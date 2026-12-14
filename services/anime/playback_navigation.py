"""Episode navigation and ordered playback source construction."""

import json

import httpx
from services.repository import rep
from utils.logging import get_logger
from services.anime.playback_models import EpisodePlaybackResult, PlaybackContext

__all__ = [
    "build_episode_sources",
    "navigate_episodes",
]

logger = get_logger(__name__)


def navigate_episodes(
    ctx: PlaybackContext,
    action: str,
    target_idx: int | None = None,
) -> PlaybackContext:
    """Navigate to a different episode.

    This function creates a new PlaybackContext with updated episode_idx.
    The original context is never modified (immutability).

    Args:
        ctx: Current playback context
        action: Navigation action - "next", "previous", "replay", "choose"
        target_idx: Target episode index for "choose" action (0-indexed)

    Returns:
        New PlaybackContext with updated episode_idx
    """
    new_idx = ctx.episode_idx

    if action == "next":
        # Go to next episode if not at the end
        if ctx.episode_idx < ctx.num_episodes - 1:
            new_idx = ctx.episode_idx + 1
    elif action == "previous":
        # Go to previous episode if not at the beginning
        if ctx.episode_idx > 0:
            new_idx = ctx.episode_idx - 1
    elif action == "replay":
        # Keep same episode
        new_idx = ctx.episode_idx
    elif action == "choose":
        # Jump to specific episode
        if target_idx is not None:
            # Clamp to valid range
            if target_idx < 0:
                new_idx = 0
            elif target_idx >= ctx.num_episodes:
                new_idx = max(0, ctx.num_episodes - 1)
            else:
                new_idx = target_idx
    # For unknown actions, keep current episode

    # Return new context with updated episode_idx
    return PlaybackContext(
        anime_title=ctx.anime_title,
        episode_idx=new_idx,
        source=ctx.source,
        anilist_id=ctx.anilist_id,
        anilist_title=ctx.anilist_title,
        total_episodes_anilist=ctx.total_episodes_anilist,
        num_episodes=ctx.num_episodes,
        episode_list=ctx.episode_list,
    )


def build_episode_sources(
    anime_title: str,
    episode: int,
    url_result: "EpisodePlaybackResult",
    *,
    include_source_context: bool = False,
    defer_alternatives: bool = False,
) -> list[tuple[str, str, str | None]]:
    """Build ordered playback sources for an episode.

    Keeps any direct/fast-path URL as the first candidate, but still collects
    all remaining repository-backed sources so playback fallback can continue
    when the first source fails. With defer_alternatives, pass the result's
    resolve_candidate method to the player so page URLs are resolved on demand.
    """
    sources: list[tuple[str, str, str | None]] = []
    seen_sources: set[str] = set()

    if url_result.success and url_result.player_url:
        direct_source = url_result.source or "unknown"
        sources.append((url_result.player_url, direct_source, None))
        seen_sources.add(direct_source)
        logger.debug(
            "Using direct URL from get_episode_url_and_source: %s...", url_result.player_url[:80]
        )
    else:
        logger.debug(
            "get_episode_url_and_source failed (success=%s), using fallback", url_result.success
        )

    page_sources = rep.get_all_episode_sources(anime_title, episode)
    logger.debug("Found %d page sources", len(page_sources))

    if include_source_context:
        for index, (video_url, source_name, referrer) in enumerate(sources):
            if referrer is None:
                page_url = next(
                    (url for url, source in page_sources if source == source_name), None
                )
                if page_url:
                    sources[index] = (video_url, source_name, page_url)

    for page_url, source_name in page_sources:
        if source_name in seen_sources:
            logger.debug("Skipping duplicate source already queued: %s", source_name)
            continue

        if defer_alternatives:
            sources.append((page_url, source_name, page_url))
            seen_sources.add(source_name)
            continue

        logger.debug("Extracting video URL from %s page: %s...", source_name, page_url[:80])
        try:
            video_urls = rep.search_player_from_page(page_url, source_name)
            if video_urls:
                logger.debug(
                    "Got %d candidate URL(s) from %s (first: %s...)",
                    len(video_urls),
                    source_name,
                    video_urls[0][:80],
                )
                for video_url in video_urls:
                    sources.append((video_url, source_name, page_url))
                seen_sources.add(source_name)
            else:
                logger.debug("search_player_from_page returned no URLs for %s", source_name)
        except (httpx.TimeoutException, httpx.ConnectError, json.JSONDecodeError, ValueError) as e:
            logger.debug("Exception extracting from %s: %s", source_name, e)
            continue

    return [(url, source, referrer) for url, source, referrer in sources if url and source]
