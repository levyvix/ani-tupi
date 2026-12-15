"""Exercise speculative extraction with an actual source and offline HTTP."""

from unittest.mock import MagicMock, patch

import httpx

from models.config import settings
from scrapers.loader import load_plugins
from services.anime.playback_coordinator import PlaybackCoordinator


def test_prefetch_only_resolves_current_source_and_consumes_once():
    sources = []
    load_plugins(sources.append, plugins=["anitube"])
    coordinator = PlaybackCoordinator({plugin.name: plugin for plugin in sources})
    page = "https://example.com/ep2"
    video = "https://cdn.example.com/ep2.m3u8"
    response = httpx.Response(
        200,
        request=httpx.Request("GET", page),
        text=f"https://api.anivideo.net/videohls.php?d={video}",
    )
    client = MagicMock()
    client.request.return_value = response
    with patch("scrapers.plugins.utils.get_shared_http_client", return_value=client):
        worker = coordinator.prefetch(page, "anitube")
        assert worker
        worker.join(timeout=2)
        assert client.request.call_count == 1
        assert coordinator.search_player_from_page(page, "anitube") == [video]
        assert client.request.call_count == 1
        assert coordinator.search_player_from_page(page, "anitube") == [video]
        assert client.request.call_count == 2


def test_prefetch_ignores_local_unknown_and_disabled_sources(monkeypatch):
    coordinator = PlaybackCoordinator({})
    assert coordinator.prefetch("file:///episode", "local") is None
    monkeypatch.setattr(settings.performance, "prefetch_next_episode", False)
    load_plugins(lambda item: coordinator.sources.update({item.name: item}), plugins=["anitube"])
    assert coordinator.prefetch("https://example.com/episode", "anitube") is None


def test_direct_stream_defers_alternatives_until_requested(repository, monkeypatch):
    from services.anime import playback_models, playback_navigation, playback_service

    monkeypatch.setattr(playback_navigation, "rep", repository)
    monkeypatch.setattr(playback_service, "rep", repository)
    load_plugins(repository.register, plugins=["anitube"])
    page = "https://example.com/episode"
    repository.add_episode_list("Title", ["1"], [page], "anitube")
    direct = "https://example.com/direct.mp4"
    result = playback_models.EpisodePlaybackResult(direct, "pattern", True, None)
    other = "https://example.com/video.m3u8"
    response = httpx.Response(
        200,
        request=httpx.Request("GET", page),
        text=f"https://api.anivideo.net/videohls.php?d={other}",
    )
    client = MagicMock()
    client.request.return_value = response
    with patch("scrapers.plugins.utils.get_shared_http_client", return_value=client):
        sources = playback_navigation.build_episode_sources(
            "Title", 1, result, defer_alternatives=True
        )
        assert result.resolve_candidate(*sources[0][:2]) == [direct]
        client.request.assert_not_called()
        assert result.resolve_candidate(*sources[1][:2]) == [other]
        client.request.assert_called_once()
