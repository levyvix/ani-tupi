"""Integration tests for the Shift+F source switch in the MPV IPC event loop.

These drive the real ``IPCHandler.ipc_event_loop`` over a real UNIX socket: a tiny
fake "MPV" accepts the connection, pushes IPC events, and records every command the
handler sends back. Only the MPV process itself is faked.
"""

import json
import socket
import threading

import pytest

from utils.video_player import VideoPlayer


class FakeMPVProcess:
    """Stands in for the MPV subprocess: alive while the socket stays open."""

    stderr = None

    def __init__(self):
        self.returncode = 0

    def poll(self):
        return None


class FakeMPV:
    """UNIX-socket server that feeds IPC events and records received commands."""

    def __init__(self, socket_path: str, events: list[dict]):
        self.socket_path = socket_path
        self.events = events
        self.commands: list[list] = []
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(socket_path)
        self._server.listen(1)
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc_info):
        self._thread.join(timeout=5)
        self._server.close()

    def _run(self):
        conn, _ = self._server.accept()
        try:
            conn.settimeout(1.0)
            for event in self.events:
                conn.sendall((json.dumps(event) + "\n").encode("utf-8"))
            buffer = ""
            while True:
                try:
                    chunk = conn.recv(4096).decode("utf-8", errors="ignore")
                except TimeoutError:
                    break
                if not chunk:
                    break
                buffer += chunk
            for line in buffer.splitlines():
                if line.strip():
                    self.commands.append(json.loads(line)["command"])
        finally:
            conn.close()


@pytest.fixture
def socket_path(tmp_path):
    return str(tmp_path / "mpv.sock")


def run_loop(socket_path: str, events: list[dict], episode_context: dict):
    """Run the real IPC loop against a fake MPV and return (result, commands)."""
    player = VideoPlayer()
    with FakeMPV(socket_path, events) as fake_mpv:
        result = player._ipc_event_loop(FakeMPVProcess(), socket_path, episode_context)
    return result, fake_mpv.commands


def commands_of(commands: list[list], name: str) -> list[list]:
    return [c for c in commands if c and c[0] == name]


class TestNextSourceSwitch:
    """Shift+F swaps the stream in place and updates the episode context."""

    def test_switch_sends_expected_command_sequence(self, socket_path):
        context = {
            "anime_title": "Test Anime",
            "episode_number": 3,
            "source": "anitube",
            "url": "https://video-anitube.mp4",
            "referrer": None,
            "candidates": [
                ("https://video-anitube.mp4", "anitube", None),
                ("https://video-animefire.mp4", "animefire", "https://page-animefire"),
            ],
            "candidates_extractor": None,
        }

        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["next-source"]}],
            context,
        )

        assert ["loadfile", "https://video-animefire.mp4", "replace"] in commands
        assert ["set_property", "referrer", "https://page-animefire"] in commands
        assert ["set_property", "start", "none"] in commands
        texts = [c[1] for c in commands_of(commands, "show-text")]
        assert "Trocando para animefire (2/2)..." in texts

        # Context now points at the new source; episode is untouched.
        assert context["source"] == "animefire"
        assert context["url"] == "https://video-animefire.mp4"
        assert context["referrer"] == "https://page-animefire"
        assert context["episode_number"] == 3

    def test_observed_time_pos_is_applied_as_start(self, socket_path):
        context = {
            "anime_title": "Test Anime",
            "episode_number": 1,
            "source": "anitube",
            "url": "https://video-anitube.mp4",
            "referrer": None,
            "candidates": [
                ("https://video-anitube.mp4", "anitube", None),
                ("https://video-animefire.mp4", "animefire", None),
            ],
            "candidates_extractor": None,
        }

        _, commands = run_loop(
            socket_path,
            [
                {"event": "property-change", "name": "time-pos", "data": 128.25},
                {"event": "client-message", "args": ["next-source"]},
            ],
            context,
        )

        start_cmds = [c for c in commands_of(commands, "set_property") if c[1] == "start"]
        assert start_cmds[0] == ["set_property", "start", "128.250"]
        # start is restored right after the swap so later loads are not offset.
        assert start_cmds[-1] == ["set_property", "start", "none"]
        assert commands.index(start_cmds[0]) < commands.index(
            ["loadfile", "https://video-animefire.mp4", "replace"]
        )

    def test_single_source_reports_no_alternative(self, socket_path):
        context = {
            "anime_title": "Test Anime",
            "episode_number": 1,
            "source": "anitube",
            "url": "https://hd.mp4",
            "referrer": None,
            "candidates": [
                ("https://hd.mp4", "anitube", None),
                ("https://sd.mp4", "anitube", None),
            ],
            "candidates_extractor": None,
        }

        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["next-source"]}],
            context,
        )

        texts = [c[1] for c in commands_of(commands, "show-text")]
        assert texts == ["Não há outra fonte disponível"]
        assert commands_of(commands, "loadfile") == []
        assert context["source"] == "anitube"

    def test_missing_candidates_reports_unavailable(self, socket_path):
        context = {
            "anime_title": "Test Anime",
            "episode_number": 1,
            "source": "anitube",
            "url": "https://hd.mp4",
            "referrer": None,
        }

        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["next-source"]}],
            context,
        )

        texts = [c[1] for c in commands_of(commands, "show-text")]
        assert texts == ["Troca de fonte não disponível"]
        assert commands_of(commands, "loadfile") == []

    def test_lazy_candidate_is_extracted_on_switch(self, socket_path):
        """With lazy sources the page URL is resolved only when the user switches."""
        extracted = []

        def extractor(page_url, source):
            extracted.append((page_url, source))
            return ["https://video-animefire.mp4"]

        context = {
            "anime_title": "Test Anime",
            "episode_number": 1,
            "source": "anitube",
            "url": "https://video-anitube.mp4",
            "referrer": "https://page-anitube",
            "candidates": [
                ("https://page-anitube", "anitube", None),
                ("https://page-animefire", "animefire", None),
            ],
            "candidates_extractor": extractor,
        }

        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["next-source"]}],
            context,
        )

        assert extracted == [("https://page-animefire", "animefire")]
        assert ["loadfile", "https://video-animefire.mp4", "replace"] in commands
        # The page doubles as referrer when the candidate has none.
        assert context["referrer"] == "https://page-animefire"

    def test_failed_extraction_keeps_current_source(self, socket_path):
        context = {
            "anime_title": "Test Anime",
            "episode_number": 1,
            "source": "anitube",
            "url": "https://video-anitube.mp4",
            "referrer": None,
            "candidates": [
                ("https://page-anitube", "anitube", None),
                ("https://page-animefire", "animefire", None),
            ],
            "candidates_extractor": lambda page_url, source: None,
        }

        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["next-source"]}],
            context,
        )

        texts = [c[1] for c in commands_of(commands, "show-text")]
        assert "Falha ao carregar a fonte animefire" in texts
        assert commands_of(commands, "loadfile") == []
        assert context["source"] == "anitube"


class TestHistoryAfterSwitch:
    """History must credit the source actually being watched."""

    def test_mark_next_after_switch_saves_new_source(self, socket_path, monkeypatch):
        saved = {}

        def fake_save_history_from_event(**kwargs):
            saved.update(kwargs)

        monkeypatch.setattr(
            "services.core.history_service.save_history_from_event",
            fake_save_history_from_event,
        )
        from services.repository import rep

        monkeypatch.setattr(rep, "search_player", lambda title, ep: "https://next-episode.mp4")

        context = {
            "anime_title": "Test Anime",
            "episode_number": 3,
            "total_episodes": 12,
            "source": "anitube",
            "url": "https://video-anitube.mp4",
            "referrer": None,
            "anilist_id": None,
            "candidates": [
                ("https://video-anitube.mp4", "anitube", None),
                ("https://video-animefire.mp4", "animefire", None),
            ],
            "candidates_extractor": None,
        }

        result, _ = run_loop(
            socket_path,
            [
                {"event": "client-message", "args": ["next-source"]},
                {"event": "client-message", "args": ["mark-next"]},
            ],
            context,
        )

        assert saved["source"] == "animefire"
        assert saved["episode_idx"] == 2
        assert result.data["source"] == "animefire"


class TestLocalEpisodeNavigation:
    """Shift+N/Shift+P navigate downloaded files without hitting scrapers."""

    def _context(self, episode_number: int) -> dict:
        return {
            "anime_title": "Test Anime",
            "episode_number": episode_number,
            "total_episodes": 2,
            "source": "local",
            "url": f"file:///tmp/{episode_number}.mkv",
            "referrer": None,
            "anilist_id": 42,
            "local_episodes": [
                (1, "file:///tmp/1.mkv"),
                (2, "file:///tmp/2.mkv"),
            ],
        }

    def test_mark_next_loads_next_local_file_without_scraping(self, socket_path, monkeypatch):
        saved = {}
        search_calls = []

        def fake_save_history_from_event(**kwargs):
            saved.update(kwargs)

        def fake_search_player(title, episode):
            search_calls.append((title, episode))
            return "https://online-next.mp4"

        monkeypatch.setattr(
            "services.core.history_service.save_history_from_event",
            fake_save_history_from_event,
        )
        from services.repository import rep

        monkeypatch.setattr(rep, "search_player", fake_search_player)

        context = self._context(1)
        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["mark-next"]}],
            context,
        )

        assert ["loadfile", "file:///tmp/2.mkv", "replace"] in commands
        assert search_calls == []
        assert context["episode_number"] == 2
        assert context["url"] == "file:///tmp/2.mkv"
        assert saved["source"] == "local"
        assert saved["episode_idx"] == 0

    def test_mark_next_at_last_local_episode_does_not_fall_back_online(
        self, socket_path, monkeypatch
    ):
        monkeypatch.setattr(
            "services.core.history_service.save_history_from_event",
            lambda **kwargs: None,
        )
        from services.repository import rep

        def fake_search_player(title, episode):
            raise AssertionError("local navigation must not call scraper search")

        monkeypatch.setattr(rep, "search_player", fake_search_player)

        context = self._context(2)
        result, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["mark-next"]}],
            context,
        )

        assert result.action != "next"
        assert commands_of(commands, "loadfile") == []
        texts = [c[1] for c in commands_of(commands, "show-text")]
        assert "Não há mais episódios disponíveis" in texts
        assert context["episode_number"] == 2

    def test_failed_online_mark_next_does_not_advance_to_missing_episode(
        self, socket_path, monkeypatch
    ):
        """A failed next lookup must not surface action=next for that episode."""
        saved = []

        def fake_save_history_from_event(**kwargs):
            saved.append(kwargs)

        monkeypatch.setattr(
            "services.core.history_service.save_history_from_event",
            fake_save_history_from_event,
        )
        from services.repository import rep

        monkeypatch.setattr(rep, "search_player", lambda title, ep: None)

        context = {
            "anime_title": "Test Anime",
            "episode_number": 9,
            "total_episodes": 12,
            "source": "anitube",
            "url": "https://video-9.mp4",
            "referrer": None,
            "anilist_id": 42,
        }
        result, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["mark-next"]}],
            context,
        )

        assert result.action != "next"
        assert context["episode_number"] == 9
        assert len(saved) == 1
        assert saved[0]["episode_idx"] == 8
        texts = [c[1] for c in commands_of(commands, "show-text")]
        assert any("Não há mais episódios" in text for text in texts)

    def test_previous_loads_previous_local_file_without_scraping(self, socket_path, monkeypatch):
        from services.repository import rep

        def fake_search_player(title, episode):
            raise AssertionError("local navigation must not call scraper search")

        monkeypatch.setattr(rep, "search_player", fake_search_player)

        context = self._context(2)
        _, commands = run_loop(
            socket_path,
            [{"event": "client-message", "args": ["previous"]}],
            context,
        )

        assert ["loadfile", "file:///tmp/1.mkv", "replace"] in commands
        assert context["episode_number"] == 1
        assert context["url"] == "file:///tmp/1.mkv"


@pytest.mark.parametrize(
    ("source", "total", "expected"), [("anitube", 2, 1), ("local", 2, 0), ("anitube", 1, 0)]
)
def test_prefetch_only_once_near_end(socket_path, repository, monkeypatch, source, total, expected):
    from types import SimpleNamespace

    import httpx
    from scrapers.loader import load_plugins
    from models.config import settings

    monkeypatch.setattr(settings.performance, "prefetch_percent", 85)
    monkeypatch.setattr(settings.performance, "prefetch_next_episode", True)
    monkeypatch.setattr("services.repository.rep", repository)
    load_plugins(repository.register, plugins=["anitube"])
    page = "https://example.com/2"
    repository.add_episode_list("Test", ["1", "2"], ["https://example.com/1", page], "anitube")
    requested = []

    def request(method, url, **kwargs):
        requested.append(url)
        return httpx.Response(
            200,
            request=httpx.Request(method, url),
            text="https://api.anivideo.net/videohls.php?d=https://example.com/2.m3u8",
        )

    monkeypatch.setattr(
        "scrapers.plugins.utils.get_shared_http_client",
        lambda: SimpleNamespace(request=request),
    )
    context = {
        "anime_title": "Test",
        "episode_number": 1,
        "total_episodes": total,
        "source": source,
    }
    events = [
        {"event": "property-change", "name": "percent-pos", "data": percent}
        for percent in (84, 85, 86)
    ]
    run_loop(socket_path, events, context)
    assert requested == [page] * expected
    if expected:
        assert repository.search_player("Test", 2) == "https://example.com/2.m3u8"
        assert requested == [page]
