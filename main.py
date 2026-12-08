import argparse
import importlib
import sys
from types import SimpleNamespace


def _run_command(module_name: str, handler_name: str, args):
    """Import one command only when argument dispatch selects it."""
    module = importlib.import_module(f"commands.{module_name}")
    return getattr(module, handler_name)(args)


def anime_cmd(args):
    return _run_command("anime", "anime", args)


def anilist_auth_cmd(args):
    return _run_command("anilist", "anilist_auth", args)


def anilist_menu_cmd(args):
    return _run_command("anilist", "anilist_menu", args)


def config_cmd(args):
    return _run_command("config", "config", args)


def manage_sources_cmd(args):
    return _run_command("sources", "manage_sources", args)


def manga_cmd(args):
    return _run_command("manga", "manga", args)


def update_cmd(args):
    return _run_command("update", "update", args)


def _run_airing_downloads(args):
    return _run_command("airing_downloads", "airing_downloads", args)


# Kept as a patchable command namespace for callers that customize dispatch.
airing_downloads_cmd = SimpleNamespace(airing_downloads=_run_airing_downloads)


def run_startup_update_check() -> None:
    from commands.update import run_startup_update_check as check

    check()


def show_version_info() -> None:
    from commands.update import show_version_info as show

    show()


def handle_clear_cache(cache_arg) -> None:
    from commands.cache import handle_clear_cache as clear

    clear(cache_arg)


def handle_local_library(args) -> None:
    """Handle local anime library browsing and playback.

    Shows downloaded anime and allows playback of offline episodes.
    """
    from commands.local_anime import handle_local_library_playback

    handle_local_library_playback(args)


def show_main_menu() -> str | None:
    """Display main menu with options."""
    from ui.components import menu

    options = [
        "🔍 Buscar Anime",
        "✅ Marcar episódio como assistido",
        "▶️  Continuar Assistindo",
        "📂 Biblioteca Local",
        "📺 AniList",
        "📚 Mangá",
        "⚙️  Gerenciar Fontes",
    ]
    return menu(options, msg="Ani-Tupi - Menu Principal")


def main_menu_flow(args) -> None:
    """Show main menu and route to appropriate command handler."""
    while True:
        choice = show_main_menu()

        if choice == "🔍 Buscar Anime":
            anime_cmd(args)
        elif choice == "✅ Marcar episódio como assistido":
            mark_values = vars(args).copy()
            mark_values["mark_watched"] = True
            anime_cmd(argparse.Namespace(**mark_values))
        elif choice == "▶️  Continuar Assistindo":
            # Keep the menu's shared namespace immutable between handlers.
            continue_values = vars(args).copy()
            continue_values["continue_watching"] = True
            anime_cmd(argparse.Namespace(**continue_values))
        elif choice == "📂 Biblioteca Local":
            handle_local_library(args)
        elif choice == "📺 AniList":
            anilist_menu_cmd(args)
        elif choice == "📚 Mangá":
            manga_cmd(args)
        elif choice == "⚙️  Gerenciar Fontes":
            manage_sources_cmd(args)


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser without executing application startup."""
    parser = argparse.ArgumentParser(
        prog="ani-tupi",
        description="Veja anime sem sair do terminal.",
    )
    subparsers = parser.add_subparsers(dest="command", help="Comandos disponíveis")

    anilist_parser = subparsers.add_parser("anilist", help="Integração com AniList")
    anilist_parser.add_argument(
        "action",
        nargs="?",
        default="menu",
        choices=["auth", "menu"],
        help="auth: fazer login | menu: navegar listas (padrão)",
    )
    airing_downloads_parser = subparsers.add_parser(
        "airing", help="Monitor de downloads de episódios em lançamento"
    )
    airing_actions = airing_downloads_parser.add_subparsers(
        dest="airing_downloads", metavar="ACTION"
    )
    airing_actions.add_parser(
        "configure", help="Escolher e salvar a fonte de cada anime em lançamento"
    )
    airing_actions.add_parser("install", help="Instalar ou atualizar o timer systemd do usuário")
    airing_actions.add_parser("run", help="Executar uma verificação única sem interação")
    airing_actions.add_parser("status", help="Consultar agendamento e última execução")
    airing_actions.add_parser("remove", help="Remover o agendamento sem apagar os downloads")
    subparsers.add_parser("update", help="Verificar e atualizar ani-tupi")
    subparsers.add_parser("config", help="Configurar o ani-tupi interativamente")

    parser.add_argument("--query", "-q")
    parser.add_argument(
        "-e", "--episode", type=int, help="Número do episódio para assistir (ex: 5)"
    )
    parser.add_argument(
        "-S", "--season", type=int, help="Número da estação para anime com múltiplas estações"
    )
    parser.add_argument("--debug", "-d", action="store_true")
    parser.add_argument(
        "--version",
        action="store_true",
        help="Mostrar versão local e comparar com a release remota",
    )
    parser.add_argument("--continue-watching", "-c", action="store_true", dest="continue_watching")
    parser.add_argument("--manga", "-m", action="store_true")
    parser.add_argument(
        "--list-sources", action="store_true", help="Listar todas as fontes de anime disponíveis"
    )
    parser.add_argument(
        "--random",
        "-r",
        action="store_true",
        help="Sortear um anime aleatório da lista do AniList e reproduzir",
    )
    parser.add_argument(
        "--clear-cache", nargs="?", const=True, metavar="[anime_name]", help="Limpar cache"
    )
    return parser


def cli() -> None:
    """Entry point for CLI."""
    parser = build_parser()
    args = parser.parse_args()

    airing_action = getattr(args, "airing_downloads", None)
    if args.command == "airing" and airing_action is None:
        parser.parse_args(["airing", "--help"])

    if airing_action:
        conflicts = []
        if args.query:
            conflicts.append("--query")
        if args.episode is not None:
            conflicts.append("--episode")
        if args.season is not None:
            conflicts.append("--season")
        if args.continue_watching:
            conflicts.append("--continue-watching")
        if args.manga:
            conflicts.append("--manga")
        if args.list_sources:
            conflicts.append("--list-sources")
        if args.random:
            conflicts.append("--random")
        if args.clear_cache:
            conflicts.append("--clear-cache")
        if args.version:
            conflicts.append("--version")
        if conflicts:
            parser.error("airing não pode ser combinado com: " + ", ".join(conflicts))

    # Keep parser-only commands lightweight; configure logging only after the
    # parser has accepted an actual command.
    from utils.logging import configure_logging, get_logger

    configure_logging(debug=args.debug)
    logger = get_logger(__name__)

    # Monitor actions must run before startup checks, plugin loading, MPV and
    # offline AniList retries.  The systemd service is intentionally one-shot.
    if airing_action:
        sys.exit(airing_downloads_cmd.airing_downloads(args))

    if args.command == "update":
        sys.exit(update_cmd(args))
    if args.command == "config":
        sys.exit(config_cmd(args))

    if args.version:
        show_version_info()
        sys.exit(0)

    run_startup_update_check()

    # Load plugins once at startup
    from scrapers import loader
    from services.repository import rep

    logger.info("🔌 Carregando fontes de anime...")
    loader.load_plugins(rep.register)
    logger.info(f"✅ {len(rep.get_active_sources())} fonte(s) carregada(s).")

    # Retry offline AniList syncs on startup
    from models.config import settings

    if settings.offline_sync.enable_auto_retry:
        from services.anime.offline_sync_service import retry_offline_syncs

        logger.info("📡 Verificando sincronizações pendentes com o AniList...")
        result = retry_offline_syncs()
        if result["successful"] > 0 or result["failed"] > 0:
            logger.info(
                f"📡 Sincronização offline: {result['successful']} ok, "
                f"{result['failed']} falha(s) no ciclo; consulte offline_sync_queue.json "
                "para entradas pendentes e arquivadas"
            )

    # Show active sources
    active_sources = rep.get_active_sources()
    if active_sources:
        logger.debug(f"ℹ️  Fontes ativas: {', '.join(active_sources)}")

    # Handle --list-sources before other commands
    if args.list_sources:
        sources = rep.get_active_sources()
        if sources:
            logger.info("\n🔌 Fontes de anime disponíveis:")
            for i, source in enumerate(sources, 1):
                logger.info(f"   {i}. {source}")
        else:
            logger.info("\n❌ Nenhuma fonte de anime encontrada!")
        sys.exit(0)

    # Handle --clear-cache before other commands
    if args.clear_cache:
        handle_clear_cache(args.clear_cache)
        sys.exit(0)

    # Handle commands
    if args.command == "anilist":
        if args.action == "auth":
            anilist_auth_cmd(args)
            sys.exit(0)
        else:  # menu
            anilist_menu_cmd(args)
    elif args.query or args.continue_watching or args.manga or args.random:
        # Command-line arguments provided, route to appropriate handler
        if args.manga:
            manga_cmd(args)
        elif args.random:
            from commands.anime import handle_random_anime

            handle_random_anime(args)
        else:
            # Query or continue_watching - use anime command
            anime_cmd(args)
    else:
        # No arguments - show main menu and route
        main_menu_flow(args)


if __name__ == "__main__":
    cli()
