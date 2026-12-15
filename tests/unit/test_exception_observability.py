"""Failure-path observability tests for broad exception boundaries.

These tests drive real production helpers and inject failures at external or
internal boundaries (plugin, persistence, worker thread) that must be isolated,
logged with context, and never silently swallowed.
"""

import ast
import json
from collections import OrderedDict
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from utils.cache import DiskCache
from utils.logging import _base_logger


@pytest.fixture
def log_records():
    """Capture loguru records at WARNING+ level."""
    records = []
    sink_id = _base_logger.add(lambda message: records.append(message.record), level="WARNING")
    try:
        yield records
    finally:
        _base_logger.remove(sink_id)


def _messages(records):
    return [record["message"] for record in records]


# ---------------------------------------------------------------------------
# Playback concurrency / plugin boundaries
# ---------------------------------------------------------------------------


def test_safe_plugin_call_logs_exception_context(log_records):
    from services.anime.playback_service import safe_plugin_call

    class Source:
        name = "broken-source"

        def search_player_src(self, url, container, event):
            raise RuntimeError("plugin exploded")

    assert (
        safe_plugin_call(
            Source().search_player_src,
            "https://example.test/episode/1",
            [],
            Event(),
        )
        is False
    )
    matching = [record for record in log_records if "plugin exploded" in record["message"]]
    assert matching
    assert "broken-source" in matching[0]["message"]
    assert "https://example.test/episode/1" in matching[0]["message"]
    assert matching[0]["exception"] is not None


def test_playback_coordinator_logs_source_failure(log_records):
    from services.anime.playback_service import PlaybackCoordinator

    source = SimpleNamespace(
        search_player_src=MockSearchPlayer(
            "https://example.test/episode/2", RuntimeError("extractor crashed")
        )
    )
    coordinator = PlaybackCoordinator({"animesdigital": source})

    assert (
        coordinator.search_player_from_page("https://example.test/episode/2", "animesdigital") == []
    )
    assert any(
        "https://example.test/episode/2" in message and "extractor crashed" in message
        for message in _messages(log_records)
    )
    assert any(record["exception"] is not None for record in log_records)


class MockSearchPlayer:
    def __init__(self, url, error):
        self.url = url
        self.error = error

    def __call__(self, url, container, event):
        raise self.error


def test_prefetch_worker_failure_is_logged_without_preparing(log_records, monkeypatch):
    from models.config import settings
    from services.anime.playback_service import PlaybackCoordinator

    monkeypatch.setattr(settings.performance, "prefetch_next_episode", True)
    source = SimpleNamespace(
        search_player_src=MockSearchPlayer(
            "https://example.test/episode/3", RuntimeError("prefetch failed")
        )
    )
    coordinator = PlaybackCoordinator({"animesdigital": source})

    worker = coordinator.prefetch("https://example.test/episode/3", "animesdigital")
    assert worker is not None
    worker.join(timeout=5)
    assert coordinator._prepared is None
    assert any("prefetch failed" in message for message in _messages(log_records))


# ---------------------------------------------------------------------------
# Anime download worker / queue
# ---------------------------------------------------------------------------


def test_download_worker_isolates_exception_and_logs(tmp_path, monkeypatch, log_records):
    from services.anime.download_service import AnimeDownloadService

    svc = AnimeDownloadService.__new__(AnimeDownloadService)
    svc.max_parallel = 1
    svc.download_dir = tmp_path
    svc.db_path = tmp_path / "db.json"
    svc._download_single_episode_with_url = MagicMock(side_effect=RuntimeError("worker boom"))

    successful, failed, corrupted = svc._download_parallel(
        "Test Anime",
        tmp_path,
        [1],
        {1: ("https://cdn.example.test/1.mp4", "source-a")},
        max_attempts=1,
        silent=True,
    )

    assert successful == 0
    assert failed == [1]
    assert corrupted == []
    matching = [record for record in log_records if "worker boom" in record["message"]]
    assert matching
    assert "Test Anime" in matching[0]["message"]
    assert "1" in matching[0]["message"]
    assert matching[0]["exception"] is not None


def test_download_candidate_discovery_failure_is_logged(tmp_path, log_records):
    from services.anime.download_service import AnimeDownloadService

    svc = AnimeDownloadService.__new__(AnimeDownloadService)
    svc.max_parallel = 1
    svc.download_dir = tmp_path
    svc.db_path = tmp_path / "db.json"

    def broken_candidates(_episode):
        raise RuntimeError("candidate lookup failed")

    successful, failed, corrupted = svc._download_parallel(
        "Candidate Anime",
        tmp_path,
        [2],
        {2: None},
        get_episode_url_candidates=broken_candidates,
        max_attempts=1,
        silent=True,
    )

    assert successful == 0
    assert failed == [2]
    assert corrupted == []
    matching = [
        record for record in log_records if "Candidate discovery failed" in record["message"]
    ]
    assert matching
    assert "candidate lookup failed" in matching[0]["message"]
    assert "2" in matching[0]["message"]


# ---------------------------------------------------------------------------
# Airing scheduler worker
# ---------------------------------------------------------------------------


def test_airing_scheduler_logs_worker_failure_and_persists_failed_state(tmp_path, log_records):
    from services.anime.airing_download_scheduler import AiringDownloadScheduler

    entry = {
        "progress": 0,
        "media": {
            "id": 77,
            "status": "RELEASING",
            "title": {"romaji": "Broken Show", "english": None},
        },
    }

    class Client:
        @staticmethod
        def is_authenticated():
            return True

        @staticmethod
        def get_airing_episodes_for_watching():
            return [entry]

    def processor(_entry, _binding):
        raise RuntimeError("processor exploded")

    scheduler = AiringDownloadScheduler(
        client=Client(),
        binding_resolver={77: {"source": "source-a"}},
        processor=processor,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.status == "failed"
    assert result.animes[0]["status"] == "failed"
    assert any("processor exploded" in message for message in _messages(log_records))
    assert any(record["exception"] is not None for record in log_records)
    saved = json.loads((tmp_path / "state.json").read_text())
    assert saved["status"] == "failed"


# ---------------------------------------------------------------------------
# Persistence / history / metadata
# ---------------------------------------------------------------------------


def test_save_history_from_event_logs_history_read_failure(monkeypatch, log_records):
    import services.core.history_service as history_service

    class BrokenStore:
        def load(self, default=None):
            raise OSError("history disk unavailable")

        def set(self, key, value):
            self.saved = (key, value)

    store = BrokenStore()
    monkeypatch.setattr(history_service, "_history_store", store)
    # The real repository fixture is empty; avoid unrelated state.
    monkeypatch.setattr(history_service.rep, "get_episode_list", lambda _title: [])

    history_service.save_history_from_event("Broken History", episode_idx=0, action="started")

    assert store.saved[0] == "Broken History"
    matching = [record for record in log_records if "Broken History" in record["message"]]
    assert matching
    assert "history disk unavailable" in matching[0]["message"]
    assert matching[0]["exception"] is not None


def test_save_history_anilist_sync_failure_logs_context(tmp_path, monkeypatch, log_records):
    import services.anilist.client as anilist_client_module
    import services.core.history_service as history_service
    from utils.persistence import JSONStore

    store = JSONStore(tmp_path / "history.json")
    monkeypatch.setattr(history_service, "_history_store", store)
    monkeypatch.setattr(history_service.rep, "get_episode_list", lambda _title: [])

    class FailingClient:
        @staticmethod
        def is_authenticated():
            return True

        @staticmethod
        def get_media_list_entry(_anilist_id):
            raise RuntimeError("anilist offline")

    monkeypatch.setattr(anilist_client_module, "anilist_client", FailingClient())

    history_service.save_history_from_event(
        "Sync Failure Anime",
        episode_idx=2,
        action="watched",
        anilist_id=123,
    )

    matching = [
        record
        for record in log_records
        if "Error syncing 'Sync Failure Anime'" in record["message"]
    ]
    assert matching
    assert "anilist offline" in matching[0]["message"]
    assert matching[0]["exception"] is not None


def test_manga_metadata_load_and_save_failures_log(tmp_path, log_records):
    from services.manga.manga_service import UnifiedMangaService

    service = UnifiedMangaService.__new__(UnifiedMangaService)
    bad_metadata = tmp_path / "bad_metadata.json"
    bad_metadata.write_text("{not valid json")
    service.metadata_file = bad_metadata

    service._load_metadata()

    assert service.manga_plugin_map == OrderedDict()
    assert any("Failed to load manga plugin metadata" in msg for msg in _messages(log_records))

    # Saving into a directory path raises IsADirectoryError (an OSError).
    service.metadata_file = tmp_path / "metadata-dir"
    service.metadata_file.mkdir()
    service.manga_plugin_map = OrderedDict({"m1": "source-a"})

    service._save_metadata()

    matching = [
        record
        for record in log_records
        if "Failed to save manga plugin metadata" in record["message"]
    ]
    assert matching
    assert matching[0]["exception"] is not None


def test_offline_sync_load_logs_corrupt_queue(tmp_path, monkeypatch, log_records):
    from services.anime import offline_sync_service

    monkeypatch.setattr(offline_sync_service, "get_data_path", lambda: tmp_path)
    (tmp_path / "offline_sync_queue.json").write_text("{broken")

    queue = offline_sync_service._load_queue()

    assert queue.entries == []
    matching = [
        record for record in log_records if "Failed to load offline sync queue" in record["message"]
    ]
    assert matching
    assert matching[0]["exception"] is not None


# ---------------------------------------------------------------------------
# Cache persistence boundary
# ---------------------------------------------------------------------------


def test_disk_cache_failures_are_logged_and_safe(tmp_path, log_records):
    cache = DiskCache(cache_dir=tmp_path / "cache")
    cache._cache = SimpleNamespace(
        get=MagicMock(side_effect=RuntimeError("get failed")),
        set=MagicMock(side_effect=RuntimeError("set failed")),
        delete=MagicMock(side_effect=RuntimeError("delete failed")),
        clear=MagicMock(side_effect=RuntimeError("clear failed")),
        __len__=MagicMock(return_value=0),
    )

    assert cache.get("key") is None
    cache.set("key", "value")
    assert cache.delete("key") is False
    cache.clear()
    stats = cache.get_stats()

    assert stats.size == 0
    messages = _messages(log_records)
    assert any("get failed" in message for message in messages)
    assert any("set failed" in message for message in messages)
    assert any("delete failed" in message for message in messages)
    assert any("clear failed" in message for message in messages)


# ---------------------------------------------------------------------------
# Shutdown / deadline and silent-pass guards
# ---------------------------------------------------------------------------


def test_fetch_json_does_not_swallow_search_deadline():
    from scrapers.core import selenium_driver
    from scrapers.core.search_deadline import SearchDeadlineExceeded
    from scrapers.core.selenium_driver import SeleniumWebDriver

    with patch("scrapers.core.selenium_driver.webdriver.Chrome") as chrome_cls:
        handle = MagicMock()
        chrome_cls.return_value = handle
        driver = SeleniumWebDriver()

    try:
        with patch.object(
            selenium_driver,
            "bounded_timeout",
            side_effect=SearchDeadlineExceeded("deadline"),
        ):
            with pytest.raises(SearchDeadlineExceeded):
                driver.fetch_json("https://example.test/api")
    finally:
        driver.close()


def test_no_silent_except_exception_pass_in_production_code():
    """Guard the acceptance criterion across production modules."""
    root = Path(__file__).resolve().parents[2]
    files = []
    for directory in (
        "services",
        "utils",
        "scrapers",
        "manga_scrapers",
        "commands",
        "ui",
        "models",
    ):
        files.extend((root / directory).rglob("*.py"))
    for extra in ("plugin_manager.py", "manga_tupi.py"):
        files.append(root / extra)

    offenders = []
    for path in files:
        source = path.read_text()
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            exc_type = node.type
            if not (
                isinstance(exc_type, ast.Name) and exc_type.id in {"Exception", "BaseException"}
            ):
                continue
            if all(isinstance(stmt, ast.Pass) for stmt in node.body):
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")

    assert offenders == []


def test_console_hides_tracebacks_while_file_log_keeps_them(tmp_path):
    """User-facing console should not print loguru exception tracebacks."""
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[2]
    env = {**os.environ, "HOME": str(tmp_path), "PYTHONPATH": str(root)}
    script = (
        "from utils.logging import configure_logging, get_logger\n"
        "configure_logging(debug=False)\n"
        "logger = get_logger('test')\n"
        "try:\n"
        "    raise RuntimeError('plugin exploded')\n"
        "except Exception as exc:\n"
        "    logger.warning('plugin failed: %r', exc, exc_info=True)\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "plugin failed: RuntimeError('plugin exploded')" in result.stderr
    assert "Traceback" not in result.stderr
    assert (
        "plugin failed: RuntimeError('plugin exploded')"
        in (tmp_path / ".local" / "state" / "ani-tupi" / "ani-tupi.log").read_text()
    )
