"""Unified manga service with multi-source support and utilities.

Provides:
- UnifiedMangaService: Multi-source manga service with plugin support
- MangaHistory: Reading progress persistence
- DownloadedChaptersTracker: Download tracking and metadata
- Custom exceptions: MangaError, MangaNotFoundError, etc.
- handle_anilist_list: unified AniList manga list handler

This module consolidates both the legacy MangaDex-specific service
and the new multi-source unified service into a single source of truth.
"""

import itertools
import json
from collections import OrderedDict
from collections.abc import Callable

from manga_scrapers.loader import load_manga_plugins
from models.config import MangaSettings, get_data_path
from models.models import ChapterData, MangaMetadata, MangaStatus
from services.anilist.client import anilist_client
from utils.title_normalization import normalize_title_for_dedup
from services.core import ui_bridge
from utils.logging import get_logger
from services.manga.manga_errors import MangaDexError, MangaError, MangaNotFoundError
from services.manga.manga_persistence import DownloadedChaptersTracker, MangaHistory

__all__ = [
    "DownloadedChaptersTracker",
    "MangaDexError",
    "MangaError",
    "MangaHistory",
    "MangaNotFoundError",
    "UnifiedMangaService",
    "handle_anilist_list",
]

logger = get_logger(__name__)

_STATUS_MAP = {
    "ongoing": MangaStatus.ONGOING,
    "completed": MangaStatus.COMPLETED,
    "hiatus": MangaStatus.HIATUS,
    "cancelled": MangaStatus.CANCELLED,
}


class UnifiedMangaService:
    """Unified manga service supporting multiple sources.

    Orchestrates multiple manga scraper plugins and provides a clean interface
    for the manga CLI.
    """

    def __init__(self, config: MangaSettings):
        """Initialize service with config and load plugins."""
        self.config = config

        # Load all available manga scraper plugins
        self.plugins = load_manga_plugins()

        if not self.plugins:
            raise RuntimeError("Nenhum plugin de mangá disponível")

        # Default source (prioritize MugiwarasOficial for Brazilian Portuguese, MangaDex as fallback)
        self.current_source = self._determine_default_source()

        # Path to manga plugin metadata
        self.metadata_file = get_data_path() / "manga_plugin_metadata.json"
        self._load_metadata()

        # Track the last source where a manga was found (for search results)
        self.last_found_source: str | None = None

    def _load_metadata(self) -> None:
        """Load manga plugin metadata from file.

        Metadata maps manga_id to which plugin has it (e.g., {"manga-id": "mugiwaras"})
        This allows us to remember which plugin a manga was found in.
        Uses OrderedDict to implement LRU behavior.
        """
        self.manga_plugin_map: OrderedDict[str, str] = OrderedDict()
        if self.metadata_file.exists():
            try:
                with open(self.metadata_file) as f:
                    data = json.load(f)
                    # Load into OrderedDict, limiting to 1000 most recent
                    # Assuming the file stores them in some order, or just take first 1000
                    # For LRU, we want the most recent ones.
                    for k, v in itertools.islice(data.items(), 1000):
                        self.manga_plugin_map[k] = v
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                logger.warning(
                    "Failed to load manga plugin metadata from %s: %r",
                    self.metadata_file,
                    exc,
                    exc_info=True,
                )
                self.manga_plugin_map = OrderedDict()

    def _save_metadata(self) -> None:
        """Save manga plugin metadata to file."""
        try:
            self.metadata_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.metadata_file, "w") as f:
                # Save all entries from current in-memory map
                json.dump(dict(self.manga_plugin_map), f, indent=2)
        except (OSError, TypeError, ValueError) as exc:
            logger.warning(
                "Failed to save manga plugin metadata to %s: %r",
                self.metadata_file,
                exc,
                exc_info=True,
            )

    def _record_manga_in_plugin(self, manga_id: str, plugin_name: str) -> None:
        """Record which plugin a manga was found in with LRU eviction."""
        if manga_id in self.manga_plugin_map:
            # Move to end (most recent)
            self.manga_plugin_map.move_to_end(manga_id)

        self.manga_plugin_map[manga_id] = plugin_name

        # Evict oldest if limit exceeded (1000 entries)
        if len(self.manga_plugin_map) > 1000:
            self.manga_plugin_map.popitem(last=False)

        self._save_metadata()

    def _get_known_plugin_for_manga(self, manga_id: str) -> str | None:
        """Get the plugin where a manga was previously found, updating LRU."""
        if manga_id in self.manga_plugin_map:
            # Move to end (most recent)
            self.manga_plugin_map.move_to_end(manga_id)
            return self.manga_plugin_map[manga_id]
        return None

    def _determine_default_source(self) -> str:
        """Determine default source: preferred order, then any available."""
        # Use configured preferred sources
        source_priority = self.config.preferred_sources

        # Try sources in priority order
        for source in source_priority:
            if source in self.plugins:
                return source

        # Fallback to any available source
        available_sources = list(self.plugins.keys())
        if available_sources:
            return available_sources[0]

        # This should not happen due to the check in __init__
        raise RuntimeError("Nenhum plugin de mangá disponível")

    def _get_fallback_source(self, failed_source: str) -> str | None:
        """Get a fallback source when the current source fails."""
        # Use configured preferred sources for fallback logic
        preferred_sources = self.config.preferred_sources

        # Try other preferred sources first
        for source in preferred_sources:
            if source != failed_source and source in self.plugins:
                return source

        # Try any other available source
        for source in self.plugins:
            if source != failed_source:
                return source

        return None

    def get_available_sources(self) -> list[str]:
        """Get list of available manga sources."""
        return list(self.plugins.keys())

    def set_source(self, source: str) -> bool:
        """Set the current manga source. Returns False if not found."""
        if source in self.plugins:
            self.current_source = source
            return True
        return False

    def _record_and_return(
        self, results: list[MangaMetadata], source_name: str
    ) -> list[MangaMetadata]:
        for result in results:
            self._record_manga_in_plugin(result.id, source_name)
        self.last_found_source = source_name
        return results

    def search_manga(self, query: str, source: str | None = None) -> list[MangaMetadata]:
        """Search for manga by title.

        When a specific ``source`` is requested, only that source is queried.
        Otherwise every available source is searched and results are merged by
        normalized title — each merged manga keeps a ``sources`` map of
        source -> id, so the UI can show "Title [source1, source2]".
        """
        source_name = source or self.current_source

        if source_name not in self.plugins:
            raise ValueError(f"Fonte '{source_name}' não disponível")

        # Specific source requested: query only that one (no merging).
        if source is not None:
            try:
                results = self._search_manga_from_source(query, source_name)
            except Exception as exc:
                logger.warning(
                    "Falha ao buscar mangá em %s para %r: %r",
                    source_name,
                    query,
                    exc,
                    exc_info=True,
                )
                raise ValueError(f"Falha ao buscar em {source_name}: {exc}") from exc
            return self._record_and_return(results, source_name) if results else []

        return self._search_all_sources(query, primary=source_name)

    def _search_all_sources(self, query: str, primary: str) -> list[MangaMetadata]:
        """Search every source and merge results by normalized title."""
        # Search primary source first so its id/source wins ties.
        search_order = [primary] + [s for s in self.plugins if s != primary]

        merged: dict[str, MangaMetadata] = {}
        for src in search_order:
            try:
                results = self._search_manga_from_source(query, src)
            except Exception as exc:
                logger.warning(
                    "⚠️  Falha na fonte %s para %r: %r",
                    src,
                    query,
                    exc,
                    exc_info=True,
                )
                continue
            if not results:
                continue
            logger.info(f"✓ Encontrados {len(results)} resultado(s) em {src}")
            for manga in results:
                self._record_manga_in_plugin(manga.id, src)
                norm = normalize_title_for_dedup(manga.title) or manga.title.lower()
                existing = merged.get(norm)
                if existing is not None:
                    existing.sources.setdefault(src, manga.id)
                else:
                    manga.sources = {src: manga.id}
                    merged[norm] = manga

        results = list(merged.values())
        self.last_found_source = primary if results else None
        return results

    def _search_manga_from_source(self, query: str, source_name: str) -> list[MangaMetadata]:
        """Search for manga from a specific source."""
        plugin = self.plugins[source_name]
        raw_results = plugin.search_manga(query)

        # Convert plugin results to MangaMetadata objects
        results = []
        for item in raw_results:
            try:
                # Normalize status
                status_str = item.get("status", "ongoing").lower()
                status = _STATUS_MAP.get(status_str, MangaStatus.ONGOING)

                manga = MangaMetadata(
                    id=item["id"],
                    title=item["title"],
                    description=item.get("description"),
                    status=status,
                    year=item.get("year"),
                    tags=item.get("tags", []),
                )
                results.append(manga)
            except (KeyError, ValueError):
                continue

        return results

    def get_chapters(
        self, manga_id: str, manga_url: str | None = None, source: str | None = None
    ) -> list[ChapterData]:
        """Fetch chapters, trying known source from metadata then fallbacks."""
        source_name = source or self.current_source

        if source_name not in self.plugins:
            raise ValueError(f"Fonte '{source_name}' não disponível")

        # Try primary source
        try:
            return self._get_chapters_from_source(manga_id, manga_url, source_name)
        except Exception as exc:
            logger.warning(
                "Falha ao buscar capítulos em %s para mangá %s: %r",
                source_name,
                manga_id,
                exc,
                exc_info=True,
            )
            # If specific source requested, don't try others
            if source is not None:
                raise ValueError(f"Falha ao buscar capítulos em {source_name}: {exc}") from exc

            # Try known plugin for this manga from metadata
            known_source = self._get_known_plugin_for_manga(manga_id)
            if known_source and known_source != source_name:
                try:
                    logger.info(
                        f"⚠️  Falha em {source_name}, tentando fonte conhecida {known_source}..."
                    )
                    return self._get_chapters_from_source(manga_id, manga_url, known_source)
                except Exception as known_error:
                    logger.warning(
                        "Falha ao buscar capítulos na fonte conhecida %s para mangá %s: %r",
                        known_source,
                        manga_id,
                        known_error,
                        exc_info=True,
                    )

            # Try other fallback sources
            fallback_source = self._get_fallback_source(source_name)
            if fallback_source:
                logger.info(f"⚠️  Tentando fallback {fallback_source}...")
                try:
                    return self._get_chapters_from_source(manga_id, None, fallback_source)
                except Exception as fallback_error:
                    logger.warning(
                        "⚠️  Falha no fallback %s para mangá %s: %r",
                        fallback_source,
                        manga_id,
                        fallback_error,
                        exc_info=True,
                    )

            # Re-raise the original error
            raise

    def _get_chapters_from_source(
        self, manga_id: str, manga_url: str | None, source_name: str
    ) -> list[ChapterData]:
        """Get chapters from a specific source. URLs must be populated by plugin."""
        plugin = self.plugins[source_name]

        # Some plugins need the URL, others just the ID
        if manga_url is None:
            # Local import avoids a package-init import cycle
            # (services.manga.__init__ -> download -> manga_service).
            from services.manga.reading_service import build_manga_url

            manga_url = build_manga_url(source_name, manga_id) or ""

        raw_chapters = plugin.get_chapters(manga_id, manga_url)

        # Convert plugin results to ChapterData objects
        chapters = []
        for item in raw_chapters:
            try:
                # Validate URL is populated by plugin
                url = item.get("url")
                if not url:
                    logger.info(f"⚠️  Capítulo {item['id']} de {source_name} sem URL extraída")

                chapter = ChapterData(
                    id=item["id"],
                    number=item["number"],
                    title=item.get("title"),
                    url=url,  # Store chapter URL from plugin if available
                    language=source_name,  # Use source as language for now
                    published_at=None,  # Not all sources provide this
                    scanlation_group=None,  # Not all sources provide this
                )
                chapters.append(chapter)
            except (KeyError, ValueError):
                continue

        return chapters

    def get_chapter_pages(
        self, chapter_id: str, chapter_url: str | None = None, source: str | None = None
    ) -> list[str]:
        """Fetch image URLs for a chapter."""
        source_name = source or self.current_source

        if source_name not in self.plugins:
            raise ValueError(f"Fonte '{source_name}' não disponível")

        plugin = self.plugins[source_name]

        # Some plugins need the URL, others just the ID
        if chapter_url is None or chapter_url == "":
            if source_name == "mangadex":
                chapter_url = f"https://mangadex.org/chapter/{chapter_id}"
            # For other sources like mangalivre, mugiwaras that need URL,
            # pass empty string only if URL construction isn't available
            # Let plugin handle empty URL gracefully

        return plugin.get_chapter_pages(chapter_id, chapter_url or "")

    def check_manga_available(self, manga_title: str, source: str | None = None) -> bool:
        """Quick check if a manga is available in a source."""
        source_name = source or self.current_source

        if source_name not in self.plugins:
            return False

        try:
            results = self._search_manga_from_source(manga_title, source_name)
            return len(results) > 0
        except Exception as exc:
            logger.debug(
                "Falha ao verificar disponibilidade de %r em %s: %r",
                manga_title,
                source_name,
                exc,
                exc_info=True,
            )
            return False

    def get_available_sources_for_manga(self, manga_title: str) -> list[str]:
        """Get list of sources that have a specific manga."""
        available = []
        for source in self.plugins:
            if self.check_manga_available(manga_title, source):
                available.append(source)
        return available


# === Listas do AniList ===


# Status configuration: (anilist_status, loading_message, empty_message, menu_title)
LIST_CONFIG = {
    "reading": (
        "CURRENT",
        "lista de leitura",
        "Nenhum mangá na lista de leitura",
        "Reading - Manga",
    ),
    "completed": (
        "COMPLETED",
        "lista completos",
        "Nenhum mangá completado",
        "Completed - Manga",
    ),
    "planning": (
        "PLANNING",
        "lista planejados",
        "Nenhum mangá planejado",
        "Planning - Manga",
    ),
}


def handle_anilist_list(
    service: UnifiedMangaService,
    list_type: str,
    on_manga_selected: Callable[[UnifiedMangaService, str], None],
    menu=ui_bridge.menu_navigate,
    progress=ui_bridge.loading,
    pause=ui_bridge.pause,
    show_info=ui_bridge.show_info,
    show_warning=ui_bridge.show_warning,
) -> None:
    """Handle any AniList manga list (reading, completed, planning).

    Replaces three nearly-identical functions (_handle_reading_list,
    _handle_completed_list, _handle_planning_list) with a single
    parameterized implementation.

    Args:
        service: UnifiedMangaService instance
        list_type: One of "reading", "completed", "planning"
        on_manga_selected: Callback when user selects a manga
                          (receives service and title)

    Raises:
        ValueError: If list_type is not recognized
    """
    if list_type not in LIST_CONFIG:
        raise ValueError(
            f"Unknown list type: {list_type}. Must be one of {list(LIST_CONFIG.keys())}"
        )

    anilist_status, loading_msg, empty_msg, menu_title = LIST_CONFIG[list_type]

    # Check authentication
    if not anilist_client.is_authenticated():
        show_warning("Faça login primeiro: uv run python main.py anilist auth", title="AniList")
        pause()
        return

    # Load list
    with progress(f"Carregando {loading_msg}..."):
        manga_list = anilist_client.get_user_manga_list(anilist_status)

    if not manga_list:
        show_info(empty_msg, title=menu_title)
        pause()
        return

    # Format options
    options = []
    manga_map = {}

    for i, manga in enumerate(manga_list, 1):
        if manga.media:
            title = anilist_client.format_title(manga.media.title)

            # Different display format for reading vs completed/planning
            if list_type == "reading":
                progress = manga.progress or 0
                total_chapters = getattr(manga.media, "chapters", None) or "?"
                display = f"{i:2d}. {title} - Cap. {progress}/{total_chapters}"
            else:
                chapters = getattr(manga.media, "chapters", None) or "?"
                score = getattr(manga.media, "averageScore", None) or "N/A"
                display = f"{i:2d}. {title} ({chapters} caps) ⭐{score}%"

            options.append(display)
            manga_map[display] = title

    # Show menu
    selection = menu(options, menu_title)

    if selection and selection != "← Voltar":
        try:
            idx = int(selection.split(".")[0]) - 1
            if 0 <= idx < len(manga_list):
                manga_title = manga_map[selection]
                on_manga_selected(service, manga_title)
        except (ValueError, IndexError):
            pass
