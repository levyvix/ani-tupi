"""Incremental scraper search with progressive word filtering."""

from models.config import settings
from services.anime.search_state import IncrementalSearchState
from services.anime.search_result_models import (
    ContextualSearchResults,
    DualSearchResults,
    ManualSearchSelection,
)
from services.anime.search_sources import ScraperSearchOutcome, perform_scraper_search
from services.anime.search_selection import (
    select_dual_search_results,
    select_manual_search_results,
)
from services.anime.search_ranking import filter_anime_results, rank_anime_results_by_reference
from utils.title_normalization import normalize_anime_title
from services.core import ui_bridge
from services.repository import rep
from services.repository.search_budget import budget_exhausted, within_search_budget
from utils.logging import get_logger

__all__ = [
    "INCREMENTAL_SEARCH_MAX_RESULTS",
    "incremental_search_anime",
]

logger = get_logger(__name__)


def _get_ranked_titles_with_sources(
    *, filter_by_query: str | None, original_query: str | None, anilist_results, search_results
) -> list[str]:
    return rep.get_anime_titles_with_sources(
        filter_by_query=filter_by_query,
        original_query=original_query,
        anilist_results=anilist_results,
        search_results=search_results,
    )


def _perform_scraper_search(
    partial_query: str,
    on_partial_results=None,
    cancel_event=None,
) -> ScraperSearchOutcome:
    """Use injected search dependencies while preserving the legacy patch point."""

    def discover_anilist(query: str):
        from services.anilist.anilist_service import auto_discover_anilist_id

        return auto_discover_anilist_id(query)

    extra_kwargs = {}
    if on_partial_results is not None:
        extra_kwargs["on_partial_results"] = on_partial_results
    if cancel_event is not None:
        extra_kwargs["cancel_event"] = cancel_event
    return perform_scraper_search(
        partial_query,
        repository=rep,
        discover_anilist=discover_anilist,
        get_ranked_titles=_get_ranked_titles_with_sources,
        ranker=rank_anime_results_by_reference,
        log=logger,
        **extra_kwargs,
    )


def _is_cancelled(cancel_event) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def _partial_progress_message(base_message: str, metadata: dict) -> str:
    total = metadata.get("total_sources")
    completed = len(metadata.get("completed_sources", []))
    result_count = metadata.get("result_count", 0)
    if total:
        return f"{base_message} ({completed}/{total} fontes, {result_count} resultado(s))"
    return base_message


def _execute_scraper_search(
    message: str,
    query: str,
    on_partial_results=None,
    cancel_event=None,
) -> ScraperSearchOutcome:
    """Run one scraper search while updating the spinner and forwarding partials."""
    with ui_bridge.loading(message) as loading_handle:
        if on_partial_results is None and cancel_event is None:
            return _perform_scraper_search(query)

        def emit_partial(titles: list[str], metadata: dict) -> None:
            update = getattr(loading_handle, "update", None)
            if callable(update):
                update(_partial_progress_message(message, metadata))
            if on_partial_results is not None:
                on_partial_results(titles, metadata)

        return _perform_scraper_search(
            query,
            on_partial_results=emit_partial,
            cancel_event=cancel_event,
        )


def _select_from_manual_search_results(
    search_results: ContextualSearchResults, query: str, args
) -> ManualSearchSelection:
    """Delegate menu selection while retaining the historical facade API."""
    return select_manual_search_results(
        search_results, query, args, repository=rep, ui=ui_bridge, log=logger
    )


def _select_from_dual_search_results(
    dual_results: DualSearchResults,
) -> ManualSearchSelection:
    """Delegate dual-result selection while retaining the historical facade API."""
    return select_dual_search_results(dual_results, ui=ui_bridge)


# === Fluxo de busca incremental ===


# Sourced from user-tunable settings (ani-tupi config → SearchSettings).
INCREMENTAL_SEARCH_MAX_RESULTS = settings.search.incremental_max_results


def _debug_incremental_search(message: str) -> None:
    """Emit opt-in debug logs for incremental search investigations."""
    if settings.debug_incremental_search:
        logger.info(f"🔎 [incremental] {message}")


def _count_sources(titles_with_sources: list[str]) -> dict[str, int]:
    """Count how many results each source contributed.

    Parses the ``"Title [source]"`` display format and tallies each source.
    """
    source_counts: dict[str, int] = {}
    for title_entry in titles_with_sources:
        if " [" in title_entry:
            _, source = title_entry.rsplit(" [", 1)
            source = source.rstrip("]")
            source_counts[source] = source_counts.get(source, 0) + 1
    return source_counts


def _init_language_tracking(
    state: IncrementalSearchState,
    query: str,
    english_title: str | None,
    romaji_title: str | None,
) -> None:
    """Seed language-toggle tracking on ``state`` from the query's language."""
    if not (english_title and romaji_title and english_title != romaji_title):
        return

    query_lower = query.lower()
    english_lower = english_title.lower()

    if english_lower in query_lower or query_lower == english_lower:
        state.current_language = "english"
        state.current_title = english_title
        state.alternative_title = romaji_title
        state.alternative_language = "romaji"
    else:
        state.current_language = "romaji"
        state.current_title = romaji_title
        state.alternative_title = english_title
        state.alternative_language = "english"


@within_search_budget
def incremental_search_anime(
    query: str,
    english_title: str | None = None,
    romaji_title: str | None = None,
    try_alternate_title: bool = True,
    on_partial_results=None,
    cancel_event=None,
) -> tuple[IncrementalSearchState, list[str]]:
    """Perform incremental anime search starting with 1 word and adding progressively.

    Implements the filtering-based word addition strategy:
    1. Normalize query first (lowercase, remove season patterns, punctuation, etc)
    2. Start with first word of normalized query
    3. Execute initial search to get base results
    4. For each additional word: filter base results instead of re-searching
    5. Stop when results ≤ 20
    6. Fallback if zero results to previous iteration without re-searching

    Args:
        query: The user's search query (e.g., "Boku no Hero Academia Season 5")
        english_title: English title (for language toggle feature), optional
        romaji_title: Romaji title (for language toggle feature), optional
        try_alternate_title: Try the alternate-language title when the base and
            full-title searches return nothing. Callers that already retry the
            other official title themselves pass ``False`` to avoid a second
            retry layer.

    Returns:
        Tuple of (IncrementalSearchState, final_results_list)
        - State tracks all search iterations for navigation
        - Results are the final anime titles with sources to display
    """
    state = IncrementalSearchState()

    _init_language_tracking(state, query, english_title, romaji_title)

    # Normalize query first (remove season patterns, punctuation, convert to lowercase, etc)
    # normalize_anime_title() returns a list of variations from most specific to least
    # The first variation is the fully normalized query (most specific)
    variations = normalize_anime_title(query, is_english=False)
    if not variations:
        variations = [query.lower()]

    # Use the first (most specific) normalized variation for incremental search
    normalized_query = variations[0]
    words = normalized_query.split()
    _debug_incremental_search(f"query='{query}' normalized='{normalized_query}' words={words}")

    # Determine starting word count.
    # Very short first tokens like "no", "to", "re" are too ambiguous on their own,
    # so start with the first two words when possible.
    start_word_count = 1
    if len(words) >= 2 and len(words[0]) < 4:
        start_word_count = 2
    current_word_count = start_word_count
    current_results: list[str] = []
    base_results: list[str] = []  # Store base search results for filtering
    anilist_reference_title: str | None = None

    # Progressive filtering: add words until results ≤ 20
    # After the initial base search, we filter results instead of re-searching scrapers
    while current_word_count <= len(words):
        # Build search query for this iteration
        partial_query = " ".join(words[:current_word_count])
        _debug_incremental_search(f"iteration={current_word_count} partial_query='{partial_query}'")

        if current_word_count == start_word_count:
            # Initial search: execute scraper search (only happens once)
            # All subsequent iterations will filter this base result set
            try:
                outcome = _execute_scraper_search(
                    f"Buscando '{partial_query}'...",
                    partial_query,
                    on_partial_results=on_partial_results,
                    cancel_event=cancel_event,
                )

                used_query = outcome.used_query
                if outcome.anilist_reference_title:
                    anilist_reference_title = outcome.anilist_reference_title
                titles_with_sources = outcome.titles_with_sources

                # Store base results for filtering in subsequent iterations
                # These results are from the base N-word search and will be filtered, not re-searched
                base_results = titles_with_sources.copy()
                current_results = titles_with_sources
                _debug_incremental_search(
                    f"base_search results={len(current_results)} used_query='{used_query}'"
                )

                # Store results in state (with normalized used_query)
                state.add_result(
                    current_word_count,
                    partial_query,
                    titles_with_sources,
                    _count_sources(titles_with_sources),
                    used_query=used_query,
                    is_filtered=False,
                    search_results=outcome.search_results,
                )

                # This retry chain performs at most three scraper fan-outs:
                # base query, full title and alternate-language title.
                if not current_results:
                    # Repository search already tries progressively shorter
                    # prefixes. Start that pass with the complete title so a
                    # slug-based catalog can resolve the exact AniList name.
                    full_query = " ".join(words)
                    if (
                        full_query != partial_query
                        and not budget_exhausted()
                        and not _is_cancelled(cancel_event)
                    ):
                        _debug_incremental_search(
                            f"empty base results; retrying full title '{full_query}'"
                        )
                        fallback_outcome = _execute_scraper_search(
                            f"Buscando '{full_query}'...",
                            full_query,
                            on_partial_results=on_partial_results,
                            cancel_event=cancel_event,
                        )

                        used_query = fallback_outcome.used_query
                        if fallback_outcome.anilist_reference_title:
                            anilist_reference_title = fallback_outcome.anilist_reference_title
                        current_results = fallback_outcome.titles_with_sources
                        current_word_count = len(words)
                        state.add_result(
                            len(words),
                            full_query,
                            current_results,
                            _count_sources(current_results),
                            used_query=used_query,
                            is_filtered=False,
                            search_results=fallback_outcome.search_results,
                        )
                        if current_results:
                            base_results = current_results.copy()

                    if (
                        try_alternate_title
                        and not current_results
                        and not budget_exhausted()
                        and not _is_cancelled(cancel_event)
                    ):
                        alternate_title = state.alternative_title
                        if alternate_title:
                            alternate_variations = normalize_anime_title(
                                alternate_title, is_english=False
                            )
                            alternate_query = (
                                alternate_variations[0] if alternate_variations else None
                            )
                            if alternate_query and alternate_query not in {
                                partial_query,
                                full_query,
                            }:
                                _debug_incremental_search(
                                    f"empty full title; retrying alternate '{alternate_title}'"
                                )
                                alternate_outcome = _execute_scraper_search(
                                    f"Buscando '{alternate_title}'...",
                                    alternate_title,
                                    on_partial_results=on_partial_results,
                                    cancel_event=cancel_event,
                                )

                                current_results = alternate_outcome.titles_with_sources
                                current_word_count = len(words)
                                state.add_result(
                                    max(1, len(alternate_query.split())),
                                    alternate_title,
                                    current_results,
                                    _count_sources(current_results),
                                    used_query=alternate_outcome.used_query,
                                    is_filtered=False,
                                    search_results=alternate_outcome.search_results,
                                )
                                if current_results:
                                    base_results = current_results.copy()
                                    # The results came from the alternate title, so
                                    # make the language toggle offer the original one.
                                    if state.can_toggle_language():
                                        state.toggle_language()

                    if not current_results:
                        break

                # Stop only after finding something. An empty first-word search
                # must continue to more specific prefixes because some sources
                # only return results for multi-word queries.
                if current_results and len(current_results) <= INCREMENTAL_SEARCH_MAX_RESULTS:
                    # Good result set size - stop here
                    _debug_incremental_search(
                        f"stop: base results <= {INCREMENTAL_SEARCH_MAX_RESULTS}"
                    )
                    break

            except (OSError, ConnectionError, TimeoutError, ValueError) as e:
                logger.warning(f"Error during incremental search at word {current_word_count}: {e}")
                # Fall back to previous results if available
                if state.has_previous():
                    state.go_back()
                    current_results = state.get_current().results
                    break
                raise

        else:
            # Subsequent iterations: filter base results instead of re-searching
            # This avoids unnecessary scraper calls and is much faster
            try:
                with ui_bridge.loading(f"Filtrando '{partial_query}'..."):
                    # Filter the base results by the expanded query
                    # Uses substring matching on normalized titles (same as repository does)
                    filtered = filter_anime_results(base_results, partial_query)
                _debug_incremental_search(
                    f"filtered_count={len(filtered)} from_base={len(base_results)} "
                    f"for='{partial_query}'"
                )

                # If filtered results are very few (<= 3), or zero, do a fresh search instead
                # This handles cases where API returns different results for different queries
                # (e.g., AnimesDigital returns more results for "re zero" than filtering "re" results)
                #
                # Re-search strategy:
                # - If query has 2+ words AND filtered results <= 3: ALWAYS re-search
                #   (2+ words = specific enough query to be worth re-searching all scrapers)
                # - This ensures we don't miss results from APIs that only match multi-word queries
                #   (e.g., AnimesDigital finds Re:Zero for "re zero" but not for "re")
                if (
                    len(filtered) <= 3
                    and current_word_count >= 2
                    and not budget_exhausted()
                    and not _is_cancelled(cancel_event)
                ):
                    logger.debug(
                        f"Only {len(filtered)} filtered results for '{partial_query}', "
                        "performing fresh search instead"
                    )
                    _debug_incremental_search(
                        f"fresh_search triggered for='{partial_query}' because filtered_count={len(filtered)}"
                    )
                    # Clear and re-search with the full query
                    outcome = _execute_scraper_search(
                        f"Buscando '{partial_query}'...",
                        partial_query,
                        on_partial_results=on_partial_results,
                        cancel_event=cancel_event,
                    )

                    used_query = outcome.used_query
                    if outcome.anilist_reference_title:
                        anilist_reference_title = outcome.anilist_reference_title
                    titles_with_sources = outcome.titles_with_sources

                    if not titles_with_sources:
                        _debug_incremental_search(
                            f"fresh_search returned 0 results for='{partial_query}', keeping previous state"
                        )
                        current_state = state.get_current()
                        if current_state:
                            current_results = current_state.results
                        _debug_incremental_search(
                            f"continuing after empty fresh_search for='{partial_query}'"
                        )
                        current_word_count += 1
                        continue

                    # Update base_results to include new search results for future filtering
                    base_results = titles_with_sources.copy()
                    current_results = titles_with_sources
                    _debug_incremental_search(
                        f"fresh_search results={len(current_results)} used_query='{used_query}'"
                    )

                    state.add_result(
                        current_word_count,
                        partial_query,
                        titles_with_sources,
                        _count_sources(titles_with_sources),
                        used_query=used_query,
                        is_filtered=False,  # This was a fresh search, not a filter
                        search_results=outcome.search_results,
                    )

                elif filtered:
                    # Filtered results found and enough (> 3) - use them
                    if anilist_reference_title:
                        filtered = rank_anime_results_by_reference(
                            filtered, anilist_reference_title
                        )
                    current_results = filtered
                    _debug_incremental_search(
                        f"using_filtered_results count={len(current_results)} for='{partial_query}'"
                    )

                    previous_result_set = state.get_current()
                    state.add_result(
                        current_word_count,
                        partial_query,
                        filtered,
                        _count_sources(filtered),
                        used_query=partial_query,
                        is_filtered=True,
                        search_results=(
                            previous_result_set.search_results if previous_result_set else None
                        ),
                    )
                else:
                    # Filtering reached 0 results, so keep the last valid state but continue
                    # trying later words. Some sources only return the target once the query
                    # becomes specific enough.
                    _debug_incremental_search(
                        f"filter returned 0 for='{partial_query}', keeping previous valid state and continuing"
                    )
                    current_state = state.get_current()
                    if current_state:
                        current_results = current_state.results
                    current_word_count += 1
                    continue

            except (OSError, ConnectionError, TimeoutError, ValueError) as e:
                logger.warning(f"Error during filtering at word {current_word_count}: {e}")
                # Fall back to previous results if available
                if state.has_previous():
                    state.go_back()
                    current_results = state.get_current().results
                    break
                raise

            # Check stopping condition only when results exist. Empty prefixes
            # continue through the query so later words can match the title.
            if current_results and len(current_results) <= INCREMENTAL_SEARCH_MAX_RESULTS:
                # Good result set size - stop here
                _debug_incremental_search(
                    f"stop: current results={len(current_results)} <= {INCREMENTAL_SEARCH_MAX_RESULTS}"
                )
                break

        # Continue adding words
        current_word_count += 1

    # Handle zero results: revert to previous iteration if available
    if not current_results and state.has_previous():
        state.go_back()
        current_results = state.get_current().results
        _debug_incremental_search(
            "final fallback to previous state because current_results was empty"
        )

    current_state = state.get_current()
    if current_state:
        _debug_incremental_search(
            f"final_state word_count={current_state.word_count} query='{current_state.query}' "
            f"results={len(current_state.results)}"
        )

    return state, current_results
