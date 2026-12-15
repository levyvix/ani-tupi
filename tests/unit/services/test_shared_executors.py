"""Tests for the process-wide shared search executors."""

from __future__ import annotations

from concurrent.futures import TimeoutError as FutureTimeoutError
from threading import Event, enumerate as list_threads

import pytest

from services import shared_executors
from services.anime import title_resolution


@pytest.fixture(autouse=True)
def reset_shared_executors():
    shared_executors.shutdown_shared_executors(wait=True)
    yield
    shared_executors.shutdown_shared_executors(wait=True)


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


def test_run_with_timeout_uses_shared_pool_and_returns_after_timeout():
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
        assert shared_executors.get_shared_executor(shared_executors.DISCOVERY_POOL) is shared
    finally:
        release.set()
        assert finished.wait(timeout=1)
