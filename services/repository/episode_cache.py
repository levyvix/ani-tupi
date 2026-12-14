"""Optional cache of complete episode batches, scoped to the scraper request."""

import hashlib
import json

from models.anime import ScrapedEpisodes
from models.config import settings
from utils.cache import clear_cache_by_prefix, get_cache
from utils.logging import get_logger

__all__ = [
    "cached_anilist_id",
    "episode_ttl",
    "fetch_episode_batches",
    "clear_episode_cache",
    "ttl_for_status",
]

logger = get_logger(__name__)


def cached_anilist_id(title: str) -> int | None:
    """Use an existing mapping without making an API call for a cache key."""
    matches = get_cache().get(f"anilist_id:{title.lower()}")
    if isinstance(matches, list) and matches and isinstance(matches[0], dict):
        return matches[0].get("anilist_id")
    return None


def _batch_prefix(title: str) -> str:
    return f"episodes:batches:{hashlib.sha256(title.strip().casefold().encode()).hexdigest()}:"


def clear_episode_cache(title: str) -> None:
    clear_cache_by_prefix(_batch_prefix(title))


def ttl_for_status(status: str | None) -> int:
    if status == "FINISHED":
        return settings.cache.finished_episodes_cache_ttl_seconds
    return settings.cache.episodes_cache_ttl_seconds


def episode_ttl(anilist_id: int | None) -> int:
    if anilist_id:
        metadata = get_cache().get(f"anilist_meta:{anilist_id}")
        status = (
            metadata.get("status")
            if isinstance(metadata, dict)
            else getattr(metadata, "status", None)
        )
        return ttl_for_status(status)
    return ttl_for_status(None)


def fetch_episode_batches(
    plugin, anime: str, url: str, params: dict | None, anilist_id: int | None
) -> list[ScrapedEpisodes]:
    if not settings.cache.episodes_cache_enabled:
        return plugin.search_episodes(anime, url, params)

    key = None
    try:
        anilist_id = anilist_id or cached_anilist_id(anime)
        request = json.dumps([anilist_id, plugin.name, url, params], sort_keys=True)
        digest = hashlib.sha256(request.encode()).hexdigest()
        key = f"{_batch_prefix(anime)}{digest}"
        cached = get_cache().get(key)
        if cached and isinstance(cached, list):
            return [ScrapedEpisodes.model_validate(batch) for batch in cached]
    except Exception as exc:
        logger.warning(
            "Ignoring invalid episode cache for '%s' (%s): %r",
            anime,
            getattr(plugin, "name", "unknown"),
            exc,
            exc_info=True,
        )

    batches = plugin.search_episodes(anime, url, params)
    if key and batches:
        try:
            if all(batch.urls and len(batch.urls) == len(batch.titles) for batch in batches):
                get_cache().set(
                    key, [batch.model_dump() for batch in batches], ttl=episode_ttl(anilist_id)
                )
        except Exception as exc:
            logger.warning(
                "Cannot cache episode batches for '%s' (%s): %r",
                anime,
                getattr(plugin, "name", "unknown"),
                exc,
                exc_info=True,
            )
    return batches
