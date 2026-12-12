"""Utilities and helper functions, imported only when requested.

Keeping this package initializer lightweight matters because every
``utils.*`` import executes it. In particular, logging and title helpers
should not load the cache and MPV integration as a side effect.
"""

from importlib import import_module
from typing import TYPE_CHECKING, Any

__all__ = [
    "cache",
    "video_player",
    "VideoPlaybackResult",
    "play_episode",
    "play_video",
    "is_even",
]

_MODULE_EXPORTS = {"cache", "video_player"}
_VIDEO_PLAYER_EXPORTS = {"VideoPlaybackResult", "play_episode", "play_video"}
_PARITY_EXPORTS = {"is_even"}

if TYPE_CHECKING:
    from utils import cache, video_player
    from utils.parity import is_even
    from utils.video_player import VideoPlaybackResult, play_episode, play_video


def __getattr__(name: str) -> Any:
    if name in _MODULE_EXPORTS:
        value = import_module(f".{name}", __name__)
    elif name in _VIDEO_PLAYER_EXPORTS:
        value = getattr(import_module(".video_player", __name__), name)
    elif name in _PARITY_EXPORTS:
        value = getattr(import_module(".parity", __name__), name)
    else:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    globals()[name] = value
    return value
