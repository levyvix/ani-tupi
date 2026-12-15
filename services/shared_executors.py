"""Process-wide lazy thread pools shared by search hot paths."""

from __future__ import annotations

import atexit
import threading
import weakref
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from os import cpu_count

from models.config import default_search_max_workers, settings

__all__ = [
    "DISCOVERY_POOL",
    "DUAL_POOL",
    "SCRAPER_POOL",
    "TITLE_RESOLUTION_POOL",
    "cancel_shared_futures",
    "get_shared_executor",
    "retire_shared_executor",
    "shutdown_shared_executors",
    "submit_shared",
]

SCRAPER_POOL = "scrapers"
DISCOVERY_POOL = "discovery"
DUAL_POOL = "dual-search"
TITLE_RESOLUTION_POOL = "title-resolution"

_DISCOVERY_MAX_WORKERS = 2
_TITLE_RESOLUTION_MIN_WORKERS = 4

_executors: dict[str, ThreadPoolExecutor] = {}
_retired_executors: weakref.WeakSet[ThreadPoolExecutor] = weakref.WeakSet()
_executors_lock = threading.Lock()


def _configured_max_workers() -> int:
    configured = getattr(settings.performance, "search_max_workers", None)
    if isinstance(configured, int) and configured > 0:
        return configured
    return default_search_max_workers(cpu_count() or 4)


def _pool_max_workers(pool: str) -> int:
    configured = _configured_max_workers()
    if pool == DISCOVERY_POOL:
        return min(configured, _DISCOVERY_MAX_WORKERS)
    if pool == DUAL_POOL:
        # Dual search always needs room for both concurrent queries even when the
        # global search pool is configured very small.
        return max(2, configured)
    if pool == TITLE_RESOLUTION_POOL:
        # Resolutions run their providers concurrently, and searches may overlap,
        # so keep enough workers to avoid nested starvation on a tiny global pool.
        return max(_TITLE_RESOLUTION_MIN_WORKERS, configured)
    return configured


def _create_executor(pool: str) -> ThreadPoolExecutor:
    # Preserve the historical thread names for observability.
    if pool == DUAL_POOL:
        prefix = DUAL_POOL
    elif pool == TITLE_RESOLUTION_POOL:
        prefix = TITLE_RESOLUTION_POOL
    else:
        prefix = f"ani-tupi-{pool}"
    return ThreadPoolExecutor(
        max_workers=_pool_max_workers(pool),
        thread_name_prefix=prefix,
    )


def _get_or_create_locked(pool: str) -> ThreadPoolExecutor:
    executor = _executors.get(pool)
    if executor is None:
        executor = _create_executor(pool)
        _executors[pool] = executor
    return executor


def get_shared_executor(pool: str) -> ThreadPoolExecutor:
    """Return the lazily created executor for ``pool``, creating it once per process."""
    executor = _executors.get(pool)
    if executor is not None:
        return executor

    with _executors_lock:
        return _get_or_create_locked(pool)


def submit_shared(pool: str, fn, /, *args, **kwargs) -> Future:
    """Submit ``fn`` to the active shared pool for ``pool``.

    Submission is serialized with pool retirement so a concurrent timeout cannot
    shut down an executor between lookup and submission.
    """
    with _executors_lock:
        executor = _get_or_create_locked(pool)
        return executor.submit(fn, *args, **kwargs)


def retire_shared_executor(pool: str) -> ThreadPoolExecutor | None:
    """Detach the active executor for ``pool`` so late work cannot block new calls.

    The retired executor stops accepting new work but keeps running already
    queued tasks, preserving concurrent callers; its threads exit once that
    work finishes. The next call gets a fresh executor lazily.
    """
    with _executors_lock:
        executor = _executors.pop(pool, None)
        if executor is None:
            return None
        _retired_executors.add(executor)
    executor.shutdown(wait=False, cancel_futures=False)
    return executor


def cancel_shared_futures(pool: str, futures: Iterable[Future]) -> bool:
    """Cancel not-started work and retire the pool if abandoned tasks still run.

    ``Future.cancel()`` cannot interrupt a task already executing. When that
    happens, the shared pool would stay occupied by late work from a timed-out
    or cancelled call, so it is retired to isolate subsequent calls.
    """
    still_running = False
    for future in futures:
        if future.done():
            continue
        if not future.cancel() and not future.done():
            still_running = True
    if still_running:
        retire_shared_executor(pool)
    return still_running


def shutdown_shared_executors(*, wait: bool = False) -> None:
    """Shut down every shared pool; safe to call repeatedly, including at exit."""
    with _executors_lock:
        executors = list(_executors.values()) + list(_retired_executors)
        _executors.clear()
        _retired_executors.clear()
    for executor in executors:
        executor.shutdown(wait=wait, cancel_futures=True)


atexit.register(shutdown_shared_executors)
