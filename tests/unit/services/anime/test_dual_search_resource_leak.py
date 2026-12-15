"""Tests for ``run_dual_contextual_search`` concurrency and resource handling.

Dual search now runs both queries in worker threads of the current process.
These tests pin three contracts: no child process is spawned, a worker failure
propagates without hanging, and two simultaneous searches keep their
per-invocation repository state isolated.
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from threading import Event, Thread, current_thread

import pytest

import services.anime.search_incremental as incremental_mod
import services.anime.search_queries as search_mod
from models.anime import AnimeMetadata, SearchResults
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


def test_dual_search_propagates_worker_error(monkeypatch):
    """If one worker raises, the error propagates and the call returns promptly."""

    def flaky_worker(used, orig):
        if used == "user":
            raise RuntimeError("boom")
        return _contextual(used)

    monkeypatch.setattr(search_mod, "_contextual_search_worker", flaky_worker)

    with pytest.raises(RuntimeError, match="boom"):
        search_mod.run_dual_contextual_search("user", "official")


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
