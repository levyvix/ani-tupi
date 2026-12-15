"""Tests for partial-result selection and search callback propagation."""

from contextlib import nullcontext
from threading import Event
from time import monotonic
from types import SimpleNamespace

from models.anime import AnimeSearchResult, SearchResults
from models.models import AnimeMetadata
from services.anime import search_incremental
from services.anime.search_selection import (
    WAIT_FOR_ALL_SOURCES_LABEL,
    PartialSearchChooser,
)
from services.repository import search_repository
from services.repository.search_repository import SearchRepository


class _FakeUI:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []
        self.stop_calls = 0

    def menu_navigate(self, opts, msg="", **kwargs):
        self.calls.append((list(opts), msg, kwargs))
        return self.answer

    def stop_loading(self):
        self.stop_calls += 1


def _snapshot():
    return SearchResults(
        query="fast",
        results=(
            AnimeSearchResult(
                title="Fast anime",
                normalized_title="fast anime",
                sources=(("https://fast.example/anime", "fast", {}),),
            ),
        ),
    )


def _metadata(**overrides):
    metadata = {
        "used_query": "fast",
        "total_sources": 2,
        "completed_sources": ["fast"],
        "pending_sources": ["slow"],
        "titles_with_sources": ["Fast anime [fast]"],
        "search_results": _snapshot(),
    }
    metadata.update(overrides)
    return metadata


def test_selecting_partial_result_signals_cancel_and_keeps_snapshot():
    ui = _FakeUI("Fast anime [fast]")
    chooser = PartialSearchChooser(query="fast", ui=ui)

    chooser.on_partial_results(["Fast anime"], _metadata())

    assert ui.stop_calls == 1
    assert ui.calls[0][0] == [WAIT_FOR_ALL_SOURCES_LABEL, "Fast anime [fast]"]
    assert "1/2" in ui.calls[0][1]
    assert chooser.cancel_event.is_set()
    assert chooser.selection is not None
    assert chooser.selection.selected_anime == "Fast anime"
    assert chooser.selection.source == "fast"
    assert chooser.selection.search_results is not None
    assert chooser.selection.search_results.get_anime_titles() == ["Fast anime"]


def test_wait_label_does_not_cancel_and_does_not_reopen_menu():
    ui = _FakeUI(WAIT_FOR_ALL_SOURCES_LABEL)
    chooser = PartialSearchChooser(query="fast", ui=ui)

    chooser.on_partial_results(["Fast anime"], _metadata())
    chooser.on_partial_results(["Fast anime", "Slow anime"], _metadata())

    assert not chooser.cancel_event.is_set()
    assert chooser.selection is None
    assert len(ui.calls) == 1


def test_cancelling_partial_menu_signals_cancel():
    ui = _FakeUI(None)
    chooser = PartialSearchChooser(query="fast", ui=ui)

    chooser.on_partial_results(["Fast anime"], _metadata())

    assert chooser.cancel_event.is_set()
    assert chooser.selection is not None
    assert chooser.selection.was_cancelled is True


def test_completed_search_or_empty_results_does_not_open_partial_menu():
    ui = _FakeUI("Fast anime [fast]")
    chooser = PartialSearchChooser(query="fast", ui=ui)

    chooser.on_partial_results([], _metadata(pending_sources=[]))
    chooser.on_partial_results([], _metadata(titles_with_sources=[], search_results=None))

    assert not ui.calls
    assert not chooser.cancel_event.is_set()


def test_partial_chooser_selection_cancels_slow_source_during_repository_search(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()

    class _Source:
        def __init__(self, name, search):
            self.name = name
            self._search = search

        def search_anime(self, query):
            return self._search(query)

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
    monkeypatch.setattr(
        search_repository,
        "settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_timeout=10),
            plugins=SimpleNamespace(priority_order=["fast", "slow"]),
            cache=SimpleNamespace(search_cache_ttl_seconds=60),
        ),
    )
    monkeypatch.setattr(repo, "_try_cache", lambda _query, _verbose: (None, 0))
    monkeypatch.setattr(repo, "_save_cache", lambda _query, _verbose, _state=None: None)
    ui = _FakeUI("Fast anime [fast]")
    chooser = PartialSearchChooser(query="fast", ui=ui)

    try:
        began = monotonic()
        results = repo.search_anime(
            "fast",
            verbose=False,
            on_partial_results=chooser.on_partial_results,
            cancel_event=chooser.cancel_event,
        )
        duration = monotonic() - began

        assert started.wait(timeout=1)
        assert duration < 0.5
        assert results.get_anime_titles() == ["Fast anime"]
        assert chooser.selection is not None
        assert chooser.selection.selected_anime == "Fast anime"
        assert chooser.selection.source == "fast"
    finally:
        release.set()
        assert finished.wait(timeout=1)
        SearchRepository.reset_singleton()


def test_incremental_search_forwards_partial_callback_and_cancel_event(monkeypatch):
    seen = []
    updates = []
    cancel_event = Event()

    def fake_perform(query, on_partial_results=None, cancel_event=None):
        seen.append((query, on_partial_results, cancel_event))
        if on_partial_results is not None:
            on_partial_results(
                [],
                {
                    "total_sources": 1,
                    "completed_sources": ["src"],
                    "pending_sources": [],
                    "result_count": 0,
                },
            )
        return search_incremental.ScraperSearchOutcome(
            titles_with_sources=[],
            used_query=query,
            anilist_reference_title=None,
            search_results=SearchResults(query=query),
        )

    monkeypatch.setattr(search_incremental, "_perform_scraper_search", fake_perform)
    monkeypatch.setattr(
        search_incremental.ui_bridge,
        "loading",
        lambda *_args, **_kwargs: nullcontext(),
    )

    state, results = search_incremental.incremental_search_anime(
        "naruto",
        on_partial_results=lambda titles, metadata: updates.append((titles, metadata)),
        cancel_event=cancel_event,
    )

    assert state.get_current() is not None
    assert results == []
    assert len(seen) == 1
    assert seen[0][0] == "naruto"
    assert callable(seen[0][1])
    assert seen[0][2] is cancel_event
    assert updates == [
        (
            [],
            {
                "total_sources": 1,
                "completed_sources": ["src"],
                "pending_sources": [],
                "result_count": 0,
            },
        )
    ]
