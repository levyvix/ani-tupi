"""Manga reading-history and download-tracking persistence."""

import json
import threading
from datetime import datetime
from typing import Any

from models.config import get_data_path
from models.models import MangaHistoryEntry
from services.manga.manga_errors import MangaError

__all__ = [
    "DownloadedChaptersTracker",
    "MangaHistory",
]


class MangaHistory:
    """Reading progress tracker with JSON persistence."""

    _history_file = get_data_path() / "manga_history.json"
    _lock = threading.Lock()

    @classmethod
    def _ensure_dir(cls) -> None:
        """Ensure history directory exists."""
        cls._history_file.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def load(cls) -> dict[str, MangaHistoryEntry]:
        """Load history from file.

        Returns:
            Dictionary mapping manga titles to history entries
        """
        cls._ensure_dir()
        try:
            data = cls._load_raw()
            return {title: MangaHistoryEntry(**entry) for title, entry in data.items()}
        except (json.JSONDecodeError, ValueError, TypeError):
            return {}

    @classmethod
    def _load_raw(cls) -> dict:
        cls._ensure_dir()
        if not cls._history_file.exists():
            return {}

        with cls._history_file.open("r", encoding="utf-8") as history_file:
            data = json.load(history_file)
        return data if isinstance(data, dict) else {}

    @classmethod
    def get_recent(cls, limit: int = 10) -> list[tuple[str, str]]:
        """Return recent manga and display-ready chapter labels."""
        if limit <= 0:
            return []

        recent = []
        for title, entry in list(cls._load_raw().items())[:limit]:
            if isinstance(entry, dict) and "last_chapter" in entry:
                chapter = entry["last_chapter"]
            elif isinstance(entry, list) and len(entry) > 1:
                chapter = entry[1] + 1
            else:
                chapter = "Desconhecido"
            recent.append((title, str(chapter)))
        return recent

    @classmethod
    def save(cls, history: dict[str, MangaHistoryEntry]) -> None:
        """Save history to file."""
        cls._ensure_dir()

        data = {title: entry.model_dump() for title, entry in history.items()}

        try:
            with cls._history_file.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
        except OSError as e:
            raise MangaError(f"Failed to save history: {e}")

    @classmethod
    def get_last_chapter(cls, manga_title: str) -> str | None:
        """Get last read chapter for manga."""
        history = cls.load()
        entry = history.get(manga_title)
        return entry.last_chapter if entry else None

    @classmethod
    def update(
        cls,
        manga_title: str,
        chapter_number: str,
        chapter_id: str | None = None,
        manga_id: str | None = None,
        anilist_id: int | None = None,
    ) -> None:
        """Update reading progress."""
        with cls._lock:
            history = cls.load()
            entry = history.get(manga_title)

            # Preserve existing AniList data if not provided
            if entry and not anilist_id:
                anilist_id = entry.anilist_id

            history[manga_title] = MangaHistoryEntry(
                last_chapter=chapter_number,
                last_chapter_id=chapter_id,
                manga_id=manga_id,
                anilist_id=anilist_id,
            )
            cls.save(history)


class DownloadedChaptersTracker:
    """Tracks and persists downloaded chapters across the application.

    Maintains a JSON file mapping manga IDs to their downloaded chapters
    with metadata like file size and download timestamp.
    """

    _downloads_file = get_data_path() / "manga_downloads.json"
    _lock = threading.Lock()

    @classmethod
    def _ensure_dir(cls) -> None:
        """Ensure downloads directory exists."""
        cls._downloads_file.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def _load_raw(cls) -> dict[str, Any]:
        """Load raw download state from JSON file."""
        cls._ensure_dir()

        if not cls._downloads_file.exists():
            return {}

        try:
            with cls._downloads_file.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, json.JSONDecodeError):
            return {}

    @classmethod
    def _save_raw(cls, data: dict[str, Any]) -> None:
        """Save raw download state to JSON file."""
        cls._ensure_dir()

        try:
            with cls._downloads_file.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
        except OSError as e:
            raise MangaError(f"Failed to save downloads: {e}")

    @classmethod
    def is_downloaded(cls, manga_id: str, chapter_number: str) -> bool:
        """Check if a chapter is already downloaded."""
        data = cls._load_raw()
        manga_state = data.get(manga_id, {})
        downloaded = manga_state.get("downloaded_chapters", {})
        return chapter_number in downloaded

    @classmethod
    def mark_downloaded(
        cls,
        manga_id: str,
        manga_title: str,
        chapter_number: str,
        file_path: str,
        file_size_mb: float,
        source: str = "mangadex",
    ) -> None:
        """Mark a chapter as downloaded and persist metadata."""
        with cls._lock:
            data = cls._load_raw()

            if manga_id not in data:
                data[manga_id] = {
                    "manga_title": manga_title,
                    "source": source,
                    "downloaded_chapters": {},
                    "last_download_at": None,
                }

            data[manga_id]["downloaded_chapters"][chapter_number] = {
                "file_path": file_path,
                "file_size_mb": file_size_mb,
                "downloaded_at": str(datetime.now()),
            }
            data[manga_id]["last_download_at"] = str(datetime.now())

            cls._save_raw(data)

    @classmethod
    def get_downloaded_chapters(cls, manga_id: str) -> dict[str, Any]:
        """Get all downloaded chapters for a manga."""
        data = cls._load_raw()
        manga_state = data.get(manga_id, {})
        return manga_state.get("downloaded_chapters", {})

    @classmethod
    def get_download_path(cls, manga_id: str, chapter_number: str) -> str | None:
        """Get file path for a downloaded chapter."""
        data = cls._load_raw()
        manga_state = data.get(manga_id, {})
        downloaded = manga_state.get("downloaded_chapters", {})
        chapter_data = downloaded.get(chapter_number)
        return chapter_data.get("file_path") if chapter_data else None

    @classmethod
    def cleanup_download(cls, manga_id: str, chapter_number: str) -> None:
        """Remove a chapter from the download tracker."""
        data = cls._load_raw()

        if manga_id in data:
            downloaded = data[manga_id].get("downloaded_chapters", {})
            if chapter_number in downloaded:
                del downloaded[chapter_number]
                cls._save_raw(data)
