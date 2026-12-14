"""Best-effort source preferences shared by search and playback."""

import time
from typing import TypeVar

from models.config import settings
from utils.cache import get_cache
from utils.logging import get_logger

__all__ = ["record_playback", "record_source_failure", "order_sources"]

logger = get_logger(__name__)
_Entry = TypeVar("_Entry", bound=tuple)


def _preferred_key(anime: str) -> str:
    # Keep season and language qualifiers, unlike search deduplication.
    return f"last-player:{anime.strip().casefold()}"


def _cooldown_key(source: str) -> str:
    return f"source-cooldown:{source}"


def record_source_failure(source: str) -> None:
    """Keep a failed provider available for fallback, behind healthy ones."""
    ttl = settings.performance.source_cooldown_seconds
    if ttl:
        try:
            get_cache().set(_cooldown_key(source), time.time() + ttl, ttl=ttl)
        except Exception as exc:
            logger.debug("Cannot save source cooldown for %s: %r", source, exc, exc_info=True)


def record_playback(anime: str, source: str, *, successful: bool) -> None:
    if not source or source in {"cache", "unknown", "local"}:
        return
    if not successful:
        record_source_failure(source)
        return
    try:
        cache = get_cache()
        cache.delete(_cooldown_key(source))
        cache.set(_preferred_key(anime), source, ttl=settings.performance.default_ttl_hours * 3600)
    except Exception as exc:
        logger.debug(
            "Cannot save playback preference for %s (%s): %r",
            anime,
            source,
            exc,
            exc_info=True,
        )


def order_sources(
    entries: list[_Entry], anime: str, *, priority: list[str] | None = None
) -> list[_Entry]:
    """Stable ordering of (url, source, ...) entries, retaining all fallbacks."""
    if len(entries) < 2:
        return list(entries)
    if priority is None:
        priority = settings.plugins.priority_order
    ranks = {name: index for index, name in enumerate(priority)}
    preferred = None
    cooling = set()
    try:
        cache = get_cache()
        preferred = cache.get(_preferred_key(anime))
        if settings.performance.source_cooldown_seconds:
            now = time.time()
            for source in {entry[1] for entry in entries}:
                until = cache.get(_cooldown_key(source))
                if isinstance(until, (int, float)) and until > now:
                    cooling.add(source)
    except Exception as exc:
        logger.debug("Cannot read source preferences for %s: %r", anime, exc, exc_info=True)
    return sorted(
        entries,
        key=lambda entry: (
            entry[1] in cooling,
            entry[1] != preferred,
            ranks.get(entry[1], len(ranks)),
        ),
    )
