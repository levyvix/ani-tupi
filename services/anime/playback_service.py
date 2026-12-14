"""Playback service - extraction, source fallback and the full playback flow.

This service coordinates:
- Extracting video URLs from the registered scrapers (``PlaybackCoordinator``)
- Falling back to the next source when MPV fails to play an episode
- Preparing playback context from search or history
- Getting episode URLs
- Syncing progress to AniList
- Episode navigation

All results are returned as immutable dataclasses.
All errors are handled gracefully - functions never raise exceptions.

Seções:
- Coordenação de extração
- Fallback de fonte
- Fluxo de reprodução
"""

import functools
import json

import httpx  # noqa: F401  # compatibility patch point

from models.config import settings  # noqa: F401  # compatibility patch point
from models.models import Status  # noqa: F401  # compatibility patch point
from services.anilist.anilist_service import discover_anilist_info
from services.anilist.client import anilist_client  # noqa: F401  # compatibility patch point
from services.core.history_service import load_history
from services.repository import rep
from services.repository.source_priority import order_sources, record_playback  # noqa: F401
from services.anime.local_anime_service import LocalAnimeService
from utils.logging import get_logger
from utils.video_player import VideoPlayer, VideoPlaybackResult  # noqa: F401

from services.anime import (
    playback_coordinator,
    playback_fallback,
    playback_models,
    playback_navigation,
    playback_sync,
)
from services.anime.playback_coordinator import PlaybackCoordinator, safe_plugin_call
from services.anime.playback_fallback import (
    MPV_USER_ABORT_CODE,
    PlaybackFallbackResult,
)
from services.anime.playback_models import EpisodePlaybackResult, PlaybackContext

__all__ = [
    # Coordenação de extração
    "PlaybackCoordinator",
    "safe_plugin_call",
    # Fallback de fonte
    "MPV_USER_ABORT_CODE",
    "PlaybackFallbackResult",
    "play_episode_with_fallback",
    "probe_url_playable",
    # Fluxo de reprodução
    "PlaybackContext",
    "EpisodePlaybackResult",
    "build_episode_sources",
    "get_episode_url_and_source",
    "get_episode_player_candidates",
    "navigate_episodes",
    "prepare_playback_from_history",
    "prepare_playback_from_search",
    "sync_progress_to_anilist",
]

logger = get_logger(__name__)

_SUBMODULES = (
    playback_coordinator,
    playback_fallback,
    playback_models,
    playback_navigation,
    playback_sync,
)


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


play_episode_with_fallback = _wrap(playback_fallback.play_episode_with_fallback)
_normalize_candidate_urls = playback_fallback.normalize_candidate_urls
_MISSING_STATUSES = playback_fallback._MISSING_STATUSES
probe_url_playable = _wrap(playback_fallback.probe_url_playable)
navigate_episodes = _wrap(playback_navigation.navigate_episodes)
build_episode_sources = _wrap(playback_navigation.build_episode_sources)
sync_progress_to_anilist = _wrap(playback_sync.sync_progress_to_anilist)
_validate_anilist_id = _wrap(playback_sync.validate_anilist_id)


# =============================================================================
# Playback Preparation Functions
# =============================================================================


def prepare_playback_from_search(
    selected_anime: str,
    episode_idx: int,
    source: str | None,
) -> PlaybackContext | None:
    """Prepare playback context after anime search.

    This function:
    1. Discovers AniList information for the anime
    2. Gets episode list from repository
    3. Builds immutable PlaybackContext

    All errors are handled gracefully - the function never raises exceptions.

    Args:
        selected_anime: The anime title selected from search results
        episode_idx: The episode index to start from (0-indexed)
        source: The scraper source name

    Returns:
        PlaybackContext with all fields populated, or None on critical failure
    """
    # Try to discover AniList info
    anilist_id: int | None = None
    anilist_title: str | None = None
    total_episodes_anilist: int | None = None
    try:
        anilist_result = discover_anilist_info(selected_anime)
        if anilist_result.found:
            anilist_id = anilist_result.anilist_id
            anilist_title = anilist_result.anilist_title
            total_episodes_anilist = anilist_result.total_episodes
    except (httpx.TimeoutException, httpx.ConnectError, json.JSONDecodeError, ValueError) as e:
        logger.warning("Failed to discover AniList info for '%s': %s", selected_anime, e)
        # Continue without AniList info

    # Get episode list from repository
    episode_list_raw = rep.get_episode_list(selected_anime)
    episode_list = tuple(episode_list_raw) if episode_list_raw else ()
    num_episodes = len(episode_list)

    return PlaybackContext(
        anime_title=selected_anime,
        episode_idx=episode_idx,
        source=source,
        anilist_id=anilist_id,
        anilist_title=anilist_title,
        total_episodes_anilist=total_episodes_anilist,
        num_episodes=num_episodes,
        episode_list=episode_list,
    )


def prepare_playback_from_history() -> PlaybackContext | None:
    """Prepare playback context from continue watching history.

    This function:
    1. Loads history using history_service
    2. Discovers/enriches AniList information
    3. Gets episode list from repository
    4. Builds immutable PlaybackContext

    All errors are handled gracefully.

    Returns:
        PlaybackContext with all fields populated, or None if history load fails
    """
    # Load history
    history_result = load_history()
    if history_result is None:
        return None

    anime_title, episode_idx, anilist_id_from_history, anilist_title_from_history = history_result

    # Try to discover/enrich AniList info
    anilist_id: int | None = anilist_id_from_history
    anilist_title: str | None = anilist_title_from_history
    total_episodes_anilist: int | None = None
    try:
        anilist_result = discover_anilist_info(anime_title)
        if anilist_result.found:
            anilist_id = anilist_result.anilist_id
            anilist_title = anilist_result.anilist_title
            total_episodes_anilist = anilist_result.total_episodes
    except (httpx.TimeoutException, httpx.ConnectError, json.JSONDecodeError, ValueError) as e:
        logger.warning("Failed to discover AniList info for '%s': %s", anime_title, e)
        # Continue with info from history

    # Get episode list from repository
    episode_list_raw = rep.get_episode_list(anime_title)
    episode_list = tuple(episode_list_raw) if episode_list_raw else ()
    num_episodes = len(episode_list)

    return PlaybackContext(
        anime_title=anime_title,
        episode_idx=episode_idx,
        source=None,  # Source not stored in history
        anilist_id=anilist_id,
        anilist_title=anilist_title,
        total_episodes_anilist=total_episodes_anilist,
        num_episodes=num_episodes,
        episode_list=episode_list,
    )


# =============================================================================
# Episode URL Retrieval
# =============================================================================


def get_episode_url_and_source(
    anime_title: str,
    episode: int,
    current_player_url: str | None = None,
    *,
    anilist_id: int | None = None,
    season: int | None = 1,
    variant: str | None = None,
    use_local: bool = True,
) -> EpisodePlaybackResult:
    """Get video URL for an episode.

    This function:
    1. If current_player_url is provided, tries to derive the episode URL via
       pattern substitution (fast HEAD request) before falling back to scraping
    2. Checks if this is an awaiting episode with direct URL from homepage search
    3. Uses repository to search for video URL (regular path)
    4. Handles errors gracefully
    5. Returns immutable result

    Args:
        anime_title: The anime title
        episode: The episode number (1-indexed)
        current_player_url: Currently playing URL; used to attempt URL pattern
            derivation before scraping (optional)

    Returns:
        EpisodePlaybackResult with video URL or error message
    """
    try:
        # Local identity lookup is deliberately before URL derivation, cache,
        # HEAD probes, or any scraper call.  A title-only lookup remains
        # available for the existing local-library flow.
        if use_local:
            local_service = LocalAnimeService()
            local_episode = local_service.find_episode(
                anilist_id,
                episode,
                season=season if anilist_id is not None else None,
                variant=variant,
                anime_title=anime_title,
            )
            if local_episode is not None:
                local_path = local_service.path_for_record(local_episode)
                return EpisodePlaybackResult(
                    player_url=f"file://{local_path.resolve()}",
                    source="local",
                    success=True,
                    error_message=None,
                    is_local=True,
                    file_path=local_path,
                )

        # A stale video URL must never be the reason a missing local file is
        # treated as available.  Clear only the relevant video cache keys;
        # normal online source fallback remains unchanged below.
        if anilist_id is not None:
            try:
                from utils.cache import clear_cache_by_prefix

                clear_cache_by_prefix(f"video:{anilist_id}:ep:{episode}")
                clear_cache_by_prefix(f"video:{anime_title}:ep:{episode}")
            except Exception:
                logger.debug("Could not invalidate stale video URL cache", exc_info=True)

        # Fast path: try URL pattern derivation when we have an existing player URL
        if current_player_url:
            try:
                from services.anime.episode_service import (
                    derive_episode_url,
                    detect_episode_pattern,
                    validate_episode_url,
                )

                if detect_episode_pattern(current_player_url):
                    logger.info(
                        f"[URL-PATTERN] Tentando derivar ep {episode} de: {current_player_url[:80]}"
                    )
                    derived_url = derive_episode_url(current_player_url, episode)
                    if derived_url and validate_episode_url(derived_url):
                        logger.debug(
                            "Episode URL pattern hit for %s ep %d: %s",
                            anime_title,
                            episode,
                            derived_url,
                        )
                        return EpisodePlaybackResult(
                            player_url=derived_url,
                            source="pattern",
                            success=True,
                            error_message=None,
                        )
                    else:
                        logger.debug(
                            "Episode URL pattern miss for %s ep %d, falling back to scraping",
                            anime_title,
                            episode,
                        )
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                json.JSONDecodeError,
                ValueError,
            ) as e:
                logger.debug("Episode URL pattern error for %s ep %d: %s", anime_title, episode, e)

        # Check if this is an awaiting episode with a direct URL from homepage search
        from services.anime.episode_service import registry as awaiting_registry

        episode_url = awaiting_registry.get(anime_title, episode)
        if episode_url:
            # Extract player URL from the AnimesDigital episode page via the
            # repository (no direct plugin import).
            try:
                candidates = rep.search_player_from_page(episode_url, "animesdigital")
                if candidates:
                    return EpisodePlaybackResult(
                        player_url=candidates[0],
                        source="animesdigital",
                        success=True,
                        error_message=None,
                    )
                # If we couldn't extract player from the direct URL, fall back to regular search
                logger.debug(
                    f"Could not extract player from direct AnimesDigital URL for {anime_title} ep {episode}, trying regular search"
                )
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                json.JSONDecodeError,
                ValueError,
            ) as e:
                logger.debug(f"Error extracting player from AnimesDigital awaiting episode: {e}")
                # Fall back to regular search

        # Regular path: Get episode URL and source info
        episode_info = rep.get_episode_url_and_source(anime_title, episode)
        source = episode_info[1] if episode_info else None

        # Search for video player URL
        player_url = rep.search_player(anime_title, episode)

        if player_url:
            return EpisodePlaybackResult(
                player_url=player_url,
                source=source,
                success=True,
                error_message=None,
            )
        else:
            return EpisodePlaybackResult(
                player_url=None,
                source=source,
                success=False,
                error_message="Nenhuma fonte conseguiu extrair o video.",
            )
    except (httpx.TimeoutException, httpx.ConnectError, json.JSONDecodeError, ValueError) as e:
        logger.error("Failed to get episode URL for '%s' ep %d: %s", anime_title, episode, e)
        return EpisodePlaybackResult(
            player_url=None,
            source=None,
            success=False,
            error_message=f"Erro ao buscar video: {str(e)}",
        )


def get_episode_player_candidates(anime_title: str, episode: int) -> list[tuple[str, str]]:
    """Return playable URL candidates for an episode across available sources.

    Used when a download fails after exhausting retries on one URL. It never
    reads the video URL cache, because a cached dead URL would otherwise mask
    the remaining sources.
    """
    candidates: list[tuple[str, str]] = []
    seen: set[str] = set()

    try:
        page_sources = rep.get_all_episode_sources(anime_title, episode)
    except Exception as exc:
        logger.debug("Could not list sources for %s ep %s: %s", anime_title, episode, exc)
        return candidates

    for page_url, source in page_sources:
        try:
            player_urls = rep.search_player_from_page(page_url, source)
        except Exception as exc:
            logger.debug(
                "Could not extract player candidates from %s for %s ep %s: %s",
                source,
                anime_title,
                episode,
                exc,
            )
            continue

        for player_url in player_urls or ():
            if player_url and player_url not in seen:
                seen.add(player_url)
                candidates.append((player_url, source))

    return candidates
