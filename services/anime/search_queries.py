"""Contextual, dual and fallback query helpers for anime search."""

from concurrent.futures import Future

from models.config import settings
from services.anime.search_result_models import (
    ContextualSearchResults,
    DualSearchResults,
)
from services.anime.search_ranking import rank_anime_results_by_reference
from models.anime import AnimeTitleResolution, SearchResults
from services.repository import rep
from utils.logging import get_logger

from services.anime.search_incremental import incremental_search_anime

__all__ = [
    "collect_dual_contextual_results",
    "contextual_incremental_search",
    "run_dual_contextual_search",
    "submit_contextual_search",
]

logger = get_logger(__name__)


def contextual_incremental_search(
    query: str,
    reference_title: str | None = None,
    english_title: str | None = None,
    romaji_title: str | None = None,
    on_partial_results=None,
    cancel_event=None,
) -> ContextualSearchResults:
    """Run incremental scraper search and rank the final results by similarity.

    This is the scraper-first search path used by AniList-aware flows:
    start with the first normalized word, gather base results from scrapers once,
    then narrow locally and rank the final list against a reference title.
    """
    extra_kwargs = {}
    if on_partial_results is not None:
        extra_kwargs["on_partial_results"] = on_partial_results
    if cancel_event is not None:
        extra_kwargs["cancel_event"] = cancel_event
    search_state, titles_with_sources = incremental_search_anime(
        query,
        english_title=english_title,
        romaji_title=romaji_title,
        **extra_kwargs,
    )

    ranking_title = reference_title or romaji_title or english_title or query
    if titles_with_sources and ranking_title:
        titles_with_sources = rank_anime_results_by_reference(titles_with_sources, ranking_title)

    used_query = None
    current_result_set = search_state.get_current()
    if current_result_set:
        used_query = current_result_set.query

    return ContextualSearchResults(
        state=search_state,
        titles_with_sources=titles_with_sources,
        used_query=used_query,
        search_results=current_result_set.search_results if current_result_set else None,
    )


def _contextual_search_worker(query: str, reference_title: str) -> ContextualSearchResults:
    """Run one contextual search in a worker thread.

    The repository owns a ``_SearchState`` per ``search_anime`` invocation, so
    two workers can share this process without mixing their result sets.
    Scrapers keep no shared mutable state across calls: HTTP uses the pooled,
    thread-safe client and Selenium plugins open a driver per call.
    """
    return contextual_incremental_search(query, reference_title=reference_title)


def submit_contextual_search(
    query: str, reference_title: str | None = None
) -> Future[ContextualSearchResults]:
    """Submit one contextual search to the shared dual-search pool."""
    from services.shared_executors import DUAL_POOL, submit_shared

    return submit_shared(
        DUAL_POOL,
        _contextual_search_worker,
        query,
        reference_title or query,
    )


def _find_anime_search_results(selected_anime: str, *fallback_queries: str) -> SearchResults | None:
    """Resolve source URLs from an invocation snapshot for a selected title."""
    candidates: list[str] = []
    seen: set[str] = set()
    for query in (selected_anime, *fallback_queries):
        cleaned = (query or "").strip()
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            candidates.append(cleaned)

    for candidate in candidates:
        search_results = rep.search_anime(candidate, verbose=False)
        if search_results.get_sources_for_title(selected_anime):
            return search_results
    return None


def collect_dual_contextual_results(
    user_query: str,
    official_query: str,
    *,
    official_future: Future[ContextualSearchResults],
    user_future: Future[ContextualSearchResults] | None = None,
    user_results: ContextualSearchResults | None = None,
) -> DualSearchResults:
    """Wait for submitted dual-search futures and combine their results.

    Callers provide either a pending user future or an already-completed user
    result, plus the official-title future. On any failure both futures are
    cancelled/isolated through the shared DUAL_POOL before re-raising.
    """
    if (user_future is None) == (user_results is None):
        raise ValueError("provide exactly one of user_future or user_results")

    from concurrent.futures import FIRST_EXCEPTION, wait

    from services.shared_executors import DUAL_POOL, cancel_shared_futures

    futures: tuple[Future[ContextualSearchResults], ...]
    if user_future is not None:
        futures = (user_future, official_future)
    else:
        futures = (official_future,)
    # Wait for all submitted work to settle (or for the first failure). This
    # ensures a failure in one future never leaves another result unretrieved.
    wait(futures, return_when=FIRST_EXCEPTION)
    try:
        if user_future is not None:
            resolved_user_results = user_future.result()
        else:
            assert user_results is not None
            resolved_user_results = user_results
        resolved_official_results = official_future.result()
    except BaseException:
        # Cancel anything still pending and retire the shared pool if a sibling
        # worker is still running, so late work cannot block the next search.
        cancel_shared_futures(DUAL_POOL, futures)
        raise

    return DualSearchResults(
        user_query=user_query,
        user_results=resolved_user_results,
        official_query=official_query,
        official_results=resolved_official_results,
    )


def run_dual_contextual_search(user_query: str, official_query: str) -> DualSearchResults:
    """Run user query and official-title query in parallel worker threads.

    Both searches run in this process but stay independent: every
    ``search_anime`` call builds and publishes its own ``_SearchState`` and
    returns an immutable ``SearchResults`` snapshot. Running them in threads
    avoids spawning processes, reloading plugins, and re-searching to rebuild
    repository state in the main process.
    """
    from services.shared_executors import DUAL_POOL, cancel_shared_futures

    user_future = submit_contextual_search(user_query, user_query)
    try:
        official_future = submit_contextual_search(official_query, official_query)
    except BaseException:
        cancel_shared_futures(DUAL_POOL, (user_future,))
        raise

    return collect_dual_contextual_results(
        user_query,
        official_query,
        user_future=user_future,
        official_future=official_future,
    )


def _resolve_search_query(query: str) -> AnimeTitleResolution | None:
    """Resolve a failed manual query into a more canonical title."""
    if not settings.search.enable_title_resolution:
        return None

    logger.info(f"🧭 Procurando um título oficial para '{query}'...")
    from services.anime.title_resolution import AnimeTitleResolver

    resolver = AnimeTitleResolver()
    resolution = resolver.resolve(query)
    if resolution and resolution.resolved_title.casefold() != query.strip().casefold():
        return resolution
    return None


def _build_search_query_candidates(
    original_query: str,
    resolution: AnimeTitleResolution | None,
) -> list[str]:
    """Build fallback search queries from the resolved title and its aliases.

    The resolver already picks the highest-scoring provider candidate. If that
    canonical title does not yield scraper results, try the provider aliases
    before falling back to the user's original query.
    """
    candidates: list[str] = []
    seen: set[str] = set()

    def add_candidate(value: str | None) -> None:
        if not value:
            return
        cleaned = value.strip()
        if not cleaned:
            return
        key = cleaned.casefold()
        if key in seen:
            return
        seen.add(key)
        candidates.append(cleaned)

    if resolution:
        add_candidate(resolution.resolved_title)
        for alias in resolution.aliases:
            add_candidate(alias)

    add_candidate(original_query)
    return candidates


def _try_cache_hit(
    candidate_query: str, *, include_search_results: bool = False
) -> bool | SearchResults:
    """Populate the repository from cache for ``candidate_query`` if present.

    Returns ``True`` when a cache entry was found and loaded (so the caller can
    treat ``candidate_query`` as the selected anime), ``False`` otherwise.
    """
    from services.anilist.anilist_service import get_scraper_cache

    cache_data = get_scraper_cache(candidate_query)
    if not cache_data:
        return False

    logger.debug(f"Usando cache ({cache_data.episode_count} eps disponíveis)")
    # Populate repository from cache and discover available sources (background search).
    rep.load_from_cache(candidate_query, cache_data)
    search_results = rep.search_anime(candidate_query, verbose=False)
    return search_results if include_search_results else True
