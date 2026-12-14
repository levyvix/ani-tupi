"""Manga source selection wrappers wired to preferences and UI services."""

from services.anilist.client import anilist_client
from services.core import ui_bridge
from services.manga.manga_preferences import manga_source_preferences
from services.manga.manga_source_selection import (
    get_anilist_progress as _get_anilist_progress_impl,
    load_chapters_with_fallback as _load_chapters_with_fallback_impl,
    research_manga_in_new_source as _research_manga_in_new_source_impl,
    resume_from_other_source as _resume_from_other_source_impl,
    select_source as _select_source_impl,
    sources_suffix as _sources_suffix_impl,
)
from services.manga.reading_logic import match_anilist_progress
from utils.logging import get_logger

__all__ = [
    "get_anilist_progress",
    "load_chapters_with_fallback",
    "research_manga_in_new_source",
    "resume_from_other_source",
    "select_source",
    "sources_suffix",
]

logger = get_logger(__name__)


def research_manga_in_new_source(
    service, selected_manga, new_source: str, progress=ui_bridge.loading
):
    return _research_manga_in_new_source_impl(
        service, selected_manga, new_source, progress=progress, log=logger
    )


def resume_from_other_source(
    service, selected_manga, chapter_num: int, current_source: str, progress=ui_bridge.loading
):
    return _resume_from_other_source_impl(
        service, selected_manga, chapter_num, current_source, progress=progress, log=logger
    )


def _sources_suffix(sources) -> str:
    return _sources_suffix_impl(sources)


def _select_source(service, selected_manga, current_source: str, menu, progress):
    return _select_source_impl(
        service,
        selected_manga,
        current_source,
        menu,
        progress,
        preferences=manga_source_preferences,
        research_source=research_manga_in_new_source,
        ui=ui_bridge,
        log=logger,
    )


def _get_anilist_progress(selected_manga) -> int | None:
    return _get_anilist_progress_impl(
        selected_manga, client=anilist_client, match_progress=match_anilist_progress, log=logger
    )


def _load_chapters_with_fallback(
    service, selected_manga, selected_source, allow_source_change, progress
):
    return _load_chapters_with_fallback_impl(
        service,
        selected_manga,
        selected_source,
        allow_source_change,
        progress,
        preferences=manga_source_preferences,
        ui=ui_bridge,
        log=logger,
    )


sources_suffix = _sources_suffix
select_source = _select_source
get_anilist_progress = _get_anilist_progress
load_chapters_with_fallback = _load_chapters_with_fallback
