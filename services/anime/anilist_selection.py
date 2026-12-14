"""AniList-aware search, title preference and result selection flows."""

from collections.abc import Callable
from typing import Any

import httpx  # noqa: F401
from models.config import settings
from services.anilist.client import anilist_client
from services.repository import rep
from services.repository.search_budget import budget_exhausted, within_search_budget
from services.core import ui_bridge
from services.anilist.anilist_service import get_anilist_metadata, get_scraper_cache
from utils.logging import get_logger
from services.anime.anime_persistence import (
    load_language_preference,
    save_language_preference,
)
from services.anime.search_service import incremental_search_anime
from services.anime.search_service import rank_anime_results_by_reference
from utils.title_normalization import normalize_title_for_dedup

__all__ = [
    "build_anilist_post_playback_options",
    "current_used_query",
    "get_anilist_titles",
    "load_episodes_from_cache_or_search",
    "prompt_saved_title_choice",
    "resolve_preferred_title",
    "search_and_select_anime",
    "select_anime_from_results",
]

logger = get_logger(__name__)


def build_anilist_post_playback_options(current_episode_idx: int, num_episodes: int) -> list[str]:
    """Build post-playback options for AniList playback flow."""
    opts = []
    has_next_episode = current_episode_idx < num_episodes - 1

    if has_next_episode:
        opts.append("▶️  Próximo")
    else:
        opts.append("↩️  Voltar ao menu anterior")

    if current_episode_idx > 0:
        opts.append("◀️  Anterior")

    opts.append("🔁 Replay")
    opts.append("📋 Escolher outro episódio")
    opts.append("🔄 Trocar fonte")
    return opts


def resolve_preferred_title(
    anilist_id: int | None,
    english_title: str | None,
    romaji_title: str | None,
    current_title: str,
) -> str | None:
    """Resolve which title to use for searching based on user preference.

    Checks cached language preference, or prompts user to choose.
    If titles are the same when normalized, uses romaji by default.

    Args:
        anilist_id: AniList ID for preference caching
        english_title: English title from AniList
        romaji_title: Romaji title from AniList
        current_title: Current title (fallback if no preference resolution needed)

    Returns:
        Resolved title string, or None if user cancelled.
    """
    if not english_title or not romaji_title:
        return current_title

    normalized_english = normalize_title_for_dedup(english_title)
    normalized_romaji = normalize_title_for_dedup(romaji_title)

    if normalized_english == normalized_romaji:
        return romaji_title

    # Titles are different - use a saved per-anime choice, then the global
    # preference.  Romaji is the default and avoids an interactive prompt on
    # the first search.
    cached_language = load_language_preference(anilist_id) if anilist_id else None

    if cached_language:
        return english_title if cached_language == "english" else romaji_title

    default_language = "english" if settings.anilist.prefer_english_title else "romaji"
    if anilist_id:
        save_language_preference(anilist_id, default_language)
    return english_title if default_language == "english" else romaji_title


@within_search_budget
def load_episodes_from_cache_or_search(
    query: str,
    anilist_id: int | None,
    english_title: str | None,
    romaji_title: str | None,
) -> tuple[Any, list[str]]:
    """Cache-first search: try cache first, fall back to incremental search.

    Args:
        query: Search query (the anime title to search for)
        anilist_id: AniList ID for repository caching
        english_title: English title for search ranking
        romaji_title: Romaji title for search ranking

    Returns:
        Tuple of (search_state, titles_with_sources).
        search_state is None on cache hit.
    """

    def search_title(title: str) -> tuple[Any, list[str]]:
        cache_data = get_scraper_cache(title)
        if cache_data:
            logger.info(f"ℹ️  Usando cache ({cache_data.episode_count} eps disponíveis)")
            rep.load_from_cache(title, cache_data)
            search_results = rep.search_anime(title, verbose=False)
            cached_titles = search_results.get_anime_titles_with_sources()
            if not cached_titles:
                cached_titles = [title]
            return None, cached_titles

        return incremental_search_anime(
            title,
            english_title=english_title,
            romaji_title=romaji_title,
            try_alternate_title=False,
        )

    search_state, titles_with_sources = search_title(query)

    # AniList aliases are often indexed differently by Portuguese sources.
    # If the selected AniList title misses, try its other official title too.
    query_key = query.strip().casefold()
    if not titles_with_sources and not budget_exhausted():
        alternate_title = None
        if english_title and query_key == english_title.strip().casefold():
            alternate_title = romaji_title
        elif romaji_title and query_key == romaji_title.strip().casefold():
            alternate_title = english_title

        if alternate_title and alternate_title.strip().casefold() != query_key:
            logger.info(
                f"🔎 Título sem resultados; tentando o outro título do AniList: {alternate_title}"
            )
            search_state, titles_with_sources = search_title(alternate_title)

    if titles_with_sources and romaji_title:
        titles_with_sources = rank_anime_results_by_reference(titles_with_sources, romaji_title)

    return search_state, titles_with_sources


def select_anime_from_results(
    titles_with_sources: list[str],
    search_state: Any,
    query: str,
    display_title: str,
    english_title: str | None,
    romaji_title: str | None,
    anilist_id: int | None,
) -> tuple[str | None, str | None, str | None]:
    """Show anime selection menu and return user's choice.

    Handles navigation between result sets (incremental search), language toggle,
    and anime selection. Loops until the user picks an anime or cancels.

    Args:
        titles_with_sources: List of titles with source annotations
        search_state: Incremental search state (None for cache hits)
        query: Search query used
        display_title: Display title for menu header
        english_title: English title for language toggle
        romaji_title: Romaji title for language toggle
        anilist_id: AniList ID for repository updates on language toggle

    Returns:
        Tuple of (selected_anime, source, used_query).
        All None if user cancelled.
    """
    used_query = None
    if search_state:
        current_result_set = search_state.get_current()
        if current_result_set:
            used_query = current_result_set.query

    selected_anime = None
    source = None

    while selected_anime is None:
        menu_title = f"📺 Anime do AniList: '{display_title}'\n"

        if search_state:
            current_result_set = search_state.get_current()
            if current_result_set:
                display_query = current_result_set.used_query or current_result_set.query
                menu_title += f"🔍 Busca usada: '{display_query}'\n"
                menu_title += (
                    f"   ({current_result_set.word_count} palavras: "
                    f"{len(current_result_set.results)} resultados)\n"
                )
        else:
            display_query = used_query or query
            menu_title += f"🔍 Busca usada: '{display_query}'\n"

        menu_title += f"\nEncontrados {len(titles_with_sources)} resultados. Escolha:"

        # Build normalized title mapping
        normalized_to_original = {}
        normalized_titles_to_show = []
        for title_with_sources in titles_with_sources:
            if " [" in title_with_sources:
                anime_name, sources_part = title_with_sources.split(" [", 1)
                sources_part = "[" + sources_part
            else:
                anime_name = title_with_sources
                sources_part = ""

            normalized_name = normalize_title_for_dedup(anime_name)
            normalized_full = f"{normalized_name} {sources_part}".rstrip()

            normalized_to_original[normalized_name] = anime_name
            normalized_titles_to_show.append(normalized_full)

        can_toggle_language = (
            search_state
            and search_state.can_toggle_language()
            and english_title
            and romaji_title
            and english_title != romaji_title
        )
        alt_lang = search_state.get_alternative_language() if search_state else None
        alt_label = (
            f"🔄 Re-buscar em {'Inglês' if alt_lang == 'english' else 'Romanji'}"
            if can_toggle_language
            else None
        )

        selected_anime_with_source = ui_bridge.menu_navigate(
            normalized_titles_to_show,
            msg=menu_title,
            search_state=search_state,
            alternative_language_available=can_toggle_language,
            alternative_language_label=alt_label,
            refresh_search_available=True,
        )

        if not selected_anime_with_source:
            return None, None, None  # User cancelled

        if selected_anime_with_source == "__research_language__":
            assert search_state is not None
            new_lang = search_state.toggle_language()
            new_title = english_title if new_lang == "english" else romaji_title

            if anilist_id:
                rep.anime_to_anilist_id[new_title] = anilist_id

            search_state, titles_with_sources = incremental_search_anime(
                new_title,
                english_title=english_title,
                romaji_title=romaji_title,
            )

            if search_state:
                current_result_set = search_state.get_current()
                if current_result_set:
                    used_query = current_result_set.query

            continue

        if selected_anime_with_source == "__refresh_search__":
            if search_state:
                base_result = (
                    search_state.search_history[0] if search_state.search_history else None
                )
                cache_query = base_result.used_query or base_result.query if base_result else query
                refresh_query = search_state.current_title or query
            else:
                cache_query = used_query or query
                refresh_query = used_query or query

            if cache_query and cache_query.strip():
                rep.clear_search_cache(cache_query)

            search_state, titles_with_sources = incremental_search_anime(
                refresh_query,
                english_title=english_title,
                romaji_title=romaji_title,
            )

            current_result_set = search_state.get_current() if search_state else None
            if current_result_set:
                used_query = current_result_set.query

            continue

        if selected_anime_with_source == "__nav_previous__":
            assert search_state is not None
            search_state.go_back()
            new_result_set = search_state.get_current()
            assert new_result_set is not None
            titles_with_sources = new_result_set.results
            continue

        elif selected_anime_with_source == "__nav_next__":
            assert search_state is not None
            search_state.go_forward()
            new_result_set = search_state.get_current()
            assert new_result_set is not None
            titles_with_sources = new_result_set.results
            continue

        else:
            idx = normalized_titles_to_show.index(selected_anime_with_source)
            full_selected_title = titles_with_sources[idx]
            selected_anime = full_selected_title.split(" [")[0]

            source = None
            if " [" in full_selected_title and full_selected_title.endswith("]"):
                source = full_selected_title.split(" [")[1].rstrip("]")

            break

    return selected_anime, source, used_query


def _get_anilist_titles(anilist_id: int) -> tuple[str | None, str | None]:
    """Fetch English and Romaji titles for an AniList ID.

    Returns ``(english_title, romaji_title)``; either may be ``None``.
    """
    anime_info = (
        get_anilist_metadata(anilist_id, client=anilist_client)
        if settings.cache.episodes_cache_enabled
        else anilist_client.get_anime_by_id(anilist_id)
    )
    if not anime_info:
        return None, None
    return anime_info.title.english, anime_info.title.romaji


def _prompt_saved_title_choice(
    saved_title: str | None,
    saved_source: str | None,
) -> tuple[str | None, str | None, bool]:
    """Offer to reuse a previously chosen title.

    Returns ``(selected_anime, source, cancelled)``. ``selected_anime`` is set
    only when the user chose to continue with the saved title. ``cancelled`` is
    ``True`` when the user aborted the menu entirely.
    """
    if not saved_title:
        return None, None, False

    display_title_with_source = saved_title
    if saved_source:
        display_title_with_source = f"{saved_title} [{saved_source}]"

    choice = ui_bridge.menu_navigate(
        ["✅ Continuar com este", "🔄 Escolher outro"],
        msg=f"Você usou '{display_title_with_source}' antes.\nQuer continuar?",
    )

    if not choice:
        return None, None, True

    if choice == "✅ Continuar com este":
        logger.info(f"✅ Usando: {saved_title}")
        return saved_title, saved_source, False

    return None, None, False


def _search_and_select_anime(
    anime_title: str,
    anilist_id: int,
    english_title: str | None,
    romaji_title: str | None,
    display_title: str,
    query_getter: Callable[[str], str],
) -> tuple[str | None, str | None, str]:
    """Run search (cache-first + incremental) and let the user pick an anime.

    Handles the manual-search fallback when nothing is found. Returns
    ``(selected_anime, source, used_query)``; ``selected_anime`` is ``None`` if
    the user cancelled or no result could be resolved.
    """
    search_state, titles_with_sources = load_episodes_from_cache_or_search(
        anime_title, anilist_id, english_title, romaji_title
    )
    used_query = _current_used_query(search_state, anime_title)

    if not titles_with_sources:
        choice = ui_bridge.menu_navigate(
            ["🔍 Buscar manualmente", "🔙 Voltar ao AniList"], msg="O que deseja fazer?"
        )
        if choice != "🔍 Buscar manualmente":
            return None, None, used_query

        manual_query = query_getter("\n🔍 Digite o nome para buscar: ")
        search_state, titles_with_sources = load_episodes_from_cache_or_search(
            manual_query, anilist_id, english_title, romaji_title
        )
        used_query = _current_used_query(search_state, manual_query)
        if not titles_with_sources:
            return None, None, used_query

    return select_anime_from_results(
        titles_with_sources,
        search_state,
        used_query or anime_title,
        display_title,
        english_title,
        romaji_title,
        anilist_id,
    )


def _current_used_query(search_state: Any, fallback: str) -> str:
    """Return the query recorded on the current result set, or ``fallback``."""
    if search_state:
        current_result_set = search_state.get_current()
        if current_result_set:
            return current_result_set.query
    return fallback


get_anilist_titles = _get_anilist_titles
prompt_saved_title_choice = _prompt_saved_title_choice
search_and_select_anime = _search_and_select_anime
current_used_query = _current_used_query
