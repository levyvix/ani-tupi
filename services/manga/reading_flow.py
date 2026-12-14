# ruff: noqa: F401  # compatibility patch points retained for extracted collaborators
"""Manga reading service - flow logic, preferences, source choice and orchestration.

Holds the pure logic that decides *what* to read (resume point, chapter
sorting/lookup, per-source URLs), the persisted user preferences, the
source-switching helpers, and the interactive orchestration that wires them
together. UI callables (``menu``, ``progress``, ``prompt``, ``show_*``) are
injected, defaulting to lazy ``ui_bridge`` proxies.

Seções:
- Lógica de leitura
- Preferências persistidas
- Seleção de fonte
- Orquestração da leitura
"""

import functools

from models.config import get_data_path
from models.models import Status
from services.manga.reading_logic import (
    MANGA_URL_TEMPLATES,
    ResumePoint,
    build_manga_url,
    chapter_number_value,
    compute_resume_point,
    find_chapter_by_number,
    find_next_chapter_index,
    match_anilist_progress,
    promote_resume_chapter,
    sort_chapters_ascending,
)
from services.manga.manga_preferences import (
    MangaSelectionPreferences as _MangaSelectionPreferences,
    MangaSourcePreferences as _MangaSourcePreferences,
    manga_selection_preferences,
    manga_source_preferences,
)
from services.anilist.client import anilist_client
from services.core import ui_bridge
from services.manga.download_service import (
    download_chapters_batch,
    download_images,
    prompt_download_range,
    resolve_parallelism,
    split_new_and_downloaded,
)
from services.manga.manga_service import (
    DownloadedChaptersTracker,
    MangaDexError,
    MangaHistory,
    MangaNotFoundError,
    UnifiedMangaService,
)
from utils.logging import get_logger
from utils.manga_reader import is_zathura_running, open_pdf_reader
from utils.pdf_converter import create_pdf_from_images

from services.manga import (
    manga_chapter_flow,
    manga_reading_orchestration,
    manga_source_flow,
)

__all__ = [
    # Lógica de leitura
    "MANGA_URL_TEMPLATES",
    "ResumePoint",
    "build_manga_url",
    "chapter_number_value",
    "compute_resume_point",
    "find_chapter_by_number",
    "find_next_chapter_index",
    "match_anilist_progress",
    "promote_resume_chapter",
    "sort_chapters_ascending",
    # Preferências persistidas
    "MangaSelectionPreferences",
    "MangaSourcePreferences",
    "manga_selection_preferences",
    "manga_source_preferences",
    # Seleção de fonte
    "research_manga_in_new_source",
    "resume_from_other_source",
    # Orquestração da leitura
    "continue_manga_flow",
    "handle_download_for_later",
    "start_manga_search",
]

_MANGA_URL_TEMPLATES = MANGA_URL_TEMPLATES


logger = get_logger(__name__)


class MangaSelectionPreferences(_MangaSelectionPreferences):
    """Compatibility wrapper that preserves the legacy data-path patch point."""

    def __init__(self) -> None:
        super().__init__(data_path_getter=get_data_path)


class MangaSourcePreferences(_MangaSourcePreferences):
    """Compatibility wrapper that preserves the legacy data-path patch point."""

    def __init__(self) -> None:
        super().__init__(data_path_getter=get_data_path)


_SUBMODULES = (
    manga_source_flow,
    manga_chapter_flow,
    manga_reading_orchestration,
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


research_manga_in_new_source = _wrap(manga_source_flow.research_manga_in_new_source)
resume_from_other_source = _wrap(manga_source_flow.resume_from_other_source)
_sources_suffix = _wrap(manga_source_flow._sources_suffix)
_select_source = _wrap(manga_source_flow._select_source)
_get_anilist_progress = _wrap(manga_source_flow._get_anilist_progress)
_load_chapters_with_fallback = _wrap(manga_source_flow._load_chapters_with_fallback)

_show_chapter_action_menu = _wrap(manga_chapter_flow._show_chapter_action_menu)
_prepare_chapter_pdf = _wrap(manga_chapter_flow._prepare_chapter_pdf)
_sync_read_to_anilist = _wrap(manga_chapter_flow._sync_read_to_anilist)
_process_chapter = _wrap(manga_chapter_flow._process_chapter)

start_manga_search = _wrap(manga_reading_orchestration.start_manga_search)
continue_manga_flow = _wrap(manga_reading_orchestration.continue_manga_flow)
handle_download_for_later = _wrap(manga_reading_orchestration.handle_download_for_later)
