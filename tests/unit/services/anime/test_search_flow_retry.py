"""Tests for the empty-base retry chain in ``incremental_search_anime``.

The flow may fan out to the scrapers at most three times: the base query,
the full normalized title and the alternate-language title. These tests pin
the duplicate-search guard, the alternate-title fallback and that cap.
"""

from contextlib import nullcontext

from models.anime import SearchResults
from services.anime import search_incremental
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

    monkeypatch.setattr(search_incremental, "_perform_scraper_search", fake_search)
    monkeypatch.setattr(
        search_incremental.ui_bridge, "loading", lambda *_args, **_kwargs: nullcontext()
    )
    return calls


def test_same_word_count_does_not_repeat_full_search(monkeypatch):
    """``Dr. Stone`` normalizes to ``dr stone`` for both prefix and full title."""
    calls = _install(monkeypatch)

    state, results = search_incremental.incremental_search_anime("Dr. Stone")

    assert calls == ["dr stone"]
    assert results == []
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_full_title_retry_still_happens_for_shorter_prefix(monkeypatch):
    """Existing behavior: a shorter empty prefix retries with the full title."""
    calls = _install(
        monkeypatch,
        {"fullmetal alchemist brotherhood": ["Fullmetal Alchemist: Brotherhood [animefire]"]},
    )

    state, results = search_incremental.incremental_search_anime("Fullmetal Alchemist: Brotherhood")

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

    state, results = search_incremental.incremental_search_anime(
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

    state, results = search_incremental.incremental_search_anime(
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

    state, results = search_incremental.incremental_search_anime(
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

    state, results = search_incremental.incremental_search_anime(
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

    state, results = search_incremental.incremental_search_anime("Fullmetal Alchemist: Brotherhood")

    assert state.alternative_title is None
    assert calls == ["fullmetal", "fullmetal alchemist brotherhood"]
    assert results == []
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_non_empty_base_skips_retry_chain(monkeypatch):
    """A base search with results must not trigger the full/alternate chain."""
    calls = _install(
        monkeypatch,
        {"fullmetal": ["Fullmetal Alchemist: Brotherhood [animefire]"]},
    )

    state, results = search_incremental.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title="Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST",
    )

    assert calls == ["fullmetal"]
    assert results == ["Fullmetal Alchemist: Brotherhood [animefire]"]
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_full_retry_success_does_not_try_alternate(monkeypatch):
    """The alternate must not overwrite results found by the full-title retry."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    calls = _install(
        monkeypatch,
        {
            "fullmetal alchemist brotherhood": ["Fullmetal Alchemist: Brotherhood [animefire]"],
            alternate: ["Hagane no Renkinjutsushi [animefire]"],
        },
    )

    state, results = search_incremental.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title=alternate,
    )

    assert calls == ["fullmetal", "fullmetal alchemist brotherhood"]
    assert results == ["Fullmetal Alchemist: Brotherhood [animefire]"]
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_alternate_skipped_when_caller_owns_retry(monkeypatch):
    """``try_alternate_title=False`` leaves the outer retry as sole owner."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    calls = _install(monkeypatch, {alternate: ["Fullmetal Alchemist: Brotherhood [animefire]"]})

    state, results = search_incremental.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title=alternate,
        try_alternate_title=False,
    )

    assert calls == ["fullmetal", "fullmetal alchemist brotherhood"]
    assert results == []
    assert len(calls) <= MAX_SCRAPER_SEARCHES


def test_alternate_success_swaps_language_tracking(monkeypatch):
    """After the alternate wins, the toggle must offer the original title."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    _install(
        monkeypatch,
        {alternate: ["Fullmetal Alchemist: Brotherhood [animefire]"]},
    )

    state, results = search_incremental.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title=alternate,
    )

    assert results == ["Fullmetal Alchemist: Brotherhood [animefire]"]
    assert state.current_language == "romaji"
    assert state.current_title == alternate
    assert state.alternative_title == "Fullmetal Alchemist: Brotherhood"
    assert state.get_alternative_language() == "english"


def test_anilist_caller_disables_inner_alternate(monkeypatch):
    """The AniList caller keeps ownership of the alternate retry.

    Each inner call is capped at two fan-outs (base + full title), so the
    outer english -> romaji retry costs at most four.
    """
    from services.anime import anilist_selection

    calls: list[tuple[str, bool]] = []

    def fake_incremental(
        title: str,
        english_title: str | None = None,
        romaji_title: str | None = None,
        try_alternate_title: bool = True,
    ):
        calls.append((title, try_alternate_title))
        return None, []

    monkeypatch.setattr(anilist_selection, "incremental_search_anime", fake_incremental)
    monkeypatch.setattr(anilist_selection, "get_scraper_cache", lambda _title: None)

    english = "Fullmetal Alchemist: Brotherhood"
    romaji = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"

    _, results = anilist_selection.load_episodes_from_cache_or_search(
        english, None, english, romaji
    )

    assert calls == [(english, False), (romaji, False)]
    assert results == []


def test_all_three_searches_empty_is_capped(monkeypatch):
    """Every path stays within the three scraper fan-outs."""
    alternate = "Hagane no Renkinjutsushi: FULLMETAL ALCHEMIST"
    calls = _install(monkeypatch)

    state, results = search_incremental.incremental_search_anime(
        "Fullmetal Alchemist: Brotherhood",
        english_title="Fullmetal Alchemist: Brotherhood",
        romaji_title=alternate,
    )

    assert calls == ["fullmetal", "fullmetal alchemist brotherhood", alternate]
    assert results == []
    assert len(calls) == MAX_SCRAPER_SEARCHES
