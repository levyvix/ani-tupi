"""Parallel download queue and URL prefetching."""

import threading
from collections import deque
from pathlib import Path
from typing import Callable

import httpx
from tqdm import tqdm

from services.anime.download_models import DownloadTask
from utils.logging import get_logger

__all__ = ["DownloadQueueMixin"]

logger = get_logger(__name__)


class DownloadQueueMixin:
    """Queue scheduling, retries and URL prefetching for anime downloads."""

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
