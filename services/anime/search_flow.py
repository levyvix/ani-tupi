# ruff: noqa: F401  # compatibility patch points retained for extracted collaborators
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

import functools

from models.config import settings
from services.anime.search_state import IncrementalSearchState, SearchResultSet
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
from services.anime.search_ranking import (
    best_similarity_score_for_reference,
    filter_anime_results,
    rank_anime_results_by_reference,
)
from models.anime import AnimeTitleResolution, SearchResults
from utils.title_normalization import normalize_anime_title
from services.core import ui_bridge
from services.repository import rep
from services.repository.search_budget import budget_exhausted, within_search_budget
from utils.logging import get_logger

from services.anime import search_incremental, search_queries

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
_filter_anime_results = filter_anime_results
INCREMENTAL_SEARCH_MAX_RESULTS = search_incremental.INCREMENTAL_SEARCH_MAX_RESULTS

logger = get_logger(__name__)

_SUBMODULES = (search_incremental, search_queries)


def _sync_submodules() -> None:
    """Propagate legacy module-level patch points into extracted collaborators."""
    namespace = globals()
    for module in _SUBMODULES:
        for name in tuple(module.__dict__):
            if not name.startswith("__") and name in namespace:
                setattr(module, name, namespace[name])


def _wrap(implementation):
    @functools.wraps(implementation)
    def wrapper(*args, **kwargs):
        _sync_submodules()
        return implementation(*args, **kwargs)

    return wrapper


_get_ranked_titles_with_sources = _wrap(search_incremental._get_ranked_titles_with_sources)
_perform_scraper_search = _wrap(search_incremental._perform_scraper_search)
_select_from_manual_search_results = _wrap(search_incremental._select_from_manual_search_results)
_select_from_dual_search_results = _wrap(search_incremental._select_from_dual_search_results)
_debug_incremental_search = _wrap(search_incremental._debug_incremental_search)
_count_sources = _wrap(search_incremental._count_sources)
_init_language_tracking = _wrap(search_incremental._init_language_tracking)
incremental_search_anime = _wrap(search_incremental.incremental_search_anime)

contextual_incremental_search = _wrap(search_queries.contextual_incremental_search)
_parallel_contextual_search_worker = _wrap(search_queries._parallel_contextual_search_worker)
_search_results_from_serialized = _wrap(search_queries._search_results_from_serialized)
_find_anime_search_results = _wrap(search_queries._find_anime_search_results)
_ensure_anime_sources_in_repo = _wrap(search_queries._ensure_anime_sources_in_repo)
run_dual_contextual_search = _wrap(search_queries.run_dual_contextual_search)
_resolve_search_query = _wrap(search_queries._resolve_search_query)
_build_search_query_candidates = _wrap(search_queries._build_search_query_candidates)
_try_cache_hit = _wrap(search_queries._try_cache_hit)


def search_anime_flow(args):
    """Flow for searching and selecting an anime with progressive search support.

    Supports decreasing word count if user wants to see more results.
    Example: "Spy Family Season 2" (4 words) → Try 4 → 3 → 2 words progressively.

    Resolution-first: resolves the canonical title before cache and scraper search.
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

    source = None
    resolution = _resolve_search_query(query)
    if resolution:
        official_title = resolution.resolved_title.strip()
        if official_title and official_title.casefold() != query.strip().casefold():
            logger.info(f"💡 Nome oficial/romaji encontrado: {official_title}")

    selected_anime = None
    selected_search_results: SearchResults | None = None
    source = None
    search_query_used = query
    fallback_resolution = resolution

    if resolution:
        official_title = resolution.resolved_title.strip()
        dual_results = run_dual_contextual_search(query, official_title)
        selection = _select_from_dual_search_results(dual_results)
        if selection.was_cancelled:
            return None, None, None
        if selection.found:
            selected_anime = selection.selected_anime
            source = selection.source
            selected_search_results = selection.search_results
            if selection.search_query_used:
                search_query_used = selection.search_query_used

    for candidate_query in [] if selected_anime else [query]:
        # Cache-first: Check if query is in cache before searching scrapers
        cache_results = _try_cache_hit(candidate_query, include_search_results=True)
        if cache_results:
            selected_anime = candidate_query
            selected_search_results = cache_results
            break

        search_result = _select_from_manual_search_results(
            contextual_incremental_search(
                candidate_query,
                reference_title=resolution.resolved_title if resolution else candidate_query,
            ),
            candidate_query,
            args,
        )
        if search_result.was_cancelled:
            return None, None, None

        if search_result.found:
            selected_anime = search_result.selected_anime
            source = search_result.source
            selected_search_results = search_result.search_results
            break

    if not selected_anime:
        search_candidates = _build_search_query_candidates(query, fallback_resolution)

        # Skip only the original query because it was already tried above.
        fallback_candidates = [
            candidate_query
            for candidate_query in search_candidates
            if candidate_query.strip().casefold() != query.strip().casefold()
        ]

        for candidate_query in fallback_candidates:
            if fallback_resolution:
                logger.info(
                    f"🔎 Tentando novamente com título resolvido via {fallback_resolution.provider}: "
                    f"{candidate_query}"
                )

            cache_results = _try_cache_hit(candidate_query, include_search_results=True)
            if cache_results:
                selected_anime = candidate_query
                selected_search_results = cache_results
                break

            contextual_results = contextual_incremental_search(
                candidate_query,
                reference_title=fallback_resolution.resolved_title
                if fallback_resolution
                else candidate_query,
            )
            search_result = _select_from_manual_search_results(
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

    if selected_search_results is None:
        selected_search_results = _find_anime_search_results(selected_anime, *fallback_queries)

    with ui_bridge.loading("Carregando episódios..."):
        if selected_search_results is None:
            logger.warning(
                "Não foi possível localizar fontes para '%s' após a seleção.",
                selected_anime,
            )
            rep.search_episodes(selected_anime)
        else:
            rep.search_episodes(selected_anime, search_results=selected_search_results)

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
                except Exception:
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
