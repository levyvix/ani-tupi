"""Manga chapter reading, PDF preparation and AniList sync flow."""

from models.models import Status
from services.anilist.client import anilist_client
from services.core import ui_bridge
from services.manga.download_service import download_images
from services.manga.manga_errors import MangaDexError
from services.manga.reading_logic import chapter_number_value, find_next_chapter_index
from utils.logging import get_logger
from utils.manga_reader import is_zathura_running, open_pdf_reader
from utils.pdf_converter import create_pdf_from_images

__all__ = [
    "prepare_chapter_pdf",
    "process_chapter",
    "show_chapter_action_menu",
    "sync_read_to_anilist",
]

logger = get_logger(__name__)


def _show_chapter_action_menu(menu) -> str | None:
    selection = menu(
        [
            "📖 Ler Agora (Read Now)",
            "⬇️  Baixar para Depois (Download for Later)",
            "↩️  Voltar (Back)",
        ],
        "O que deseja fazer?",
    )
    if selection is None or selection == "↩️  Voltar (Back)":
        return None
    if "📖" in selection:
        return "read"
    if "⬇️" in selection:
        return "download"
    return None


def _prepare_chapter_pdf(selected_manga, selected_chapter, selected_source, service, progress):
    """Download images and build the chapter PDF. Returns pdf_path or None."""
    from models.config import settings

    config = settings.manga
    output_path = config.output_directory / selected_manga.title / selected_chapter.number
    output_path.mkdir(parents=True, exist_ok=True)
    pdf_path = output_path / f"{selected_chapter.number}.pdf"

    if pdf_path.exists():
        logger.info("📖 Abrindo capítulo existente...")
        return pdf_path

    try:
        with progress("Carregando páginas..."):
            pages = service.get_chapter_pages(
                selected_chapter.id, chapter_url=selected_chapter.url or "", source=selected_source
            )
    except MangaDexError as e:
        ui_bridge.show_warning(f"⚠️  {e.user_message}")
        return None
    except Exception as exc:
        logger.warning(
            "Erro ao carregar páginas do capítulo %s de %r: %r",
            selected_chapter.number,
            selected_manga.title,
            exc,
            exc_info=True,
        )
        ui_bridge.show_warning(f"❌ Erro ao carregar páginas: {exc}")
        return None

    if not pages:
        ui_bridge.show_warning("❌ Nenhuma página disponível para este capítulo")
        return None

    logger.info(f"Baixando {len(pages)} páginas...")
    try:
        download_images(pages, output_path, config)
        if not config.auto_create_pdf:
            ui_bridge.show_info(f"✓ Capítulo salvo em: {output_path}")
            return None
        logger.info("📄 Criando PDF...")
        create_pdf_from_images(output_path, pdf_path, quality=config.pdf_quality)
        if config.delete_images_after_pdf:
            for ext in ["*.png", "*.jpg", "*.jpeg", "*.webp"]:
                for img in output_path.glob(ext):
                    img.unlink()
            logger.info("🗑️  Imagens removidas (mantendo apenas PDF)")
        logger.info(f"✓ PDF criado: {pdf_path}")
        return pdf_path
    except Exception as exc:
        logger.warning(
            "Erro ao processar capítulo %s de %r: %r",
            selected_chapter.number,
            selected_manga.title,
            exc,
            exc_info=True,
        )
        ui_bridge.show_warning(f"❌ Erro ao processar capítulo: {exc}")
        if output_path.exists():
            for f in output_path.glob("*"):
                f.unlink(missing_ok=True)
        return None


def _sync_read_to_anilist(selected_manga, selected_chapter, pdf_path, menu) -> None:
    """Confirm chapter completion and sync progress to AniList (interactive)."""
    from models.config import settings

    if not anilist_client.is_authenticated():
        return
    try:
        confirm = menu(
            ["✅ Sim, li até o final", "❌ Não, parei antes"],
            f"Você leu o capítulo {selected_chapter.number} até o final?",
        )
        if confirm != "✅ Sim, li até o final":
            ui_bridge.show_info("✓ Progresso não atualizado no AniList (capítulo não concluído)")
            return

        search_results = anilist_client.search_manga(selected_manga.title)
        if not search_results:
            ui_bridge.show_warning(f"⚠️  Mangá não encontrado no AniList: {selected_manga.title}")
            return

        best_match = search_results[0]
        list_entry = anilist_client.get_manga_list_entry(best_match.id)
        chapter_value = chapter_number_value(selected_chapter.number)
        chapter_num = int(chapter_value) if chapter_value is not None else 0
        if anilist_client.update_manga_progress(best_match.id, chapter_num):
            ui_bridge.show_info(
                f"✓ Progresso atualizado no AniList: {selected_manga.title} "
                f"- Cap. {selected_chapter.number}"
            )
            if not list_entry or list_entry.status == "PLANNING":
                anilist_client.change_manga_status(best_match.id, Status.CURRENT)
                ui_bridge.show_info("✓ Status alterado para: Lendo")
        else:
            ui_bridge.show_warning("⚠️  Falha ao atualizar progresso no AniList")

        if settings.manga.auto_delete_read_chapters and pdf_path and pdf_path.exists():
            try:
                import shutil

                shutil.rmtree(pdf_path.parent)
                ui_bridge.show_info(
                    "✓ Capítulo deletado automaticamente: economizando espaço em disco"
                )
            except Exception as exc:
                logger.warning(
                    "Não foi possível deletar automaticamente o capítulo %s de %r: %r",
                    selected_chapter.number,
                    selected_manga.title,
                    exc,
                    exc_info=True,
                )
                ui_bridge.show_warning(
                    f"⚠️  Não foi possível deletar capítulo automaticamente: {exc}"
                )
    except Exception as exc:
        logger.warning(
            "Erro ao sincronizar capítulo %s de %r com AniList: %r",
            selected_chapter.number,
            selected_manga.title,
            exc,
            exc_info=True,
        )
        ui_bridge.show_warning(f"⚠️  Erro ao sincronizar com AniList: {exc}")


def _process_chapter(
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
) -> None:
    """Process chapter reading, looping through next/previous/re-read navigation."""
    while True:
        pdf_path = _prepare_chapter_pdf(
            selected_manga, selected_chapter, selected_source, service, progress
        )
        if pdf_path is None:
            return

        reader_process = open_pdf_reader(pdf_path)
        if reader_process is None:
            ui_bridge.show_warning(
                f"⚠️  Não foi possível abrir o leitor de PDF. O capítulo foi salvo em: {pdf_path}"
            )
            return

        ui_bridge.prompt("📖 Feche o leitor de PDF e pressione Enter para continuar...")
        reader_exit_code = reader_process.wait()
        if reader_exit_code != 0:
            ui_bridge.show_warning(
                f"⚠️  O leitor de PDF encerrou com erro. O capítulo foi salvo em: {pdf_path}"
            )
            return
        if is_zathura_running():
            ui_bridge.show_info("📖 Feche o Zathura para continuar.")
            while is_zathura_running():
                import time

                time.sleep(1)
        ui_bridge.show_info("✓ Leitor fechado. Continuando...")
        history.update(
            selected_manga.title,
            selected_chapter.number,
            chapter_id=selected_chapter.id,
            manga_id=selected_manga.id,
        )

        _sync_read_to_anilist(selected_manga, selected_chapter, pdf_path, menu)

        try:
            action = menu(
                ["Próximo", "Anterior", "Ler novamente", "Selecionar outro capítulo"],
                "O que deseja fazer?",
            )
        except KeyboardInterrupt:
            return

        if action is None or action in ("Sair", "Selecionar outro capítulo"):
            return

        if action == "Próximo":
            next_index = find_next_chapter_index(chapters, selected_chapter.number)
            if next_index is None:
                ui_bridge.show_info("Você chegou ao final dos capítulos disponíveis")
                return
            current_index = next_index
            chapter_labels[current_index] = chapter_labels[current_index].replace(
                "⮕ Retomar - ", ""
            )
        elif action == "Anterior":
            if current_index - 1 >= 0:
                current_index -= 1
                chapter_labels[current_index] = chapter_labels[current_index].replace(
                    "⮕ Retomar - ", ""
                )
            else:
                ui_bridge.show_info("Você está no primeiro capítulo")
        # "Ler novamente" re-reads the current chapter (no index change).

        selected_chapter = chapters[current_index]


show_chapter_action_menu = _show_chapter_action_menu
prepare_chapter_pdf = _prepare_chapter_pdf
sync_read_to_anilist = _sync_read_to_anilist
process_chapter = _process_chapter
