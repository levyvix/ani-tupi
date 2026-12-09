"""Tests for local anime library navigation flow."""

import importlib
from pathlib import Path

from utils.video_player import VideoPlaybackResult


class _FakeLocalAnimeService:
    """In-memory local anime service for flow tests."""

    def __init__(self, base: Path, by_identity=None):
        self._episodes: dict[str, list[tuple[int, Path]]] = {
            "Naruto": [(1, base / "1.mp4"), (2, base / "2.mp4")],
            "Bleach": [(1, base / "10.mp4")],
        }
        self._by_identity = by_identity or {}

    def get_downloaded_anime_list(self) -> list[str]:
        return sorted([title for title, episodes in self._episodes.items() if episodes])

    def get_anime_info(self, anime_title: str) -> dict:
        return {"total_episodes": len(self._episodes.get(anime_title, []))}

    def get_downloaded_episodes(self, anime_title: str) -> list[tuple[int, Path]]:
        if anime_title not in self._episodes:
            raise FileNotFoundError(anime_title)
        return list(self._episodes[anime_title])

    def get_downloaded_episodes_by_identity(self, anilist_id: int, **kwargs):
        return list(self._by_identity.get(anilist_id, []))

    def delete_episode(self, anime_title: str, episode_num: int, *, anilist_id=None) -> bool:
        if anime_title not in self._episodes:
            return False
        original = self._episodes[anime_title]
        kept = [entry for entry in original if entry[0] != episode_num]
        self._episodes[anime_title] = kept
        return len(kept) != len(original)


def _patch_common(monkeypatch, tmp_path, menu_returns, by_identity=None):
    """Patch local anime command dependencies for deterministic tests."""
    anime_cmd = importlib.import_module("commands.anime")
    local_anime = importlib.import_module("commands.local_anime")

    service = _FakeLocalAnimeService(tmp_path, by_identity=by_identity)
    calls = []
    menu_iter = iter(menu_returns)

    def fake_menu(opts, msg="", **kwargs):
        calls.append((msg, list(opts)))
        return next(menu_iter)

    class FakePlayer:
        call_count = 0

        def play_episode(self, **kwargs):
            FakePlayer.call_count += 1
            return VideoPlaybackResult(exit_code=0, action="quit", data=None)

    monkeypatch.setattr(local_anime, "LocalAnimeService", lambda: service)
    monkeypatch.setattr(local_anime, "menu_navigate", fake_menu)
    monkeypatch.setattr(local_anime, "VideoPlayer", FakePlayer)
    monkeypatch.setattr(local_anime, "_discover_anilist_id", lambda _title: None)
    monkeypatch.setattr(anime_cmd, "handle_post_playback_confirmation", lambda **kwargs: True)

    return local_anime, calls, FakePlayer


def test_back_inside_anime_returns_to_local_library_list(monkeypatch, tmp_path):
    """Back from episode list should return to anime list, not exit local library."""
    local_anime, calls, fake_player = _patch_common(
        monkeypatch,
        tmp_path,
        [
            "Naruto (2 eps)",  # Select anime
            None,  # Back from episode list
            None,  # Exit from local library anime list
        ],
    )

    local_anime.handle_local_library_playback(args=None)

    local_menu_calls = [msg for msg, _ in calls if "Biblioteca Local - Selecione um anime" in msg]
    assert len(local_menu_calls) == 2
    assert fake_player.call_count == 0


def test_post_playback_back_to_anime_library_returns_to_episode_list(monkeypatch, tmp_path):
    """Back to anime library after playback should land on episode list of same anime."""
    local_anime, calls, fake_player = _patch_common(
        monkeypatch,
        tmp_path,
        [
            "Naruto (2 eps)",  # Select anime
            "Episódio 1",  # Select episode
            "▶️  Assistir agora",  # Episode actions
            "📚 Voltar à biblioteca do anime",  # Post playback
            None,  # Back from episode list to anime list
            None,  # Exit local library list
        ],
    )

    local_anime.handle_local_library_playback(args=None)

    episode_list_calls = [msg for msg, _ in calls if "Selecione um episódio" in msg]
    assert len(episode_list_calls) == 2
    assert fake_player.call_count == 1


def test_post_playback_back_to_local_library_returns_to_anime_list(monkeypatch, tmp_path):
    """Back to local library after playback should jump to anime list directly."""
    local_anime, calls, _ = _patch_common(
        monkeypatch,
        tmp_path,
        [
            "Naruto (2 eps)",  # Select anime
            "Episódio 1",  # Select episode
            "▶️  Assistir agora",  # Episode actions
            "📂 Voltar à biblioteca local",  # Post playback
            None,  # Exit local library list
        ],
    )

    local_anime.handle_local_library_playback(args=None)

    local_menu_calls = [msg for msg, _ in calls if "Biblioteca Local - Selecione um anime" in msg]
    episode_list_calls = [msg for msg, _ in calls if "Selecione um episódio" in msg]
    assert len(local_menu_calls) == 2
    assert len(episode_list_calls) == 1


class TestPlayDownloadedEpisodes:
    """The AniList/airing flow opens the local selector without scraping."""

    def test_continue_option_plays_next_downloaded_episode(self, monkeypatch, tmp_path):
        ep5 = tmp_path / "5.mp4"
        ep6 = tmp_path / "6.mp4"
        local_anime, calls, fake_player = _patch_common(
            monkeypatch,
            tmp_path,
            [
                "▶️  Continuar do episódio 6",  # selector
                "📂 Voltar à biblioteca local",  # exit after playback
            ],
            by_identity={42: [(5, ep5), (6, ep6)]},
        )

        handled = local_anime.play_downloaded_episodes(
            "Search Title",
            anilist_id=42,
            continue_from=5,
            allow_online=True,
        )

        assert handled is True
        assert fake_player.call_count == 1
        selector_options = next(opts for msg, opts in calls if "Selecione um episódio" in msg)
        assert selector_options == [
            "▶️  Continuar do episódio 6",
            "Episódio 5",
            "Episódio 6",
            local_anime.ONLINE_EPISODES_OPTION,
        ]

    def test_continue_skips_gap_to_next_downloaded_episode(self, monkeypatch, tmp_path):
        ep7 = tmp_path / "7.mp4"
        local_anime, calls, fake_player = _patch_common(
            monkeypatch,
            tmp_path,
            ["▶️  Continuar do episódio 7", "📂 Voltar à biblioteca local"],
            by_identity={42: [(7, ep7)]},
        )

        assert local_anime.play_downloaded_episodes(
            "Search Title", anilist_id=42, continue_from=5, allow_online=True
        )
        assert fake_player.call_count == 1
        selector_options = next(opts for msg, opts in calls if "Selecione um episódio" in msg)
        assert "▶️  Continuar do episódio 7" in selector_options

    def test_online_choice_falls_back_to_caller(self, monkeypatch, tmp_path):
        local_anime = importlib.import_module("commands.local_anime")
        _, _calls, fake_player = _patch_common(
            monkeypatch,
            tmp_path,
            [local_anime.ONLINE_EPISODES_OPTION],
            by_identity={42: [(5, tmp_path / "5.mp4")]},
        )

        handled = local_anime.play_downloaded_episodes(
            "Search Title",
            anilist_id=42,
            continue_from=4,
            allow_online=True,
        )

        assert handled is False
        assert fake_player.call_count == 0

    def test_no_downloads_returns_false_without_menu(self, monkeypatch, tmp_path):
        local_anime, calls, fake_player = _patch_common(monkeypatch, tmp_path, [])

        handled = local_anime.play_downloaded_episodes("Unknown", anilist_id=42)

        assert handled is False
        assert calls == []
        assert fake_player.call_count == 0
