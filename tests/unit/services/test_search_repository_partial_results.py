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
