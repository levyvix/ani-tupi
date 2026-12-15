"""Contextual, dual and fallback query helpers for anime search."""

from models.config import settings
from services.anime.search_state import IncrementalSearchState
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
    "contextual_incremental_search",
    "run_dual_contextual_search",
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


def _parallel_contextual_search_worker(query: str, reference_title: str) -> dict:
    """Run a contextual search in an isolated process and return serializable data."""
    from scrapers import loader

    loader.load_plugins(rep.register)
    result = contextual_incremental_search(query, reference_title=reference_title)
    return {
        "used_query": result.used_query,
        "titles_with_sources": result.titles_with_sources,
        "search_results": (
            result.search_results.model_dump(mode="python") if result.search_results else None
        ),
    }


def _search_results_from_serialized(query: str, payload: dict) -> ContextualSearchResults:
    """Rebuild minimal contextual results from a serialized worker payload."""
    used_query = payload.get("used_query") or query
    search_results_payload = payload.get("search_results")
    search_results = (
        SearchResults.model_validate(search_results_payload) if search_results_payload else None
    )
    state = IncrementalSearchState()
    if payload.get("titles_with_sources"):
        word_count = max(1, len(used_query.split()))
        state.add_result(
            word_count=word_count,
            query=used_query,
            results=list(payload["titles_with_sources"]),
            used_query=used_query,
            search_results=search_results,
        )
    return ContextualSearchResults(
        state=state,
        titles_with_sources=list(payload.get("titles_with_sources", [])),
        used_query=used_query,
        search_results=search_results,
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


def _ensure_anime_sources_in_repo(selected_anime: str, *fallback_queries: str) -> bool:
    """Populate ``anime_to_urls`` after searches that ran outside the main process.

    Dual contextual search uses worker processes, so their repository state is not
    visible here. Re-run lightweight scraper searches in-process until the chosen
    anime title is registered.
    """
    if rep.anime_to_urls.get(selected_anime):
        return True

    candidates: list[str] = []
    seen: set[str] = set()
    for query in (selected_anime, *fallback_queries):
        cleaned = (query or "").strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        candidates.append(cleaned)

    for candidate in candidates:
        rep.search_anime(candidate, verbose=False)
        if rep.anime_to_urls.get(selected_anime):
            return True

    return bool(rep.anime_to_urls.get(selected_anime))


def run_dual_contextual_search(user_query: str, official_query: str) -> DualSearchResults:
    """Run user query and official-title query in parallel and return both result sets."""
    from concurrent.futures import FIRST_EXCEPTION, ProcessPoolExecutor, wait

    with ProcessPoolExecutor(max_workers=2) as executor:
        user_future = executor.submit(
            _parallel_contextual_search_worker,
            user_query,
            user_query,
        )
        official_future = executor.submit(
            _parallel_contextual_search_worker,
            official_query,
            official_query,
        )
        futures = (user_future, official_future)
        # Wait for both to settle (or for the first failure). This ensures a
        # failure in one future never leaves the other's result unretrieved.
        wait(futures, return_when=FIRST_EXCEPTION)
        try:
            user_payload = user_future.result()
            official_payload = official_future.result()
        except BaseException:
            # Cancel anything still pending, then let the ``with`` block's
            # shutdown(wait=True) reap the running worker, and re-raise.
            for future in futures:
                future.cancel()
            raise

    return DualSearchResults(
        user_query=user_query,
        user_results=_search_results_from_serialized(user_query, user_payload),
        official_query=official_query,
        official_results=_search_results_from_serialized(official_query, official_payload),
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

    logger.info(f"Usando cache ({cache_data.episode_count} eps disponíveis)")
    # Populate repository from cache and discover available sources (background search).
    rep.load_from_cache(candidate_query, cache_data)
    search_results = rep.search_anime(candidate_query, verbose=False)
    return search_results if include_search_results else True
