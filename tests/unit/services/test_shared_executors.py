"""Tests for the process-wide shared search executors."""

from __future__ import annotations

from concurrent.futures import TimeoutError as FutureTimeoutError
from threading import Event, enumerate as list_threads
from time import monotonic
from types import SimpleNamespace

import pytest

from models.anime import SearchResults
from models.models import AnimeMetadata
from scrapers.core.search_deadline import use_search_deadline
from services import shared_executors
from services.anime import search_sources, title_resolution
from services.repository import search_repository
from services.repository.search_repository import SearchRepository


def _configure_repo(monkeypatch, repo, *, http_timeout=0.02):
    monkeypatch.setattr(
        search_repository,
        "settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_timeout=http_timeout),
            plugins=SimpleNamespace(priority_order=["slow"]),
            cache=SimpleNamespace(search_cache_ttl_seconds=60),
        ),
    )
    monkeypatch.setattr(repo, "_try_cache", lambda _query, _verbose: (None, 0))
    monkeypatch.setattr(repo, "_save_cache", lambda _query, _verbose, _state=None: None)


def test_get_shared_executor_reuses_one_executor_per_pool(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 3)

    scrapers_first = shared_executors.get_shared_executor(shared_executors.SCRAPER_POOL)
    scrapers_second = shared_executors.get_shared_executor(shared_executors.SCRAPER_POOL)
    discovery = shared_executors.get_shared_executor(shared_executors.DISCOVERY_POOL)

    assert scrapers_first is scrapers_second
    assert discovery is not scrapers_first
    assert scrapers_first._max_workers == 3
    assert discovery._max_workers == 2


def test_shutdown_is_safe_to_repeat_and_clears_pool():
    first = shared_executors.get_shared_executor(shared_executors.SCRAPER_POOL)
    first.submit(lambda: None).result(timeout=1)

    shared_executors.shutdown_shared_executors(wait=True)
    shared_executors.shutdown_shared_executors(wait=True)

    second = shared_executors.get_shared_executor(shared_executors.SCRAPER_POOL)
    assert second is not first
    assert not [t for t in list_threads() if t.name.startswith("ani-tupi-scrapers")]


def test_run_with_timeout_retires_blocked_pool_and_next_call_runs(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
    started = Event()
    release = Event()
    finished = Event()

    def slow():
        started.set()
        try:
            release.wait(timeout=2)
            return "late"
        finally:
            finished.set()

    shared = shared_executors.get_shared_executor(shared_executors.DISCOVERY_POOL)
    try:
        with pytest.raises(FutureTimeoutError):
            title_resolution._run_with_timeout(slow, timeout=0.05)
        assert started.wait(timeout=1)
        assert shared_executors.get_shared_executor(shared_executors.DISCOVERY_POOL) is not shared

        began = monotonic()
        assert title_resolution._run_with_timeout(lambda: "fresh", timeout=1) == "fresh"
        assert monotonic() - began < 0.5
    finally:
        release.set()
        assert finished.wait(timeout=1)


def test_perform_scraper_search_timeout_does_not_block_next_discovery(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
    started = Event()
    release = Event()
    finished = Event()

    def slow_discovery(_query):
        started.set()
        try:
            release.wait(timeout=2)
            return [SimpleNamespace(title="Late discovery")]
        finally:
            finished.set()

    class FakeRepository:
        def search_anime(self, query, verbose=True):
            return SearchResults(query=query)

        def get_search_metadata(self, search_results=None):
            return SimpleNamespace(used_query="anime")

    log = SimpleNamespace(
        info=lambda *_args, **_kwargs: None, warning=lambda *_args, **_kwargs: None
    )
    common = {
        "repository": FakeRepository(),
        "get_ranked_titles": lambda **_kwargs: [],
        "ranker": lambda titles, _reference: titles,
        "log": log,
    }
    try:
        with use_search_deadline(monotonic() + 0.05):
            first = search_sources.perform_scraper_search(
                "anime", discover_anilist=slow_discovery, **common
            )
        assert started.wait(timeout=1)
        assert first.anilist_reference_title is None

        began = monotonic()
        second = search_sources.perform_scraper_search(
            "anime",
            discover_anilist=lambda _query: [SimpleNamespace(title="Fresh discovery")],
            **common,
        )
        assert monotonic() - began < 0.5
        assert second.anilist_reference_title == "Fresh discovery"
    finally:
        release.set()
        assert finished.wait(timeout=1)


def test_search_repository_timeout_does_not_block_next_search(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()

    class BlockingSource:
        name = "slow"

        def search_anime(self, query):
            if query == "blocked":
                started.set()
                try:
                    release.wait(timeout=2)
                    return [
                        AnimeMetadata(
                            title="Late anime", url="https://late.example/anime", source=self.name
                        )
                    ]
                finally:
                    finished.set()
            return [
                AnimeMetadata(
                    title="Fresh anime", url="https://fresh.example/anime", source=self.name
                )
            ]

    repo.register(BlockingSource())
    _configure_repo(monkeypatch, repo)
    try:
        first = repo.search_anime("blocked", verbose=False)
        assert started.wait(timeout=1)
        assert first.get_anime_titles() == []
        assert first.metadata["timed_out_sources"] == ["slow"]

        began = monotonic()
        second = repo.search_anime("fresh", verbose=False)
        assert monotonic() - began < 0.5
        assert second.get_anime_titles() == ["Fresh anime"]
        assert second.metadata["timed_out_sources"] == []
    finally:
        release.set()
        assert finished.wait(timeout=1)


def test_search_repository_cancel_does_not_block_next_search(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()
    cancel_event = Event()

    class CancellingSource:
        name = "slow"

        def search_anime(self, query):
            if query == "blocked":
                started.set()
                cancel_event.set()
                try:
                    release.wait(timeout=2)
                    return [
                        AnimeMetadata(
                            title="Late anime", url="https://late.example/anime", source=self.name
                        )
                    ]
                finally:
                    finished.set()
            return [
                AnimeMetadata(
                    title="Fresh anime", url="https://fresh.example/anime", source=self.name
                )
            ]

    repo.register(CancellingSource())
    _configure_repo(monkeypatch, repo)
    try:
        first = repo.search_anime("blocked", verbose=False, cancel_event=cancel_event)
        assert started.wait(timeout=1)
        assert first.get_anime_titles() == []
        assert first.metadata["cancelled_sources"] == ["slow"]

        began = monotonic()
        second = repo.search_anime("fresh", verbose=False)
        assert monotonic() - began < 0.5
        assert second.get_anime_titles() == ["Fresh anime"]
    finally:
        release.set()
        assert finished.wait(timeout=1)


def test_search_repository_submit_failure_cancels_queued_sources(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)
    repo = SearchRepository()
    blocker_started = Event()
    release_blocker = Event()
    blocker_finished = Event()
    first_source_ran = Event()

    class Source:
        def __init__(self, name):
            self.name = name

        def search_anime(self, _query):
            if self.name == "first":
                first_source_ran.set()
            return []

    repo.register(Source("first"))
    repo.register(Source("second"))
    _configure_repo(monkeypatch, repo)
    monkeypatch.setattr(search_repository.settings.plugins, "priority_order", ["first", "second"])

    def blocker():
        blocker_started.set()
        try:
            release_blocker.wait(timeout=2)
        finally:
            blocker_finished.set()

    shared_executors.submit_shared(shared_executors.SCRAPER_POOL, blocker)
    assert blocker_started.wait(timeout=1)

    real_submit = shared_executors.submit_shared
    calls = 0

    def flaky_submit(pool, fn, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("submit failed")
        return real_submit(pool, fn, *args, **kwargs)

    monkeypatch.setattr(search_repository, "submit_shared", flaky_submit)
    try:
        with pytest.raises(RuntimeError, match="submit failed"):
            repo.search_anime("blocked", verbose=False)
    finally:
        release_blocker.set()
        assert blocker_finished.wait(timeout=1)

    assert not first_source_ran.wait(timeout=0.1)


def test_default_search_max_workers_scales_with_cpu_with_bounds(monkeypatch):
    from models import config as config_module

    cases = {
        None: 16,
        1: 16,
        4: 16,
        8: 16,
        12: 24,
        32: 32,
        128: 32,
    }
    for detected, expected in cases.items():
        monkeypatch.setattr(config_module.os, "cpu_count", lambda value=detected: value)
        performance = config_module.PerformanceSettings()
        assert performance.search_max_workers == expected
        assert config_module.default_search_max_workers() == expected


def test_configured_max_workers_fallback_uses_default_policy(monkeypatch):
    monkeypatch.setattr(
        shared_executors,
        "settings",
        SimpleNamespace(performance=SimpleNamespace(search_max_workers=None)),
    )
    cases = {None: 16, 4: 16, 12: 24, 64: 32}
    for detected, expected in cases.items():
        monkeypatch.setattr(shared_executors, "cpu_count", lambda value=detected: value)
        assert shared_executors._configured_max_workers() == expected


def test_pool_sizing_for_discovery_and_dual(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 16)

    scrapers = shared_executors.get_shared_executor(shared_executors.SCRAPER_POOL)
    discovery = shared_executors.get_shared_executor(shared_executors.DISCOVERY_POOL)
    dual = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)

    assert scrapers._max_workers == 16
    assert discovery._max_workers == 2
    assert dual._max_workers == 16


def test_dual_pool_keeps_two_workers_when_global_pool_is_tiny(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)

    dual = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)
    discovery = shared_executors.get_shared_executor(shared_executors.DISCOVERY_POOL)

    assert dual._max_workers == 2
    assert discovery._max_workers == 1


def test_title_resolution_pool_keeps_provider_capacity_when_global_pool_is_tiny(monkeypatch):
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 1)

    pool = shared_executors.get_shared_executor(shared_executors.TITLE_RESOLUTION_POOL)

    assert pool._max_workers >= 4
    assert pool._thread_name_prefix == "title-resolution"


def test_title_resolution_timeout_retires_pool_and_next_resolution_reuses_clean_pool(monkeypatch):
    from models.models import AnimeTitleResolution
    from services.anime.title_resolution import AnimeTitleResolver

    class FakeCache:
        def get(self, _key):
            return None

        def set(self, _key, _value, ttl=None):
            pass

    class BlockingProvider:
        name = "blocking"

        def __init__(self):
            self.started = Event()
            self.release = Event()
            self.finished = Event()

        def resolve(self, _query):
            self.started.set()
            try:
                self.release.wait(timeout=2)
                return None
            finally:
                self.finished.set()

    class StaticProvider:
        name = "static"

        def resolve(self, _query):
            return AnimeTitleResolution(
                original_query="fresh",
                resolved_title="Fresh anime",
                provider="static",
                confidence=90,
                aliases=("Fresh anime",),
            )

    monkeypatch.setattr(
        "services.anime.title_resolution.settings.search.title_resolution_timeout_seconds",
        0.05,
    )
    old_pool = shared_executors.get_shared_executor(shared_executors.TITLE_RESOLUTION_POOL)
    provider = BlockingProvider()
    try:
        assert AnimeTitleResolver(providers=[provider], cache=FakeCache()).resolve("slow") is None
        assert provider.started.wait(timeout=1)
        assert (
            shared_executors.get_shared_executor(shared_executors.TITLE_RESOLUTION_POOL)
            is not old_pool
        )

        began = monotonic()
        assert (
            AnimeTitleResolver(providers=[StaticProvider()], cache=FakeCache())
            .resolve("fresh")
            .resolved_title
            == "Fresh anime"
        )
        assert monotonic() - began < 0.5
    finally:
        provider.release.set()
        assert provider.finished.wait(timeout=1)


def test_title_resolution_provider_error_reuses_healthy_pool(monkeypatch):
    from services.anime.title_resolution import AnimeTitleResolver

    class FakeCache:
        def get(self, _key):
            return None

        def set(self, _key, _value, ttl=None):
            pass

    class FailingProvider:
        name = "failing"

        def resolve(self, _query):
            raise RuntimeError("provider down")

    pool = shared_executors.get_shared_executor(shared_executors.TITLE_RESOLUTION_POOL)
    assert AnimeTitleResolver(providers=[FailingProvider()], cache=FakeCache()).resolve("q") is None
    assert shared_executors.get_shared_executor(shared_executors.TITLE_RESOLUTION_POOL) is pool
