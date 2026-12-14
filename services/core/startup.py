"""Start optional maintenance independently of interactive commands."""

from collections.abc import Callable
from threading import Lock, Thread

from models.config import settings
from utils.logging import get_logger

__all__ = ["ensure_anime_sources", "start_background_tasks"]

logger = get_logger(__name__)
_sources_lock = Lock()


def ensure_anime_sources() -> None:
    """Register the configured scrapers on first use by an online anime flow."""
    from scrapers import loader
    from services.repository import rep

    with _sources_lock:
        if not rep.get_active_sources():
            loader.load_plugins(rep.register)


def _retry_pending_syncs() -> None:
    from services.anime.offline_sync_service import retry_offline_syncs

    retry_offline_syncs()


def _run_task(task: Callable[[], None]) -> None:
    try:
        task()
    except Exception as exc:
        logger.warning(
            "Falha na tarefa de inicialização %s: %r",
            task.__name__,
            exc,
            exc_info=True,
        )


def start_background_tasks(check_updates: Callable[[], None]) -> list[Thread]:
    """Run best-effort checks without delaying either the menu or program exit."""
    workers = []
    for enabled, task in (
        (settings.updates.enabled, check_updates),
        (settings.offline_sync.enable_auto_retry, _retry_pending_syncs),
    ):
        if enabled:
            worker = Thread(target=_run_task, args=(task,), daemon=True)
            worker.start()
            workers.append(worker)
    return workers
