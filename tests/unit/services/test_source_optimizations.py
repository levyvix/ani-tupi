"""Exercise search budgets, persistent ordering and per-source episode cache."""

from threading import Event
from time import monotonic
from types import SimpleNamespace

import httpx
import pytest

from models.config import settings
from scrapers.loader import load_plugins
from services.repository.source_priority import order_sources, record_playback
from utils import cache


def test_playback_preference_survives_restart_and_respects_variants(
    repository, tmp_path, monkeypatch
):
    monkeypatch.setattr(cache, "_global_cache", cache.DiskCache(tmp_path))
    monkeypatch.setattr(settings.plugins, "priority_order", ["a", "b"])
    for source in ("a", "b"):
        repository.add_episode_list(
            "Anime", ["1", "2"], ["https://example.org/1", "https://example.org/2"], source
        )
    record_playback("Anime", "b", successful=True)
    monkeypatch.setattr(cache, "_global_cache", cache.DiskCache(tmp_path))
    assert repository.get_episode_url_and_source("Anime", 2) == ("https://example.org/2", "b")
    assert repository.get_all_episode_sources("Anime", 2) == [
        ("https://example.org/2", "b"),
        ("https://example.org/2", "a"),
    ]
    entries = [("https://example.org/1", "a"), ("https://example.org/2", "b")]
    assert order_sources(entries, "Anime Dublado") == entries
    record_playback("Anime", "b", successful=False)
    assert order_sources(entries, "Anime") == entries
    record_playback("Anime", "b", successful=True)
    assert order_sources(entries, "Anime") == entries[::-1]


def test_source_cooldown_expires(monkeypatch):
    monkeypatch.setattr(settings.plugins, "priority_order", ["a", "b"])
    monkeypatch.setattr(settings.performance, "source_cooldown_seconds", 10)
    monkeypatch.setattr("time.time", lambda: 100.0)
    entries = [("https://example.org/1", "a"), ("https://example.org/2", "b")]
    record_playback("Anime", "a", successful=False)
    assert order_sources(entries, "Anime") == entries[::-1]
    monkeypatch.setattr("time.time", lambda: 111.0)
    assert order_sources(entries, "Anime") == entries


def test_progressive_search_exhausts_one_budget(repository, monkeypatch):
    load_plugins(repository.register, plugins=["sushianimes"])
    monkeypatch.setattr(settings.performance, "search_timeout_seconds", 0.12)
    calls = []
    release = Event()

    def request(method, url, **kwargs):
        calls.append(url)
        if len(calls) > 1:
            release.wait(timeout=2)
        return httpx.Response(200, request=httpx.Request(method, url), text="")

    monkeypatch.setattr(
        "scrapers.plugins.utils.get_shared_http_client",
        lambda: SimpleNamespace(request=request),
    )
    try:
        start = monotonic()
        results = repository.search_anime("Multiple search terms here", verbose=False)
        assert monotonic() - start < 1
        assert len(calls) == 2
        assert results.metadata["timed_out_sources"] == ["sushianimes"]
        assert (
            order_sources([("u", "sushianimes"), ("v", "ok")], "Multiple", priority=[])[0][1]
            == "ok"
        )
    finally:
        release.set()


@pytest.mark.parametrize(
    ("status", "expected_calls"), [("FINISHED", 1), ("RELEASING", 2), (None, 2)]
)
def test_episode_cache_preserves_source_and_expires_by_status(
    repository, monkeypatch, status, expected_calls
):
    load_plugins(repository.register, plugins=["sushianimes"])
    monkeypatch.setattr(settings.cache, "episodes_cache_enabled", True)
    monkeypatch.setattr(settings.cache, "episodes_cache_ttl_seconds", 60)
    monkeypatch.setattr(settings.cache, "finished_episodes_cache_ttl_seconds", 600)
    monkeypatch.setattr("time.time", lambda: 100.0)
    if status:
        cache.get_cache().set("anilist_meta:77", {"status": status})
    calls = []

    def request(method, url, **kwargs):
        calls.append(url)
        return httpx.Response(
            200,
            request=httpx.Request(method, url),
            text="""
            <div class="episodes tab-content">
              <div class="tab-pane" id="season-1">
                <a href="/anime/example/1" title="Episode 1"></a>
              </div>
            </div>""",
        )

    monkeypatch.setattr(
        "scrapers.plugins.utils.get_shared_http_client",
        lambda: SimpleNamespace(request=request),
    )
    repository.add_anime("Example", "https://example.org/catalog", "sushianimes", {"season": 1})
    repository.search_episodes("Example", anilist_id=77)
    repository.search_episodes("Example", anilist_id=77)
    assert len(calls) == 1
    monkeypatch.setattr("time.time", lambda: 161.0)
    repository.search_episodes("Example", anilist_id=77)
    assert len(calls) == expected_calls
    assert repository.get_episode_url_and_source("Example", 1) == (
        "https://sushianimes.com.br/anime/example/1",
        "sushianimes",
    )


@pytest.mark.parametrize("backend", ["memory", "disk", "hybrid"])
def test_clear_single_title_invalidates_only_its_episode_batches(
    repository, monkeypatch, tmp_path, backend
):
    from commands.cache import handle_clear_cache

    monkeypatch.setattr(settings.cache, "cache_dir", tmp_path)
    monkeypatch.setattr(cache, "_global_cache", cache.create_cache(backend))
    load_plugins(repository.register, plugins=["sushianimes"])
    calls = []

    def request(method, url, **kwargs):
        calls.append(url)
        return httpx.Response(
            200,
            request=httpx.Request(method, url),
            text="""
            <div class="episodes tab-content">
              <div class="tab-pane" id="season-1">
                <a href="/anime/example/1" title="Episode 1"></a>
              </div>
            </div>""",
        )

    monkeypatch.setattr(
        "scrapers.plugins.utils.get_shared_http_client",
        lambda: SimpleNamespace(request=request),
    )
    for title in ["Example", "Example 2"]:
        repository.add_anime(title, "https://example.org/list", "sushianimes", {"season": 1})
        repository.search_episodes(title, anilist_id=77)
    assert len(calls) == 2
    handle_clear_cache("example")
    repository.search_episodes("Example 2", anilist_id=77)
    assert len(calls) == 2
    repository.search_episodes("Example", anilist_id=77)
    assert len(calls) == 3


def test_register_defers_playback_coordinator_until_needed(repository):
    plugin = SimpleNamespace(name="demo")
    repository.register(plugin)

    assert repository._playback_coordinator is None
    assert repository._detect_source_from_url("https://goyabu.io/anime/x") == "goyabu"
    assert repository._playback_coordinator is not None
