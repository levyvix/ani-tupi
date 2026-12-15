"""Partial-result callbacks, cancellation and late responses in SearchRepository."""

from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

from models.models import AnimeMetadata
from services.repository import search_repository
from services.repository.search_repository import SearchRepository


class _Source:
    def __init__(self, name, search):
        self.name = name
        self._search = search

    def search_anime(self, query):
        return self._search(query)


def _configure(monkeypatch, repo, *, http_timeout=10.0):
    monkeypatch.setattr(
        search_repository,
        "settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_timeout=http_timeout),
            plugins=SimpleNamespace(priority_order=["fast", "slow"]),
            cache=SimpleNamespace(search_cache_ttl_seconds=60),
        ),
    )
    monkeypatch.setattr(repo, "_try_cache", lambda _query, _verbose: (None, 0))
    monkeypatch.setattr(repo, "_save_cache", lambda _query, _verbose, _state=None: None)


def _register_slow_and_fast(repo, *, started, release, finished):
    def slow_search(_query):
        started.set()
        try:
            release.wait(timeout=2)
            return [
                AnimeMetadata(title="Late anime", url="https://late.example/anime", source="slow")
            ]
        finally:
            finished.set()

    def fast_search(_query):
        started.wait(timeout=1)
        return [AnimeMetadata(title="Fast anime", url="https://fast.example/anime", source="fast")]

    repo.register(_Source("slow", slow_search))
    repo.register(_Source("fast", fast_search))


def test_partial_callback_runs_before_slow_source_finishes_and_cancel_returns_early(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()
    cancel_event = Event()
    updates = []
    _register_slow_and_fast(repo, started=started, release=release, finished=finished)
    _configure(monkeypatch, repo)

    def on_partial_results(titles, metadata):
        updates.append((list(titles), dict(metadata)))
        if "Fast anime" in titles:
            cancel_event.set()

    try:
        began = monotonic()
        results = repo.search_anime(
            "partial-check",
            verbose=False,
            on_partial_results=on_partial_results,
            cancel_event=cancel_event,
        )
        duration = monotonic() - began

        assert started.wait(timeout=1)
        assert duration < 0.5
        assert results.get_anime_titles() == ["Fast anime"]
        assert updates
        titles, metadata = updates[-1]
        assert titles == ["Fast anime"]
        assert metadata["completed_sources"] == ["fast"]
        assert metadata["pending_sources"] == ["slow"]
        assert metadata["total_sources"] == 2
        assert metadata["result_count"] == 1
        assert metadata["titles_with_sources"] == ["Fast anime [fast]"]
        assert metadata["search_results"].get_anime_titles() == ["Fast anime"]
        assert results.metadata["timed_out_sources"] == []
        assert results.metadata["cancelled_sources"] == ["slow"]
    finally:
        release.set()
        assert finished.wait(timeout=1)
        SearchRepository.reset_singleton()


def test_late_response_after_cancel_does_not_overwrite_displayed_state(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()
    cancel_event = Event()
    _register_slow_and_fast(repo, started=started, release=release, finished=finished)
    _configure(monkeypatch, repo)

    try:
        repo.search_anime(
            "cancel-check",
            verbose=False,
            on_partial_results=lambda titles, _metadata: (
                cancel_event.set() if "Fast anime" in titles else None
            ),
            cancel_event=cancel_event,
        )

        repo.clear_search_results()
        repo.add_anime("Displayed anime", "https://displayed.example/anime", "manual")
        release.set()
        assert finished.wait(timeout=1)
        sleep(0.05)

        assert repo.get_anime_titles() == ["Displayed anime"]
        assert "Late anime" not in repo.anime_to_urls
    finally:
        release.set()
        SearchRepository.reset_singleton()


def test_partial_callback_still_reports_fast_source_at_deadline(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()
    updates = []
    _register_slow_and_fast(repo, started=started, release=release, finished=finished)
    _configure(monkeypatch, repo, http_timeout=0.03)

    try:
        began = monotonic()
        results = repo.search_anime(
            "deadline-partial",
            verbose=False,
            on_partial_results=lambda titles, metadata: updates.append(
                (list(titles), dict(metadata))
            ),
        )
        duration = monotonic() - began

        assert started.wait(timeout=1)
        assert duration < 0.8
        assert results.get_anime_titles() == ["Fast anime"]
        assert results.metadata["timed_out_sources"] == ["slow"]
        assert updates
        assert updates[-1][0] == ["Fast anime"]
        assert updates[-1][1]["pending_sources"] == ["slow"]
    finally:
        release.set()
        assert finished.wait(timeout=1)
        SearchRepository.reset_singleton()


def _script_batched_repository(monkeypatch, repo, *, batches):
    """Drive ``_search_with_incremental_results`` with deterministic batches.

    Each batch is ``(source_name, results, clock_value)``. A single source can
    complete per batch so tests control the exact order and timing of partial
    snapshots without sleeps or real worker threads.
    """
    from concurrent.futures import Future

    from services.repository import search_repository

    clock = {"now": 0.0}
    monkeypatch.setattr(search_repository, "_monotonic", lambda: clock["now"])

    futures_by_source = {}
    remaining_batches = list(batches)

    def fake_submit(_pool, _fn, plugin, _query, _deadline):
        future = Future()
        futures_by_source[plugin.name] = future
        return future

    def fake_wait(pending, timeout=None, return_when=None):
        source, results, now = remaining_batches.pop(0)
        clock["now"] = now
        future = futures_by_source[source]
        future.set_result(search_repository._SourceSearchOutcome(results, completed_at=0.0))
        return {future}, set(pending) - {future}

    monkeypatch.setattr(search_repository, "submit_shared", fake_submit)
    monkeypatch.setattr(search_repository, "wait", fake_wait)


def _configure_sources(monkeypatch, repo, source_names):
    monkeypatch.setattr(
        search_repository,
        "settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_timeout=10.0),
            plugins=SimpleNamespace(priority_order=list(source_names)),
            cache=SimpleNamespace(search_cache_ttl_seconds=60),
        ),
    )
    monkeypatch.setattr(repo, "_try_cache", lambda _query, _verbose: (None, 0))
    monkeypatch.setattr(repo, "_save_cache", lambda _query, _verbose, _state=None: None)


def _register_names(repo, source_names):
    for name in source_names:
        repo.register(
            _Source(
                name,
                lambda _query, _name=name: [
                    AnimeMetadata(
                        title=f"{_name} anime",
                        url=f"https://{_name}.example/anime",
                        source=_name,
                    )
                ],
            )
        )


def test_partial_snapshots_throttle_rapid_completions_and_force_final(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    updates = []
    _register_names(repo, ["s1", "s2", "s3"])
    _configure_sources(monkeypatch, repo, ["s1", "s2", "s3"])
    _script_batched_repository(
        monkeypatch,
        repo,
        batches=[
            (
                "s1",
                [AnimeMetadata(title="s1 anime", url="https://s1.example/anime", source="s1")],
                0.0,
            ),
            (
                "s2",
                [AnimeMetadata(title="s2 anime", url="https://s2.example/anime", source="s2")],
                0.05,
            ),
            (
                "s3",
                [AnimeMetadata(title="s3 anime", url="https://s3.example/anime", source="s3")],
                0.10,
            ),
        ],
    )

    try:
        results = repo.search_anime(
            "throttle",
            verbose=False,
            on_partial_results=lambda titles, metadata: updates.append(
                (list(titles), dict(metadata))
            ),
        )

        assert {result.title for result in results.results} == {
            "s1 anime",
            "s2 anime",
            "s3 anime",
        }
        assert len(updates) == 2
        first_titles, first_metadata = updates[0]
        assert first_titles == ["s1 anime"]
        assert first_metadata["pending_sources"] == ["s2", "s3"]
        final_titles, final_metadata = updates[-1]
        assert final_titles == ["s1 anime", "s2 anime", "s3 anime"]
        assert final_metadata["pending_sources"] == []
        assert final_metadata["completed_sources"] == ["s1", "s2", "s3"]
        assert final_metadata["result_count"] == 3
        assert len(final_metadata["titles_with_sources"]) == 3
    finally:
        SearchRepository.reset_singleton()


def test_partial_snapshots_emit_again_after_interval_and_always_final(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    updates = []
    _register_names(repo, ["s1", "s2", "s3"])
    _configure_sources(monkeypatch, repo, ["s1", "s2", "s3"])
    _script_batched_repository(
        monkeypatch,
        repo,
        batches=[
            (
                "s1",
                [AnimeMetadata(title="s1 anime", url="https://s1.example/anime", source="s1")],
                0.0,
            ),
            (
                "s2",
                [AnimeMetadata(title="s2 anime", url="https://s2.example/anime", source="s2")],
                0.2,
            ),
            (
                "s3",
                [AnimeMetadata(title="s3 anime", url="https://s3.example/anime", source="s3")],
                0.21,
            ),
        ],
    )

    try:
        repo.search_anime(
            "interval",
            verbose=False,
            on_partial_results=lambda titles, metadata: updates.append(
                (list(titles), dict(metadata))
            ),
        )

        assert [len(titles) for titles, _metadata in updates] == [1, 2, 3]
        assert updates[0][1]["pending_sources"] == ["s2", "s3"]
        assert updates[1][1]["pending_sources"] == ["s3"]
        assert updates[2][1]["pending_sources"] == []
    finally:
        SearchRepository.reset_singleton()


def test_first_results_emit_immediately_after_empty_source_and_empty_batches_skip(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    updates = []
    _register_names(repo, ["s1", "s2", "s3", "s4"])
    _configure_sources(monkeypatch, repo, ["s1", "s2", "s3", "s4"])
    _script_batched_repository(
        monkeypatch,
        repo,
        batches=[
            ("s1", [], 0.0),
            ("s2", [], 0.01),
            (
                "s3",
                [AnimeMetadata(title="s3 anime", url="https://s3.example/anime", source="s3")],
                0.02,
            ),
            ("s4", [], 0.03),
        ],
    )

    try:
        repo.search_anime(
            "first-results",
            verbose=False,
            on_partial_results=lambda titles, metadata: updates.append(
                (list(titles), dict(metadata))
            ),
        )

        assert [titles for titles, _metadata in updates] == [
            [],
            ["s3 anime"],
            ["s3 anime"],
        ]
        assert updates[0][1]["pending_sources"] == ["s2", "s3", "s4"]
        assert updates[1][1]["pending_sources"] == ["s4"]
        assert updates[2][1]["pending_sources"] == []
    finally:
        SearchRepository.reset_singleton()
