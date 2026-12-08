"""Anime service exports, imported from their owning module on demand."""

from importlib import import_module
from typing import Any

__all__ = [
    "normalize_anime_title",
    "load_anilist_mapping",
    "save_anilist_mapping",
    "load_anilist_search_title",
    "get_next_episode_context",
    "offer_sequel_and_continue",
    "anilist_anime_flow",
    "switch_anime_source",
    "search_anime_flow",
    "AniListDiscoveryResult",
    "discover_anilist_info",
    "EpisodeProgressInfo",
    "ProgressContext",
    "get_episode_progress_info",
    "calculate_watch_context",
    "PlaybackContext",
    "EpisodePlaybackResult",
    "prepare_playback_from_search",
    "prepare_playback_from_history",
    "get_episode_url_and_source",
    "sync_progress_to_anilist",
    "navigate_episodes",
]

_EXPORTS = {
    "normalize_anime_title": ("utils.title_normalization", "normalize_anime_title"),
    "load_anilist_mapping": (".anime_persistence", "load_anilist_mapping"),
    "save_anilist_mapping": (".anime_persistence", "save_anilist_mapping"),
    "load_anilist_search_title": (".anime_persistence", "load_anilist_search_title"),
    "get_next_episode_context": (".episode_service", "get_next_episode_context"),
    "offer_sequel_and_continue": (".anilist_integration", "offer_sequel_and_continue"),
    "anilist_anime_flow": (".anilist_integration", "anilist_anime_flow"),
    "switch_anime_source": (".source_management", "switch_anime_source"),
    "search_anime_flow": (".search_service", "search_anime_flow"),
    "AniListDiscoveryResult": ("services.anilist.anilist_service", "AniListDiscoveryResult"),
    "discover_anilist_info": ("services.anilist.anilist_service", "discover_anilist_info"),
    "EpisodeProgressInfo": (".progress_service", "EpisodeProgressInfo"),
    "ProgressContext": (".progress_service", "ProgressContext"),
    "get_episode_progress_info": (".progress_service", "get_episode_progress_info"),
    "calculate_watch_context": (".progress_service", "calculate_watch_context"),
    "PlaybackContext": (".playback_service", "PlaybackContext"),
    "EpisodePlaybackResult": (".playback_service", "EpisodePlaybackResult"),
    "prepare_playback_from_search": (".playback_service", "prepare_playback_from_search"),
    "prepare_playback_from_history": (".playback_service", "prepare_playback_from_history"),
    "get_episode_url_and_source": (".playback_service", "get_episode_url_and_source"),
    "sync_progress_to_anilist": (".playback_service", "sync_progress_to_anilist"),
    "navigate_episodes": (".playback_service", "navigate_episodes"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name, __name__), attribute_name)
    globals()[name] = value
    return value
