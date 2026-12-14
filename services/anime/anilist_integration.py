"""AniList integration flows for anime playback.

Handles AniList-specific anime flows including search, selection, progress tracking,
sequel detection, and synchronization with AniList API.
"""

from services.anilist.anilist_service import offer_sequel_and_continue
from services.anime.anilist_playback_flow import anilist_anime_flow
from services.anime.anilist_selection import (
    build_anilist_post_playback_options,
    load_episodes_from_cache_or_search,
    resolve_preferred_title,
    select_anime_from_results,
)

__all__ = [
    "anilist_anime_flow",
    "build_anilist_post_playback_options",
    "load_episodes_from_cache_or_search",
    "offer_sequel_and_continue",
    "resolve_preferred_title",
    "select_anime_from_results",
]
