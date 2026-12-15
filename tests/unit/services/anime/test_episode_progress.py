"""Tests for episode-source loading progress updates."""

from services.anime import episode_progress


def test_episode_progress_callback_updates_loading_message(monkeypatch):
    messages = []
    monkeypatch.setattr(episode_progress.ui_bridge, "update_loading", messages.append)

    episode_progress.episode_progress_callback(
        {
            "total_sources": 3,
            "completed_sources": ["fast"],
            "episode_count": 12,
        }
    )

    assert messages == ["Carregando episódios... 1/3 fontes · 12 episódios"]
