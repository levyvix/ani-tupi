"""Manga service exports, imported from their owner module on demand."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .download_service import (
        BatchDownloadResult,
        download_chapter,
        download_chapters_batch,
        prompt_download_range,
        resolve_parallelism,
        split_new_and_downloaded,
    )
    from .manga_service import handle_anilist_list
    from .reading_service import (
        ResumePoint,
        build_manga_url,
        chapter_number_value,
        compute_resume_point,
        find_chapter_by_number,
        find_next_chapter_index,
        match_anilist_progress,
        promote_resume_chapter,
        research_manga_in_new_source,
        resume_from_other_source,
        sort_chapters_ascending,
    )

__all__ = [
    "BatchDownloadResult",
    "ResumePoint",
    "build_manga_url",
    "chapter_number_value",
    "compute_resume_point",
    "download_chapter",
    "download_chapters_batch",
    "find_chapter_by_number",
    "find_next_chapter_index",
    "handle_anilist_list",
    "match_anilist_progress",
    "promote_resume_chapter",
    "prompt_download_range",
    "research_manga_in_new_source",
    "resolve_parallelism",
    "resume_from_other_source",
    "sort_chapters_ascending",
    "split_new_and_downloaded",
]

_EXPORTS = {
    "BatchDownloadResult": (".download_service", "BatchDownloadResult"),
    "download_chapter": (".download_service", "download_chapter"),
    "download_chapters_batch": (".download_service", "download_chapters_batch"),
    "prompt_download_range": (".download_service", "prompt_download_range"),
    "resolve_parallelism": (".download_service", "resolve_parallelism"),
    "split_new_and_downloaded": (".download_service", "split_new_and_downloaded"),
    "handle_anilist_list": (".manga_service", "handle_anilist_list"),
    "ResumePoint": (".reading_service", "ResumePoint"),
    "build_manga_url": (".reading_service", "build_manga_url"),
    "chapter_number_value": (".reading_service", "chapter_number_value"),
    "compute_resume_point": (".reading_service", "compute_resume_point"),
    "find_chapter_by_number": (".reading_service", "find_chapter_by_number"),
    "find_next_chapter_index": (".reading_service", "find_next_chapter_index"),
    "match_anilist_progress": (".reading_service", "match_anilist_progress"),
    "promote_resume_chapter": (".reading_service", "promote_resume_chapter"),
    "research_manga_in_new_source": (".reading_service", "research_manga_in_new_source"),
    "resume_from_other_source": (".reading_service", "resume_from_other_source"),
    "sort_chapters_ascending": (".reading_service", "sort_chapters_ascending"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name, __name__), attribute_name)
    globals()[name] = value
    return value
