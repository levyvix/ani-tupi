"""Tests for the empty-base retry chain in ``incremental_search_anime``.

The flow may fan out to the scrapers at most three times: the base query,
the full normalized title and the alternate-language title. These tests pin
the duplicate-search guard, the alternate-title fallback and that cap.
"""

from contextlib import nullcontext

from models.anime import SearchResults
from services.anime import search_flow
from services.anime.search_sources import ScraperSearchOutcome

MAX_SCRAPER_SEARCHES = 3


def _outcome(query: str, titles: list[str]) -> ScraperSearchOutcome:
    return ScraperSearchOutcome(
        titles_with_sources=list(titles),
        used_query=query,
        anilist_reference_title=None,
        search_results=SearchResults(query=query),
    )


def _install(monkeypatch, results_by_query: dict[str, list[str]] | None = None) -> list[str]:
    results_by_query = results_by_query or {}
    calls: list[str] = []

    def fake_search(query: str) -> ScraperSearchOutcome:
        calls.append(query)
        return _outcome(query, results_by_query.get(query, []))

    monkeypatch.setattr(search_flow, "_perform_scraper_search", fake_search)
    monkeypatch.setattr(search_flow.ui_bridge, "loading", lambda *_args, **_kwargs: nullcontext())
    return calls


def test_same_word_count_does_not_repeat_full_search(monkeypatch):
    """``Dr. Stone`` normalizes to ``dr stone`` for both prefix and full title."""
    calls = _install(monkeypatch)

    state, results = search_flow.incremental_search_anime("Dr. Stone")

    assert calls == ["dr stone"]
    assert results == []
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_full_title_retry_still_happens_for_shorter_prefix(monkeypatch):
    """Existing behavior: a shorter empty prefix retries with the full title."""
    calls = _install(
        monkeypatch,
        {"fullmetal alchemist brotherhood": ["Fullmetal Alchemist: Brotherhood [animefire]"]},
    )

    state, results = search_flow.incremental_search_anime("Fullmetal Alchemist: Brotherhood")

    assert calls == ["fullmetal", "fullmetal alchemist brotherhood"]
    assert results == ["Fullmetal Alchemist: Brotherhood [animefire]"]
    assert state.get_current().used_query == "fullmetal alchemist brotherhood"
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_full_title_empty_uses_alternate_title_results(monkeypatch):
    """When the full title is empty, the alternate-language title is searched."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    calls = _install(
        monkeypatch,
        {alternate: ["Fullmetal Alchemist: Brotherhood [animefire]"]},
    )

    state, results = search_flow.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title=alternate,
    )

    assert calls == ["fullmetal", "fullmetal alchemist brotherhood", alternate]
    assert results == ["Fullmetal Alchemist: Brotherhood [animefire]"]
    current = state.get_current()
    assert current.query == alternate
    assert current.used_query == alternate
    assert current.search_results is not None
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_duplicate_full_title_still_tries_alternate(monkeypatch):
    """The skipped full-title retry must not prevent the alternate search."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    calls = _install(
        monkeypatch,
        {alternate: ["Fullmetal Alchemist: Brotherhood [animefire]"]},
    )

    state, results = search_flow.incremental_search_anime(
        "Dr. Stone",
        english_title="Dr. Stone",
        romaji_title=alternate,
    )

    assert calls == ["dr stone", alternate]
    assert results == ["Fullmetal Alchemist: Brotherhood [animefire]"]
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_alternate_equal_to_prefix_is_not_searched(monkeypatch):
    """An alternate that normalizes to the same query adds no extra fan-out."""
    calls = _install(monkeypatch)

    state, results = search_flow.incremental_search_anime(
        "Dr. Stone",
        english_title="Dr. Stone",
        romaji_title="Dr Stone",
    )

    assert state.alternative_title == "Dr Stone"
    assert calls == ["dr stone"]
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_alternate_equal_to_full_title_is_not_searched(monkeypatch):
    """An alternate that normalizes to the full title is also skipped."""
    calls = _install(monkeypatch)

    state, results = search_flow.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title="Fullmetal Alchemist Brotherhood",
    )

    assert state.alternative_title == "Fullmetal Alchemist Brotherhood"
    assert calls == ["fullmetal", "fullmetal alchemist brotherhood"]
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_no_alternate_title_keeps_two_searches(monkeypatch):
    """Without language titles only base and full-title searches run."""
    calls = _install(monkeypatch)

    state, results = search_flow.incremental_search_anime("Fullmetal Alchemist: Brotherhood")

    assert state.alternative_title is None
    assert calls == ["fullmetal", "fullmetal alchemist brotherhood"]
    assert results == []
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_all_three_searches_empty_is_capped(monkeypatch):
    """Every path stays within the three scraper fan-outs."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    calls = _install(monkeypatch)

    state, results = search_flow.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title=alternate,
    )

    assert calls == ["fullmetal", "fullmetal alchemist brotherhood", alternate]
    assert results == []
    assert len(calls) == MAX_SCRAPER_SEARCHES
