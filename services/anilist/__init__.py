"""AniList service exports, imported from their owner module on demand."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .anilist_service import (
        AniListDiscoveryResult,
        auto_discover_anilist_id,
        clear_discovery_cache,
        discover_anilist_info,
        get_anilist_id_from_title,
        get_anilist_id_with_interactive_fallback,
        get_anilist_metadata,
        get_scraper_cache,
        offer_sequel_and_continue,
        set_scraper_cache,
        sync_anilist_progress,
    )
    from .client import AniListClient, get_anilist_client

__all__ = [
    "AniListClient",
    "AniListDiscoveryResult",
    "auto_discover_anilist_id",
    "clear_discovery_cache",
    "discover_anilist_info",
    "get_anilist_client",
    "get_anilist_id_from_title",
    "get_anilist_id_with_interactive_fallback",
    "get_anilist_metadata",
    "get_scraper_cache",
    "offer_sequel_and_continue",
    "set_scraper_cache",
    "sync_anilist_progress",
]

_EXPORTS = {
    "AniListClient": (".client", "AniListClient"),
    "get_anilist_client": (".client", "get_anilist_client"),
    "AniListDiscoveryResult": (".anilist_service", "AniListDiscoveryResult"),
    "auto_discover_anilist_id": (".anilist_service", "auto_discover_anilist_id"),
    "clear_discovery_cache": (".anilist_service", "clear_discovery_cache"),
    "discover_anilist_info": (".anilist_service", "discover_anilist_info"),
    "get_anilist_id_from_title": (".anilist_service", "get_anilist_id_from_title"),
    "get_anilist_id_with_interactive_fallback": (
        ".anilist_service",
        "get_anilist_id_with_interactive_fallback",
    ),
    "get_anilist_metadata": (".anilist_service", "get_anilist_metadata"),
    "get_scraper_cache": (".anilist_service", "get_scraper_cache"),
    "offer_sequel_and_continue": (".anilist_service", "offer_sequel_and_continue"),
    "set_scraper_cache": (".anilist_service", "set_scraper_cache"),
    "sync_anilist_progress": (".anilist_service", "sync_anilist_progress"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name, __name__), attribute_name)
    globals()[name] = value
    return value
