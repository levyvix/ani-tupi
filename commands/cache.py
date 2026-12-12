"""Cache command handler for ani-tupi CLI."""

from __future__ import annotations

from utils.logging import get_logger

logger = get_logger(__name__)


def handle_clear_cache(target) -> None:
    """Clear scraper cache, optionally scoped to a single anime title.

    Args:
        target: ``True`` clears everything; a string clears only that title's
            cache (resolving its AniList id when possible for a precise prefix).
    """
    from services.repository import rep
    from services.repository.episode_cache import cached_anilist_id
    from services.anime.anime_persistence import clear_anilist_mapping
    from utils.cache import clear_cache_all_with_mappings, clear_cache_by_prefix, get_cache

    if target is True:
        clear_cache_all_with_mappings()
        logger.info("✅ Cache completamente limpo!")
        return

    anilist_id = cached_anilist_id(target)
    rep.clear_search_cache(target)
    cache = get_cache()
    cache.delete(f"anilist_id:{target.lower()}")
    cache.delete(f"episodes:{target}")
    cache.delete(f"last-player:{target.strip().casefold()}")
    clear_cache_by_prefix((f"video:{target}:ep:", f"video:{target.lower()}:ep:"))
    if anilist_id:
        cache.delete(f"anilist_meta:{anilist_id}")
        cache.delete(f"episodes:{anilist_id}")
        clear_cache_by_prefix(f"video:{anilist_id}:ep:")
        clear_anilist_mapping(anilist_id)
    logger.info(f"✅ Cache de '{target}' foi limpo!")
