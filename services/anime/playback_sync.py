"""AniList progress synchronization for watched episodes."""

import json

import httpx
from models.models import Status
from services.anilist.client import anilist_client
from utils.logging import get_logger

__all__ = [
    "sync_progress_to_anilist",
    "validate_anilist_id",
]

logger = get_logger(__name__)


def validate_anilist_id(
    anilist_id: int,
    episode: int,
    anime_title: str | None = None,
) -> bool:
    """Validate AniList ID by checking anime exists.

    Args:
        anilist_id: The AniList media ID to validate
        episode: The episode number being synced
        anime_title: Original anime title (for cache cleanup if invalid)

    Returns:
        True if anime exists and is valid, False otherwise
    """
    try:
        anime_info = anilist_client.get_anime_by_id(anilist_id)
        if not anime_info:
            logger.warning(
                "AniList ID %d not found. Anime may not exist or ID is incorrect.",
                anilist_id,
            )
            # Clear the invalid cached mapping if provided
            if anime_title:
                from services.anilist.anilist_service import clear_discovery_cache

                try:
                    clear_discovery_cache(anime_title)
                    logger.info(
                        "Cleared invalid cache mapping for '%s' (was ID %d)",
                        anime_title,
                        anilist_id,
                    )
                except (OSError, IOError, ValueError) as exc:
                    logger.debug("Failed to clear discovery cache for '%s': %s", anime_title, exc)
            return False

        # Check if episode number is reasonable
        if anime_info.episodes and episode > anime_info.episodes:
            logger.warning(
                "Episode %d exceeds total episodes (%d) for anime_id=%d (%s). "
                "AniList ID may be incorrect.",
                episode,
                anime_info.episodes,
                anilist_id,
                anime_info.title.romaji,
            )
            return False

        return True
    except (httpx.TimeoutException, httpx.ConnectError, json.JSONDecodeError, ValueError) as e:
        logger.error("Failed to validate anime_id=%d: %s", anilist_id, e)
        return False


def sync_progress_to_anilist(
    anilist_id: int | None,
    episode: int,
    num_episodes: int | None,
    anime_title: str | None = None,
    total_episodes: int | None = None,
    *,
    only_advance: bool = False,
) -> bool:
    """Sync episode progress to AniList.

    This function:
    1. Checks if AniList is authenticated and has valid ID
    2. Validates the AniList ID exists and episode number is valid
    3. Adds anime to list if not present
    4. Promotes status if needed (PLANNING -> CURRENT)
    5. Updates episode progress
    6. Marks as COMPLETED only when AniList's total episode count is known

    All errors are handled gracefully - function never raises exceptions.

    Args:
        anilist_id: The AniList media ID (None = no sync)
        episode: The episode number watched (1-indexed)
        num_episodes: Total number of episodes available from the scraper
        anime_title: Original anime title (for cache cleanup if ID is invalid)
        total_episodes: Total number of episodes known by AniList, when available
        only_advance: Ignore queued progress already reached on AniList.

    Returns:
        True if sync was successful, False otherwise
    """
    # Check if we have an AniList ID
    if anilist_id is None:
        logger.debug("No AniList ID provided, skipping sync")
        return False

    # Check if client is authenticated
    if not anilist_client.is_authenticated():
        logger.debug("AniList not authenticated, skipping sync")
        return False

    try:
        # Validate anilist_id is positive
        if not isinstance(anilist_id, int) or anilist_id <= 0:
            logger.error(
                "Invalid AniList ID: %r (must be positive integer)",
                anilist_id,
            )
            return False

        # Validate AniList ID exists and episode is valid
        if not validate_anilist_id(anilist_id, episode, anime_title):
            logger.warning(
                "AniList ID validation failed for anime_id=%d ep=%d. "
                "Skipping sync - check that ID is correct.",
                anilist_id,
                episode,
            )
            return False

        logger.debug(
            "Syncing to AniList: anime_id=%d, episode=%d/%s",
            anilist_id,
            episode,
            num_episodes,
        )

        # Check if anime is in any list
        if not anilist_client.is_in_any_list(anilist_id):
            logger.info("Adding anime %d to AniList CURRENT list", anilist_id)
            anilist_client.add_to_list(anilist_id, Status.CURRENT.value)
        else:
            # Check current status and promote if needed
            entry = anilist_client.get_media_list_entry(anilist_id)
            if only_advance:
                if entry is None or entry.progress is None:
                    return False
                if entry.progress >= episode:
                    return True
            if entry:
                if entry.status == "PLANNING":
                    logger.info("Promoting anime %d from PLANNING to CURRENT", anilist_id)
                    anilist_client.add_to_list(anilist_id, Status.CURRENT.value)

        # Update progress
        success = anilist_client.update_progress(anilist_id, episode)
        if not success:
            logger.warning(
                "Failed to update progress for anime_id=%d ep=%d. "
                "Check logs above for specific error.",
                anilist_id,
                episode,
            )
            return False

        from services.anime.airing_episodes_service import AiringEpisodesService

        AiringEpisodesService().invalidate_watching_cache()

        # Fetch entry once for log and completion check
        entry = anilist_client.get_media_list_entry(anilist_id)
        if entry and entry.status == "COMPLETED":
            logger.info(f"Anime anime_id={anilist_id} is already COMPLETED on AniList")
            logger.info(f"✅ Anime já está marcado como COMPLETO no AniList (ID: {anilist_id})")
        else:
            logger.info(
                f"✅ Successfully synced anime_id={anilist_id} progress to episode {episode}"
            )
            logger.info(f"✅ Progresso sincronizado com AniList (ID: {anilist_id})")

        # Check if last episode - mark as completed
        if total_episodes is not None and total_episodes > 0 and episode >= total_episodes:
            if entry and entry.status == "CURRENT":
                logger.info("Marking anime %d as COMPLETED", anilist_id)
                logger.info("✅ Anime marcado como COMPLETO no AniList")
                anilist_client.change_status(anilist_id, Status.COMPLETED)

        return True

    except (httpx.TimeoutException, httpx.ConnectError, json.JSONDecodeError, ValueError) as e:
        logger.error("Failed to sync progress to AniList for anime %d: %s", anilist_id, e)
        return False
