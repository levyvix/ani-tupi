"""User-facing selection helpers for anime search results."""

import threading

from models.anime import SearchResults
from services.anime.search_result_models import (
    ContextualSearchResults,
    DualSearchResults,
    ManualSearchSelection,
)

WAIT_FOR_ALL_SOURCES_LABEL = "⏳ Aguardar todas as fontes"


class PartialSearchChooser:
    """Offer already-found results while slower sources are still running.

    The chooser is driven by ``SearchRepository`` partial-result callbacks. When
    the user picks a partial result (or cancels), it signals the cancellation
    event so the repository stops waiting for remaining sources immediately.
    """

    def __init__(self, *, query: str, ui):
        self.query = query
        self.ui = ui
        self.cancel_event = threading.Event()
        self.selection: ManualSearchSelection | None = None
        self._prompted = False

    def on_partial_results(self, titles: list[str], metadata: dict) -> None:
        if self._prompted or self.selection is not None:
            return
        pending_sources = metadata.get("pending_sources") or []
        if not pending_sources:
            return

        search_results = metadata.get("search_results")
        display_titles = metadata.get("titles_with_sources")
        if display_titles is None and isinstance(search_results, SearchResults):
            display_titles = search_results.get_anime_titles_with_sources()
        display_titles = list(display_titles or [])
        if not display_titles:
            return

        completed = len(metadata.get("completed_sources", []))
        total = metadata.get("total_sources", completed + len(pending_sources))
        self._prompted = True

        stop_loading = getattr(self.ui, "stop_loading", None)
        if callable(stop_loading):
            stop_loading()

        selected = self.ui.menu_navigate(
            [WAIT_FOR_ALL_SOURCES_LABEL, *display_titles],
            msg=f"Escolha o Anime. (resultados parciais: {completed}/{total} fontes)",
            enable_search=False,
        )
        snapshot = search_results if isinstance(search_results, SearchResults) else None
        used_query = metadata.get("used_query") or self.query

        if not selected:
            self.cancel_event.set()
            self.selection = ManualSearchSelection(
                selected_anime=None,
                source=None,
                was_cancelled=True,
                search_query_used=used_query,
                search_results=snapshot,
            )
            return

        if selected == WAIT_FOR_ALL_SOURCES_LABEL:
            return

        self.cancel_event.set()
        selected_anime = selected.split(" [")[0]
        source = None
        if " [" in selected and selected.endswith("]"):
            source = selected.split(" [")[1].rstrip("]")

        self.selection = ManualSearchSelection(
            selected_anime=selected_anime,
            source=source,
            was_cancelled=False,
            search_query_used=used_query,
            search_results=snapshot,
        )


def select_manual_search_results(
    search_results: ContextualSearchResults,
    query: str,
    args,
    *,
    repository,
    ui,
    log,
) -> ManualSearchSelection:
    """Run the manual incremental search UI for one query."""
    search_state = search_results.state
    current_titles = search_results.titles_with_sources
    while True:
        current_result = search_state.get_current()
        used_query = current_result.used_query if current_result else query
        titles_with_sources = current_titles

        if not titles_with_sources:
            return ManualSearchSelection(
                selected_anime=None,
                source=None,
                was_cancelled=False,
                search_query_used=query,
                search_results=current_result.search_results if current_result else None,
            )

        filtered_titles = titles_with_sources
        if hasattr(args, "season") and args.season is not None:
            requested_season = args.season

            if requested_season > 1:
                filtered_titles = []
                for title in titles_with_sources:
                    base_title = title.split(" [")[0] if " [" in title else title
                    inferred_season = repository._infer_season_from_title(base_title)
                    inferred_season = inferred_season or 1

                    if inferred_season == requested_season:
                        filtered_titles.append(title)

                if not filtered_titles:
                    log.warning(
                        f"⚠️  Nenhum resultado encontrado especificamente para a estação {requested_season}. "
                        f"Mostrando todos os resultados."
                    )
                    filtered_titles = titles_with_sources
                else:
                    log.info(f"🎬 Filtrando resultados para estação {requested_season}")

        continue_button = "🔍 Continuar buscando (menos palavras)"
        if search_state.has_previous():
            titles_with_button = [continue_button] + filtered_titles
            word_count = current_result.word_count if current_result else len(used_query.split())
            show_continue_msg = f" (usando {word_count} palavras)"
        else:
            titles_with_button = filtered_titles
            show_continue_msg = ""

        selected_anime_with_source = ui.menu_navigate(
            titles_with_button,
            msg=f"Escolha o Anime.{show_continue_msg}",
            enable_search=False,
        )

        if not selected_anime_with_source:
            return ManualSearchSelection(
                selected_anime=None,
                source=None,
                was_cancelled=True,
                search_query_used=used_query,
                search_results=current_result.search_results if current_result else None,
            )

        if selected_anime_with_source == continue_button:
            previous = search_state.go_back()
            current_titles = previous.results if previous else current_titles
            continue

        selected_anime = selected_anime_with_source.split(" [")[0]
        source = None
        if " [" in selected_anime_with_source and selected_anime_with_source.endswith("]"):
            source = selected_anime_with_source.split(" [")[1].rstrip("]")

        return ManualSearchSelection(
            selected_anime=selected_anime,
            source=source,
            was_cancelled=False,
            search_query_used=used_query,
            search_results=current_result.search_results if current_result else None,
        )


def select_dual_search_results(
    dual_results: DualSearchResults,
    *,
    ui,
) -> ManualSearchSelection:
    """Show both user-query and official-title results in one menu."""
    options: list[str] = []
    seen_titles: set[str] = set()
    title_snapshots = {}

    def add_group(label: str, results: ContextualSearchResults) -> None:
        if not results.titles_with_sources:
            return
        options.append(f"─ {label}")
        for title in results.titles_with_sources:
            if title in seen_titles:
                continue
            seen_titles.add(title)
            options.append(title)
            title_snapshots[title.split(" [")[0]] = results.search_results

    add_group(f"Sua busca: {dual_results.user_query}", dual_results.user_results)
    add_group(f"Nome oficial/romaji: {dual_results.official_query}", dual_results.official_results)

    if not seen_titles:
        return ManualSearchSelection(selected_anime=None, source=None, was_cancelled=False)

    selected_anime_with_source = ui.menu_navigate(
        options,
        msg="Escolha o Anime.",
        enable_search=False,
    )
    if not selected_anime_with_source:
        return ManualSearchSelection(selected_anime=None, source=None, was_cancelled=True)

    selected_anime = selected_anime_with_source.split(" [")[0]
    source = None
    if " [" in selected_anime_with_source and selected_anime_with_source.endswith("]"):
        source = selected_anime_with_source.split(" [")[1].rstrip("]")

    return ManualSearchSelection(
        selected_anime=selected_anime,
        source=source,
        was_cancelled=False,
        search_query_used=dual_results.official_results.used_query
        or dual_results.user_results.used_query,
        search_results=title_snapshots.get(selected_anime),
    )


__all__ = [
    "PartialSearchChooser",
    "WAIT_FOR_ALL_SOURCES_LABEL",
    "select_dual_search_results",
    "select_manual_search_results",
]
