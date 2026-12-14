"""Anime download service for offline viewing.

This service orchestrates:
- Episode downloading with parallel queue management
- Download validation and intelligent retry logic
- Download history persistence
- Storage organization

All operations maintain immutability - no state mutation.
"""

import json
import ipaddress
import os
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
from tqdm import tqdm

from models.config import get_data_path, settings
from models.models import (
    AnimeDownloadDatabase,
    AnimeDownloadHistory,
    DownloadResult,
    DownloadedEpisode,
)
from utils.range_parser import parse_episode_range, RangeParseError
from utils.playback_hints import (
    DEFAULT_STREAM_USER_AGENT,
    DEFAULT_YTDL_FORMAT,
    is_anidrive_hls,
    resolve_mpv_stream_options,
)
from services.anime.download_catalog import (
    DownloadCatalog,
    atomic_write_json,
    catalog_lock,
    is_valid_media_file,
    history_key,
    stable_anime_directory,
)
from utils.logging import get_logger

__all__ = [
    "AnimeDownloadService",
    "DownloadTask",
]

logger = get_logger(__name__)


@dataclass
class DownloadTask:
    """Represents a download task with retry tracking."""

    episode_number: int
    attempts: int = 0
    max_attempts: int = 3
    candidate_index: int = 0

    def can_retry(self) -> bool:
        """Check if task can be retried."""
        return self.attempts < self.max_attempts

    def increment_attempt(self) -> None:
        """Increment attempt counter."""
        self.attempts += 1


class AnimeDownloadService:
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
            logger.info(f"Downloading {len(to_download)} episodes for {anime_title}")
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

    def _prefetch_episode_urls(
        self,
        anime_title: str,
        episodes: list[int],
        get_episode_url: Callable[[int], tuple[str, str] | None],
        *,
        allow_pattern_derivation: bool = True,
        source_filter: str | None = None,
    ) -> dict[int, tuple[str, str] | None]:
        """Pre-fetch all episode URLs serially to avoid browser pool exhaustion.

        Uses URL pattern derivation as a fast path when CDN URLs follow a
        predictable episode-number pattern (e.g. /03.mp4/index.m3u8).
        Falls back to full scraping when pattern derivation fails.

        Args:
            anime_title: Anime title for logging
            episodes: List of episode numbers to fetch
            get_episode_url: Function to get URL for episode

        Returns:
            Dict mapping episode number to (url, source) or None
        """
        from services.anime.episode_service import (
            derive_episode_url,
            detect_episode_pattern,
            validate_episode_url,
        )

        logger.debug(f"Pre-fetching URLs for {len(episodes)} episodes")
        episode_urls: dict[int, tuple[str, str] | None] = {}
        last_known_url: str | None = None
        last_known_source: str | None = None

        for ep_num in episodes:
            # Fast path: try to derive URL from last known URL via pattern
            if (
                allow_pattern_derivation
                and last_known_url
                and detect_episode_pattern(last_known_url)
            ):
                try:
                    derived = derive_episode_url(last_known_url, ep_num)
                    if derived and validate_episode_url(derived):
                        logger.debug(f"URL pattern hit for {anime_title} ep {ep_num}: {derived}")
                        episode_urls[ep_num] = (derived, last_known_source or "pattern")
                        last_known_url = derived
                        continue
                    else:
                        logger.debug(
                            f"URL pattern miss for {anime_title} ep {ep_num}, falling back to scraping"
                        )
                except (ValueError, AttributeError, TypeError) as e:
                    logger.debug(f"URL pattern error for {anime_title} ep {ep_num}: {e}")

            # Fallback: full scraping
            try:
                url_info = get_episode_url(ep_num)
                if (
                    source_filter is not None
                    and url_info is not None
                    and url_info[1] != source_filter
                ):
                    logger.warning(
                        "Ignoring episode %s from unlinked source %s",
                        ep_num,
                        url_info[1],
                    )
                    url_info = None
                episode_urls[ep_num] = url_info
                if url_info:
                    last_known_url, last_known_source = url_info
                    logger.debug(f"Fetched URL for episode {ep_num}")
                else:
                    last_known_url = None
                    logger.warning(f"No URL found for {anime_title} episode {ep_num}")
            except (
                httpx.TimeoutException,
                httpx.ConnectError,
                ValueError,
                AttributeError,
                TypeError,
            ) as e:
                logger.warning(f"Error fetching URL for episode {ep_num}: {e}")
                episode_urls[ep_num] = None
                last_known_url = None

        return episode_urls

    def _download_parallel(
        self,
        anime_title: str,
        anime_dir: Path,
        episodes: list[int],
        episode_urls: dict[int, tuple[str, str] | None],
        *,
        get_episode_url_candidates: Callable[[int], list[tuple[str, str]]] | None = None,
        silent: bool = False,
        headers: dict[str, str] | None = None,
        referrer: str | None = None,
        max_attempts: int = 3,
        request_timeout_seconds: float | None = None,
        progress_position: int | None = 0,
    ) -> tuple[int, list[int], list[int]]:
        """Download episodes with intelligent retry queue and TQDM progress.

        The prefetched URL is retried up to ``max_attempts`` times. When it is
        exhausted, ``get_episode_url_candidates`` is consulted for the next
        source and that candidate gets its own retry budget.

        Args:
            anime_title: Anime title for logging
            anime_dir: Directory to save episodes
            episodes: List of episode numbers to download
            episode_urls: Pre-fetched URLs for episodes
            get_episode_url_candidates: Lazy provider of additional URL/source
                candidates for an episode

        Returns:
            Tuple of (successful_count, failed_list, corrupted_list)
        """
        # Initialize download queue. A missing prefetched URL starts at -1 so
        # candidate discovery can offer the first alternative.
        download_queue = deque(
            [
                DownloadTask(
                    ep_num,
                    max_attempts=max_attempts,
                    candidate_index=0 if episode_urls.get(ep_num) else -1,
                )
                for ep_num in episodes
            ]
        )
        queue_lock = threading.Lock()

        # Discovered candidates stay cached per episode. Discovery is
        # serialized to avoid exhausting the scraper/browser pool.
        candidates: dict[int, list[tuple[str, str]]] = {
            ep_num: ([info] if info else []) for ep_num, info in episode_urls.items()
        }
        candidates_loaded: set[int] = set()
        candidate_lock = threading.Lock()

        def advance_candidate(
            ep_num: int, current_index: int
        ) -> tuple[int, tuple[str, str]] | None:
            """Return the next untried candidate, discovering it on first use."""
            with candidate_lock:
                if get_episode_url_candidates is not None and ep_num not in candidates_loaded:
                    candidates_loaded.add(ep_num)
                    try:
                        discovered = get_episode_url_candidates(ep_num) or []
                    except Exception as exc:
                        logger.warning(
                            "Candidate discovery failed for episode %s: %r",
                            ep_num,
                            exc,
                            exc_info=True,
                        )
                        discovered = []
                    known = set(candidates.setdefault(ep_num, []))
                    for candidate in discovered:
                        if candidate and candidate not in known:
                            candidates[ep_num].append(candidate)
                            known.add(candidate)

                options = candidates.get(ep_num, [])
                next_index = current_index + 1
                if next_index < len(options):
                    return next_index, options[next_index]
                return None

        successful = 0
        failed = []
        corrupted = []
        results_lock = threading.Lock()

        # Progress bar
        pbar = None
        if not silent:
            pbar = tqdm(
                total=len(episodes),
                desc=f"📥 {anime_title}",
                unit="ep",
                position=progress_position,
                bar_format=(
                    "{desc} ᗧ{bar} {percentage:3.0f}% "
                    "{n_fmt}/{total_fmt} ep [{elapsed}<{remaining}]"
                ),
            )

        def worker():
            """Worker thread that processes download queue."""
            nonlocal successful

            while True:
                # Get next task from queue
                with queue_lock:
                    if not download_queue:
                        break
                    task = download_queue.popleft()

                # Increment attempt counter
                task.increment_attempt()

                # Download episode. Isolate unexpected worker failures so
                # one bad episode cannot kill a worker thread or strand tasks.
                ep_num = task.episode_number
                url_info = episode_urls.get(ep_num)
                try:
                    success, is_valid = self._download_single_episode_with_url(
                        anime_title,
                        anime_dir,
                        ep_num,
                        url_info,
                        headers=headers,
                        referrer=referrer,
                        request_timeout_seconds=request_timeout_seconds,
                    )
                except Exception as exc:
                    logger.exception(
                        "Unexpected worker error downloading '%s' episode %s: %r",
                        anime_title,
                        ep_num,
                        exc,
                    )
                    success, is_valid = False, False

                # Process result
                with results_lock:
                    if success and is_valid:
                        successful += 1
                        if pbar:
                            pbar.update(1)
                            pbar.set_postfix({"✓": successful, "❌": len(failed)})

                    elif success and not is_valid:
                        # File corrupted - don't retry
                        corrupted.append(ep_num)
                        if pbar:
                            pbar.update(1)
                            pbar.set_postfix({"✓": successful, "⚠️": len(corrupted)})

                    else:
                        # Retry the same URL before moving to another source,
                        # unless the prefetched URL was already absent.
                        if url_info is not None and task.can_retry():
                            with queue_lock:
                                download_queue.append(task)
                            logger.debug(
                                f"Episode {ep_num} re-added to queue "
                                f"(attempt {task.attempts}/{task.max_attempts})"
                            )
                            continue

                        advanced = advance_candidate(ep_num, task.candidate_index)
                        if advanced is not None:
                            task.candidate_index, next_info = advanced
                            episode_urls[ep_num] = next_info
                            task.attempts = 0
                            with queue_lock:
                                download_queue.append(task)
                            logger.debug(
                                f"Episode {ep_num} failed on current source; "
                                f"trying candidate {next_info[1]}"
                            )
                            continue

                        # All candidates exhausted
                        failed.append(ep_num)
                        if pbar:
                            pbar.update(1)
                            pbar.set_postfix({"✓": successful, "❌": len(failed)})
                        logger.error(
                            f"Episode {ep_num} failed on all "
                            f"{len(candidates.get(ep_num, []))} candidate(s)"
                        )

        # Launch worker threads
        threads = []
        for _ in range(min(self.max_parallel, len(episodes))):
            thread = threading.Thread(target=worker, daemon=False)
            thread.start()
            threads.append(thread)

        # Wait for all threads to complete
        for thread in threads:
            thread.join()

        for episode_num in episodes:
            self._cleanup_partial_download(anime_dir, episode_num)

        if pbar:
            pbar.close()
        return successful, failed, corrupted

    def _cleanup_partial_download(self, anime_dir: Path, episode_num: int) -> None:
        partial_dir = anime_dir / (
            f".{episode_num}.{settings.anime_download.video_format}.download"
        )
        shutil.rmtree(partial_dir, ignore_errors=True)

    def _download_single_episode_with_url(
        self,
        anime_title: str,
        anime_dir: Path,
        episode_num: int,
        url_info: tuple[str, str] | None,
        *,
        headers: dict[str, str] | None = None,
        referrer: str | None = None,
        request_timeout_seconds: float | None = None,
    ) -> tuple[bool, bool]:
        """Download a single episode with pre-fetched URL (single attempt).

        Retry logic is handled by the queue system in _download_parallel().

        Args:
            anime_title: Anime title
            anime_dir: Directory to save episode
            episode_num: Episode number
            url_info: Pre-fetched (url, source) or None

        Returns:
            Tuple of (success, is_valid)
            - success: File was created
            - is_valid: File size > 1MB (not HTML error page)
        """
        # Check if URL is available
        if not url_info:
            logger.warning(f"No URL found for {anime_title} episode {episode_num}")
            return False, False

        url, source = url_info
        file_path = anime_dir / f"{episode_num}.{settings.anime_download.video_format}"

        # Single download attempt
        try:
            download_kwargs = {}
            if headers is not None:
                download_kwargs["headers"] = headers
            if referrer is not None:
                download_kwargs["referrer"] = referrer
            if request_timeout_seconds is not None:
                download_kwargs["request_timeout_seconds"] = request_timeout_seconds
            success = self._download_file(url, file_path, **download_kwargs)
            if success:
                # Validate file
                is_valid = self._validate_file(file_path)
                if is_valid:
                    logger.debug(f"✓ Episode {episode_num}: Downloaded successfully")
                    return True, True

                logger.debug(f"⚠️  Episode {episode_num}: File invalid (too small)")
                if file_path.exists():
                    file_path.unlink()
                return False, False

            return False, False
        except (OSError, ValueError) as exc:
            logger.warning(
                "Episode %s download error for '%s': %r",
                episode_num,
                anime_title,
                exc,
                exc_info=True,
            )
            return False, False

    def _download_file(
        self,
        url: str,
        file_path: Path,
        *,
        headers: dict[str, str] | None = None,
        referrer: str | None = None,
        request_timeout_seconds: float | None = None,
    ) -> bool:
        """Download a file from URL using yt-dlp for HLS/wrapper URL support.

        Args:
            url: Download URL
            file_path: Path to save file

        Returns:
            True if download succeeded
        """
        try:
            import yt_dlp

            # Use yt-dlp to handle HLS streams, proxy URLs, and other complex formats
            # Keep the temporary directory stable so a retry can resume the
            # current HLS fragment instead of restarting the whole episode.
            temp_path = file_path.parent / f".{file_path.name}.download"
            temp_path.mkdir(parents=True, exist_ok=True)
            if any(temp_path.glob("download.*.part")) or any(temp_path.glob("download.*.ytdl")):
                logger.debug(f"Resuming partial download for {file_path.name}")

            # Configure yt-dlp to download best quality
            ydl_opts = {
                # Match MPV's streaming profile so downloads resolve the same
                # provider formats and fallbacks as playback.
                "format": DEFAULT_YTDL_FORMAT,
                "quiet": True,
                "no_warnings": True,
                "outtmpl": str(temp_path / "download.%(ext)s"),
                "merge_output_format": settings.anime_download.video_format,
                "continuedl": True,
                "overwrites": False,
                "retries": 2,
                "fragment_retries": 2,
                "file_access_retries": 1,
                "skip_unavailable_fragments": False,
            }
            # Googlevideo signatures can be bound to the address family that
            # received the URL. Use that same family for the media request;
            # never rewrite the signed `ip`, `expire`, `sig` or other query
            # parameters because doing so invalidates the provider signature.
            parsed_url = urlsplit(url)
            signed_ip = parse_qs(parsed_url.query).get("ip", [None])[0]
            if signed_ip and (parsed_url.hostname or "").endswith("googlevideo.com"):
                try:
                    if ipaddress.ip_address(signed_ip).version == 6:
                        ydl_opts["source_address"] = "::"
                    else:
                        ydl_opts["source_address"] = "0.0.0.0"
                except ValueError:
                    pass
            anidrive_hls = is_anidrive_hls(url)
            # Share MPV's source-specific referrer resolution (AniDrive token
            # embeds and the Anivideo referrer used by imagesskill HLS).
            referrer, _ = resolve_mpv_stream_options(url, referrer)
            if anidrive_hls:
                ydl_opts["extractor_args"] = {"generic": {"impersonate": ["firefox-135"]}}
                ydl_opts["hls_prefer_native"] = True
            # MPV streaming sends this UA and the source episode page as its
            # referrer. Keep signed query strings untouched: tokens, IP,
            # expiry and provider parameters are part of the URL signature.
            http_headers = {"User-Agent": DEFAULT_STREAM_USER_AGENT}
            http_headers.update(headers or {})
            if referrer:
                http_headers["Referer"] = referrer
            if anidrive_hls:
                http_headers.setdefault("Accept", "*/*")
            ydl_opts["http_headers"] = http_headers
            if request_timeout_seconds is not None:
                ydl_opts["socket_timeout"] = request_timeout_seconds

            last_progress_at = 0.0

            def log_progress(progress: dict) -> None:
                nonlocal last_progress_at
                if progress.get("status") != "downloading":
                    return
                now = time.monotonic()
                if now - last_progress_at < 10:
                    return
                last_progress_at = now
                fragment = progress.get("fragment_index")
                downloaded = progress.get("downloaded_bytes")
                total = progress.get("total_bytes") or progress.get("total_bytes_estimate")
                logger.debug(
                    f"Downloading {file_path.name}: "
                    f"fragment={fragment if fragment is not None else '?'} "
                    f"bytes={downloaded if downloaded is not None else '?'}"
                    f"/{total if total is not None else '?'}"
                )

            ydl_opts["progress_hooks"] = [log_progress]

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])

            # Find the completed file and ignore yt-dlp resume metadata/partials.
            downloaded_files = [
                path
                for path in temp_path.glob("download.*")
                if path.is_file() and not path.name.endswith((".part", ".ytdl"))
            ]
            if not downloaded_files:
                logger.error(f"No file downloaded for {url}")
                return False

            downloaded_file = downloaded_files[0]

            # Publish with a same-filesystem replace. Validation remains in
            # _download_single_episode_with_url for compatibility with the
            # existing service contract and tests.
            os.replace(downloaded_file, file_path)
            shutil.rmtree(temp_path, ignore_errors=True)

            return True
        except Exception as exc:
            parsed_url = urlsplit(url)
            safe_url = f"{parsed_url.scheme}://{parsed_url.netloc}/[redacted]"
            safe_error = str(exc).replace(url, safe_url)
            logger.error(
                "Failed to download %s: %s (%s)",
                safe_url,
                safe_error,
                type(exc).__name__,
                exc_info=True,
            )
            return False

    def _validate_file(self, file_path: Path) -> bool:
        """Validate downloaded file is not corrupt.

        Args:
            file_path: Path to file to validate

        Returns:
            True if file is valid (size > 1MB)
        """
        if not file_path.exists():
            return False

        file_size_mb = file_path.stat().st_size / (1024 * 1024)
        if file_size_mb < 1.0:
            logger.warning(f"File too small ({file_size_mb:.1f}MB): {file_path}")
            return False

        return True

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
