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

from models.config import get_data_path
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
from services.manga.manga_source_flow import (
    research_manga_in_new_source,
    resume_from_other_source,
)
from services.manga.manga_reading_orchestration import (
    continue_manga_flow,
    handle_download_for_later,
    start_manga_search,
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


class MangaSelectionPreferences(_MangaSelectionPreferences):
    """Compatibility wrapper that preserves the legacy data-path patch point."""

    def __init__(self) -> None:
        super().__init__(data_path_getter=get_data_path)


class MangaSourcePreferences(_MangaSourcePreferences):
    """Compatibility wrapper that preserves the legacy data-path patch point."""

    def __init__(self) -> None:
        super().__init__(data_path_getter=get_data_path)
