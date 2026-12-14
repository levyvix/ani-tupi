"""AniList anime playback loop and top-level flow orchestration."""

from collections.abc import Callable

from services.repository import rep
from services.core import ui_bridge
from services.core.history_service import save_history
from services.core.startup import ensure_anime_sources
from utils.video_player import VideoPlayer
from utils.logging import get_logger
from services.anime.anime_persistence import (
    load_anilist_mapping,
)
from services.anime.playback_service import play_episode_with_fallback, probe_url_playable
from services.anime.source_management import switch_anime_source
from services.anime.local_anime_service import LocalAnimeService
from services.anime.airing_sources import AiringSourceStore
from services.anime.source_contexts import source_names_for
from services.anime.episode_service import registry as awaiting_registry
from models.download import AiringSourceBinding
from utils.video_player import _format_episode_progress
from services.anime.episode_service import resolve_start_episode_idx, SWITCH_SOURCE
from services.anime.episode_service import load_episode_list, read_local_progress
from services.anime.anime_persistence import persist_anime_choice
from services.anilist.anilist_service import sync_anilist_progress

from services.anime.anilist_selection import (
    build_anilist_post_playback_options,
    get_anilist_titles as _get_anilist_titles,
    prompt_saved_title_choice as _prompt_saved_title_choice,
    resolve_preferred_title,
    search_and_select_anime as _search_and_select_anime,
)
from services.anime.anilist_watch_actions import (
    confirm_watch_or_download as _confirm_watch_or_download,
    delete_local_episode_after_watch as _delete_local_episode_after_watch,
    maybe_offer_sequel_on_finish as _maybe_offer_sequel_on_finish,
    record_playback_source as _record_playback_source,
)

__all__ = [
    "anilist_anime_flow",
    "run_playback_loop",
]

logger = get_logger(__name__)


def _run_playback_loop(
    selected_anime: str,
    source: str | None,
    display_title: str,
    start_episode_idx: int,
    episode_list: list,
    anilist_id: int,
    total_episodes: int | None,
    args,
    *,
    source_filter: str | None = None,
    season: int | None = 1,
    variant: str | None = None,
    source_binding: AiringSourceBinding | None = None,
) -> None:
    """Run the playback + AniList-sync loop until the user exits."""
    current_episode_idx = start_episode_idx
    episode_idx = start_episode_idx
    num_episodes = len(episode_list)
    # Reuse one player for the whole playback loop so session state (notably
    # autoplay toggled from MPV) survives when loading the next episode.
    player = VideoPlayer()

    while True:
        episode = current_episode_idx + 1

        local_service = LocalAnimeService()
        local_episode = local_service.find_episode(
            anilist_id,
            episode,
            season=season,
            variant=variant,
            anime_title=selected_anime,
        )
        local_path = None
        is_local = local_episode is not None
        all_sources = []
        if is_local:
            local_path = local_service.path_for_record(local_episode)
            all_sources = [(f"file://{local_path.resolve()}", "local", None)]
        else:
            all_sources = rep.get_all_episode_sources(selected_anime, episode)
            if source_filter:
                all_sources = [
                    candidate for candidate in all_sources if candidate[1] == source_filter
                ]
            if not all_sources:
                logger.info("❌ Nenhuma fonte conseguiu extrair o vídeo.")
                logger.info("   💡 O episódio está indisponível em todas as fontes.")
                break

        progress_str = _format_episode_progress(episode, num_episodes, total_episodes)
        logger.info(f"▶️  Iniciando reprodução do episódio {progress_str}...")

        source_names = [s for _, s, *_ in all_sources]
        if len(source_names) > 1:
            logger.info(f"   🔄 Tentando fontes: {', '.join(source_names)}")
        else:
            logger.info(f"   Fonte: {source_names[0]}")

        fallback_result = play_episode_with_fallback(
            player=player,
            sources=all_sources,
            anime_title=selected_anime,
            episode_number=episode,
            total_episodes=num_episodes,
            use_ipc=True,
            debug=args.debug,
            anilist_id=anilist_id,
            anilist_episodes=total_episodes,
            extractor=None if is_local else rep.search_player_from_page,
            url_probe=None if is_local else probe_url_playable,
        )

        result = fallback_result.playback_result
        source_used = fallback_result.source_used or "unknown"

        # A local file failing to open is allowed one fresh online resolution;
        # voluntary cancellation is preserved and never falls through.
        if is_local and result.exit_code not in (0, 3):
            is_local = False
            all_sources = rep.get_all_episode_sources(selected_anime, episode)
            if source_filter:
                all_sources = [
                    candidate for candidate in all_sources if candidate[1] == source_filter
                ]
            if not all_sources:
                logger.info("❌ O arquivo local falhou e não há fonte online disponível.")
                break
            fallback_result = play_episode_with_fallback(
                player=player,
                sources=all_sources,
                anime_title=selected_anime,
                episode_number=episode,
                total_episodes=num_episodes,
                use_ipc=True,
                debug=args.debug,
                anilist_id=anilist_id,
                anilist_episodes=total_episodes,
                extractor=rep.search_player_from_page,
                url_probe=probe_url_playable,
            )
            result = fallback_result.playback_result
            source_used = fallback_result.source_used or "unknown"

        logger.info("📊 Reprodução encerrada:")
        logger.info(f"   Exit code: {result.exit_code}")
        logger.info(f"   Ação: {result.action}")
        if fallback_result.sources_tried:
            logger.info(f"   Fonte usada: {source_used}")

        error_hint = result.data.get("error_hint") if isinstance(result.data, dict) else None
        if result.exit_code not in [0, 3] and error_hint:
            logger.info(f"   ❌ {error_hint}")

        if result.action == "next":
            if result.data and "episode" in result.data:
                next_episode = result.data["episode"]
                if next_episode <= num_episodes:
                    episode_idx = next_episode - 1
                    current_episode_idx = next_episode - 1
                    if next_episode == num_episodes and _maybe_offer_sequel_on_finish(
                        anilist_id, args, next_episode
                    ):
                        return
                    continue
        elif result.action == "quit":
            if result.data and "episode" in result.data:
                final_episode = result.data["episode"]
                if 1 <= final_episode <= num_episodes:
                    episode_idx = final_episode - 1
                    current_episode_idx = final_episode - 1
                    episode = final_episode
        elif result.action == "auto-next":
            current_episode = result.data.get("episode", episode) if result.data else episode

            if not is_local and not getattr(args, "debug", False):
                _record_playback_source(
                    anilist_id,
                    selected_anime,
                    source_used,
                    current_episode,
                    configured_binding=source_binding,
                    season=season,
                    variant=variant,
                )

            sync_anilist_progress(
                anilist_id,
                current_episode,
                num_episodes,
                total_episodes=total_episodes,
            )

            if is_local:
                _delete_local_episode_after_watch(
                    local_service,
                    selected_anime,
                    current_episode,
                    anilist_id,
                )

            episode_idx = current_episode - 1
            current_episode_idx = current_episode - 1
            next_episode_idx = episode_idx + 1
            if next_episode_idx < num_episodes:
                episode_idx = next_episode_idx
                current_episode_idx = next_episode_idx
                logger.info(f"▶️  Carregando próximo episódio: {episode_idx + 1}")
                continue
            else:
                logger.info("✅ Último episódio assistido!")
                if anilist_id and _maybe_offer_sequel_on_finish(anilist_id, args, current_episode):
                    return
                return
        elif result.action == "previous":
            if result.data and "episode" in result.data:
                prev_episode = result.data["episode"]
                if prev_episode >= 1:
                    episode_idx = prev_episode - 1
                    current_episode_idx = prev_episode - 1
                    continue
        elif result.action == "reload":
            continue
        elif result.action == "mark-menu":
            pass
        elif result.exit_code not in [0, 3]:
            logger.info(f"⚠️  MPV exit code: {result.exit_code}")
            if result.exit_code == 2:
                logger.info(" (Possível erro ao reproduzir ou janela fechada)")

        if result.action != "next":
            if result.exit_code != 0:
                ui_bridge.pause()

            confirm = ui_bridge.menu_navigate(
                ["✅ Sim, assisti até o final", "❌ Não, parei antes."],
                msg=f"Você assistiu o episódio {episode} de '{selected_anime}' até o final?",
            )

            if confirm == "✅ Sim, assisti até o final":
                episode = current_episode_idx + 1
                save_history(selected_anime, episode_idx, anilist_id, source)

                # Delete as soon as the user confirms watching, before the
                # AniList sync, so cleanup never depends on network success.
                if is_local:
                    _delete_local_episode_after_watch(
                        local_service,
                        selected_anime,
                        episode,
                        anilist_id,
                    )

                sync_anilist_progress(
                    anilist_id,
                    episode,
                    num_episodes,
                    total_episodes=total_episodes,
                )

                if not is_local and not getattr(args, "debug", False):
                    _record_playback_source(
                        anilist_id,
                        selected_anime,
                        source_used,
                        episode,
                        configured_binding=source_binding,
                        season=season,
                        variant=variant,
                    )

                if episode == num_episodes and _maybe_offer_sequel_on_finish(
                    anilist_id, args, episode
                ):
                    return

        selected_opt = ui_bridge.menu_navigate(
            build_anilist_post_playback_options(current_episode_idx, num_episodes),
            msg="O que quer fazer agora?",
        )

        if not selected_opt or selected_opt in {
            "🔙 Voltar",
            "↩️  Voltar ao menu anterior",
        }:
            return
        if selected_opt == "▶️  Próximo":
            current_episode_idx += 1
            episode_idx = current_episode_idx
        elif selected_opt == "◀️  Anterior":
            current_episode_idx -= 1
            episode_idx = current_episode_idx
        elif selected_opt == "🔁 Replay":
            pass
        elif selected_opt == "📋 Escolher outro episódio":
            episode_list = rep.get_episode_list(selected_anime)
            new_idx = ui_bridge.menu_navigate_episodes(episode_list)
            if not isinstance(new_idx, int):
                return
            episode_idx = new_idx
            current_episode_idx = new_idx
        elif selected_opt == "🔄 Trocar fonte":
            new_anime, new_episode_idx = switch_anime_source(
                selected_anime, args, anilist_id, display_title
            )
            if new_anime and new_episode_idx is not None:
                selected_anime = new_anime
                episode_idx = new_episode_idx
                current_episode_idx = new_episode_idx
                num_episodes = len(rep.get_episode_list(selected_anime))
                source_filter = None
                season = 1
                variant = None
                source_binding = None


def anilist_anime_flow(
    anime_title: str,
    anilist_id: int,
    args,
    anilist_progress: int = 0,
    display_title: str | None = None,
    total_episodes: int | None = None,
    query_getter: Callable[[str], str] = ui_bridge.prompt,
) -> None:
    """Flow for anime selected from AniList.

    Searches scrapers for the anime and starts normal playback flow.

    Args:
        anime_title: Title to search for (romaji or english)
        anilist_id: AniList ID for syncing
        args: Command line arguments
        anilist_progress: Current episode progress from AniList (0 if not watching)
        display_title: Full bilingual title for display (romaji / english)
        total_episodes: Total number of episodes from AniList (None if unknown)
        query_getter: Callable to get manual search query from user (default: ui_bridge.prompt)
    """
    if not display_title:
        display_title = anime_title

    english_title, romaji_title = _get_anilist_titles(anilist_id)

    ensure_anime_sources()

    if anilist_id:
        rep.anime_to_anilist_id[anime_title] = anilist_id

    active_sources = rep.get_active_sources()
    if active_sources:
        logger.debug(f"ℹ️  Fontes ativas: {', '.join(active_sources)}")

    # 1. Resolve which anime/source to play (saved choice, or search + select).
    saved_title, saved_source, saved_url = (
        load_anilist_mapping(anilist_id) if anilist_id else (None, None, None)
    )

    configured_binding = None
    saved_params = None
    if anilist_id:
        effective_source = AiringSourceStore().effective(anilist_id)
        if effective_source.binding is not None:
            configured_binding = effective_source.binding
            if configured_binding is not None:
                saved_title = configured_binding.title
                saved_source = source_names_for(configured_binding)
                saved_url = configured_binding.anime_url
                saved_params = configured_binding.params

    selected_anime, source, saved_cancelled = _prompt_saved_title_choice(saved_title, saved_source)
    if saved_cancelled:
        return

    if selected_anime is None:
        if english_title and romaji_title:
            resolved = resolve_preferred_title(anilist_id, english_title, romaji_title, anime_title)
            if resolved is None:
                return  # User cancelled
            anime_title = resolved

        selected_anime, source, _used_query = _search_and_select_anime(
            anime_title,
            anilist_id,
            english_title,
            romaji_title,
            display_title,
            query_getter,
        )
        if selected_anime is None:
            return  # User cancelled or nothing found
        # Capture the chosen page URLs from this search result set. The legacy
        # repository view may have been replaced by another concurrent search.
        search_results = rep.search_anime(selected_anime, verbose=False)
    else:
        search_results = None

    use_configured_source = (
        configured_binding is not None
        and selected_anime == configured_binding.title
        and source == configured_binding.source
    )
    source_filter = (
        configured_binding.source
        if use_configured_source and not configured_binding.alternatives
        else None
    )
    playback_season = None
    playback_variant = configured_binding.variant if use_configured_source else None
    playback_binding = configured_binding if use_configured_source else None

    # Clear any stale awaiting episode URLs from previous sessions for this anime.
    awaiting_registry.clear(selected_anime)

    # 2. Persist the resolved choice for next time.
    if anilist_id:
        if search_results is None:
            persist_anime_choice(anilist_id, selected_anime, anime_title, source)
        else:
            persist_anime_choice(
                anilist_id, selected_anime, anime_title, source, search_results=search_results
            )
        shared_binding = AiringSourceStore().effective(anilist_id).binding
        if (
            shared_binding is not None
            and shared_binding.title == selected_anime
            and shared_binding.source == source
        ):
            configured_binding = shared_binding

    # 3. Load the episode list (cache-first).
    episode_load_options = {
        "source_filter": source_filter,
        "season": playback_season,
        "saved_params": saved_params,
    }
    if search_results is not None and selected_anime != saved_title:
        episode_load_options["search_results"] = search_results
    episode_list, scraper_episode_count = load_episode_list(
        selected_anime,
        saved_title,
        saved_source,
        saved_url,
        anilist_id,
        **episode_load_options,
    )
    if episode_list is None:
        return

    # 4. Decide which episode to start from.
    local_progress = read_local_progress(selected_anime)
    while True:
        start_episode_idx = resolve_start_episode_idx(
            selected_anime,
            episode_list,
            anilist_progress,
            local_progress,
            total_episodes,
            scraper_episode_count,
        )
        if start_episode_idx is None:
            return

        if start_episode_idx is not SWITCH_SOURCE:
            break

        # User chose to switch sources: run a fresh search + selection. On
        # success, jump straight to playback with the new source; on cancel,
        # re-show the "de onde continuar" menu.
        new_anime, new_episode_idx = switch_anime_source(
            selected_anime, args, anilist_id, display_title
        )
        if new_anime and new_episode_idx is not None:
            selected_anime = new_anime
            episode_list = rep.get_episode_list(selected_anime)
            scraper_episode_count = len(episode_list)
            start_episode_idx = new_episode_idx
            source_filter = None
            playback_season = None
            playback_variant = None
            playback_binding = None
            break

    if not isinstance(start_episode_idx, int):
        raise ValueError(f"episode_idx should be int, got {type(start_episode_idx)}")

    # 5. Confirm watch vs download.
    watch_episode_idx = _confirm_watch_or_download(
        selected_anime,
        episode_list,
        start_episode_idx,
        len(episode_list),
        source,
        anilist_id=anilist_id,
        total_episodes_anilist=total_episodes,
        season=playback_season,
        variant=playback_variant,
    )
    if watch_episode_idx is None:
        return

    # 6. Play (with AniList sync).
    _run_playback_loop(
        selected_anime,
        source,
        display_title,
        watch_episode_idx,
        episode_list,
        anilist_id,
        total_episodes,
        args,
        source_filter=source_filter,
        season=playback_season,
        variant=playback_variant,
        source_binding=playback_binding,
    )


run_playback_loop = _run_playback_loop
