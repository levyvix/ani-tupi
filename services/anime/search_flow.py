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

from models.anime import SearchResults
from services.core import ui_bridge
from services.repository import rep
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
    resolution = search_queries._resolve_search_query(query)
    if resolution:
        official_title = resolution.resolved_title.strip()
        if official_title and official_title.casefold() != query.strip().casefold():
            logger.info(f"💡 Nome oficial/romaji encontrado: {official_title}")

    selected_anime = None
    selected_search_results: SearchResults | None = None
    source = None
    search_query_used = query
    fallback_resolution = resolution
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

    if resolution:
        official_title = resolution.resolved_title.strip()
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

    for candidate_query in [] if selected_anime else [query]:
        # Cache-first: Check if query is in cache before searching scrapers
        cache_results = search_queries._try_cache_hit(candidate_query, include_search_results=True)
        if cache_results:
            selected_anime = candidate_query
            selected_search_results = cache_results
            break

        query_key = remember_attempt(candidate_query)
        contextual_results = attempted_results.get(query_key)
        search_result = None
        if contextual_results is None:
            partial_chooser = PartialSearchChooser(query=candidate_query, ui=ui_bridge)
            contextual_results = search_queries.contextual_incremental_search(
                candidate_query,
                reference_title=resolution.resolved_title if resolution else candidate_query,
                on_partial_results=partial_chooser.on_partial_results,
                cancel_event=partial_chooser.cancel_event,
            )
            attempted_results[query_key] = contextual_results
            search_result = partial_chooser.selection
        if search_result is None:
            search_result = search_incremental._select_from_manual_search_results(
                contextual_results, candidate_query, args
            )
        if search_result.was_cancelled:
            return None, None, None

        if search_result.found:
            selected_anime = search_result.selected_anime
            source = search_result.source
            selected_search_results = search_result.search_results
            break

    if not selected_anime:
        search_candidates = search_queries._build_search_query_candidates(
            query, fallback_resolution
        )

        # Skip every query already attempted in the dual search or main loop,
        # while still trying genuinely new fallback aliases.
        fallback_candidates = [
            candidate_query
            for candidate_query in search_candidates
            if _normalize_query_key(candidate_query) not in attempted_queries
        ]

        for candidate_query in fallback_candidates:
            if fallback_resolution:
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
