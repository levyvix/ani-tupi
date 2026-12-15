"""Scraper-backed source search and AniList-assisted result ranking."""

from dataclasses import dataclass
from contextvars import copy_context

from scrapers.core.search_deadline import remaining_search_time

from models.anime import SearchResults
from services.shared_executors import DISCOVERY_POOL, get_shared_executor


@dataclass
class ScraperSearchOutcome:
    """Result of a single scraper search + ranking pass."""

    titles_with_sources: list[str]
    used_query: str
    anilist_reference_title: str | None
    search_results: SearchResults


def perform_scraper_search(
    partial_query: str, *, repository, discover_anilist, get_ranked_titles, ranker, log
) -> ScraperSearchOutcome:
    """Run a scraper search for ``partial_query`` and rank the results.

    Clears prior results, searches all scrapers, attempts an AniList match for
    ranking, and returns the ranked titles-with-sources plus the query actually
    used and any AniList reference title discovered.
    """
    # AniList lookup and source scraping use independent network requests. Run
    # them together so result ranking adds only the slower of the two waits.
    discovery_executor = get_shared_executor(DISCOVERY_POOL)
    discovery_future = discovery_executor.submit(
        copy_context().run, discover_anilist, partial_query
    )
    try:
        search_results = repository.search_anime(partial_query, verbose=True)

        search_metadata = repository.get_search_metadata(search_results=search_results)
        used_query = search_metadata.used_query or partial_query

        ranking_query = used_query
        anilist_reference_title: str | None = None
        anilist_results = None
        try:
            log.info("🔍 Conferindo correspondência e progresso no AniList...")
            anilist_results = discovery_future.result(timeout=remaining_search_time())
            if anilist_results:
                ranking_query = anilist_results[0].title
                anilist_reference_title = ranking_query
        except Exception as exc:
            log.warning(
                "AniList indisponível para '%s': %r",
                used_query,
                exc,
                exc_info=True,
            )

        titles_with_sources = get_ranked_titles(
            filter_by_query=used_query,
            original_query=ranking_query,
            anilist_results=anilist_results,
            search_results=search_results,
        )

        if anilist_reference_title:
            titles_with_sources = ranker(titles_with_sources, anilist_reference_title)

        return ScraperSearchOutcome(
            titles_with_sources, used_query, anilist_reference_title, search_results
        )
    finally:
        if not discovery_future.done():
            discovery_future.cancel()


__all__ = ["ScraperSearchOutcome", "perform_scraper_search"]
