"""Public model exports, resolved lazily from their domain modules."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = [
    "AnimeMetadata",
    "EpisodeData",
    "VideoUrl",
    "settings",
    "get_data_path",
    "EpisodeContext",
    "ChapterContext",
    "DownloadRequest",
    "DownloadResult",
    "ReadingSession",
]

_EXPORTS = {
    "AnimeMetadata": (".anime", "AnimeMetadata"),
    "EpisodeData": (".anime", "EpisodeData"),
    "EpisodeContext": (".anime", "EpisodeContext"),
    "VideoUrl": (".update", "VideoUrl"),
    "settings": (".config", "settings"),
    "get_data_path": (".config", "get_data_path"),
    "ChapterContext": (".manga_context", "ChapterContext"),
    "DownloadRequest": (".manga_context", "DownloadRequest"),
    "DownloadResult": (".manga_context", "DownloadResult"),
    "ReadingSession": (".manga_context", "ReadingSession"),
}

if TYPE_CHECKING:
    from models.anime import AnimeMetadata, EpisodeContext, EpisodeData
    from models.config import get_data_path, settings
    from models.manga_context import ChapterContext, DownloadRequest, DownloadResult, ReadingSession
    from models.update import VideoUrl


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name, __name__), attribute_name)
    globals()[name] = value
    return value
