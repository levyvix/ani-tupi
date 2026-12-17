"""Offline sync queue management for AniList progress updates.

Handles queuing failed syncs for retry when network is unavailable.
Persists queue to JSON and retries on app startup.

Architecture:
- add_to_queue(): Classifies errors and queues only retryable ones
- retry_offline_syncs(): Retries queued entries, removes successful ones
- _classify_error(): Determines if error is retryable (network) or not (auth)
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from models.config import get_data_path, settings

if TYPE_CHECKING:
    from models.models import OfflineSyncQueue, OfflineSyncQueueEntry

__all__ = [
    "add_to_queue",
    "retry_offline_syncs",
]


class _LazyLogger:
    """Avoid initializing logging when no offline queue needs processing."""

    _logger = None

    def __getattr__(self, name: str):
        if self._logger is None:
            from utils.logging import get_logger

            self._logger = get_logger(__name__)
        return getattr(self._logger, name)


logger = _LazyLogger()


def sync_progress_to_anilist(*args, **kwargs):
    """Load playback integration only when a queued sync needs a retry."""
    from services.anime.playback_service import sync_progress_to_anilist as sync

    return sync(*args, **kwargs)


def _get_queue_path() -> Path:
    """Get path to offline sync queue JSON file."""
    queue_dir = get_data_path()
    queue_dir.mkdir(parents=True, exist_ok=True)
    return queue_dir / "offline_sync_queue.json"


def _load_queue() -> OfflineSyncQueue:
    """Load offline sync queue from disk.

    Returns:
        OfflineSyncQueue (empty if file not found)
    """
    from models.models import OfflineSyncQueue

    queue_path = _get_queue_path()
    if not queue_path.exists():
        return OfflineSyncQueue()

    try:
        import json

        with open(queue_path) as f:
            data = json.load(f)
            return OfflineSyncQueue.model_validate(data)
    except (OSError, ValueError, TypeError) as exc:
        logger.error(
            "Failed to load offline sync queue %s: %r",
            queue_path,
            exc,
            exc_info=True,
        )
        return OfflineSyncQueue()


def _save_queue(queue: OfflineSyncQueue) -> None:
    """Save offline sync queue to disk.

    Args:
        queue: Queue to save
    """
    queue_path = _get_queue_path()
    try:
        from services.anime.download_catalog import atomic_write_json

        atomic_write_json(queue_path, queue.model_dump(mode="json"))
        logger.debug(f"Saved offline sync queue: {queue_path}")
    except (OSError, TypeError, ValueError) as exc:
        logger.error(
            "Failed to save offline sync queue %s: %r",
            queue_path,
            exc,
            exc_info=True,
        )


def _classify_error(exception: Exception | None) -> bool:
    """Classify whether an error is retryable.

    Retryable errors (network-related):
    - ConnectionError, TimeoutError, socket.timeout
    - RequestException (requests library)
    - 5xx HTTP status codes
    - Rate limit errors (429)

    Not retryable (auth/client errors):
    - 401 Unauthorized, 403 Forbidden
    - Token expired
    - Invalid AniList ID

    Args:
        exception: Exception to classify (None if no exception)

    Returns:
        True if retryable (network error), False if not retryable
    """
    if exception is None:
        return True  # None error = successful, not queued

    error_msg = str(exception).lower()

    # Not retryable: auth errors
    if any(x in error_msg for x in ["401", "403", "unauthorized", "forbidden"]):
        return False

    if any(x in error_msg for x in ["expired", "invalid token", "token"]):
        return False

    if "invalid anilist" in error_msg or "not found" in error_msg:
        return False

    # Retryable: network errors
    if any(
        x in error_msg
        for x in [
            "connection",
            "timeout",
            "network",
            "errno",
            "socket",
            "refused",
            "reset",
            "500",
            "502",
            "503",
            "504",
            "429",
        ]
    ):
        return True

    # Default to retryable if unsure (network is more likely than auth)
    return True


def add_to_queue(
    anime_title: str,
    episode_number: int,
    anilist_id: int,
    error: Exception | None = None,
    is_local: bool = False,
    file_path: Path | None = None,
) -> None:
    """Add a failed sync to offline queue for retry.

    Only queues retryable errors (network-related). Non-retryable errors
    (auth, invalid ID) are logged but not queued.

    Args:
        anime_title: Anime title (for reference)
        episode_number: Episode watched (1-indexed)
        anilist_id: AniList media ID
        error: Exception that caused the failure (None if offline)
        is_local: Whether episode came from local library
        file_path: Path to local episode file (for cleanup after sync)
    """
    from models.models import OfflineSyncQueueEntry
    from services.anime.download_catalog import catalog_lock

    entry = OfflineSyncQueueEntry(
        anime_title=anime_title,
        episode_number=episode_number,
        anilist_id=anilist_id,
        last_error=str(error) if error else None,
        is_local=is_local,
        file_path=str(file_path) if file_path else None,
    )

    with catalog_lock(_get_queue_path()):
        _enqueue(entry, error)


def _enqueue(entry: OfflineSyncQueueEntry, error: Exception | None) -> None:
    queue = _load_queue()
    anime_title = entry.anime_title
    episode_number = entry.episode_number
    anilist_id = entry.anilist_id
    if not _classify_error(error):
        queue.entries = [
            pending
            for pending in queue.entries
            if (pending.anilist_id, pending.episode_number) != (anilist_id, episode_number)
        ]
        queue.failed_entries = [
            failed
            for failed in queue.failed_entries
            if (failed.anilist_id, failed.episode_number) != (anilist_id, episode_number)
        ]
        queue.failed_entries.append(entry)
        logger.warning(
            "Archived non-retryable sync failure for %s ep %s: %s",
            anime_title,
            episode_number,
            error,
        )
        _save_queue(queue)
        return

    # A new failure for this episode starts a fresh retry lifecycle.
    queue.failed_entries = [
        failed
        for failed in queue.failed_entries
        if (failed.anilist_id, failed.episode_number) != (anilist_id, episode_number)
    ]

    # Check if entry already exists
    existing_idx = None
    for i, pending in enumerate(queue.entries):
        if pending.anilist_id == anilist_id and pending.episode_number == episode_number:
            existing_idx = i
            break

    # Create new entry or update existing
    if existing_idx is not None:
        queue.entries[existing_idx] = entry
        logger.debug(f"Updated queue entry for {anime_title} ep {episode_number}")
    else:
        queue.entries.append(entry)
        logger.debug(
            f"Queued sync for {anime_title} ep {episode_number} ({len(queue.entries)} total)"
        )

    # Save updated queue
    _save_queue(queue)


def retry_offline_syncs() -> dict[str, int]:
    """Retry all queued offline syncs.

    Retries each entry:
    - If successful: removes from queue, deletes local file if configured
    - If failed: increments retry_count, updates last_error
    - If max_retry_count exceeded: archives the entry as terminal

    Returns:
        Dictionary with {"successful": N, "failed": M} counts
    """
    queue_path = _get_queue_path()
    if not queue_path.exists():
        return {"successful": 0, "failed": 0}

    queue = _load_queue()
    if not queue.entries:
        if queue.failed_entries:
            logger.warning(
                "Offline sync has %s archived failure(s) in %s",
                len(queue.failed_entries),
                _get_queue_path(),
            )
        return {"successful": 0, "failed": 0}

    successful_count = 0
    failed_count = 0

    # Process each entry
    entries_to_keep = []
    failed_entries = []

    for original in queue.entries:
        entry = original.model_copy()
        # Check if max retries exceeded
        if entry.retry_count >= settings.offline_sync.max_retry_count:
            logger.warning(
                f"Giving up on {entry.anime_title} ep {entry.episode_number} "
                f"after {entry.retry_count} retries"
            )
            failed_entries.append(entry)
            failed_count += 1
            continue

        # Try to sync
        logger.debug(f"Retrying sync for {entry.anime_title} ep {entry.episode_number}")
        try:
            success = sync_progress_to_anilist(
                entry.anilist_id,
                entry.episode_number,
                0,  # num_episodes: 0 prevents false completion triggers
                entry.anime_title,
                only_advance=True,
            )

            if success:
                logger.info(
                    f"✅ Offline sync successful for {entry.anime_title} ep {entry.episode_number}"
                )
                successful_count += 1

                # Delete local file if sync successful and file cleanup enabled
                if entry.is_local and settings.offline_sync.enable_file_cleanup:
                    try:
                        from services.anime.local_anime_service import LocalAnimeService

                        service = LocalAnimeService()
                        deleted = service.delete_episode(
                            entry.anime_title, entry.episode_number, anilist_id=entry.anilist_id
                        )
                        if deleted:
                            logger.info(
                                f"🗑️  Deleted {entry.anime_title} ep {entry.episode_number} after sync"
                            )
                    except Exception as exc:
                        logger.error(
                            "Failed to delete %s ep %s after offline sync: %r",
                            entry.anime_title,
                            entry.episode_number,
                            exc,
                            exc_info=True,
                        )

                # Don't keep this entry (sync successful)
                continue

            else:
                # Sync failed, increment retry counter and keep entry
                entry.retry_count += 1
                entry.last_error = (
                    "Sync failed (check logs for details). "
                    "Common issues: wrong AniList ID, anime already COMPLETED, "
                    "episode number exceeds total"
                )
                failed_count += 1
                entries_to_keep.append(entry)
                logger.warning(
                    f"❌ Offline sync failed for {entry.anime_title} ep {entry.episode_number} "
                    f"anime_id={entry.anilist_id} "
                    f"(retry {entry.retry_count}/{settings.offline_sync.max_retry_count}). "
                    f"Check logs above for error details."
                )

        except Exception as exc:
            # Exception during sync, increment retry counter
            entry.retry_count += 1
            entry.last_error = str(exc)
            failed_count += 1
            entries_to_keep.append(entry)
            logger.error(
                "❌ Exception during offline sync for %s ep %s (anime_id=%s): %r",
                entry.anime_title,
                entry.episode_number,
                entry.anilist_id,
                exc,
                exc_info=True,
            )

    _merge_retries(queue, entries_to_keep, failed_entries)
    return {"successful": successful_count, "failed": failed_count}


def _merge_retries(
    snapshot: OfflineSyncQueue,
    pending: list[OfflineSyncQueueEntry],
    archived: list[OfflineSyncQueueEntry],
) -> None:
    """Apply retry results only to entries unchanged during the network requests."""
    from services.anime.download_catalog import catalog_lock

    def key(entry: OfflineSyncQueueEntry) -> tuple[int, int]:
        return entry.anilist_id, entry.episode_number

    originals = {key(entry): entry for entry in snapshot.entries}
    retry = {key(entry): entry for entry in pending}
    terminal = {key(entry): entry for entry in archived}
    path = _get_queue_path()
    with catalog_lock(path):
        current = _load_queue()
        retained = []
        for entry in current.entries:
            identity = key(entry)
            if originals.get(identity) != entry:
                retained.append(entry)
            elif identity in retry:
                retained.append(retry[identity])
            elif identity in terminal:
                current.failed_entries.append(terminal[identity])

        if retained or current.failed_entries:
            _save_queue(current.model_copy(update={"entries": retained}))
        else:
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.debug("Failed to delete empty offline sync queue file: {}", exc)
