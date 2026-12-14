"""Interactive manga search, chapter selection and download-for-later flow."""

from services.core import ui_bridge
from services.manga.download_service import (
    download_chapters_batch,
    prompt_download_range,
    resolve_parallelism,
    split_new_and_downloaded,
)
from services.manga.manga_chapter_flow import (
    process_chapter as _process_chapter,
    show_chapter_action_menu as _show_chapter_action_menu,
)
from services.manga.manga_errors import MangaDexError, MangaNotFoundError
from services.manga.manga_preferences import (
    manga_selection_preferences,
    manga_source_preferences,
)
from services.manga.manga_service import (
    DownloadedChaptersTracker,
    MangaHistory,
    UnifiedMangaService,
)
from services.manga.manga_source_flow import (
    get_anilist_progress as _get_anilist_progress,
    load_chapters_with_fallback as _load_chapters_with_fallback,
    resume_from_other_source,
    select_source as _select_source,
    sources_suffix as _sources_suffix,
)
from services.manga.reading_logic import (
    compute_resume_point,
    find_chapter_by_number,
    promote_resume_chapter,
    sort_chapters_ascending,
)
from utils.logging import get_logger

__all__ = [
    "continue_manga_flow",
    "handle_download_for_later",
    "start_manga_search",
]

logger = get_logger(__name__)


def start_manga_search(
    service: UnifiedMangaService,
    title: str,
    menu=ui_bridge.menu_navigate,
    progress=ui_bridge.loading,
) -> None:
    """Search for a manga by title, pick one, then continue into the read flow."""
    search_term = title.split(" / ")[-1].strip() if " / " in title else title

    try:
        with progress(f"Buscando '{search_term}'..."):
            results = service.search_manga(search_term)
    except MangaNotFoundError:
        ui_bridge.show_warning("❌ Mangá não encontrado. Tente outra pesquisa.")
        return
    except MangaDexError as e:
        ui_bridge.show_warning(f"⚠️  {e.user_message}")
        return
    except Exception as exc:
        logger.warning("Erro inesperado ao buscar mangá %r: %r", search_term, exc, exc_info=True)
        ui_bridge.show_warning(f"❌ Erro inesperado: {exc}")
        return

    if not results:
        ui_bridge.show_warning("❌ Nenhum mangá encontrado. Tente outra pesquisa.")
        return

    preferred_manga_id = manga_selection_preferences.get_preferred_manga_id(title)
    selected_manga = None
    if preferred_manga_id:
        selected_manga = next((m for m in results if m.id == preferred_manga_id), None)

    if selected_manga:
        suffix = _sources_suffix(selected_manga.sources)
        try:
            choice = menu(
                [
                    f"⭐ Continuar com: {selected_manga.title}{suffix} (salvo)",
                    "🔄 Trocar de mangá",
                ],
                "Qual mangá deseja ler?",
            )
        except KeyboardInterrupt:
            return
        if choice is None:
            return
        if choice.startswith("🔄"):
            selected_manga = None

    if not selected_manga:
        if len(results) > 1:
            label_to_manga = {}
            for manga in results:
                suffix = _sources_suffix(manga.sources)
                if manga.id == preferred_manga_id:
                    label = f"⭐ {manga.title}{suffix} (salvo)"
                else:
                    label = f"{manga.title}{suffix}"
                label_to_manga[label] = manga
            try:
                selected_title = menu(list(label_to_manga), "Selecione mangá")
            except KeyboardInterrupt:
                return
            if selected_title is None:
                return
            selected_manga = label_to_manga.get(selected_title)
            if selected_manga is None:
                logger.error(f"Manga '{selected_title}' não encontrado nos resultados.")
                return
        else:
            selected_manga = results[0]

    manga_selection_preferences.set_preferred_manga_id(title, selected_manga.id)
    ui_bridge.show_info(f"✓ Preferência salva: {selected_manga.title}")

    continue_manga_flow(
        service, selected_manga, allow_source_change=True, menu=menu, progress=progress
    )


def continue_manga_flow(
    service: UnifiedMangaService,
    selected_manga,
    allow_source_change: bool = True,
    menu=ui_bridge.menu_navigate,
    progress=ui_bridge.loading,
) -> None:
    """Continue with chapter selection and reading for a selected manga."""
    manga_sources = list(getattr(selected_manga, "sources", {}) or {})
    selected_source = (
        manga_sources[0] if manga_sources else (service.last_found_source or service.current_source)
    )

    if allow_source_change:
        chosen, selected_manga = _select_source(
            service, selected_manga, selected_source, menu, progress
        )
        if chosen is None:
            return
        selected_source = chosen

    if manga_source_preferences.get_preferred_source(selected_manga.title) != selected_source:
        manga_source_preferences.set_preferred_source(selected_manga.title, selected_source)

    history = MangaHistory()
    resume_point = compute_resume_point(
        _get_anilist_progress(selected_manga),
        history.get_last_chapter(selected_manga.title),
    )

    resume_immediately = False
    if resume_point is not None:
        try:
            resume_choice = menu(
                [
                    f"⮕ Sim, retomar capítulo {resume_point.chapter_number} "
                    f"({resume_point.source})",
                    "📋 Não, ver lista completa de capítulos",
                ],
                f"{selected_manga.title} - Retomar leitura?",
            )
        except KeyboardInterrupt:
            return
        if resume_choice and resume_choice.startswith("⮕ Sim, retomar"):
            resume_immediately = True
            ui_bridge.show_info(f"✓ Retomando capítulo {resume_point.chapter_number}...")

    chapters, selected_source, manga_url, selected_manga = _load_chapters_with_fallback(
        service, selected_manga, selected_source, allow_source_change, progress
    )
    if not chapters:
        ui_bridge.show_warning("❌ Nenhum capítulo disponível")
        return

    sort_chapters_ascending(chapters)

    if resume_immediately and resume_point is not None:
        recommended = find_chapter_by_number(chapters, resume_point.chapter_number)
        if not recommended or not recommended.url:
            ui_bridge.show_warning(
                f"⚠️  Capítulo {resume_point.chapter_number} não disponível em "
                f"{selected_source}. Tentando outras fontes..."
            )
            fallback = resume_from_other_source(
                service,
                selected_manga,
                resume_point.chapter_number,
                selected_source,
                progress=progress,
            )
            if fallback:
                selected_source, manga_url, chapters, recommended, selected_manga = fallback
                manga_source_preferences.set_preferred_source(selected_manga.title, selected_source)

        if recommended and recommended.url:
            ui_bridge.show_info(
                f"✓ Capítulo {resume_point.chapter_number} encontrado em {selected_source}. "
                "Iniciando leitura..."
            )
            _process_chapter(
                service,
                selected_manga,
                recommended,
                manga_url,
                selected_source,
                history,
                chapters,
                [ch.display_name() for ch in chapters],
                chapters.index(recommended),
                menu,
                progress,
            )
            return
        ui_bridge.show_warning(
            f"⚠️  Capítulo {resume_point.chapter_number} não encontrado em nenhuma fonte. "
            "Mostrando lista completa..."
        )

    chapter_labels = [ch.display_name() for ch in chapters]
    if resume_point is not None and not resume_immediately:
        promote_resume_chapter(chapters, chapter_labels, resume_point)

    current_index = 0
    auto_load_next = False
    while True:
        if not auto_load_next:
            try:
                selected_label = menu(chapter_labels, "Selecione capítulo")
            except KeyboardInterrupt:
                return
            if not selected_label:
                return
            display_label = selected_label.replace("⮕ Retomar - ", "")
            current_index = next(
                (
                    i
                    for i, label in enumerate(chapter_labels)
                    if label.replace("⮕ Retomar - ", "") == display_label
                ),
                0,
            )

        auto_load_next = False
        selected_chapter = chapters[current_index]
        action = _show_chapter_action_menu(menu)
        if action is None:
            continue
        if action == "read":
            _process_chapter(
                service,
                selected_manga,
                selected_chapter,
                manga_url,
                selected_source,
                history,
                chapters,
                chapter_labels,
                current_index,
                menu,
                progress,
            )
        elif action == "download":
            handle_download_for_later(
                service,
                selected_manga,
                selected_chapter,
                manga_url,
                selected_source,
                history,
                chapters,
                menu=menu,
                progress=progress,
            )


def handle_download_for_later(
    service,
    selected_manga,
    selected_chapter,
    manga_url,
    selected_source,
    history,
    chapters: list | None = None,
    menu=ui_bridge.menu_navigate,
    progress=ui_bridge.loading,
    prompt=ui_bridge.prompt,
) -> None:
    """Download-for-later flow: menus here, batching in the download service."""
    from models.config import settings

    config = settings.manga

    if chapters is None:
        try:
            with progress(f"Carregando capítulos de {selected_source}..."):
                all_chapters = service.get_chapters(
                    selected_manga.id, manga_url=manga_url, source=selected_source
                )
        except Exception as exc:
            logger.warning(
                "Erro ao carregar capítulos de %r na fonte %s: %r",
                selected_manga.title,
                selected_source,
                exc,
                exc_info=True,
            )
            ui_bridge.show_warning(f"❌ Erro ao carregar capítulos: {exc}")
            return
        all_chapters.reverse()  # scraper returns descending
    else:
        all_chapters = chapters

    if not all_chapters:
        ui_bridge.show_warning("❌ Nenhum capítulo disponível")
        return

    chapters_to_download = prompt_download_range(
        history.get_last_chapter(selected_manga.title),
        all_chapters,
        default_count=config.default_download_range,
    )
    if not chapters_to_download:
        return

    tracker = DownloadedChaptersTracker()
    new_chapters, already_downloaded = split_new_and_downloaded(
        chapters_to_download, selected_manga.id, tracker
    )

    if already_downloaded and config.skip_already_downloaded:
        confirm = menu(
            ["✅ Sim, continuar", "❌ Cancelar", "🔄 Re-baixar todos"],
            f"{len(already_downloaded)} capítulo(s) já baixado(s). Continuar apenas com novos?",
        )
        if confirm == "❌ Cancelar":
            return
        if confirm == "🔄 Re-baixar todos":
            new_chapters = chapters_to_download

    if not new_chapters:
        ui_bridge.show_info(f"✓ Todos os {len(already_downloaded)} capítulo(s) já estão baixados")
        return

    logger.info(f"\n📥 Baixando {len(new_chapters)} capítulo(s)...")
    max_parallel = resolve_parallelism(config.max_parallel_downloads)

    if max_parallel == 1 or len(new_chapters) == 1:

        def _on_failure(_error_msg: str) -> bool:
            try:
                return (
                    menu(["✅ Continuar", "❌ Cancelar"], "Continuar com próximo capítulo?")
                    == "✅ Continuar"
                )
            except Exception as exc:
                logger.warning(
                    "Continuar-após-falha prompt failed for %r: %r",
                    selected_manga.title,
                    exc,
                    exc_info=True,
                )
                return False

        result = download_chapters_batch(
            new_chapters,
            service,
            selected_manga,
            manga_url,
            selected_source,
            config,
            tracker,
            max_parallel=1,
            on_failure=_on_failure,
        )
    else:
        logger.info(f"🚀 Usando {max_parallel} downloads paralelos...")
        from tqdm import tqdm

        with tqdm(total=len(new_chapters), desc="📥 Baixando capítulos", unit="cap") as pbar:

            def _on_progress(successful: int, failed: list[str]) -> None:
                pbar.set_postfix({"✅": successful, "❌": len(failed)}, refresh=False)
                pbar.update(1)

            result = download_chapters_batch(
                new_chapters,
                service,
                selected_manga,
                manga_url,
                selected_source,
                config,
                tracker,
                max_parallel=max_parallel,
                on_progress=_on_progress,
            )

    ui_bridge.show_info(f"✓ Download concluído: {result.successful} capítulo(s) baixados")
    if result.failed_chapters:
        ui_bridge.show_warning(
            f"⚠️  {len(result.failed_chapters)} capítulo(s) falharam: "
            f"{', '.join(result.failed_chapters)}"
        )
    prompt("Pressione Enter para voltar ao menu...")
