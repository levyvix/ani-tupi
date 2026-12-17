"""Manga chapter download service.

Handles single chapter downloads, batch downloads, and download range prompting.
Extracted from manga_tupi.py to improve maintainability and enable unit testing.
"""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from os import cpu_count
from pathlib import Path
from InquirerPy import inquirer

from services.manga.manga_service import DownloadedChaptersTracker
from utils.pdf_converter import create_pdf_from_images
from utils.logging import get_logger
from utils.range_parser import parse_range_input
from scrapers.plugins.utils import http_get_with_retry

__all__ = [
    "BatchDownloadResult",
    "download_chapter",
    "download_chapters_batch",
    "download_images",
    "prompt_download_range",
    "resolve_parallelism",
    "split_new_and_downloaded",
]

logger = get_logger(__name__)

# Minimum fraction of a chapter's pages that must download successfully for the
# chapter to be considered a valid download (below this the chapter is failed).
MIN_DOWNLOAD_SUCCESS_RATIO = 0.5


@dataclass
class BatchDownloadResult:
    """Outcome of a batch download run."""

    successful: int = 0
    failed_chapters: list[str] = field(default_factory=list)
    cancelled: bool = False


def split_new_and_downloaded(
    chapters: list,
    manga_id: str,
    tracker: DownloadedChaptersTracker,
) -> tuple[list, list]:
    """Split chapters into (new, already_downloaded) per the tracker.

    Pure helper so the command layer can decide how to prompt the user.
    """
    already_downloaded = []
    new_chapters = []
    for chapter in chapters:
        if tracker.is_downloaded(manga_id, chapter.number):
            already_downloaded.append(chapter)
        else:
            new_chapters.append(chapter)
    return new_chapters, already_downloaded


def resolve_parallelism(max_parallel: int) -> int:
    """Resolve the effective worker count (0 means use CPU count)."""
    if max_parallel == 0:
        return cpu_count() or 4
    return max_parallel


def download_chapter(
    chapter,
    service,
    selected_manga,
    manga_url: str | None,
    selected_source: str,
    config,
    tracker: DownloadedChaptersTracker,
    chapter_idx: int,
    total_chapters: int,
) -> tuple[bool, str]:
    """Download a single chapter and return (success, error_message).

    This function orchestrates the complete download process:
    1. Fetches chapter page URLs
    2. Downloads images with error handling
    3. Creates PDF from images
    4. Cleans up temporary files if configured
    5. Tracks download metadata

    Args:
        chapter: ChapterData object to download
        service: UnifiedMangaService instance
        selected_manga: Selected manga metadata
        manga_url: Base manga URL
        selected_source: Source name (mangadex, mugiwaras, etc.)
        config: Manga settings (output_directory, pdf_quality, etc.)
        tracker: DownloadedChaptersTracker instance for tracking
        chapter_idx: Chapter index for progress display (1-based)
        total_chapters: Total number of chapters being downloaded

    Returns:
        tuple: (success: bool, error_message: str)
               success=True if download completed, False otherwise
               error_message contains human-readable error if failed
    """
    try:
        logger.info(f"\n[{chapter_idx}/{total_chapters}] Capítulo {chapter.number}...")

        # Construct chapter URL based on source
        chapter_url = _construct_chapter_url(selected_source, manga_url, chapter, selected_manga)

        if config.debug_download_failures:
            logger.info(f"  🔍 Buscando páginas do capítulo {chapter.number}...")
            logger.info(f"     URL: {chapter_url}")
            logger.info(f"     ID: {chapter.id}")

        # Get chapter pages
        try:
            pages = service.get_chapter_pages(
                chapter.id, chapter_url=chapter_url, source=selected_source
            )
        except Exception as exc:
            logger.warning(
                "Falha ao buscar páginas do capítulo %s (fonte %s): %r",
                chapter.number,
                selected_source,
                exc,
                exc_info=True,
            )
            error_msg = f"Falha ao buscar páginas do capítulo {chapter.number}: {str(exc)}"
            if config.debug_download_failures:
                logger.info(f"  ❌ {error_msg}")
            return False, error_msg

        if not pages:
            error_msg = f"Nenhuma página disponível para capítulo {chapter.number} (fonte: {selected_source})"
            if config.debug_download_failures:
                logger.info(f"  ❌ {error_msg}")
            return False, error_msg

        if config.debug_download_failures:
            logger.info(f"  ✓ Encontradas {len(pages)} páginas")

        # Create output directory
        output_path = config.output_directory / selected_manga.title / chapter.number
        output_path.mkdir(parents=True, exist_ok=True)

        # Download images
        download_images(pages, output_path, config)

        # Check if download was successful (at least 50% of pages)
        image_files = _get_image_files(output_path)

        if len(image_files) == 0:
            return (
                False,
                f"Nenhuma imagem válida baixada para capítulo {chapter.number}",
            )

        if len(image_files) < len(pages) * MIN_DOWNLOAD_SUCCESS_RATIO:
            return (
                False,
                f"Apenas {len(image_files)}/{len(pages)} imagens válidas baixadas para capítulo {chapter.number}",
            )

        # Create PDF
        pdf_path = output_path / f"{chapter.number}.pdf"
        logger.debug(f"📄 Criando PDF com {len(image_files)} imagens...")
        try:
            create_pdf_from_images(
                output_path,
                pdf_path,
                quality=config.pdf_quality,
            )
        except Exception as exc:
            logger.warning(
                "Falha ao criar PDF do capítulo %s de %r: %r",
                chapter.number,
                selected_manga.title,
                exc,
                exc_info=True,
            )
            return False, f"Falha ao criar PDF para capítulo {chapter.number}: {str(exc)}"

        # Delete images if configured
        if config.delete_images_after_pdf:
            for ext in ["*.png", "*.jpg", "*.jpeg", "*.webp"]:
                for img in output_path.glob(ext):
                    img.unlink()

        # Track download
        file_size_mb = pdf_path.stat().st_size / (1024 * 1024)
        tracker.mark_downloaded(
            selected_manga.id,
            selected_manga.title,
            chapter.number,
            str(pdf_path),
            file_size_mb,
            source=selected_source,
        )

        logger.info(f"✓ Capítulo {chapter.number} baixado ({file_size_mb:.1f} MB)")
        return True, ""

    except Exception as exc:
        logger.exception(
            "Erro ao baixar capítulo %s de %r: %r",
            chapter.number,
            selected_manga.title,
            exc,
        )
        return False, f"Erro ao baixar capítulo {chapter.number}: {exc}"


def download_chapters_batch(
    chapters: list,
    service,
    selected_manga,
    manga_url: str | None,
    selected_source: str,
    config,
    tracker: DownloadedChaptersTracker,
    max_parallel: int = 1,
    on_progress: Callable[[int, list[str]], None] | None = None,
    on_failure: Callable[[str], bool] | None = None,
) -> BatchDownloadResult:
    """Download multiple chapters sequentially or in parallel.

    UI-free: no menus, no progress bars. Callers hook in via callbacks.

    Args:
        chapters: List of ChapterData objects to download
        service: UnifiedMangaService instance
        selected_manga: Selected manga metadata
        manga_url: Base manga URL
        selected_source: Source name
        config: Manga settings
        tracker: DownloadedChaptersTracker instance
        max_parallel: Number of parallel workers (0 = CPU count, 1 = sequential)
        on_progress: Optional callback(successful, failed) invoked after each
            chapter finishes (used to update a progress bar).
        on_failure: Optional callback(error_msg) -> bool invoked when a chapter
            fails during a *sequential* run. Return False to abort the batch.
            Ignored in parallel mode (all submitted tasks run to completion).

    Returns:
        BatchDownloadResult with counts and (for sequential) a cancelled flag.
    """
    workers = resolve_parallelism(max_parallel)
    total = len(chapters)
    result = BatchDownloadResult()

    if workers == 1 or total == 1:
        for i, chapter in enumerate(chapters, 1):
            success, error_msg = download_chapter(
                chapter,
                service,
                selected_manga,
                manga_url,
                selected_source,
                config,
                tracker,
                i,
                total,
            )
            if success:
                result.successful += 1
            else:
                logger.info(f"❌ {error_msg}")
                result.failed_chapters.append(chapter.number)
                if on_failure is not None and not on_failure(error_msg):
                    result.cancelled = True
                    break
            if on_progress is not None:
                on_progress(result.successful, result.failed_chapters)
        return result

    # Parallel download.
    with ThreadPoolExecutor(max_workers=workers) as executor:
        future_to_chapter = {
            executor.submit(
                download_chapter,
                chapter,
                service,
                selected_manga,
                manga_url,
                selected_source,
                config,
                tracker,
                i,
                total,
            ): chapter
            for i, chapter in enumerate(chapters, 1)
        }

        for future in as_completed(future_to_chapter):
            chapter = future_to_chapter[future]
            try:
                success, error_msg = future.result()
                if success:
                    result.successful += 1
                else:
                    logger.info(f"❌ {error_msg}")
                    result.failed_chapters.append(chapter.number)
            except Exception as exc:
                logger.exception(
                    "Erro inesperado no worker do capítulo %s de %r: %r",
                    chapter.number,
                    selected_manga.title,
                    exc,
                )
                result.failed_chapters.append(chapter.number)
            if on_progress is not None:
                on_progress(result.successful, result.failed_chapters)

    return result


def prompt_download_range(
    last_chapter: str | None,
    available_chapters: list,
    default_count: int = 5,
) -> list | None:
    """Prompt user for chapter range to download via free-text input.

    Args:
        last_chapter: Last read chapter number
        available_chapters: List of available ChapterData objects
        default_count: Default number of chapters to download

    Returns:
        List of ChapterData objects to download, or None if cancelled
    """
    if not available_chapters:
        return None

    chapter_numbers = [ch.number for ch in available_chapters]

    prompt_text = "Quantos capítulos deseja baixar?\n"
    if last_chapter:
        prompt_text += f"  (último lido: {last_chapter})\n"
    prompt_text += f"  (padrão: {default_count}, próximos após o último)\n\n"
    prompt_text += "Digite número ou intervalo:\n"
    prompt_text += '  • "5" → Próximos 5 capítulos\n'
    prompt_text += '  • "3-10" → Capítulos 3-10\n'
    prompt_text += '  • "all" → Todos disponíveis\n'
    prompt_text += "  (Enter para padrão)"

    try:
        user_input = inquirer.text(message=prompt_text).execute()  # type: ignore[attr-defined]
    except KeyboardInterrupt:
        return None

    if user_input is None:
        return None

    try:
        selected_numbers = parse_range_input(
            user_input.strip(),
            last_chapter=last_chapter,
            available_chapters=chapter_numbers,
            default_count=default_count,
        )
    except ValueError as e:
        logger.info(f"❌ {e}")
        logger.debug("Voltando...")
        return None

    chapter_map = {ch.number: ch for ch in available_chapters}
    result = [chapter_map[num] for num in selected_numbers if num in chapter_map]

    if not result:
        logger.info("❌ Nenhum capítulo selecionado")
        return None

    return result


# ========== Private Helpers ==========


def _construct_chapter_url(
    source: str, manga_url: str | None, chapter, manga_metadata
) -> str | None:
    """Construct chapter URL based on source.

    Args:
        source: Source name
        manga_url: Base manga URL
        chapter: ChapterData object
        manga_metadata: Selected manga metadata

    Returns:
        Chapter URL or None if source doesn't need URL
    """
    # First, try using the URL already stored in chapter data (from plugin)
    if chapter.url:
        return chapter.url

    # Fall back to source-specific construction
    if source == "mugiwaras":
        # Mugiwaras uses format: /manga/{manga-slug}/capitulo-{number}-{manga-slug}/
        manga_slug = (
            manga_metadata.title.lower().replace(" ", "-").replace(":", "").replace("?", "")
        )
        return f"{manga_url}capitulo-{chapter.number}-{manga_slug}/"
    elif source == "mangadex":
        return f"https://mangadex.org/chapter/{chapter.id}"
    elif source == "mangalivre":
        # MangaLivre format: /capitulo/{manga-slug}-capitulo-{number}-{subtitle}/
        # The URL should already be in chapter.url from the plugin - use it if available
        # Otherwise, try to construct it (though this may not work for all chapters)
        if chapter.url:
            return chapter.url
        # Fallback construction if URL is missing
        manga_slug = (
            manga_metadata.title.lower().replace(" ", "-").replace(":", "").replace("?", "")
        )
        return f"{manga_url}capitulo/{manga_slug}-capitulo-{chapter.number}/"

    return None


def download_images(pages: list, output_path: Path, config) -> int:
    """Download chapter images and return count of valid downloads.

    Args:
        pages: List of image URLs to download
        output_path: Directory to save images
        config: Manga settings (for debug flags)

    Returns:
        Number of successfully downloaded images
    """
    valid_downloads = 0
    failed_pages = []

    for i, url in enumerate(pages):
        if config.debug_download_failures and (i % 10 == 0 or i < 3):
            logger.info(f"     Página {i + 1}/{len(pages)}: {url[:60]}...")

        ext = Path(url.split("?")[0]).suffix or ".png"
        img_path = output_path / f"{i:03d}{ext}"

        if not img_path.exists():
            response = None
            try:
                response = http_get_with_retry(url, timeout=15, follow_redirects=True)

                # Validate content is actually an image. Some CDNs (e.g.
                # mugiwaras) serve images as application/octet-stream, so also
                # accept generic binary payloads with an image file extension.
                content_type = response.headers.get("content-type", "").lower()
                is_image_ext = ext.lower() in (".jpg", ".jpeg", ".png", ".webp", ".gif")
                if not content_type.startswith("image/") and not (
                    content_type in ("application/octet-stream", "binary/octet-stream", "")
                    and is_image_ext
                ):
                    failed_pages.append(f"Page {i}: Invalid content-type '{content_type}'")
                    continue

                img_data = response.content
                if len(img_data) < 1024:  # Skip very small files (likely errors)
                    failed_pages.append(f"Page {i}: Too small ({len(img_data)} bytes)")
                    continue

                img_path.write_bytes(img_data)
                valid_downloads += 1
            except Exception as exc:
                logger.warning(
                    "Falha ao baixar página %d de %d (%s): %r",
                    i + 1,
                    len(pages),
                    url,
                    exc,
                    exc_info=True,
                )
                failed_pages.append(f"Page {i}: {type(exc).__name__} - {str(exc)}")
                continue
        else:
            valid_downloads += 1

    # Log failed pages if any
    if failed_pages:
        logger.info(f"  ⚠️  {len(failed_pages)} páginas falharam:")
        for failure in failed_pages[:5]:  # Show first 5 failures
            logger.info(f"    {failure}")
        if len(failed_pages) > 5:
            logger.info(f"    ... e mais {len(failed_pages) - 5} falhas")

    logger.debug(f"✓ {valid_downloads} imagens válidas baixadas")
    return valid_downloads


def _get_image_files(output_path: Path) -> list[Path]:
    """Get all image files in output directory.

    Args:
        output_path: Directory to search

    Returns:
        List of image file paths
    """
    image_extensions = ["*.png", "*.jpg", "*.jpeg", "*.webp"]
    image_files = []
    for ext in image_extensions:
        image_files.extend(output_path.glob(ext))
    return image_files
