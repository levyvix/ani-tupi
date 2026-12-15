"""Anime search service - incremental flow, filtering, ranking and state.

Handles manual anime search with progressive word reduction, cache
integration and scraper discovery.

Seções:
- Conjunto de resultados
- Estado da busca incremental
- Filtragem
- Ranqueamento
- Busca nos scrapers
- Fluxo de busca incremental
"""

from concurrent.futures import Future, TimeoutError as FutureTimeoutError
from threading import Lock, Thread
from time import monotonic

from models.anime import AnimeTitleResolution, SearchResults
from models.config import settings
from services.core import ui_bridge
from services.repository import rep
from services.shared_executors import DUAL_POOL, cancel_shared_futures
from utils.logging import get_logger

from services.anime import search_incremental, search_queries
from services.anime.episode_progress import episode_progress_callback
from services.anime.search_incremental import (
    INCREMENTAL_SEARCH_MAX_RESULTS,
    incremental_search_anime,
)
from services.anime.search_queries import (
    contextual_incremental_search,
    run_dual_contextual_search,
)
from services.anime.search_ranking import (
    best_similarity_score_for_reference,
    rank_anime_results_by_reference,
)
from services.anime.search_result_models import (
    ContextualSearchResults,
    DualSearchResults,
    ManualSearchSelection,
)
from services.anime.search_selection import PartialSearchChooser
from services.anime.search_state import IncrementalSearchState, SearchResultSet

__all__ = [
    "ContextualSearchResults",
    "DualSearchResults",
    "INCREMENTAL_SEARCH_MAX_RESULTS",
    "IncrementalSearchState",
    "ManualSearchSelection",
    "SearchResultSet",
    "_best_similarity_score_for_reference",
    "contextual_incremental_search",
    "incremental_search_anime",
    "rank_anime_results_by_reference",
    "run_dual_contextual_search",
    "search_anime_flow",
]

_best_similarity_score_for_reference = best_similarity_score_for_reference

logger = get_logger(__name__)


def _normalize_query_key(query: str) -> str:
    """Normalize a candidate query for per-invocation deduplication."""
    return (query or "").strip().casefold()


def _start_title_resolution(query: str) -> Future:
    """Start title resolution in a daemon thread without blocking the caller."""
    future: Future = Future()

    def worker() -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(search_queries._resolve_search_query(query))
        except BaseException as exc:
            future.set_exception(exc)

    Thread(target=worker, name="title-resolution", daemon=True).start()
    return future


def _await_title_resolution(future: Future, started_at: float) -> AnimeTitleResolution | None:
    """Wait for title resolution within the configured shared deadline."""
    remaining = settings.search.title_resolution_timeout_seconds - (monotonic() - started_at)
    try:
        if remaining <= 0:
            return future.result() if future.done() else None
        return future.result(timeout=remaining)
    except FutureTimeoutError:
        logger.debug("Title resolution did not finish before the shared deadline")
        return None
    except Exception as exc:
        logger.warning("Title resolution failed: %r", exc, exc_info=True)
        return None


def _distinct_official_title(resolution: AnimeTitleResolution | None, query: str) -> str | None:
    if not resolution:
        return None
    official_title = resolution.resolved_title.strip()
    if official_title and official_title.casefold() != query.strip().casefold():
        return official_title
    return None


class _OfficialSearchLauncher:
    """Start the official-title search as soon as resolution produces a new title."""

    def __init__(self, query: str) -> None:
        self.query = query
        self._lock = Lock()
        self._closed = False
        self.future: Future | None = None
        self.official_title: str | None = None
        self.submit_error: BaseException | None = None

    def attach(self, resolution_future: Future) -> None:
        resolution_future.add_done_callback(self._on_resolution_done)

    def _on_resolution_done(self, resolution_future: Future) -> None:
        try:
            resolution = resolution_future.result()
        except BaseException:
            return
        if resolution is not None:
            try:
                self.start_for_resolution(resolution)
            except BaseException as exc:
                with self._lock:
                    if self.submit_error is None:
                        self.submit_error = exc

    def start_for_resolution(self, resolution: AnimeTitleResolution) -> Future | None:
        """Submit the official search once, immediately, if it differs from the query."""
        official_title = _distinct_official_title(resolution, self.query)
        with self._lock:
            if self._closed or official_title is None:
                return None
            if self.future is None:
                self.official_title = official_title
                self.submit_error = None
                try:
                    self.future = search_queries.submit_contextual_search(
                        official_title, official_title
                    )
                except BaseException as exc:
                    self.submit_error = exc
                    raise
            return self.future

    def close(self) -> None:
        """Prevent late official searches and cancel one that was already submitted."""
        with self._lock:
            self._closed = True
            future = self.future
        if future is not None:
            cancel_shared_futures(DUAL_POOL, (future,))


def search_anime_flow(args):
    """Flow for searching and selecting an anime with progressive search support.

    Supports decreasing word count if user wants to see more results.
    Example: "Spy Family Season 2" (4 words) → Try 4 → 3 → 2 words progressively.

    Title resolution starts in the background while the first user-query
    scraper search runs. Once resolution finds a distinct official title, that
    official search is submitted immediately on the shared pool in parallel
    with the still-running user search, and the dual-results chooser is built
    from both snapshots without repeating the user-query fan-out.
    """
    if args.query:
        query = args.query
    else:
        try:
            query = ui_bridge.prompt("\n🔍 Pesquise anime (Enter para voltar): ").strip()
        except KeyboardInterrupt:
            # Treat Ctrl+C at the search prompt as navigation back to the main menu.
            return None, None, None

        if not query:
            return None, None, None

    resolution_started_at = monotonic()
    resolution_future = _start_title_resolution(query)

    selected_anime = None
    selected_search_results: SearchResults | None = None
    source = None
    search_query_used = query
    fallback_resolution = None
    attempted_queries: set[str] = set()
    attempted_results: dict[str, ContextualSearchResults] = {}

    def remember_attempt(
        candidate_query: str, results: ContextualSearchResults | None = None
    ) -> str:
        key = _normalize_query_key(candidate_query)
        if key:
            attempted_queries.add(key)
            if results is not None:
                attempted_results[key] = results
        return key

    # Cache-first: check for a cached episode record before touching scrapers.
    cache_results = search_queries._try_cache_hit(query, include_search_results=True)
    if cache_results:
        resolution = _await_title_resolution(resolution_future, resolution_started_at)
        if resolution:
            fallback_resolution = resolution
            official_title = _distinct_official_title(resolution, query)
            if official_title:
                logger.info(f"💡 Nome oficial/romaji encontrado: {official_title}")
                dual_results = search_queries.run_dual_contextual_search(query, official_title)
                remember_attempt(query, dual_results.user_results)
                remember_attempt(official_title, dual_results.official_results)
                selection = search_incremental._select_from_dual_search_results(dual_results)
                if selection.was_cancelled:
                    return None, None, None
                if selection.found:
                    selected_anime = selection.selected_anime
                    source = selection.source
                    selected_search_results = selection.search_results
                    if selection.search_query_used:
                        search_query_used = selection.search_query_used
        if not selected_anime:
            selected_anime = query
            selected_search_results = cache_results
            remember_attempt(query)
    else:
        partial_chooser = PartialSearchChooser(query=query, ui=ui_bridge)
        official_launcher = _OfficialSearchLauncher(query)
        official_launcher.attach(resolution_future)
        # The user-query scraper fan-out overlaps with both background title
        # resolution and, as soon as it resolves, the official-title search.
        user_results = search_queries.contextual_incremental_search(
            query,
            reference_title=query,
            on_partial_results=partial_chooser.on_partial_results,
            cancel_event=partial_chooser.cancel_event,
        )
        remember_attempt(query, user_results)
        if partial_chooser.selection is not None:
            official_launcher.close()
            selection = partial_chooser.selection
            if selection.was_cancelled:
                return None, None, None
            if selection.found:
                selected_anime = selection.selected_anime
                source = selection.source
                selected_search_results = selection.search_results
                if selection.search_query_used:
                    search_query_used = selection.search_query_used
        else:
            resolution = _await_title_resolution(resolution_future, resolution_started_at)
            if resolution is None:
                official_launcher.close()
            if resolution:
                fallback_resolution = resolution
                official_title = _distinct_official_title(resolution, query)
                if official_title:
                    logger.info(f"💡 Nome oficial/romaji encontrado: {official_title}")
                    official_future = official_launcher.start_for_resolution(resolution)
                    if official_future is None and official_launcher.submit_error is not None:
                        raise official_launcher.submit_error
                    if official_future is not None:
                        try:
                            official_results = official_future.result()
                        except BaseException:
                            cancel_shared_futures(DUAL_POOL, (official_future,))
                            raise
                        remember_attempt(official_title, official_results)
                        dual_results = DualSearchResults(
                            user_query=query,
                            user_results=user_results,
                            official_query=official_title,
                            official_results=official_results,
                        )
                        selection = search_incremental._select_from_dual_search_results(
                            dual_results
                        )
                        if selection.was_cancelled:
                            return None, None, None
                        if selection.found:
                            selected_anime = selection.selected_anime
                            source = selection.source
                            selected_search_results = selection.search_results
                            if selection.search_query_used:
                                search_query_used = selection.search_query_used

            if not selected_anime:
                search_result = search_incremental._select_from_manual_search_results(
                    user_results, query, args
                )
                if search_result.was_cancelled:
                    return None, None, None
                if search_result.found:
                    selected_anime = search_result.selected_anime
                    source = search_result.source
                    selected_search_results = search_result.search_results
                    if search_result.search_query_used:
                        search_query_used = search_result.search_query_used

    if not selected_anime:
        search_candidates = search_queries._build_search_query_candidates(
            query, fallback_resolution
        )

        for candidate_query in search_candidates:
            # Queries already searched in the dual search or main loop still
            # get a cache check so a resolved-title cache hit is not lost, but
            # they must not fan out to scrapers again.
            already_attempted = _normalize_query_key(candidate_query) in attempted_queries
            if fallback_resolution and not already_attempted:
                logger.info(
                    f"🔎 Tentando novamente com título resolvido via {fallback_resolution.provider}: "
                    f"{candidate_query}"
                )

            cache_results = search_queries._try_cache_hit(
                candidate_query, include_search_results=True
            )
            if cache_results:
                selected_anime = candidate_query
                selected_search_results = cache_results
                break

            if already_attempted:
                continue

            query_key = remember_attempt(candidate_query)
            contextual_results = attempted_results.get(query_key)
            search_result = None
            if contextual_results is None:
                partial_chooser = PartialSearchChooser(query=candidate_query, ui=ui_bridge)
                contextual_results = search_queries.contextual_incremental_search(
                    candidate_query,
                    reference_title=fallback_resolution.resolved_title
                    if fallback_resolution
                    else candidate_query,
                    on_partial_results=partial_chooser.on_partial_results,
                    cancel_event=partial_chooser.cancel_event,
                )
                attempted_results[query_key] = contextual_results
                search_result = partial_chooser.selection
            if search_result is None:
                search_result = search_incremental._select_from_manual_search_results(
                    contextual_results,
                    candidate_query,
                    args,
                )
            if search_result.was_cancelled:
                return None, None, None

            if search_result.found:
                selected_anime = search_result.selected_anime
                source = search_result.source
                selected_search_results = search_result.search_results
                if search_result.search_query_used:
                    search_query_used = search_result.search_query_used
                break

    if not selected_anime:
        logger.error(
            "❌ Nenhum resultado encontrado nem pela busca direta nem pela resolução externa."
        )
        return None, None, None

    # At this point, selected_anime is set from either cache or scrapers
    fallback_queries = [query, search_query_used]
    if fallback_resolution:
        fallback_queries.append(fallback_resolution.resolved_title)

    # Selection from the dual/manual search already carries the invocation
    # snapshot. Only fall back to a fresh scraper search when that snapshot has
    # no sources for the chosen title.
    if selected_search_results is not None and not selected_search_results.get_sources_for_title(
        selected_anime
    ):
        selected_search_results = None

    if selected_search_results is None:
        selected_search_results = search_queries._find_anime_search_results(
            selected_anime, *fallback_queries
        )

    with ui_bridge.loading("Carregando episódios..."):
        if selected_search_results is None:
            logger.warning(
                "Não foi possível localizar fontes para '%s' após a seleção.",
                selected_anime,
            )
            rep.search_episodes(
                selected_anime,
                on_partial_results=episode_progress_callback,
            )
        else:
            rep.search_episodes(
                selected_anime,
                search_results=selected_search_results,
                on_partial_results=episode_progress_callback,
            )

    # Handle season selection
    requested_season = None
    if hasattr(args, "season") and args.season is not None:
        # User specified season via -S flag
        requested_season = args.season
        available_seasons = rep.get_available_seasons(selected_anime)
        if requested_season not in available_seasons:
            logger.error(
                f"❌ Estação {requested_season} não encontrada. "
                f"Estações disponíveis: {available_seasons}"
            )
            return None, None, None

        logger.info(f"🎬 Filtrando: Estação {requested_season}")
    else:
        # Show season menu if applicable
        available_seasons = rep.get_available_seasons(selected_anime)
        if len(available_seasons) > 1:
            # Multiple seasons: show menu
            season_options = []
            for season in available_seasons:
                try:
                    season_episodes = rep.get_episode_list(selected_anime, season=season)
                    ep_count = len(season_episodes)
                    season_options.append((season, f"🎬 Estação {season} ({ep_count} episódios)"))
                except Exception as exc:
                    logger.warning(
                        "Não foi possível contar episódios de '%s' na estação %s: %r",
                        selected_anime,
                        season,
                        exc,
                        exc_info=True,
                    )
                    season_options.append((season, f"🎬 Estação {season}"))

            season_options_display = [opt[1] for opt in season_options]
            selected_option = ui_bridge.menu_navigate(
                season_options_display, msg="Escolha a estação."
            )

            if selected_option is None:
                return None, None, None  # User cancelled

            # Extract season from selected option
            for season_num, display in season_options:
                if display == selected_option:
                    requested_season = season_num
                    break

    # Now get episodes filtered by season (if specified)
    episode_list = rep.get_episode_list(selected_anime, season=requested_season)

    # Handle -e flag: skip menu if episode number provided
    if hasattr(args, "episode") and args.episode is not None:
        total_episodes = len(episode_list)

        # Validate episode number is within bounds
        if args.episode < 1 or args.episode > total_episodes:
            logger.error(
                f"❌ Episódio {args.episode} não existe ou ainda não foi ao ar. "
                f"Episódios disponíveis: 1-{total_episodes}"
            )
            return None, None, None

        # Use episode directly (0-indexed for episode_idx)
        episode_idx = args.episode - 1
    else:
        # No -e flag: show menu for user to select
        episode_idx = ui_bridge.menu_navigate_episodes(episode_list)

        if episode_idx is None:
            return None, None, None  # User cancelled

    return selected_anime, episode_idx, source
