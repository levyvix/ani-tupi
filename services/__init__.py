"""Business logic services grouped by domain.

Subpackages are intentionally imported on demand. Importing one focused
service must not initialize unrelated domains such as manga or AniList.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from . import anime, anilist, core, manga, repository

__all__ = ["anime", "anilist", "repository", "manga", "core"]
