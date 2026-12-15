"""Process-wide lazy thread pools shared by search hot paths."""

from __future__ import annotations

import atexit
import threading
from concurrent.futures import ThreadPoolExecutor
from os import cpu_count

from models.config import settings

__all__ = [
    "DISCOVERY_POOL",
    "SCRAPER_POOL",
    "get_shared_executor",
    "shutdown_shared_executors",
]

SCRAPER_POOL = "scrapers"
DISCOVERY_POOL = "discovery"

_DISCOVERY_MAX_WORKERS = 2

_executors: dict[str, ThreadPoolExecutor] = {}
_executors_lock = threading.Lock()


def _configured_max_workers() -> int:
    configured = getattr(settings.performance, "search_max_workers", None)
    if isinstance(configured, int) and configured > 0:
        return configured
    return max(2, min(cpu_count() or 4, 8))


def _pool_max_workers(pool: str) -> int:
    configured = _configured_max_workers()
    if pool == DISCOVERY_POOL:
        return min(configured, _DISCOVERY_MAX_WORKERS)
    return configured


def get_shared_executor(pool: str) -> ThreadPoolExecutor:
    """Return the lazily created executor for ``pool``, creating it once per process."""
    executor = _executors.get(pool)
    if executor is not None:
        return executor

    with _executors_lock:
        executor = _executors.get(pool)
        if executor is None:
            executor = ThreadPoolExecutor(
                max_workers=_pool_max_workers(pool),
                thread_name_prefix=f"ani-tupi-{pool}",
            )
            _executors[pool] = executor
    return executor


def shutdown_shared_executors(*, wait: bool = False) -> None:
    """Shut down every shared pool; safe to call repeatedly, including at exit."""
    with _executors_lock:
        executors = list(_executors.values())
        _executors.clear()
    for executor in executors:
        executor.shutdown(wait=wait, cancel_futures=True)


atexit.register(shutdown_shared_executors)
