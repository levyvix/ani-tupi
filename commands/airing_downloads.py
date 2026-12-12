"""CLI handlers for the airing-download monitor."""

from __future__ import annotations

from typing import Any

from services.anime.airing_download_systemd import (
    JOB_HISTORY_LIMIT,
    AiringDownloadSystemd,
    SystemdError,
)
from services.anime.airing_download_scheduler import AiringDownloadScheduler


def airing_downloads(args: Any) -> int:
    """Dispatch one monitor action and return its process exit code."""
    action = getattr(args, "airing_downloads", None)
    handlers = {
        "configure": configure,
        "install": install,
        "run": run,
        "status": status,
        "remove": remove,
    }
    handler = handlers.get(action)
    if handler is None:
        return 2
    return int(handler(args) or 0)


def configure(_args: Any) -> int:
    from services.core.startup import ensure_anime_sources
    from services.anime.airing_download_configuration import configure_airing_downloads

    ensure_anime_sources()
    return int(configure_airing_downloads() or 0)


def install(_args: Any) -> int:
    try:
        monitor = AiringDownloadSystemd()
        result = monitor.install()
    except (SystemdError, ValueError, OSError) as exc:
        print(f"Erro ao instalar o monitor: {exc}")
        return 1
    print(
        "Monitor instalado: "
        f"intervalo configurado, launcher em {result.launcher_path}. "
        "A validade remota da credencial será verificada no ciclo."
    )
    return 0


def run(_args: Any) -> int:
    from services.core.startup import ensure_anime_sources

    print("Consultando AniList e verificando episódios locais...", flush=True)
    monitor = AiringDownloadSystemd()
    result = AiringDownloadScheduler(
        ensure_sources=ensure_anime_sources,
        state_path=monitor.state_path,
        lock_path=monitor.state_dir / "airing_download.lock",
        log_path=monitor.state_dir / "airing_download.log",
    ).run_once()
    if result.error:
        print(result.error)
    elif not result.active:
        print(
            "Verificação concluída: "
            f"{result.successful} baixados, {result.skipped} ignorados, "
            f"{result.failed} falharam.",
            flush=True,
        )
    else:
        print("Já existe outra verificação em andamento.", flush=True)
    return result.exit_code


def status(_args: Any) -> int:
    monitor = AiringDownloadSystemd()
    systemd_status = monitor.status()
    last = AiringDownloadScheduler(
        state_path=monitor.state_path,
        lock_path=monitor.state_dir / "airing_download.lock",
        log_path=monitor.state_dir / "airing_download.log",
    ).status()
    print(f"Agendamento systemd: {'instalado' if systemd_status.installed else 'não instalado'}")
    print(f"Daemon systemd user: {systemd_status.daemon}")
    from services.anilist.client import anilist_client

    if systemd_status.message:
        print(systemd_status.message)
    if systemd_status.installed:
        info = monitor.diagnostics()
        print(f"Intervalo configurado: {info.interval_minutes} min")
        print(f"Próxima execução: {info.next_run or 'indisponível'}")
        if info.running:
            print(f"Serviço em execução desde {info.last_run}")
        elif info.last_run:
            print(
                f"Última execução do serviço: {info.last_run} ({info.service_result}, código {info.exit_status})"
            )
        if info.consecutive_failures:
            prefix = "pelo menos " if info.consecutive_failures == JOB_HISTORY_LIMIT else ""
            print(f"Falhas consecutivas do serviço: {prefix}{info.consecutive_failures}")
        if info.launcher_error:
            print(f"{info.launcher_error}. Reinstale com `ani-tupi airing install`.")
        else:
            print("Launcher e executável disponíveis")
    print(
        "Credencial local do AniList:",
        "presente" if anilist_client.is_authenticated() else "ausente",
    )
    print(f"Estado do monitor: {last.get('status', 'unknown')}")
    if last.get("finished_at"):
        print(f"Último ciclo registrado: {last['finished_at']}")
    if last.get("total_releasing") is not None:
        print(
            f"Em lançamento: {last['total_releasing']} · Em dia: {last['caught_up']} · "
            f"Já baixados: {last['already_downloaded']} · Pendentes: {last['pending']}"
        )
    if last.get("error"):
        print(last["error"])
    print(f"Estado: {last.get('state_path', monitor.state_path)}")
    for anime in last.get("animes", []):
        source = anime.get("source")
        origin = anime.get("source_origin")
        source_info = f" fonte={source} origem={origin}" if source else ""
        print(
            f"- {anime.get('title', anime.get('anilist_id', 'anime'))}: "
            f"{anime.get('status', 'unknown')} {anime.get('reason', '')}{source_info}"
        )
    return 0


def remove(_args: Any) -> int:
    try:
        result = AiringDownloadSystemd().remove()
    except (SystemdError, OSError) as exc:
        print(f"Erro ao remover o monitor: {exc}")
        return 1
    print(f"Monitor removido; launcher preservado em {result.launcher_path}.")
    return 0


__all__ = ["airing_downloads", "configure", "install", "run", "status", "remove"]
