"""Business logic services grouped by domain.

Subpackages are intentionally imported on demand. Importing one focused
service must not initialize unrelated domains such as manga or AniList.
"""

__all__ = ["anime", "anilist", "repository", "manga", "core"]
