"""Immutable playback context and result models."""

from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "EpisodePlaybackResult",
    "PlaybackContext",
]


@dataclass(frozen=True)
class PlaybackContext:
    """Immutable context for anime playback session.

    Attributes:
        anime_title: Selected anime title
        episode_idx: Current episode index (0-indexed)
        source: Video source/scraper name
        anilist_id: AniList ID if discovered
        anilist_title: Formatted AniList title if found
        total_episodes_anilist: Total episodes from AniList
        num_episodes: Total episodes from scraper
        episode_list: List of episode strings for menu display
    """

    anime_title: str
    episode_idx: int
    source: str | None
    anilist_id: int | None
    anilist_title: str | None
    total_episodes_anilist: int | None
    num_episodes: int
    episode_list: tuple[str, ...]


@dataclass(frozen=True)
class EpisodePlaybackResult:
    """Immutable result from episode video URL extraction.

    Attributes:
        player_url: Video URL for playback
        source: Source that provided the video
        success: Whether video URL was found
        error_message: Error message if failed
    """

    player_url: str | None
    source: str | None
    success: bool
    error_message: str | None
    is_local: bool = False
    file_path: Path | None = None

    def resolve_candidate(self, url: str, source: str) -> list[str]:
        """Pass through an already resolved stream and resolve other pages on demand."""
        if url == self.player_url:
            return [url]
        from services.anime import playback_service

        return playback_service.rep.search_player_from_page(url, source)
