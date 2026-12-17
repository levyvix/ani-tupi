"""Anime download service for offline viewing.

This service orchestrates:
- Episode downloading with parallel queue management
- Download validation and intelligent retry logic
- Download history persistence
- Storage organization

All operations maintain immutability - no state mutation.
"""

import json
from collections.abc import Callable
from pathlib import Path

from models.config import get_data_path, settings
from models.models import (
    AnimeDownloadDatabase,
    AnimeDownloadHistory,
    DownloadResult,
    DownloadedEpisode,
)
from utils.range_parser import parse_episode_range, RangeParseError
from services.anime.download_catalog import (
    DownloadCatalog,
    atomic_write_json,
    catalog_lock,
    is_valid_media_file,
    history_key,
    stable_anime_directory,
)
from utils.logging import get_logger

from services.anime.download_models import DownloadTask
from services.anime.download_queue import DownloadQueueMixin
from services.anime.download_transfer import DownloadTransferMixin

__all__ = [
    "AnimeDownloadService",
    "DownloadTask",
]

logger = get_logger(__name__)


class AnimeDownloadService(DownloadQueueMixin, DownloadTransferMixin):
    """Manages anime episode downloads and local library.

    Handles:
    - Parallel downloads with ordered execution
    - File validation (size, integrity)
    - Retry logic with exponential backoff
    - Metadata tracking and persistence
    """

    def __init__(self):
        """Initialize download service."""
        self.download_dir = settings.anime_download.download_directory
        self.max_parallel = settings.anime_download.max_parallel_downloads
        self.db_path = get_data_path() / "anime_downloads.json"
        self._ensure_directories()

    def _ensure_directories(self) -> None:
        """Create necessary directories if they don't exist."""
        self.download_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    def download_episodes(
        self,
        anime_title: str,
        range_input: str,
        total_episodes: int,
        get_episode_url: Callable[[int], tuple[str, str] | None],
        *,
        get_episode_url_candidates: Callable[[int], list[tuple[str, str]]] | None = None,
        anilist_id: int | None = None,
        season: int | None = 1,
        source: str | None = None,
        variant: str | None = None,
        silent: bool = False,
        strict: bool = False,
        headers: dict[str, str] | None = None,
        referrer: str | None = None,
        max_attempts: int = 3,
        request_timeout_seconds: float | None = None,
        catalog_episode_number: int | None = None,
        progress_position: int | None = 0,
    ) -> DownloadResult:
        """Download episodes, optionally using a strict linked source context.

        Existing callers keep the title-indexed, interactive behavior.  The
        optional identity and ``strict`` mode are used by non-interactive
        callers and never change the legacy call signature or URL policy.

        ``get_episode_url_candidates`` is consulted lazily after the current
        URL exhausts its retries, allowing the downloader to move to another
        source instead of failing the episode outright.
        """
        # Protect the destination (including partial files) across processes.
        # Other anime can transfer while the shared catalog remains available.
        destination = stable_anime_directory(self.download_dir, anime_title, anilist_id)
        with catalog_lock(destination):
            return self._download_episodes(
                anime_title,
                range_input,
                total_episodes,
                get_episode_url,
                get_episode_url_candidates=get_episode_url_candidates,
                anilist_id=anilist_id,
                season=season,
                source=source,
                variant=variant,
                silent=silent,
                strict=strict,
                headers=headers,
                referrer=referrer,
                max_attempts=max_attempts,
                request_timeout_seconds=request_timeout_seconds,
                catalog_episode_number=catalog_episode_number,
                progress_position=progress_position,
            )

    def _download_episodes(
        self,
        anime_title: str,
        range_input: str,
        total_episodes: int,
        get_episode_url: Callable[[int], tuple[str, str] | None],
        *,
        get_episode_url_candidates: Callable[[int], list[tuple[str, str]]] | None,
        anilist_id: int | None,
        season: int | None,
        source: str | None,
        variant: str | None,
        silent: bool,
        strict: bool,
        headers: dict[str, str] | None,
        referrer: str | None,
        max_attempts: int,
        request_timeout_seconds: float | None,
        catalog_episode_number: int | None,
        progress_position: int | None,
    ) -> DownloadResult:
        """Download episodes for an anime.

        Args:
            anime_title: Title of the anime
            range_input: User input for episode range (e.g., "1-12", "5", "5-")
            total_episodes: Total episodes available
            get_episode_url: Function(episode_num) -> (url, source) or None

        Returns:
            DownloadResult with summary of operation

        Raises:
            RangeParseError: If range parsing fails
        """
        # Parse and validate range
        try:
            episodes_to_download = parse_episode_range(range_input, total_episodes)
        except RangeParseError as e:
            logger.error(f"Invalid range '{range_input}': {e}")
            raise

        # Sanitize anime_title to prevent path traversal
        safe_title = Path(anime_title).name
        if safe_title != anime_title or not safe_title:
            raise ValueError("Título de anime inválido")

        # Create anime directory
        anime_dir = stable_anime_directory(self.download_dir, safe_title, anilist_id)
        anime_dir.mkdir(parents=True, exist_ok=True)

        # Load existing history
        db = self._load_database()
        key = history_key(db, anime_title, anilist_id)
        history = db.anime.get(
            key,
            AnimeDownloadHistory(
                anime_title=anime_title,
                anilist_id=anilist_id,
                season=season,
                variant=variant,
            ),
        )

        # Separate: skip already downloaded, prepare new downloads
        skipped = []
        to_download = []

        for ep_num in episodes_to_download:
            catalog_ep_num = catalog_episode_number or ep_num
            known = history.episodes.get(catalog_ep_num)
            known_path = known.file_path if known else None
            known_identity_matches = bool(known)
            if known and anilist_id is not None:
                known_identity_matches = (
                    ((known.anilist_id or history.anilist_id) == anilist_id)
                    and (season is None or (known.season or history.season) == season)
                    and (variant is None or known.variant == variant)
                )
            already_valid = bool(
                known_identity_matches and known and known.status == "success" and known_path
            )
            if already_valid and known_path is not None:
                already_valid = is_valid_media_file(
                    known_path if known_path.is_absolute() else self.download_dir / known_path
                )
            if anilist_id is not None and not already_valid:
                reconciled = DownloadCatalog(self.db_path, self.download_dir).reconcile_episode(
                    anime_title,
                    catalog_ep_num,
                    anilist_id=anilist_id,
                    season=season,
                    variant=variant,
                    source=source or "unknown",
                    storage_episode_number=ep_num,
                )
                already_valid = reconciled is not None
            if settings.anime_download.skip_already_downloaded and already_valid:
                skipped.append(ep_num)
            else:
                to_download.append(ep_num)

        # Download in parallel batches
        successful = 0
        failed = []
        corrupted = []

        if to_download:
            logger.debug(f"Downloading {len(to_download)} episodes for {anime_title}")
            # Pre-fetch all episode URLs serially to avoid browser pool exhaustion
            episode_urls = self._prefetch_episode_urls(
                anime_title,
                to_download,
                get_episode_url,
                allow_pattern_derivation=not strict,
                source_filter=source if strict else None,
            )
            # Then download files in parallel
            successful, failed, corrupted = self._download_parallel(
                anime_title,
                anime_dir,
                to_download,
                episode_urls,
                get_episode_url_candidates=get_episode_url_candidates,
                silent=silent,
                headers=headers,
                referrer=referrer,
                max_attempts=max_attempts,
                request_timeout_seconds=request_timeout_seconds,
                progress_position=progress_position,
            )

        updates: dict[int, DownloadedEpisode] = {}
        for ep_num in to_download:
            if ep_num not in failed and ep_num not in corrupted:
                file_path = anime_dir / f"{ep_num}.{settings.anime_download.video_format}"
                if file_path.exists():
                    file_size_mb = file_path.stat().st_size / (1024 * 1024)
                    url_info = episode_urls.get(ep_num)
                    catalog_ep_num = catalog_episode_number or ep_num
                    updates[catalog_ep_num] = DownloadedEpisode(
                        episode_number=catalog_ep_num,
                        file_path=file_path,
                        file_size_mb=file_size_mb,
                        source=url_info[1] if url_info else (source or "unknown"),
                        status="success",
                        anilist_id=anilist_id,
                        season=season,
                        variant=variant,
                        episode_url=url_info[0] if url_info else None,
                    )

        # Mark corrupted episodes
        for ep_num in corrupted:
            catalog_ep_num = catalog_episode_number or ep_num
            updates[catalog_ep_num] = DownloadedEpisode(
                episode_number=catalog_ep_num,
                file_path=anime_dir / f"{ep_num}.{settings.anime_download.video_format}",
                file_size_mb=0.0,
                source="unknown",
                status="corrupted",
            )

        # Never write the pre-transfer snapshot over concurrent changes.
        if updates:
            with catalog_lock(self.db_path):
                latest = self._load_database()
                latest_key = history_key(latest, anime_title, anilist_id)
                current = latest.anime.get(latest_key) or AnimeDownloadHistory(
                    anime_title=anime_title, anilist_id=anilist_id, season=season, variant=variant
                )
                current.episodes.update(updates)
                current.total_size_mb = sum(ep.file_size_mb for ep in current.episodes.values())
                latest.anime[latest_key] = current
                self._save_database_unlocked(latest)

        # Build summary
        summary = self._build_summary(successful, len(to_download), failed, corrupted, skipped)

        return DownloadResult(
            successful=successful,
            failed=failed,
            corrupted=corrupted,
            skipped=skipped,
            summary=summary,
        )

    def _load_database(self) -> AnimeDownloadDatabase:
        """Load download history from disk.

        Returns:
            AnimeDownloadDatabase (empty if not found)
        """
        if not self.db_path.exists():
            return AnimeDownloadDatabase()

        try:
            with open(self.db_path) as f:
                data = json.load(f)
                return AnimeDownloadDatabase.model_validate(data)
        except (json.JSONDecodeError, FileNotFoundError, IOError, OSError, ValueError) as e:
            logger.error(f"Failed to load download database: {e}")
            return AnimeDownloadDatabase()

    def _save_database(self, db: AnimeDownloadDatabase) -> None:
        """Save download history to disk.

        Args:
            db: Database to save
        """
        try:
            with catalog_lock(self.db_path):
                self._save_database_unlocked(db)
            logger.debug(f"Saved download database: {self.db_path}")
        except (IOError, OSError, FileNotFoundError, PermissionError, ValueError) as e:
            logger.error(f"Failed to save download database: {e}")

    def _save_database_unlocked(self, db: AnimeDownloadDatabase) -> None:
        """Persist without taking the lock; callers already holding it use this."""
        atomic_write_json(self.db_path, db.model_dump(mode="json"))

    def _build_summary(
        self,
        successful: int,
        total: int,
        failed: list[int],
        corrupted: list[int],
        skipped: list[int],
    ) -> str:
        """Build human-readable summary.

        Args:
            successful: Number of successful downloads
            total: Total episodes attempted
            failed: List of failed episode numbers
            corrupted: List of corrupted episode numbers
            skipped: List of skipped episode numbers

        Returns:
            Formatted summary string
        """
        parts = []

        if successful == total and not failed and not corrupted:
            parts.append(f"✓ {successful}/{total} episódios baixados com sucesso")
        else:
            parts.append(f"✓ {successful}/{total} episódios baixados")

            if failed:
                parts.append(f"❌ {len(failed)} falharam (episódios {', '.join(map(str, failed))})")

            if corrupted:
                parts.append(
                    f"⚠️  {len(corrupted)} corrompidos (episódios {', '.join(map(str, corrupted))})"
                )

        if skipped:
            parts.append(f"⊘ {len(skipped)} já existiam")

        return " | ".join(parts)
