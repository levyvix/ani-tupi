"""Anime search, selection, and playback command handler.

This module handles:
- Interactive anime search or continue watching
- Episode selection and playback loop
- History management and AniList progress sync
- Source switching and quality selection

This is a thin coordinator that delegates all business logic to services.
"""

from commands._shared import build_nav_options, is_next, is_prev, is_replay
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from services.anime.playback_service import PlaybackContext


class _LazyLogger:
    """Resolve application logging only when the command actually runs."""

    _logger = None

    def __getattr__(self, name: str):
        if self._logger is None:
            from utils.logging import get_logger

            self._logger = get_logger(__name__)
        return getattr(self._logger, name)


logger = _LazyLogger()


def episode_index(episode_number: int, total_episodes: int) -> int:
    """Convert a user-facing episode number to a zero-based index.

    Raises:
        ValueError: if the requested episode is outside the available range.
    """
    if total_episodes < 1 or not 1 <= episode_number <= total_episodes:
        raise ValueError(
            f"Episódio {episode_number} não existe ou ainda não foi ao ar. "
            f"Episódios disponíveis: 1-{total_episodes}"
        )
    return episode_number - 1


def build_post_playback_options(ctx: "PlaybackContext") -> list[str]:
    """Build post-playback action options for current context."""
    has_next = ctx.episode_idx < ctx.num_episodes - 1
    extra = [
        "📋 Escolher outro episódio",
        "📥 Baixar para assistir depois",
        "🔄 Trocar fonte",
    ]
    return build_nav_options(
        has_next,
        ctx.episode_idx > 0,
        extra,
        back_label="↩️  Voltar ao menu anterior",
    )


def select_episode_from_menu(ctx: "PlaybackContext") -> "PlaybackContext | None":
    """Select an episode from menu and return updated context.

    Returns:
        Updated PlaybackContext when episode is selected.
        None when user chooses to go back from episode selection.
    """
    from services.anime.playback_service import navigate_episodes
    from ui.components import menu_navigate_episodes

    episode_idx = menu_navigate_episodes(list(ctx.episode_list))
    if not isinstance(episode_idx, int):
        return None

    return navigate_episodes(ctx, "choose", episode_idx)


def handle_anime_download(ctx: "PlaybackContext", args) -> None:
    """Handle anime download workflow.

    Prompts user for episode range and downloads episodes for offline viewing.

    Args:
        ctx: Current playback context
        args: Command-line arguments
    """
    from services.anime.download_service import AnimeDownloadService
    from ui.components import loading
    from utils.range_parser import RangeParseError, parse_episode_range

    logger.info("📥 Baixar episódios para assistir depois")
    logger.info(f"   Anime: {ctx.anime_title}")
    logger.info(f"   Total de episódios: {ctx.num_episodes}")

    # Calculate default range (next unwatched to end)
    # episode_idx is 0-based: watched ep (idx+1), next is (idx+2)
    next_episode = ctx.episode_idx + 2
    if next_episode > ctx.num_episodes:
        next_episode = ctx.num_episodes

    default_range = f"{next_episode}-"
    logger.info(f"   Padrão: {default_range} (do episódio {next_episode} até o fim)\n")

    # Prompt for range
    try:
        range_input = input("Qual intervalo? (pressione Enter para padrão): ").strip()

        # If empty, use default (next unwatched to end)
        if not range_input:
            range_input = default_range
            logger.info(f"   Usando: {range_input}")

        # Parse range
        episodes = parse_episode_range(range_input, ctx.num_episodes)
    except RangeParseError as e:
        logger.info(f"❌ {e}")
        return

    # Initialize download service
    service = AnimeDownloadService()

    # Create a function to get episode URL from context
    def get_episode_url_for_download(episode_num: int):
        """Get episode URL for download."""
        from services.anime.playback_service import get_episode_url_and_source

        result = get_episode_url_and_source(ctx.anime_title, episode_num)
        if result.success and result.player_url:
            return (result.player_url, result.source or "unknown")
        return None

    def get_episode_candidates_for_download(episode_num: int):
        """Get alternative URL/source candidates for a failed download."""
        from services.anime.playback_service import get_episode_player_candidates

        return get_episode_player_candidates(ctx.anime_title, episode_num)

    # Download episodes
    logger.info(f"⏳ Baixando {len(episodes)} episódio(s)...")
    try:
        with loading(f"Baixando {len(episodes)} episódio(s)..."):
            result = service.download_episodes(
                anime_title=ctx.anime_title,
                range_input=range_input,
                total_episodes=ctx.num_episodes,
                get_episode_url=get_episode_url_for_download,
                get_episode_url_candidates=get_episode_candidates_for_download,
            )

        # Show result
        logger.info(f"{result.summary}")

        if result.successful > 0:
            logger.info(f"✅ {result.successful} episódio(s) baixado(s) com sucesso!")
            logger.info(f"   Localização: {service.download_dir / ctx.anime_title}")
    except Exception as exc:
        logger.warning(
            "❌ Erro ao baixar '%s' (intervalo %s): %r",
            ctx.anime_title,
            range_input,
            exc,
            exc_info=True,
        )


def _delete_watched_local_episode(
    anime_title: str, episode_number: int, anilist_id: int | None
) -> bool:
    """Delete a local episode file after the user confirms watching it.

    When the watched episode is the newest downloaded one, older episodes are
    removed too (unless disabled). Returns whether the watched file was deleted.
    """
    from models.config import settings
    from services.anime.local_anime_service import LocalAnimeService

    try:
        service = LocalAnimeService()
        deleted = service.delete_after_watch(
            anime_title,
            episode_number,
            anilist_id=anilist_id,
            delete_watched=True,
            delete_older=settings.offline_sync.delete_older_after_watch,
        )
        if episode_number in deleted:
            logger.info(f"🗑️  Arquivo local deletado (episódio {episode_number})")
        older = [number for number in deleted if number != episode_number]
        if older:
            logger.info(f"🗑️  Episódios antigos apagados: {', '.join(map(str, older))}")
        return episode_number in deleted
    except Exception as exc:
        logger.warning(
            "⚠️  Erro ao deletar arquivo local de '%s' ep %s: %r",
            anime_title,
            episode_number,
            exc,
            exc_info=True,
        )
        return False


def handle_post_playback_confirmation(
    anime_title: str,
    episode_number: int,
    num_episodes: int | None,
    anilist_id: int | None,
    source: str | None,
    total_episodes_anilist: int | None = None,
    is_local: bool = False,
    file_path: "Path | None" = None,
    source_url: str | None = None,
    season: int | None = 1,
) -> bool:
    """Handle post-playback confirmation and syncing.

    After episode playback, ask if user watched until the end.
    If confirmed, save history and sync to AniList.
    If AniList sync fails and configured, queue for offline retry.

    Args:
        anime_title: Title of anime just watched
        episode_number: Episode number (1-indexed)
        num_episodes: Total episodes in series
        anilist_id: AniList ID if discovered (None = no sync)
        source: Video source name
        total_episodes_anilist: Total episode count reported by AniList
        is_local: Whether episode came from local library
        file_path: Path to local episode file (deleted after confirmation when
            local cleanup is enabled)

    Returns:
        True if user confirmed watching until end, False otherwise
    """
    from services.anime.playback_service import sync_progress_to_anilist
    from services.core.history_service import save_history
    from ui.components import menu_navigate, show_info

    # Ask if watched until the end
    confirm_options = ["✅ Sim, assisti até o final", "❌ Não, parei antes."]
    confirm = menu_navigate(
        confirm_options, msg=f"Você assistiu o episódio {episode_number} até o final?"
    )

    confirmed = confirm == confirm_options[0]

    if confirmed:
        if anilist_id and not is_local:
            from services.anime.download_catalog import record_confirmed_remote_playback

            record_confirmed_remote_playback(
                anilist_id,
                anime_title,
                source,
                source_url,
                season=season,
                episode_number=episode_number,
            )

        # Save history for both remote and local episodes
        save_history(
            anime_title,
            episode_number - 1,
            anilist_id,
            source or "local",
            total_episodes=num_episodes,
        )

        show_info("Sincronizado localmente!")

        # Delete the local file as soon as the user confirms watching it,
        # before AniList sync, so cleanup never depends on network success.
        local_deleted = False
        if is_local and file_path:
            from models.config import settings

            if settings.offline_sync.delete_after_watch:
                local_deleted = _delete_watched_local_episode(
                    anime_title, episode_number, anilist_id
                )

        # AniList sync
        if anilist_id:
            success = sync_progress_to_anilist(
                anilist_id,
                episode_number,
                num_episodes,
                anime_title,
                total_episodes_anilist,
            )
            if success:
                logger.info("✅ Progresso salvo no AniList!")

                # Fallback cleanup for users who disabled delete_after_watch
                # but still want files removed after a successful sync.
                if is_local and file_path and not local_deleted:
                    from models.config import settings

                    if settings.offline_sync.enable_file_cleanup:
                        _delete_watched_local_episode(anime_title, episode_number, anilist_id)
            else:
                logger.info("⚠️  Não foi possível salvar no AniList")
                logger.info("   Será sincronizado quando estiver online.")

                # Queue for offline sync
                from services.anime.offline_sync_service import add_to_queue

                add_to_queue(
                    anime_title=anime_title,
                    episode_number=episode_number,
                    anilist_id=anilist_id,
                    error=None,
                    is_local=is_local,
                    file_path=file_path,
                )

    return confirmed


def anime(args) -> None:
    """Handle anime search, selection, and playback flow.

    Supports:
    - Direct search with -q flag
    - Continue watching from history
    - Episode selection and playback loop
    - AniList progress sync
    - Source switching
    """
    # Variables for AniList integration and source tracking
    source = None
    from services.repository import rep
    from services.anime.search_service import search_anime_flow

    # If command-line args provided, use them; otherwise handled by main menu
    if args.query or args.continue_watching:
        if args.continue_watching:
            # Prepare playback context from history
            from services.anime.playback_service import prepare_playback_from_history

            ctx = prepare_playback_from_history()
            if ctx is None:
                return

            # Handle -e flag override for continue watching
            if hasattr(args, "episode") and args.episode is not None:
                from services.anime.playback_service import prepare_playback_from_search
                from ui.components import show_error

                episode_list = rep.get_episode_list(ctx.anime_title)
                total_episodes = len(episode_list)

                if total_episodes == 0:
                    show_error("Nao foi possivel carregar episodios para este anime.")
                    return

                try:
                    requested_episode = episode_index(args.episode, total_episodes)
                except ValueError as exc:
                    show_error(str(exc))
                    return

                # Replace context with the requested episode.
                ctx = prepare_playback_from_search(
                    ctx.anime_title,
                    requested_episode,
                    ctx.source,
                )
                if ctx is None:
                    return
        else:
            # Search for anime (handles -e flag internally)
            result = search_anime_flow(args)
            selected_anime, episode_idx, source = result
            if not selected_anime or episode_idx is None:
                return

            # Prepare playback context from search results
            from services.anime.playback_service import prepare_playback_from_search

            ctx = prepare_playback_from_search(selected_anime, episode_idx, source)
            if ctx is None:
                return
    else:
        # This path is used when called from main menu
        result = search_anime_flow(args)
        selected_anime, episode_idx, source = result
        if not selected_anime or episode_idx is None:
            return

        # Handle -e flag for episode specification
        if hasattr(args, "episode") and args.episode is not None:
            from ui.components import show_error

            episode_list = rep.get_episode_list(selected_anime)
            total_episodes = len(episode_list)

            if total_episodes == 0:
                logger.error("❌ Nao foi possivel carregar episodios para este anime.")
                return

            try:
                episode_idx = episode_index(args.episode, total_episodes)
            except ValueError as exc:
                show_error(str(exc))
                return

        # Prepare playback context from search results
        from services.anime.playback_service import prepare_playback_from_search

        ctx = prepare_playback_from_search(selected_anime, episode_idx, source)
        if ctx is None:
            return

    if getattr(args, "mark_watched", False):
        from services.core.history_service import mark_episode_watched

        mark_episode_watched(
            anime=ctx.anime_title,
            episode_idx=ctx.episode_idx,
            anilist_id=ctx.anilist_id,
            source=ctx.source,
            total_episodes=ctx.num_episodes,
            total_episodes_anilist=ctx.total_episodes_anilist,
        )
        logger.info(f"✅ Episódio {ctx.episode_idx + 1} marcado como assistido.")
        return

    from services.anime.playback_service import (
        PlaybackContext,
        build_episode_sources,
        get_episode_url_and_source,
        navigate_episodes,
        play_episode_with_fallback,
        probe_url_playable,
    )
    from ui.components import (
        loading,
        menu_navigate,
        pause,
        show_error,
        show_info,
        show_warning,
    )
    from utils.video_player import VideoPlayer

    # Display AniList discovery info if found
    if ctx.anilist_title:
        show_info(f"Encontrado: {ctx.anilist_title}", title="AniList")
    else:
        show_warning("Não foi possível encontrar no AniList (continuando sem sincronização)")

    # Initialize video player for this session
    player = VideoPlayer()

    # Main playback loop
    current_player_url: str | None = None  # tracks URL from previous episode for pattern opt.
    while True:
        episode = ctx.episode_idx + 1  # Convert to 1-indexed

        # Get all episode sources with fallback support
        with loading("Buscando vídeo..."):
            url_result = get_episode_url_and_source(
                ctx.anime_title,
                episode,
                current_player_url=current_player_url,
                anilist_id=ctx.anilist_id,
                season=getattr(args, "season", None) or 1,
            )
            if url_result.is_local and url_result.player_url:
                sources = [(url_result.player_url, "local", None)]
            else:
                sources = build_episode_sources(
                    ctx.anime_title,
                    episode,
                    url_result,
                    include_source_context=True,
                    defer_alternatives=True,
                )
            logger.info(f"[DEBUG] Final sources count: {len(sources)}")

        if not sources:
            show_error("Nenhuma fonte conseguiu extrair o video.")
            show_info(
                "O episódio pode estar indisponível em todas as fontes. Tente outro episódio ou espere e tente novamente mais tarde."
            )
            break

        # Use first source for initial display
        initial_source = sources[0][1]

        # Format progress string
        from services.anime.progress_service import get_episode_progress_info
        from services.anilist.anilist_service import AniListDiscoveryResult

        anilist_result = None
        if ctx.anilist_id:
            anilist_result = AniListDiscoveryResult(
                anilist_id=ctx.anilist_id,
                anilist_title=ctx.anilist_title,
                total_episodes=ctx.total_episodes_anilist,
                found=True,
                authenticated=True,
            )

        progress_info = get_episode_progress_info(episode, ctx.num_episodes, anilist_result)

        logger.info(f"▶️  Iniciando reprodução do episódio {progress_info.progress_str}...")
        if len(sources) > 1:
            logger.info(f"   Fontes disponíveis: {', '.join(s[1] for s in sources)}")
        else:
            logger.info(f"   Fonte: {initial_source}")
        logger.info(f"   URL: {sources[0][0][:80]}{'...' if len(sources[0][0]) > 80 else ''}\n")

        # Use fallback logic to try each source in priority order
        fallback_result = play_episode_with_fallback(
            player=player,
            sources=sources,
            anime_title=ctx.anime_title,
            episode_number=episode,
            total_episodes=ctx.num_episodes,
            use_ipc=True,
            debug=args.debug,
            anilist_id=ctx.anilist_id,
            anilist_episodes=ctx.total_episodes_anilist,
            extractor=None if url_result.is_local else url_result.resolve_candidate,
            url_probe=None if url_result.is_local else probe_url_playable,
        )

        playback_result = fallback_result.playback_result
        source_used = fallback_result.source_used
        all_failed = fallback_result.all_failed

        if url_result.is_local and playback_result.exit_code not in (0, 3):
            logger.info("Arquivo local não abriu; buscando uma URL online atualizada.")
            fresh_result = get_episode_url_and_source(
                ctx.anime_title,
                episode,
                anilist_id=ctx.anilist_id,
                season=getattr(args, "season", None) or 1,
                use_local=False,
            )
            if fresh_result.success and not fresh_result.is_local:
                url_result = fresh_result
                sources = build_episode_sources(
                    ctx.anime_title,
                    episode,
                    fresh_result,
                    include_source_context=True,
                    defer_alternatives=True,
                )
                fallback_result = play_episode_with_fallback(
                    player=player,
                    sources=sources,
                    anime_title=ctx.anime_title,
                    episode_number=episode,
                    total_episodes=ctx.num_episodes,
                    use_ipc=True,
                    debug=args.debug,
                    anilist_id=ctx.anilist_id,
                    anilist_episodes=ctx.total_episodes_anilist,
                    extractor=url_result.resolve_candidate,
                    url_probe=probe_url_playable,
                )
                playback_result = fallback_result.playback_result
                source_used = fallback_result.source_used
                all_failed = fallback_result.all_failed

        exit_code = playback_result.exit_code
        error_hint = (
            playback_result.data.get("error_hint")
            if isinstance(playback_result.data, dict)
            else None
        )
        final_episode = (
            playback_result.data.get("episode", episode) if playback_result.data else episode
        )

        # Show appropriate message based on playback outcome
        if exit_code == 0:
            show_info(f"Reprodução concluída (Fonte: {source_used})", title="Playback")
        elif exit_code == 3:
            show_warning("Reprodução interrompida pelo usuário", title="Playback")
        elif all_failed:
            show_error("Nenhuma fonte conseguiu reproduzir o episódio")
            sources_tried = ", ".join(f"{source}" for source, _ in fallback_result.sources_tried)
            show_info(
                f"Fontes tentadas: {sources_tried}\nTente trocar de fonte manualmente ou verifique sua conexão."
            )
        else:
            show_warning(f"Erro ao reproduzir (código: {exit_code})")
            if error_hint:
                show_error(error_hint)

        logger.info(
            f"📊 Reprodução encerrada: \n\tExit code: {exit_code}\n\tAção: {playback_result.action}"
        )

        # Log MPV exit code if it's not a normal exit
        if exit_code not in [0, 3]:  # 0=normal, 3=user quit with 'q'
            logger.info(f"⚠️  MPV exit code: {exit_code}")
            if exit_code == 2:
                logger.info("    (Possível erro ao reproduzir ou janela fechada)")

        # Only clear terminal if playback was successful
        # If there was an error, keep messages visible for user to read
        if exit_code != 0:
            # Error occurred - give user time to see error messages
            pause()

        # Save the URL that was played so next iteration can try pattern derivation
        if exit_code in (0, 3):
            current_player_url = fallback_result.player_url
        else:
            current_player_url = None

        # Update context with actual episode watched (accounts for Shift+N navigation)
        # PlaybackContext is immutable, so create a new one with updated episode_idx
        # Context tracks playback position (what was played), not watch status (what was confirmed)
        ctx = PlaybackContext(
            anime_title=ctx.anime_title,
            episode_idx=final_episode - 1,  # Convert 1-indexed to 0-indexed
            source=ctx.source,
            anilist_id=ctx.anilist_id,
            anilist_title=ctx.anilist_title,
            total_episodes_anilist=ctx.total_episodes_anilist,
            num_episodes=ctx.num_episodes,
            episode_list=ctx.episode_list,
        )

        # Handle post-playback confirmation only on successful playback.
        # On errors, skip confirmation to avoid accidental history corruption.
        if exit_code == 0:
            confirmed = handle_post_playback_confirmation(
                anime_title=ctx.anime_title,
                episode_number=final_episode,
                num_episodes=ctx.num_episodes,
                anilist_id=ctx.anilist_id,
                source=source_used,
                total_episodes_anilist=ctx.total_episodes_anilist,
                is_local=url_result.is_local,
                file_path=url_result.file_path,
                source_url=next(
                    (
                        referrer
                        for _, source, referrer in sources
                        if source == source_used and referrer
                    ),
                    None,
                ),
                season=getattr(args, "season", None) or 1,
            )
        else:
            confirmed = False

        # Check for sequels when last episode is watched and confirmed
        if confirmed and ctx.anilist_id and final_episode == ctx.num_episodes:
            from services.anime import offer_sequel_and_continue

            if offer_sequel_and_continue(ctx.anilist_id, args):
                return  # Sequel started, exit this flow

        # Post-playback action layer
        while True:
            selected_opt = menu_navigate(
                build_post_playback_options(ctx), msg="O que quer fazer agora?"
            )

            if not selected_opt:
                return  # Exit to main menu

            if selected_opt == "↩️  Voltar ao menu anterior":
                return

            if is_next(selected_opt):
                ctx = navigate_episodes(ctx, "next")
                break

            if is_prev(selected_opt):
                ctx = navigate_episodes(ctx, "previous")
                break

            if is_replay(selected_opt):
                ctx = navigate_episodes(ctx, "replay")
                break

            if selected_opt == "📋 Escolher outro episódio":
                selected_ctx = select_episode_from_menu(ctx)
                if selected_ctx is None:
                    continue  # Back to action layer
                ctx = selected_ctx
                break

            if selected_opt == "📥 Baixar para assistir depois":
                handle_anime_download(ctx, args)
                continue  # Stay in action layer

            if selected_opt == "🔄 Trocar fonte":
                from services.anime import switch_anime_source
                from services.anime.playback_service import prepare_playback_from_search

                result = switch_anime_source(ctx.anime_title, args, ctx.anilist_id)
                new_anime, new_episode_idx = result
                if new_anime and new_episode_idx is not None:
                    new_ctx = prepare_playback_from_search(new_anime, new_episode_idx, source)
                    if new_ctx:
                        ctx = navigate_episodes(new_ctx, "choose", new_episode_idx)
                        break
                else:
                    show_warning("Troca de fonte cancelada ou não foi possível trocar de fonte.")


def handle_random_anime(args) -> None:
    """Handle --random flag to pick and play a random anime.

    Args:
        args: Command line arguments
    """
    from services.anime.random_anime_service import (
        handle_random_anime as service_handler,
    )

    service_handler(args)
