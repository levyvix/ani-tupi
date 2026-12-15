"""Episode repository for managing episode data and caching."""

import re
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, wait
from dataclasses import dataclass
from threading import Event, Lock
from time import monotonic
from typing import Any

from models.anime import EpisodeData
from models.config import settings
from scrapers.core.search_deadline import (
    SearchDeadlineExceeded,
    current_search_deadline,
    use_search_deadline,
)
from services.repository.episode_cache import fetch_episode_batches
from services.repository.source_priority import order_sources, record_source_failure
from services.shared_executors import SCRAPER_POOL, cancel_shared_futures, submit_shared
from utils.logging import get_logger

__all__ = ["EpisodeRepository", "parse_episode_number", "sort_by_priority"]

logger = get_logger(__name__)

EpisodePartialResultsCallback = Callable[[dict[str, Any]], None]

# Poll interval used only when callers provide a cancellation event so a user
# action can interrupt the wait before the episode-search deadline is reached.
_CANCEL_POLL_INTERVAL = 0.05


@dataclass(frozen=True)
class _EpisodeSourceOutcome:
    batches: list
    completed_at: float
    error: Exception | None = None


def sort_by_priority(items: list, priority_order: list[str], source_index: int = 1) -> list:
    """Sort items by source priority.

    Sorts a list of items (tuples or objects with indexed access) by a source's
    priority order. Items with sources not in priority_order are placed last.

    Args:
        items: List of tuples/sequences where source_index indicates the source field
        priority_order: List of source names in priority order (highest first)
        source_index: Index position of the source name in each item (default: 1)

    Returns:
        Sorted list of items, ordered by priority (highest first)

    Example:
        >>> sources = [("url1", "dub"), ("url2", "sub"), ("url3", "dub")]
        >>> priority = ["sub", "dub"]
        >>> sorted_sources = sort_by_priority(sources, priority, source_index=1)
        # Result: [("url2", "sub"), ("url1", "dub"), ("url3", "dub")]
    """
    if not items:
        return []

    def priority_key(item):
        source = item[source_index]
        if source in priority_order:
            return priority_order.index(source)
        return len(priority_order)

    return sorted(items, key=priority_key)


def parse_episode_number(title: str, fallback: int) -> int:
    """Normalize a scraper episode title to its episode number.

    Scrapers expose inconsistent labels ("Episódio 1", "Episodio - Legendado - 1",
    "Ep 1"). The episode number is the last integer in the label; if none is
    present, fall back to the positional index.

    Args:
        title: Raw episode label from a scraper
        fallback: Positional number to use when no digit is found (1-indexed)

    Returns:
        Episode number as int
    """
    numbers = re.findall(r"\d+", title)
    return int(numbers[-1]) if numbers else fallback


class EpisodeRepository:
    """Manages episode lists and episode state for anime.

    Single responsibility: track episode metadata, cache, and state management
    for all registered anime.
    """

    _instance = None
    _initialized = False

    def __new__(cls):
        """Enforce singleton pattern."""
        if not cls._instance:
            cls._instance = super().__new__(cls)
            cls._initialized = False
        return cls._instance

    def __init__(self) -> None:
        """Initialize episode repository (only once)."""
        if EpisodeRepository._initialized:
            return

        self.sources = {}  # Will be injected when needed
        self.anime_episodes_numbers = defaultdict(list)
        self.anime_episodes_urls = defaultdict(list)
        self.anime_episodes_seasons = defaultdict(list)  # Season info for each episode
        self.last_search_failures = defaultdict(list)
        self._failure_lock = Lock()
        self._write_lock = Lock()

        EpisodeRepository._initialized = True

    def set_sources(self, sources: dict) -> None:
        """Set available sources (scrapers). Called during initialization."""
        self.sources = sources

    def add_episode_list(
        self, anime: str, title_list: list[str], url_list: list[str], source: str, season: int = 1
    ) -> None:
        """Add episode list with validation.

        Episode labels are normalized to plain episode numbers (int) so that all
        sources expose a consistent list regardless of their labelling style.

        Args:
            anime: Anime title
            title_list: List of raw episode labels from the scraper
            url_list: List of episode URLs
            source: Plugin source name
            season: Season number (default: 1, inferred from title if not specified)

        Raises:
            ValueError: If title_list and url_list have different lengths.
        """
        if len(title_list) != len(url_list):
            raise ValueError(
                f"Mismatched episodes: {len(title_list)} titles vs {len(url_list)} URLs"
            )

        # Infer season from anime title if not explicitly provided
        if season == 1:  # Only infer if default
            inferred_season = self._infer_season_from_title(anime)
            if inferred_season:
                season = inferred_season

        # Normalize raw labels ("Episódio 1", "Episodio - Legendado - 1") to ints
        valid_episodes = []
        for i, (title, url) in enumerate(zip(title_list, url_list)):
            episode_number = parse_episode_number(title, fallback=i + 1)
            if episode_number > 0:
                valid_episodes.append((episode_number, url))
        if not valid_episodes:
            return

        episode_numbers = [number for number, _ in valid_episodes]
        episode_urls = [url for _, url in valid_episodes]

        # Validate using EpisodeData model
        episode_data = EpisodeData(
            anime_title=anime,
            episode_numbers=episode_numbers,
            episode_urls=episode_urls,
            source=source,
            season=season,
        )

        with self._write_lock:
            # Check if entry for (anime, source) already exists
            existing_index = None
            for i, (_, existing_source) in enumerate(self.anime_episodes_urls[anime]):
                if existing_source == source:
                    existing_index = i
                    break

            if existing_index is not None:
                # Replace existing entry
                self.anime_episodes_numbers[anime][existing_index] = episode_data.episode_numbers
                self.anime_episodes_urls[anime][existing_index] = (
                    episode_data.episode_urls,
                    source,
                )
                self.anime_episodes_seasons[anime][existing_index] = season
            else:
                # Add new entry
                self.anime_episodes_numbers[anime].append(episode_data.episode_numbers)
                self.anime_episodes_urls[anime].append((episode_data.episode_urls, source))
                self.anime_episodes_seasons[anime].append(season)

    @staticmethod
    def _infer_season_from_title(title: str) -> int | None:
        """Infer season number from anime title.

        Detects patterns like "Season 2", "temporada 12", "2nd Season", "7ª".
        Works for any season number 2-99. Returns None for season 1 (default).
        """
        title_lower = title.lower()

        # Patterns to detect season numbers, ordered by specificity
        patterns = [
            r"season\s+(\d+)",  # "Season 2", "season 7"
            r"(\d+)(?:st|nd|rd|th)\s+season",  # "2nd season", "7th season"
            r"season\s+(\d+)(?:st|nd|rd|th)",  # "season 2nd"
            r"temporada\s+(\d+)",  # "temporada 2"
            r"(\d+)º\s+temporada",  # "2º temporada"
            r"(\d+)ª\s+temporada",  # "2ª temporada"
            r"temp\s+(\d+)",  # "temp 2"
            r"\s-\s(\d+)(?:\s|$|[^0-9])",  # " - 2 "
            r"\|\s(\d+)(?:\s|$|[^0-9])",  # "| 2 "
            r"\s([2-9]|[1-9]\d)(?:\s|$)",  # 2-99 at end
        ]

        for pattern in patterns:
            match = re.search(pattern, title_lower)
            if match:
                season_num = int(match.group(1))
                if season_num >= 2:
                    return season_num

        return None  # Default to season 1

    def get_episode_list(self, anime: str, season: int | None = None) -> list[int]:
        """Get episode list for anime (returns longest list if multiple sources).

        Args:
            anime: Anime title
            season: Optional season number to filter by (default: None = all seasons)

        Returns:
            List of episode numbers from source with most episodes (optionally filtered by season)
        """
        episodes = self.anime_episodes_numbers[anime]
        if not episodes:
            return []

        # If season filter requested, find episodes matching that season
        if season is not None:
            seasons = self.anime_episodes_seasons[anime]
            # Find all sources with matching season and pick the longest
            matching_episodes = []
            for i, episode_list in enumerate(episodes):
                source_season = seasons[i] if i < len(seasons) else 1
                if source_season == season:
                    matching_episodes.append(episode_list)

            if not matching_episodes:
                return []  # No episodes for this season
            episode_list = sorted(matching_episodes, key=len)[-1]
            return episode_list
        else:
            # No season filter: return longest list, but drop obvious outliers
            # (e.g. mistaking global post IDs for sequential episode numbers).
            if len(episodes) == 1:
                return episodes[0]
            lengths = sorted(len(episode_list) for episode_list in episodes)
            second_largest = lengths[-2]
            largest = lengths[-1]
            outlier_threshold = max(second_largest * 3, second_largest + 50)
            pool = (
                [episode_list for episode_list in episodes if len(episode_list) < largest]
                if largest > outlier_threshold
                else episodes
            )
            episode_list = sorted(pool, key=lambda number_list: len(number_list))[-1]
            return episode_list

    def get_episode_url_and_source(self, anime: str, episode_num: int) -> tuple[str, str] | None:
        """Get episode URL and source name for a specific episode.

        Respects the priority order configured in settings.

        Args:
            anime: Anime title
            episode_num: Episode number (1-indexed)

        Returns:
            Tuple of (episode_url, source_name) or None if not found
        """
        sources = self.get_all_episode_sources(anime, episode_num)
        return sources[0] if sources else None

    def get_all_episode_sources(self, anime: str, episode_num: int) -> list[tuple[str, str]]:
        """Get all available sources for an episode, sorted by priority.

        Returns all (url, source) pairs for an episode, ordered by configured
        priority. Used for source fallback when playback fails.

        Args:
            anime: Anime title
            episode_num: Episode number (1-indexed)

        Returns:
            List of (url, source) tuples sorted by priority, or empty list if episode not found
        """
        if episode_num < 1:
            return []

        available_sources = []
        for urls, source in self.anime_episodes_urls[anime]:
            if len(urls) >= episode_num:
                available_sources.append((urls[episode_num - 1], source))

        return order_sources(available_sources, anime)

    def save_episode_state(self, anime: str) -> dict:
        """Save the current episode state for an anime.

        Used by source switching to preserve episode data across searches.

        Args:
            anime: Anime title

        Returns:
            Dict with keys 'urls' and 'numbers' containing episode data
        """
        return {
            "urls": list(self.anime_episodes_urls[anime]),
            "numbers": list(self.anime_episodes_numbers[anime]),
        }

    def restore_episode_state(self, anime: str, state: dict) -> None:
        """Restore previously saved episode state for an anime.

        Used by source switching to restore episode data after search.

        Args:
            anime: Anime title
            state: Dict with 'urls' and 'numbers' keys
        """
        self.anime_episodes_urls[anime] = state["urls"]
        self.anime_episodes_numbers[anime] = state["numbers"]

    def load_from_cache(self, anime: str, cache_data) -> None:
        """Populate repository from cached data.

        Cache-first approach: When anime is found in cache, load its data
        directly into the repository without searching scrapers.

        Args:
            anime: Anime title
            cache_data: ScraperCacheData model or dict with keys 'episode_urls' and 'episode_count'
        """
        if not cache_data:
            return

        # Handle both Pydantic models and dicts
        if hasattr(cache_data, "episode_urls"):
            # It's a Pydantic model
            episode_urls = cache_data.episode_urls
        else:
            # It's a dict
            episode_urls = cache_data.get("episode_urls", [])

        if not episode_urls:
            return

        # Generate sequential episode numbers from URL count (1-indexed)
        episode_numbers = list(range(1, len(episode_urls) + 1))

        # Add to repository as if it came from a "cache" source
        self.anime_episodes_numbers[anime].append(episode_numbers)
        self.anime_episodes_urls[anime].append((episode_urls, "cache"))

        # Note: We don't add a "dummy" entry to anime_to_urls here because:
        # 1. It's not a real scraper source - just cached episode data
        # 2. It would appear as "[cached]" in user-facing source lists
        # 3. search_anime() is called later to discover real sources for display

    def get_next_available_episode(self, anime: str, from_episode: int) -> tuple[int, str] | None:
        """Get next available episode from a given episode number.

        Searches all sources for the next available episode after the given one,
        respecting the priority order configured in settings.

        Args:
            anime: Anime title
            from_episode: Episode number to search from (1-indexed)

        Returns:
            Tuple of (episode_number, url) or None if no more episodes
        """
        next_episode = max(1, from_episode) + 1
        source = self.get_episode_url_and_source(anime, next_episode)
        return (next_episode, source[0]) if source else None

    def clear_episode_state(self, anime: str) -> None:
        """Clear episode state for a specific anime.

        Args:
            anime: Anime title
        """
        self.anime_episodes_numbers[anime] = []
        self.anime_episodes_urls[anime] = []
        self.anime_episodes_seasons[anime] = []
        self.last_search_failures[anime] = []

    @classmethod
    def reset_singleton(cls) -> None:
        """Reset singleton instance for testing.

        Use only in test fixtures.
        """
        cls._instance = None

    @staticmethod
    def _fetch_source(
        plugin,
        anime: str,
        url: str,
        params: dict | None,
        anilist_id: int | None,
        deadline: float,
    ) -> _EpisodeSourceOutcome:
        """Fetch one source's episode batches under a cooperative deadline."""
        try:
            with use_search_deadline(deadline):
                batches = fetch_episode_batches(plugin, anime, url, params, anilist_id)
            return _EpisodeSourceOutcome(list(batches or []), monotonic())
        except Exception as exc:
            logger.warning(
                "Failed to load episodes for '%s' from source '%s': %r",
                anime,
                getattr(plugin, "name", "unknown"),
                exc,
                exc_info=True,
            )
            return _EpisodeSourceOutcome([], monotonic(), error=exc)

    def search_episodes(
        self,
        anime: str,
        anime_to_urls: dict,
        source_filter: str | None = None,
        source_entries: list[tuple[str, str, dict]] | None = None,
        anilist_id: int | None = None,
        *,
        on_partial_results: EpisodePartialResultsCallback | None = None,
        cancel_event: Event | None = None,
    ) -> None:
        """Search for episodes from all sources or a specific source.

        Args:
            anime: Anime title to search episodes for
            anime_to_urls: Dict mapping anime titles to (url, source, params) tuples
            source_filter: Optional source name to search only that source (e.g., "animefire")
            source_entries: Optional entries taken from one SearchResults snapshot.
            anilist_id: Optional AniList ID used for cache keys.
            on_partial_results: Optional callback receiving a metadata snapshot as
                each source finishes.
            cancel_event: Optional cooperative cancellation event.
        """
        urls_and_scrapers = (
            list(source_entries) if source_entries is not None else anime_to_urls.get(anime, [])
        )
        self.last_search_failures[anime] = []

        # Filter by source if specified
        if source_filter:
            urls_and_scrapers = [
                (url, source, params)
                for url, source, params in urls_and_scrapers
                if source == source_filter
            ]

        deadline = monotonic() + settings.performance.search_timeout_seconds
        budget = current_search_deadline()
        if budget is not None:
            deadline = min(deadline, budget)

        future_to_source: dict = {}
        futures: list = []
        pending: set = set()
        completed_sources: list[str] = []
        timed_out_sources: list[str] = []
        cancelled_sources: list[str] = []
        failed_sources: list[str] = []

        def record_failure(source_name: str, message: str) -> None:
            with self._failure_lock:
                self.last_search_failures[anime].append((source_name, message))

        def emit_partial_results() -> None:
            if on_partial_results is None:
                return
            metadata = {
                "anime": anime,
                "total_sources": len(future_to_source),
                "completed_sources": list(completed_sources),
                "pending_sources": [
                    future_to_source[future] for future in pending if future in future_to_source
                ],
                "timed_out_sources": list(dict.fromkeys(timed_out_sources)),
                "cancelled_sources": list(dict.fromkeys(cancelled_sources)),
                "failed_sources": list(dict.fromkeys(failed_sources)),
                "episode_count": len(self.get_episode_list(anime)),
            }
            try:
                on_partial_results(metadata)
            except Exception as exc:
                logger.warning(
                    "Partial episode results callback failed for %r: %r",
                    anime,
                    exc,
                    exc_info=True,
                )

        try:
            for url, source, params in urls_and_scrapers:
                # Handle invalid source names (e.g., "animefire, animesdigital")
                actual_source = source

                # If source is not valid, try comma-separated source fallbacks
                if actual_source not in self.sources and "," in actual_source:
                    for candidate_source in actual_source.split(","):
                        candidate_source = candidate_source.strip()
                        if candidate_source in self.sources:
                            actual_source = candidate_source
                            break

                if actual_source not in self.sources:
                    continue

                future = submit_shared(
                    SCRAPER_POOL,
                    self._fetch_source,
                    self.sources[actual_source],
                    anime,
                    url,
                    params,
                    anilist_id,
                    deadline,
                )
                future_to_source[future] = actual_source
                futures.append(future)

            pending = set(future_to_source)
            if not pending:
                return

            cancelled = False
            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    break

                remaining = deadline - monotonic()
                if remaining <= 0:
                    break

                wait_timeout = remaining
                if cancel_event is not None:
                    wait_timeout = min(remaining, _CANCEL_POLL_INTERVAL)

                done, pending = wait(
                    pending,
                    timeout=wait_timeout,
                    return_when=FIRST_COMPLETED,
                )
                if not done:
                    continue

                for future in done:
                    source_name = future_to_source[future]
                    try:
                        outcome = future.result()
                    except Exception as exc:
                        outcome = _EpisodeSourceOutcome([], monotonic(), error=exc)

                    if isinstance(outcome.error, SearchDeadlineExceeded) or (
                        outcome.completed_at >= deadline
                    ):
                        timed_out_sources.append(source_name)
                        record_source_failure(source_name)
                        error_message = str(outcome.error) if outcome.error is not None else ""
                        record_failure(
                            source_name,
                            error_message or "Anime source search deadline exceeded",
                        )
                        continue

                    if outcome.error is not None:
                        failed_sources.append(source_name)
                        record_source_failure(source_name)
                        record_failure(source_name, str(outcome.error))
                        continue

                    try:
                        for batch in outcome.batches:
                            self.add_episode_list(
                                anime,
                                batch.titles,
                                batch.urls,
                                batch.source,
                                batch.season,
                            )
                    except Exception as exc:
                        failed_sources.append(source_name)
                        record_source_failure(source_name)
                        record_failure(source_name, str(exc))
                        logger.warning(
                            "Failed to merge episodes for '%s' from source '%s': %r",
                            anime,
                            source_name,
                            exc,
                            exc_info=True,
                        )
                        continue
                    completed_sources.append(source_name)

                emit_partial_results()

            if pending:
                if cancelled:
                    cancelled_sources.extend(future_to_source[future] for future in pending)
                    logger.info(
                        "Episode search cancelled for '%s'; keeping %d completed source(s)",
                        anime,
                        len(completed_sources),
                    )
                else:
                    pending_timed_out = [future_to_source[future] for future in pending]
                    timed_out_sources.extend(pending_timed_out)
                    for source_name in pending_timed_out:
                        record_source_failure(source_name)
                        record_failure(source_name, "Anime source search deadline exceeded")
                    logger.warning(
                        "Timeout ao carregar episódios de '%s' nas fontes: %s",
                        anime,
                        ", ".join(pending_timed_out),
                    )
                for future in pending:
                    future.cancel()
        finally:
            # Cancel only this call's work; retire the pool if late tasks still
            # run so a stuck source cannot occupy workers needed by new searches.
            cancel_shared_futures(SCRAPER_POOL, futures)

    def get_last_search_failures(self, anime: str) -> list[tuple[str, str]]:
        """Return scraper failures from the most recent episode search for an anime."""
        return list(self.last_search_failures.get(anime, []))

    def get_available_seasons(self, anime: str) -> list[int]:
        """Get available season numbers for an anime (from longest episode list).

        Args:
            anime: Anime title

        Returns:
            Sorted list of available season numbers
        """
        # Get seasons from the longest episode list (most complete source)
        episodes_by_source = self.anime_episodes_seasons[anime]
        if not episodes_by_source:
            return [1]  # Default to season 1 if no info

        # Get the season from the source with most episodes
        episodes_numbers = self.anime_episodes_numbers[anime]
        longest_idx = max(range(len(episodes_numbers)), key=lambda i: len(episodes_numbers[i]))
        season = episodes_by_source[longest_idx] if longest_idx < len(episodes_by_source) else 1

        return [season]  # For now, return single season per source

    def get_episode_list_for_season(self, anime: str, season: int) -> list[int]:
        """Get episode list for a specific season.

        For now, since episodes are organized by source and each source
        returns one season, this returns the full episode list if season matches.

        Args:
            anime: Anime title
            season: Season number

        Returns:
            List of episode numbers for that season, or empty list if not found
        """
        # Get the longest episode list
        episodes = self.anime_episodes_numbers[anime]
        if not episodes:
            return []
        longest_idx = max(range(len(episodes)), key=lambda i: len(episodes[i]))
        longest_episodes = episodes[longest_idx]

        # Check if the season matches
        seasons = self.anime_episodes_seasons[anime]
        source_season = seasons[longest_idx] if longest_idx < len(seasons) else 1

        if source_season == season:
            return longest_episodes
        return []
