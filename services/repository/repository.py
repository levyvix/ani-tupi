"""Repository aggregator for anime search, episodes, and playback.

Coordinates between specialized repositories:
- SearchRepository: anime search and deduplication
- EpisodeRepository: episode management and source selection
- PlaybackCoordinator: video extraction from sources (imported lazily to
  avoid a cycle, since playback_service imports this package)
"""

from services.repository.search_repository import SearchRepository
from services.repository.episode_repository import EpisodeRepository
from models.anime import SearchResults
from utils.logging import get_logger

__all__ = ["Repository", "rep"]

logger = get_logger(__name__)


class Repository:
    """Central repository aggregating specialized data storage.

    Coordinates between SearchRepository, EpisodeRepository, and PlaybackCoordinator
    to provide unified interface for anime search, episode management, and playback.
    """

    _instance = None
    _initialized = False

    def __new__(cls):
        if not Repository._instance:
            Repository._instance = super().__new__(cls)
            Repository._initialized = False
        return Repository._instance

    def __init__(self) -> None:
        # Only initialize once
        if Repository._initialized:
            return

        self._search_repo = SearchRepository()
        self._episode_repo = EpisodeRepository()
        self._playback_coordinator = None

        Repository._initialized = True

    @classmethod
    def reset_singleton(cls) -> None:
        """Reset singleton instance for testing."""
        cls._instance = None
        cls._initialized = False
        SearchRepository.reset_singleton()
        EpisodeRepository.reset_singleton()

    def _ensure_coordinator(self):
        """Return the playback coordinator, creating it on first use.

        Imported here rather than at module level: ``playback_service`` imports
        this package, so a top-level import would close an import cycle.
        """
        if self._playback_coordinator is None:
            from services.anime.playback_service import PlaybackCoordinator

            self._playback_coordinator = PlaybackCoordinator(self._search_repo.sources)
        return self._playback_coordinator

    # Registration & Sources
    def register(self, plugin) -> None:
        """Register a scraper plugin."""
        self._search_repo.register(plugin)
        self._episode_repo.set_sources(self._search_repo.sources)
        # PlaybackCoordinator keeps a reference to this shared sources dict and
        # is imported lazily; creating it on first playback avoids importing
        # the playback stack for search, listing or cached flows.
        self.sources = self._search_repo.sources

    def get_active_sources(self) -> list[str]:
        """Get list of currently registered plugin names."""
        return self._search_repo.get_active_sources()

    # Search Methods
    def clear_search_results(self) -> None:
        """Clear all search results."""
        self._search_repo.clear_search_results()

    def clear_search_cache(self, query: str) -> bool:
        """Remove cached search results for one query."""
        return self._search_repo.clear_search_cache(query)

    def search_anime(
        self,
        query: str,
        verbose: bool = True,
        on_partial_results=None,
        cancel_event=None,
    ):
        """Search for anime across all registered sources."""
        if on_partial_results is None and cancel_event is None:
            return self._search_repo.search_anime(query, verbose)
        return self._search_repo.search_anime(
            query,
            verbose,
            on_partial_results=on_partial_results,
            cancel_event=cancel_event,
        )

    def search_anime_with_word_limit(
        self,
        query: str,
        word_limit: int,
        verbose: bool = True,
        on_partial_results=None,
        cancel_event=None,
    ):
        """Search anime with a word limit."""
        if on_partial_results is None and cancel_event is None:
            return self._search_repo.search_anime_with_word_limit(query, word_limit, verbose)
        return self._search_repo.search_anime_with_word_limit(
            query,
            word_limit,
            verbose,
            on_partial_results=on_partial_results,
            cancel_event=cancel_event,
        )

    def get_search_metadata(self, search_results: SearchResults | None = None):
        """Get metadata about the last search."""
        return self._search_repo.get_search_metadata(search_results)

    def add_anime(self, title: str, url: str, source: str, params=None) -> None:
        """Add anime with deduplication."""
        self._search_repo.add_anime(title, url, source, params)

    def get_anime_titles(
        self,
        filter_by_query: str | None = None,
        min_score: int | None = None,
        search_results: SearchResults | None = None,
    ) -> list[str]:
        """Get anime titles."""
        return self._search_repo.get_anime_titles(filter_by_query, min_score, search_results)

    def get_anime_titles_with_sources(
        self,
        filter_by_query: str | None = None,
        original_query: str | None = None,
        anilist_results: list | None = None,
        search_results: SearchResults | None = None,
    ) -> list[str]:
        """Get anime titles with sources."""
        return self._search_repo.get_anime_titles_with_sources(
            filter_by_query, original_query, anilist_results, search_results
        )

    # Episode Methods
    def add_episode_list(
        self,
        anime: str,
        title_list: list[str],
        url_list: list[str],
        source: str,
        season: int = 1,
    ) -> None:
        """Add episode list.

        Args:
            anime: Anime title
            title_list: List of episode titles
            url_list: List of episode URLs
            source: Plugin source name
            season: Season number (default: 1, inferred from title if not specified)
        """
        # EpisodeRepository owns season inference so there is one implementation.
        self._episode_repo.add_episode_list(anime, title_list, url_list, source, season)

    def get_episode_list(self, anime: str, season: int | None = None) -> list[int]:
        """Get episode list for anime, optionally filtered by season.

        Args:
            anime: Anime title
            season: Optional season number to filter by

        Returns:
            List of episode numbers
        """
        return self._episode_repo.get_episode_list(anime, season)

    def get_available_seasons(self, anime: str) -> list[int]:
        """Get available seasons for an anime.

        Args:
            anime: Anime title

        Returns:
            List of available season numbers
        """
        return self._episode_repo.get_available_seasons(anime)

    def get_episode_list_for_season(self, anime: str, season: int) -> list[int]:
        """Get episode list for a specific season.

        Args:
            anime: Anime title
            season: Season number

        Returns:
            List of episode numbers for that season
        """
        return self._episode_repo.get_episode_list_for_season(anime, season)

    def save_episode_state(self, anime: str) -> dict:
        """Save episode state."""
        return self._episode_repo.save_episode_state(anime)

    def restore_episode_state(self, anime: str, state: dict) -> None:
        """Restore episode state."""
        self._episode_repo.restore_episode_state(anime, state)

    def load_from_cache(self, anime: str, cache_data) -> None:
        """Load episodes from cache."""
        self._episode_repo.load_from_cache(anime, cache_data)

    def get_episode_url_and_source(self, anime: str, episode_num: int) -> tuple[str, str] | None:
        """Get episode URL and source."""
        return self._episode_repo.get_episode_url_and_source(anime, episode_num)

    def get_all_episode_sources(self, anime: str, episode_num: int) -> list[tuple[str, str]]:
        """Get all episode sources sorted by priority."""
        return self._episode_repo.get_all_episode_sources(anime, episode_num)

    def get_next_available_episode(self, anime: str, from_episode: int) -> tuple[int, str] | None:
        """Get next available episode."""
        return self._episode_repo.get_next_available_episode(anime, from_episode)

    def search_episodes(
        self,
        anime: str,
        source_filter: str | None = None,
        search_results: SearchResults | None = None,
        anilist_id: int | None = None,
        *,
        on_partial_results=None,
        cancel_event=None,
    ) -> None:
        """Search for episodes using one search snapshot or the legacy view."""
        source_entries = (
            search_results.get_sources_for_title(anime) if search_results is not None else None
        )
        self._episode_repo.search_episodes(
            anime,
            self._search_repo.anime_to_urls,
            source_filter,
            source_entries,
            anilist_id,
            on_partial_results=on_partial_results,
            cancel_event=cancel_event,
        )

    # Playback Methods
    def _detect_source_from_url(self, url: str) -> str | None:
        """Detect source from URL."""
        return self._ensure_coordinator()._detect_source_from_url(url)

    def prefetch_episode(self, anime: str, episode: int, source: str) -> None:
        """Resolve only the current provider's next page when available."""
        for page, provider in self.get_all_episode_sources(anime, episode):
            if provider == source:
                self._ensure_coordinator().prefetch(page, source)
                break

    def search_player(self, anime: str, episode_num: int) -> str | None:
        """Search for video URL."""
        coordinator = self._ensure_coordinator()

        selected_urls = []
        for urls, source in self._episode_repo.anime_episodes_urls[anime]:
            if len(urls) >= episode_num and source != "cache":
                selected_urls.append((urls[episode_num - 1], source))

        return coordinator.search_player(selected_urls, anime, episode_num)

    def search_player_from_page(self, page_url: str, source_name: str) -> list[str]:
        """Extract candidate video URLs from an episode page."""
        return self._ensure_coordinator().search_player_from_page(page_url, source_name)

    def search_homepage_incremental(self, source_name: str, title: str) -> list[dict]:
        """Find freshly-released episodes for ``title`` on a source's homepage.

        Routes through the registered plugin instead of importing it directly,
        keeping the service layer decoupled from concrete scrapers. Returns an
        empty list if the source is unavailable or does not support homepage
        incremental search.
        """
        plugin = self._search_repo.sources.get(source_name)
        if plugin is None or not hasattr(plugin, "search_homepage_incremental"):
            logger.warning(f"Source '{source_name}' unavailable for homepage incremental search")
            return []
        return plugin.search_homepage_incremental(title)

    # Data access (for backward compatibility)
    @property
    def anime_to_urls(self):
        """Search repo anime_to_urls."""
        return self._search_repo.anime_to_urls

    @property
    def anime_episodes_numbers(self):
        """Episode repo anime_episodes_numbers."""
        return self._episode_repo.anime_episodes_numbers

    @property
    def anime_episodes_urls(self):
        """Episode repo anime_episodes_urls."""
        return self._episode_repo.anime_episodes_urls

    @property
    def sources(self):
        """Registered sources."""
        return self._search_repo.sources

    @sources.setter
    def sources(self, value):
        """Set sources."""
        self._search_repo.sources = value
        self._episode_repo.sources = value

    @property
    def norm_titles(self):
        """Normalized titles."""
        return self._search_repo.norm_titles

    @property
    def anime_to_anilist_id(self):
        """Anime to AniList ID mapping."""
        if self._search_repo.sources:
            self._ensure_coordinator()
        if self._playback_coordinator:
            return self._playback_coordinator.anime_to_anilist_id
        return {}

    @anime_to_anilist_id.setter
    def anime_to_anilist_id(self, value):
        """Set anime to AniList ID mapping."""
        if self._search_repo.sources:
            self._ensure_coordinator()
        if self._playback_coordinator:
            self._playback_coordinator.anime_to_anilist_id = value

    # Legacy internal methods (kept for compatibility)
    def _build_search_results(self, query: str):
        """Build search results."""
        return self._search_repo._build_search_results(query)

    def _search_with_incremental_results(
        self,
        query: str,
        verbose: bool = True,
        on_partial_results=None,
        cancel_event=None,
    ) -> None:
        """Search with incremental results."""
        if on_partial_results is None and cancel_event is None:
            self._search_repo._search_with_incremental_results(query, verbose)
            return
        self._search_repo._search_with_incremental_results(
            query,
            verbose,
            on_partial_results=on_partial_results,
            cancel_event=cancel_event,
        )


# Global singleton instance
rep = Repository()
