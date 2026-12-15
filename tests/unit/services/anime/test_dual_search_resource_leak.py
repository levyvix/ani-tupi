"""Tests for ``run_dual_contextual_search`` concurrency and resource handling.

Dual search now runs both queries in worker threads of the current process.
These tests pin three contracts: no child process is spawned, a worker failure
propagates without hanging, and two simultaneous searches keep their
per-invocation repository state isolated.
"""

from __future__ import annotations

import os
from concurrent.futures import Future
from contextlib import nullcontext
from threading import Event, Thread, current_thread
from time import monotonic

import pytest

import services.anime.search_incremental as incremental_mod
import services.anime.search_queries as search_mod
from models.anime import AnimeMetadata, SearchResults
from services import shared_executors
from services.anime.search_result_models import ContextualSearchResults, DualSearchResults
from services.anime.search_state import IncrementalSearchState
from services.repository.search_repository import SearchRepository


def _contextual(query: str) -> ContextualSearchResults:
    return ContextualSearchResults(
        state=IncrementalSearchState(),
        titles_with_sources=[f"{query}!"],
        used_query=query,
    )


def test_dual_search_runs_in_threads_of_the_current_process(monkeypatch):
    """Both queries run in the main process, on the executor's worker threads."""
    worker_pids: list[int] = []
    worker_threads: list[str] = []

    def fake_worker(query, reference_title):
        worker_pids.append(os.getpid())
        worker_threads.append(current_thread().name)
        return _contextual(reference_title)

    monkeypatch.setattr(search_mod, "_contextual_search_worker", fake_worker)

    result = search_mod.run_dual_contextual_search("user", "official")

    assert result.user_results.titles_with_sources == ["user!"]
    assert result.official_results.titles_with_sources == ["official!"]
    assert worker_pids == [os.getpid(), os.getpid()]
    assert all(name.startswith("dual-search") for name in worker_threads)


def test_dual_search_never_uses_process_pool(monkeypatch):
    """A regression to ProcessPoolExecutor fails loudly instead of forking."""

    def fail_process_pool(*_args, **_kwargs):
        raise AssertionError("run_dual_contextual_search must not spawn processes")

    monkeypatch.setattr("concurrent.futures.ProcessPoolExecutor", fail_process_pool)
    monkeypatch.setattr(
        search_mod,
        "_contextual_search_worker",
        lambda query, reference_title: _contextual(query),
    )

    result = search_mod.run_dual_contextual_search("user", "official")

    assert result.user_results.titles_with_sources == ["user!"]


def test_dual_search_reuses_shared_worker_threads(monkeypatch):
    """Repeated dual searches reuse the process-wide pool instead of creating one per call."""
    worker_threads: list[str] = []
    executor_creations = 0
    real_create_executor = shared_executors._create_executor

    def counting_create_executor(pool):
        nonlocal executor_creations
        executor_creations += 1
        return real_create_executor(pool)

    def fake_worker(query, reference_title):
        worker_threads.append(current_thread().name)
        return _contextual(query)

    monkeypatch.setattr(shared_executors, "_create_executor", counting_create_executor)
    monkeypatch.setattr(search_mod, "_contextual_search_worker", fake_worker)

    search_mod.run_dual_contextual_search("user", "official")
    first_executor = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)
    search_mod.run_dual_contextual_search("user", "official")
    second_executor = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)

    assert executor_creations == 1
    assert second_executor is first_executor
    assert worker_threads
    assert all(name.startswith("dual-search") for name in worker_threads)


def test_dual_search_propagates_worker_error(monkeypatch):
    """If one worker raises, the error propagates and the call returns promptly."""

    def flaky_worker(used, orig):
        if used == "user":
            raise RuntimeError("boom")
        return _contextual(used)

    monkeypatch.setattr(search_mod, "_contextual_search_worker", flaky_worker)

    with pytest.raises(RuntimeError, match="boom"):
        search_mod.run_dual_contextual_search("user", "official")


def test_dual_search_error_cancels_queued_sibling(monkeypatch):
    """A queued sibling is cancelled without retiring a healthy shared pool."""
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 2)
    blocker_started = Event()
    release_blocker = Event()
    blocker_finished = Event()

    def blocker():
        blocker_started.set()
        try:
            release_blocker.wait(timeout=2)
        finally:
            blocker_finished.set()

    blocker_future = shared_executors.submit_shared(shared_executors.DUAL_POOL, blocker)
    assert blocker_started.wait(timeout=1)
    executor = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)
    calls: list[str] = []

    def flaky_worker(query, _reference_title):
        calls.append(query)
        if query == "user":
            raise RuntimeError("boom")
        return _contextual(query)

    monkeypatch.setattr(search_mod, "_contextual_search_worker", flaky_worker)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            search_mod.run_dual_contextual_search("user", "official")
        assert calls == ["user"]
        assert shared_executors.get_shared_executor(shared_executors.DUAL_POOL) is executor
    finally:
        release_blocker.set()
        blocker_future.result(timeout=2)
        assert blocker_finished.wait(timeout=1)


def test_dual_search_error_retires_pool_with_running_sibling(monkeypatch):
    """A running sibling is isolated on a retired pool so the next search is not blocked."""
    monkeypatch.setattr(shared_executors.settings.performance, "search_max_workers", 2)
    sibling_started = Event()
    release_sibling = Event()
    sibling_finished = Event()

    def flaky_worker(query, reference_title):
        if query == "user":
            assert sibling_started.wait(timeout=2)
            raise RuntimeError("boom")
        sibling_started.set()
        try:
            release_sibling.wait(timeout=2)
            return _contextual(query)
        finally:
            sibling_finished.set()

    monkeypatch.setattr(search_mod, "_contextual_search_worker", flaky_worker)
    old_executor = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            search_mod.run_dual_contextual_search("user", "official")
        assert shared_executors.get_shared_executor(shared_executors.DUAL_POOL) is not old_executor

        monkeypatch.setattr(
            search_mod,
            "_contextual_search_worker",
            lambda query, _reference_title: _contextual(query),
        )
        began = monotonic()
        result = search_mod.run_dual_contextual_search("fresh", "other")
        assert monotonic() - began < 0.5
        assert result.user_results.titles_with_sources == ["fresh!"]
    finally:
        release_sibling.set()
        assert sibling_finished.wait(timeout=1)


def test_dual_search_keeps_per_invocation_state_isolated(monkeypatch):
    """Two overlapping searches must not swap results, even when interleaved."""

    class InterleavedPlugin:
        name = "interleaved"

        def __init__(self) -> None:
            self.started: dict[str, Event] = {"alpha": Event(), "beta": Event()}
            self.release: dict[str, Event] = {"alpha": Event(), "beta": Event()}

        def search_anime(self, query: str) -> list[AnimeMetadata]:
            self.started[query].set()
            assert self.release[query].wait(timeout=5)
            return [
                AnimeMetadata(
                    title=f"{query.title()} Anime",
                    url=f"https://example.test/{query}",
                    source=self.name,
                )
            ]

    repo = SearchRepository()
    plugin = InterleavedPlugin()
    repo.register(plugin)
    monkeypatch.setattr(incremental_mod, "rep", repo)
    monkeypatch.setattr(search_mod, "rep", repo)
    monkeypatch.setattr(
        incremental_mod.ui_bridge, "loading", lambda *_args, **_kwargs: nullcontext()
    )
    monkeypatch.setattr(
        "services.anilist.anilist_service.auto_discover_anilist_id",
        lambda _query: None,
    )

    results: list[DualSearchResults] = []

    def run_dual() -> None:
        results.append(search_mod.run_dual_contextual_search("alpha", "beta"))

    thread = Thread(target=run_dual, name="dual-search-test")
    thread.start()
    assert plugin.started["alpha"].wait(timeout=5)
    assert plugin.started["beta"].wait(timeout=5)
    assert thread.is_alive(), "both searches must be running concurrently"

    plugin.release["alpha"].set()
    plugin.release["beta"].set()
    thread.join(timeout=10)
    assert not thread.is_alive()

    dual = results[0]
    user_snapshot = dual.user_results.search_results
    official_snapshot = dual.official_results.search_results
    assert user_snapshot is not None
    assert official_snapshot is not None
    assert user_snapshot.get_anime_titles() == ["Alpha Anime"]
    assert official_snapshot.get_anime_titles() == ["Beta Anime"]
    assert user_snapshot.get_sources_for_title("Alpha Anime") == [
        ("https://example.test/alpha", "interleaved", {})
    ]
    assert user_snapshot.get_sources_for_title("Beta Anime") == []
    assert official_snapshot.get_sources_for_title("Beta Anime") == [
        ("https://example.test/beta", "interleaved", {})
    ]


def test_dual_search_forwards_ready_search_results(monkeypatch):
    """The SearchResults produced by the workers reach the caller untouched."""

    class ReadyPlugin:
        name = "ready"

        def search_anime(self, query: str) -> list[AnimeMetadata]:
            return [
                AnimeMetadata(
                    title=f"{query.title()} Anime",
                    url=f"https://example.test/{query}",
                    source=self.name,
                )
            ]

    repo = SearchRepository()
    repo.register(ReadyPlugin())
    monkeypatch.setattr(incremental_mod, "rep", repo)
    monkeypatch.setattr(search_mod, "rep", repo)
    monkeypatch.setattr(
        incremental_mod.ui_bridge, "loading", lambda *_args, **_kwargs: nullcontext()
    )
    monkeypatch.setattr(
        "services.anilist.anilist_service.auto_discover_anilist_id",
        lambda _query: None,
    )

    dual = search_mod.run_dual_contextual_search("alpha", "beta")

    assert isinstance(dual.user_results.search_results, SearchResults)
    assert isinstance(dual.official_results.search_results, SearchResults)
    assert dual.user_results.search_results.get_sources_for_title("Alpha Anime")
    assert dual.official_results.search_results.get_sources_for_title("Beta Anime")


def test_collect_dual_contextual_results_requires_single_user_source():
    """The reusable collector validates its user future/results contract."""
    official = Future()
    official.set_result(_contextual("official"))
    with pytest.raises(ValueError, match="exactly one"):
        search_mod.collect_dual_contextual_results(
            "user",
            "official",
            official_future=official,
        )
    with pytest.raises(ValueError, match="exactly one"):
        search_mod.collect_dual_contextual_results(
            "user",
            "official",
            user_future=official,
            user_results=_contextual("user"),
            official_future=official,
        )
