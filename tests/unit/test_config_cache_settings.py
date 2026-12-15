"""Tests for consolidated cache/performance settings and legacy migration."""

import json

from models import config as config_module
from models.anime import ScrapedEpisodes
from models.config import AppSettings, load_user_settings_overrides, settings
from services.core.settings_management_service import SettingsManagementService
from services.repository.episode_cache import fetch_episode_batches
from services.repository.player_repository import PlayerRepository
from services.repository.search_repository import SearchRepository, _negative_search_cache_key
from utils import cache as cache_module
from utils.cache import MemoryCache, create_cache
from utils.title_normalization import normalize_search_cache_key


def test_legacy_settings_file_maps_aliases_and_drops_dead_keys(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps(
            {
                "cache": {
                    "video_url_cache_ttl_seconds": 240,
                    "cache_max_size_bytes": 200 * 1024 * 1024,
                    "anilist_auto_discover": False,
                    "background_refresh_enabled": True,
                    "background_refresh_threshold_seconds": 600,
                    "background_refresh_max_workers": 4,
                },
                "performance": {
                    "search_cache_ttl": 120,
                    "episodes_cache_ttl": 900,
                    "http_retry_attempts": 5,
                    "source_ttls": {"search": 5},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(config_module, "get_user_settings_file", lambda: settings_file)

    overrides = load_user_settings_overrides()
    parsed = AppSettings.model_validate(overrides)

    assert parsed.cache.search_cache_ttl_seconds == 120
    assert parsed.cache.episodes_cache_ttl_seconds == 900
    assert parsed.performance.video_url_cache_ttl_seconds == 240
    assert parsed.performance.smart_cache_max_size_mb == 200

    assert "search_cache_ttl" not in overrides["performance"]
    assert "episodes_cache_ttl" not in overrides["performance"]
    assert "http_retry_attempts" not in overrides["performance"]
    assert "source_ttls" not in overrides["performance"]
    assert "video_url_cache_ttl_seconds" not in overrides["cache"]
    assert "cache_max_size_bytes" not in overrides["cache"]
    assert "anilist_auto_discover" not in overrides["cache"]
    assert "background_refresh_enabled" not in overrides["cache"]
    assert "background_refresh_threshold_seconds" not in overrides["cache"]
    assert "background_refresh_max_workers" not in overrides["cache"]
    assert not hasattr(parsed.cache, "background_refresh_enabled")
    assert not hasattr(parsed.performance, "http_retry_attempts")


def test_canonical_keys_win_over_legacy_aliases():
    parsed = AppSettings.model_validate(
        {
            "cache": {
                "search_cache_ttl_seconds": 600,
                "episodes_cache_ttl_seconds": 1200,
            },
            "performance": {
                "search_cache_ttl": 120,
                "episodes_cache_ttl": 300,
                "video_url_cache_ttl_seconds": 720,
                "smart_cache_max_size_mb": 80,
            },
        }
    )

    assert parsed.cache.search_cache_ttl_seconds == 600
    assert parsed.cache.episodes_cache_ttl_seconds == 1200
    assert parsed.performance.video_url_cache_ttl_seconds == 720
    assert parsed.performance.smart_cache_max_size_mb == 80


def test_search_cache_ttl_setting_controls_saved_cache_ttl(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    memory_cache = MemoryCache(default_ttl=99999)
    monkeypatch.setattr(cache_module, "_global_cache", memory_cache)
    monkeypatch.setattr(settings.cache, "search_cache_ttl_seconds", 123)

    try:
        repo._save_cache("consulta", verbose=False)
        key = normalize_search_cache_key("consulta")
        assert memory_cache._cache[key].ttl == 123
    finally:
        SearchRepository.reset_singleton()


def test_memory_cache_default_ttl_follows_search_cache_ttl(monkeypatch):
    monkeypatch.setattr(settings.cache, "search_cache_ttl_seconds", 456)
    monkeypatch.setattr(settings.performance, "smart_cache_max_size_mb", 50)

    memory_cache = create_cache("memory")
    memory_cache.set("key", "value")

    assert memory_cache._cache["key"].ttl == 456


def test_episodes_cache_ttl_setting_controls_batch_cache_ttl(monkeypatch):
    class FakePlugin:
        name = "fake"

        def search_episodes(self, anime, url, params):
            return [
                ScrapedEpisodes(
                    titles=["Episode 1"],
                    urls=["https://example.org/episode-1"],
                    source=self.name,
                    season=1,
                )
            ]

    memory_cache = MemoryCache(default_ttl=99999)
    monkeypatch.setattr(cache_module, "_global_cache", memory_cache)
    monkeypatch.setattr(settings.cache, "episodes_cache_enabled", True)
    monkeypatch.setattr(settings.cache, "episodes_cache_ttl_seconds", 180)
    monkeypatch.setattr(settings.cache, "finished_episodes_cache_ttl_seconds", 7200)

    batches = fetch_episode_batches(
        FakePlugin(),
        "Anime",
        "https://example.org/anime",
        {"season": 1},
        anilist_id=99,
    )

    assert len(batches) == 1
    batch_item = next(iter(memory_cache._cache.values()))
    assert batch_item.ttl == 180


def test_video_url_cache_ttl_setting_controls_player_repository_cache(monkeypatch):
    PlayerRepository.reset_singleton()
    repo = PlayerRepository()
    memory_cache = MemoryCache(default_ttl=99999)
    monkeypatch.setattr(cache_module, "_global_cache", memory_cache)
    monkeypatch.setattr(settings.performance, "video_url_cache_ttl_seconds", 222)

    try:
        repo.set_video_url("Anime", 1, "https://example.org/video.mp4")
        assert memory_cache._cache["video:anime:ep:1"].ttl == 222
        assert repo.get_video_url("Anime", 1) == "https://example.org/video.mp4"
    finally:
        PlayerRepository.reset_singleton()


def test_cache_menu_exposes_only_effective_fields():
    service = SettingsManagementService()
    fields = {field for _, field in service.fields_in_category("cache")}

    assert {
        "search_cache_ttl_seconds",
        "episodes_cache_ttl_seconds",
        "video_url_cache_ttl_seconds",
        "smart_cache_max_size_mb",
    } <= fields
    assert not fields & {
        "search_cache_ttl",
        "episodes_cache_ttl",
        "cache_max_size_bytes",
        "background_refresh_enabled",
        "background_refresh_threshold_seconds",
        "background_refresh_max_workers",
        "http_retry_attempts",
        "source_ttls",
        "anilist_auto_discover",
    }


def test_negative_search_cache_ttl_setting_controls_saved_cache_ttl(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    memory_cache = MemoryCache(default_ttl=99999)
    monkeypatch.setattr(cache_module, "_global_cache", memory_cache)
    monkeypatch.setattr(settings.cache, "negative_search_cache_ttl_seconds", 77)

    try:
        repo._save_negative_cache("consulta")
        key = _negative_search_cache_key("consulta")
        assert memory_cache._cache[key].ttl == 77
    finally:
        SearchRepository.reset_singleton()


def test_negative_search_cache_ttl_validation_allows_zero_and_rejects_negative():
    import pytest
    from pydantic import ValidationError

    assert (
        AppSettings.model_validate(
            {"cache": {"negative_search_cache_ttl_seconds": 0}}
        ).cache.negative_search_cache_ttl_seconds
        == 0
    )

    with pytest.raises(ValidationError):
        AppSettings.model_validate({"cache": {"negative_search_cache_ttl_seconds": -1}})
