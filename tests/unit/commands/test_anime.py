"""Unit tests for anime command menu layering helpers."""

import importlib
import json
from datetime import datetime
from unittest.mock import patch
from types import SimpleNamespace

import pytest

from models.models import AnimeDownloadDatabase, AnimeDownloadHistory, DownloadedEpisode


def _make_ctx(episode_idx: int = 1, total: int = 3):
    """Create PlaybackContext test fixture."""
    mod = importlib.import_module("services.anime.playback_service")
    return mod.PlaybackContext(
        anime_title="Test Anime",
        episode_idx=episode_idx,
        source="animefire",
        anilist_id=None,
        anilist_title=None,
        total_episodes_anilist=None,
        num_episodes=total,
        episode_list=tuple(f"Episódio {i}" for i in range(1, total + 1)),
    )


def test_build_post_playback_options_middle_episode():
    """Should include previous and next options when not at boundaries."""
    anime_cmd = importlib.import_module("commands.anime")
    ctx = _make_ctx(episode_idx=1, total=3)

    opts = anime_cmd.build_post_playback_options(ctx)

    assert any("▶️  Próximo" in opt for opt in opts)
    assert any("◀️  Anterior" in opt for opt in opts)
    assert "📋 Escolher outro episódio" in opts
    assert "📥 Baixar para assistir depois" in opts
    assert "🔄 Trocar fonte" in opts


def test_build_post_playback_options_last_episode_prioritizes_back_option():
    """Last episode should offer a safe back option before previous episode."""
    anime_cmd = importlib.import_module("commands.anime")
    ctx = _make_ctx(episode_idx=2, total=3)

    opts = anime_cmd.build_post_playback_options(ctx)

    assert opts[0] == "↩️  Voltar ao menu anterior"
    assert not any("▶️  Próximo" in opt for opt in opts)
    assert any("◀️  Anterior" in opt for opt in opts)


def test_select_episode_from_menu_returns_none_on_back():
    """Back from episode selection should return None, not raise/exit."""
    ui = importlib.import_module("ui.components")
    anime_cmd = importlib.import_module("commands.anime")
    ctx = _make_ctx()

    with patch.object(ui, "menu_navigate_episodes", return_value=None):
        selected_ctx = anime_cmd.select_episode_from_menu(ctx)

    assert selected_ctx is None


def test_select_episode_from_menu_returns_updated_context():
    """Selecting an episode should navigate to chosen index."""
    playback = importlib.import_module("services.anime.playback_service")
    ui = importlib.import_module("ui.components")
    anime_cmd = importlib.import_module("commands.anime")
    ctx = _make_ctx(episode_idx=0, total=3)

    with patch.object(ui, "menu_navigate_episodes", return_value=2):
        with patch.object(playback, "navigate_episodes", return_value="new_ctx") as mock_nav:
            selected_ctx = anime_cmd.select_episode_from_menu(ctx)

    assert selected_ctx == "new_ctx"
    mock_nav.assert_called_once_with(ctx, "choose", 2)


def test_build_episode_sources_keeps_fast_path_and_fallback_sources():
    """Fast-path URL should not suppress repository fallback sources."""
    playback = importlib.import_module("services.anime.playback_service")
    url_result = SimpleNamespace(
        success=True,
        player_url="https://cdn.example.com/ep8.m3u8",
        source="animefire",
    )

    with patch.object(
        playback.rep,
        "get_all_episode_sources",
        return_value=[
            ("https://animefire.example/ep8", "animefire"),
            ("https://animesdigital.example/ep8", "animesdigital"),
            ("https://anitube.example/ep8", "anitube"),
        ],
    ):
        with patch.object(
            playback.rep,
            "search_player_from_page",
            side_effect=[
                ["https://animesdigital.cdn/ep8.m3u8", "https://animesdigital.cdn/ep8-blogger.mp4"],
                ["https://anitube.cdn/ep8.m3u8"],
            ],
        ) as mock_extract:
            sources = playback.build_episode_sources("Kami no Shizuku", 8, url_result)

    assert sources == [
        ("https://cdn.example.com/ep8.m3u8", "animefire", None),
        (
            "https://animesdigital.cdn/ep8.m3u8",
            "animesdigital",
            "https://animesdigital.example/ep8",
        ),
        (
            "https://animesdigital.cdn/ep8-blogger.mp4",
            "animesdigital",
            "https://animesdigital.example/ep8",
        ),
        ("https://anitube.cdn/ep8.m3u8", "anitube", "https://anitube.example/ep8"),
    ]
    assert mock_extract.call_count == 2


@pytest.mark.parametrize("online", [True, False])
def test_local_episode_is_deleted_immediately_after_confirmation(
    monkeypatch, tmp_path, online, test_settings, console_messages
):
    """Confirmation must remove the local file before AniList sync, even offline."""
    anime_cmd = importlib.import_module("commands.anime")
    ui = importlib.import_module("ui.components")
    from services.anime import playback_sync

    local_module = importlib.import_module("services.anime.local_anime_service")
    history_module = importlib.import_module("services.core.history_service")
    offline_module = importlib.import_module("services.anime.offline_sync_service")
    from utils.persistence import JSONStore

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    download_dir = tmp_path / "downloads"
    download_dir.mkdir()
    anime_dir = download_dir / "anilist-42"
    anime_dir.mkdir()
    ep_file = anime_dir / "11.mkv"
    ep_file.write_bytes(b"x" * (1024 * 1024))

    db = AnimeDownloadDatabase()
    db.anime["Romaji Title"] = AnimeDownloadHistory(
        anime_title="Romaji Title",
        anilist_id=42,
        episodes={
            11: DownloadedEpisode(
                episode_number=11,
                file_path=ep_file,
                file_size_mb=1.0,
                source="local",
                downloaded_at=datetime.now(),
                status="success",
            )
        },
        total_size_mb=1.0,
    )
    (state_dir / "anime_downloads.json").write_text(
        json.dumps(db.model_dump(mode="json"), default=str)
    )

    monkeypatch.setattr(local_module, "get_data_path", lambda: state_dir)
    monkeypatch.setattr(local_module.settings.anime_download, "download_directory", download_dir)
    monkeypatch.setattr(history_module, "_history_store", JSONStore(state_dir / "history.json"))
    monkeypatch.setattr(ui, "menu_navigate", lambda *args, **kwargs: "✅ Sim, assisti até o final")
    monkeypatch.setattr(offline_module, "get_data_path", lambda: state_dir)
    monkeypatch.setattr(test_settings.offline_sync, "delete_after_watch", True)
    file_existed_at_sync = []

    def is_authenticated():
        file_existed_at_sync.append(ep_file.exists())
        return online

    client = SimpleNamespace(
        is_authenticated=is_authenticated,
        get_anime_by_id=lambda _: SimpleNamespace(episodes=12),
        is_in_any_list=lambda _: True,
        get_media_list_entry=lambda _: SimpleNamespace(status="CURRENT"),
        update_progress=lambda anime_id, episode: (anime_id, episode) == (42, 11),
    )
    monkeypatch.setattr(playback_sync, "anilist_client", client)
    confirmed = anime_cmd.handle_post_playback_confirmation(
        "English Title",
        11,
        12,
        42,
        "local",
        is_local=True,
        file_path=ep_file,
    )

    assert confirmed is True
    assert file_existed_at_sync == [False]
    assert not ep_file.exists()
    if online:
        assert console_messages == [
            "Episódio 11 · progresso salvo no AniList · arquivo local apagado"
        ]
    else:
        assert console_messages == [
            "Episódio 11 · progresso salvo localmente, sincronização com o AniList pendente · arquivo local apagado"
        ]
        assert offline_module._load_queue().entries[0].is_local
