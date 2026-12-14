# ruff: noqa: F401  # compatibility patch points retained for extracted collaborators
"""AniList integration flows for anime playback.

Handles AniList-specific anime flows including search, selection, progress tracking,
sequel detection, and synchronization with AniList API.
"""

import functools

from collections.abc import Callable
from typing import Any

from models.config import settings
from services.anilist.client import anilist_client
from services.repository import rep
from services.repository.search_budget import budget_exhausted, within_search_budget
from services.core import ui_bridge
from services.anilist.anilist_service import get_anilist_metadata, get_scraper_cache
from services.core.startup import ensure_anime_sources
from services.core.history_service import mark_episode_watched, save_history
from utils.video_player import VideoPlayer
from services.anime.source_management import switch_anime_source
from utils.logging import get_logger
from services.anime.anime_persistence import (
    load_anilist_mapping,
    load_language_preference,
    save_language_preference,
)
from services.anime.search_service import incremental_search_anime
from services.anime.search_service import rank_anime_results_by_reference
from utils.title_normalization import normalize_title_for_dedup
from services.anime.playback_service import play_episode_with_fallback, probe_url_playable
from services.anime.local_anime_service import LocalAnimeService
from services.anime.download_catalog import record_confirmed_remote_playback
from services.anime.airing_sources import AiringSourceStore
from services.anime.source_contexts import source_names_for
from services.anime.episode_service import registry as awaiting_registry
from models.download import AiringSourceBinding
from utils.video_player import _format_episode_progress

# Import extracted functions
from services.anime.episode_service import resolve_start_episode_idx, SWITCH_SOURCE
from services.anime.episode_service import load_episode_list, read_local_progress
from services.anime.anime_persistence import persist_anime_choice
from services.anilist.anilist_service import sync_anilist_progress
from services.anilist.anilist_service import offer_sequel_and_continue

from services.anime import anilist_playback_flow, anilist_selection, anilist_watch_actions

__all__ = [
    "anilist_anime_flow",
    "build_anilist_post_playback_options",
    "load_episodes_from_cache_or_search",
    "resolve_preferred_title",
    "select_anime_from_results",
]

logger = get_logger(__name__)

_SUBMODULES = (
    anilist_selection,
    anilist_watch_actions,
    anilist_playback_flow,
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


build_anilist_post_playback_options = _wrap(anilist_selection.build_anilist_post_playback_options)
resolve_preferred_title = _wrap(anilist_selection.resolve_preferred_title)
load_episodes_from_cache_or_search = _wrap(anilist_selection.load_episodes_from_cache_or_search)
select_anime_from_results = _wrap(anilist_selection.select_anime_from_results)
_get_anilist_titles = _wrap(anilist_selection._get_anilist_titles)
_prompt_saved_title_choice = _wrap(anilist_selection._prompt_saved_title_choice)
_search_and_select_anime = _wrap(anilist_selection._search_and_select_anime)
_current_used_query = _wrap(anilist_selection._current_used_query)

_confirm_watch_or_download = _wrap(anilist_watch_actions._confirm_watch_or_download)
_download_episodes = _wrap(anilist_watch_actions._download_episodes)
_available_episode_count = _wrap(anilist_watch_actions._available_episode_count)
_maybe_offer_sequel_on_finish = _wrap(anilist_watch_actions._maybe_offer_sequel_on_finish)
_source_context_for_playback = _wrap(anilist_watch_actions._source_context_for_playback)
_record_playback_source = _wrap(anilist_watch_actions._record_playback_source)
_delete_local_episode_after_watch = _wrap(anilist_watch_actions._delete_local_episode_after_watch)

anilist_anime_flow = _wrap(anilist_playback_flow.anilist_anime_flow)
_run_playback_loop = _wrap(anilist_playback_flow._run_playback_loop)
