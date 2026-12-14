"""Command handlers, imported from their modules only when requested."""

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .anilist import anilist_auth, anilist_menu
    from .anime import anime
    from .config import config
    from .manga import manga
    from .sources import manage_sources
    from .update import update

__all__ = ["anime", "anilist_auth", "anilist_menu", "config", "manga", "manage_sources", "update"]

_EXPORTS = {
    "anime": (".anime", "anime"),
    "anilist_auth": (".anilist", "anilist_auth"),
    "anilist_menu": (".anilist", "anilist_menu"),
    "config": (".config", "config"),
    "manga": (".manga", "manga"),
    "manage_sources": (".sources", "manage_sources"),
    "update": (".update", "update"),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attribute_name = _EXPORTS[name]
    except KeyError as exc:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from exc

    value = getattr(import_module(module_name, __name__), attribute_name)
    globals()[name] = value
    return value
