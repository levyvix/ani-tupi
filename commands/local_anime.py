"""Local anime library browsing and playback.

Handles offline viewing of downloaded anime episodes with:
- Episode selection and playback
- Post-playback navigation (Next, Previous, Replay, Back)
- AniList sync with offline queue for failures
- Automatic file cleanup after successful sync
"""

from pathlib import Path

from commands._shared import build_nav_options, is_next, is_prev, is_replay
from models.config import get_data_path
from services.anime.local_anime_service import LocalAnimeService
from utils.logging import get_logger
from ui.components import menu_navigate
from utils.video_player import VideoPlayer
from utils.persistence import JSONStore

logger = get_logger(__name__)

# Escape hatch offered when the local selector is opened from a flow that can
# also stream (for example the AniList airing menu).
ONLINE_EPISODES_OPTION = "🌐 Buscar episódios online"
_ONLINE = object()


def _sanitize_title(raw_title: str) -> str:
    """Sanitize anime title to prevent path traversal."""
    safe_title = Path(raw_title).name
    if not safe_title or safe_title != raw_title:
        raise ValueError("Título de anime inválido")
    return safe_title


def _extract_selected_title(selection: str) -> str:
    """Extract anime title from formatted selection string."""
    return _sanitize_title(selection.split(" (")[0])


def _discover_anilist_id(selected_title: str) -> int | None:
    """Discover AniList ID for local anime title."""
    from services.anilist.anilist_service import (
        get_anilist_id_from_title,
        get_anilist_id_with_interactive_fallback,
    )

    anilist_id = None
    try:
        # Check if this is first watched episode (non-interactive load of history)
        try:
            history_path = get_data_path()
            history_store = JSONStore(history_path / "history.json")
            history_data = history_store.load({})
            is_first_watched = selected_title not in history_data
        except (OSError, ValueError, TypeError) as exc:
            logger.warning(
                "Could not read history before AniList discovery for '%s': %r",
                selected_title,
                exc,
                exc_info=True,
            )
            is_first_watched = True

        if is_first_watched:
            # Interactive discovery for first watched episode
            anilist_id = get_anilist_id_with_interactive_fallback(
                selected_title,
                strict_threshold=95,
            )
        else:
            # Standard discovery (use cached result if available)
            anilist_id = get_anilist_id_from_title(selected_title)
    except Exception as exc:
        logger.warning(
            "AniList discovery failed for local anime '%s'; continuing without ID: %r",
            selected_title,
            exc,
            exc_info=True,
        )

    return anilist_id


def _format_anime_list(service: LocalAnimeService, anime_titles: list[str]) -> list[str]:
    """Format anime list with downloaded episode counts."""
    anime_list_with_counts = []
    for title in anime_titles:
        info = service.get_anime_info(title)
        count = info["total_episodes"]
        anime_list_with_counts.append(f"{title} ({count} eps)")
    return anime_list_with_counts


def _episodes_for_anime(
    service: LocalAnimeService,
    anime_title: str,
    anilist_id: int | None,
) -> list[tuple[int, Path]]:
    """Return downloaded episodes, preferring the AniList identity.

    The airing monitor stores files under ``anilist-<id>`` and may use a
    different display title than the one the user is browsing, so identity is
    the reliable key. Title lookup remains as a fallback for legacy downloads.
    """
    if anilist_id is not None:
        episodes = service.get_downloaded_episodes_by_identity(
            anilist_id,
            anime_title=anime_title,
        )
        if episodes:
            return episodes
    try:
        return service.get_downloaded_episodes(anime_title)
    except FileNotFoundError:
        # Auto-cleanup after a successful sync can remove the last episode and
        # its directory. That means an empty library, not an unknown anime.
        return []


def _select_episode_action(selected_title: str, selected_ep_num: int) -> str | None:
    """Show episode action menu before playback."""
    opts = ["▶️  Assistir agora", "🗑️  Apagar episódio"]
    return menu_navigate(
        opts,
        msg=f"📺 {selected_title} - Episódio {selected_ep_num}",
        enable_search=False,
    )


def _select_downloaded_episode(
    anime_title: str,
    episodes: list[tuple[int, Path]],
    *,
    continue_from: int | None,
    allow_online: bool,
) -> int | object | None:
    """Show the downloaded-episode selector.

    ``continue_from`` is the last watched episode number (1-indexed). When a
    downloaded episode continues the viewing order, it is offered first so the
    common "continue where I left off" path is a single selection.
    """
    numbers = [number for number, _ in episodes]
    options: list[str] = []
    option_map: dict[str, int] = {}

    if continue_from is not None:
        next_number = next((number for number in numbers if number >= continue_from + 1), None)
        if next_number is not None:
            label = f"▶️  Continuar do episódio {next_number}"
            options.append(label)
            option_map[label] = next_number

    for number in numbers:
        label = f"Episódio {number}"
        options.append(label)
        option_map[label] = number

    if allow_online:
        options.append(ONLINE_EPISODES_OPTION)

    selection = menu_navigate(options, msg=f"📂 {anime_title} - Selecione um episódio")
    if selection is None:
        return None
    if selection == ONLINE_EPISODES_OPTION:
        return _ONLINE
    return option_map[selection]


def _show_post_playback_menu(
    episodes: list[tuple[int, Path]],
    final_episode: int,
) -> str | None:
    """Show post-playback action menu.

    ``episodes`` must already reflect what is still on disk: the watched file
    may have been removed automatically after a successful AniList sync.
    """
    numbers = [ep_num for ep_num, _ in episodes]
    current_idx = numbers.index(final_episode) if final_episode in numbers else None
    current_exists = current_idx is not None
    has_next = current_idx is not None and current_idx < len(episodes) - 1
    has_prev = current_idx is not None and current_idx > 0
    menu_back = "📚 Voltar à biblioteca do anime"
    # When there is no next episode, the library return becomes the primary
    # action; with a next episode it stays in extras below the navigation.
    extra = [menu_back] if has_next else []
    if current_exists:
        extra.append("🗑️  Apagar episódio atual")
    extra.append("📂 Voltar à biblioteca local")
    opts = build_nav_options(
        has_next,
        has_prev,
        extra,
        back_label=menu_back,
    )
    if not current_exists:
        # The played file is gone, so replay would only fail.
        opts = [option for option in opts if not is_replay(option)]
    return menu_navigate(opts, msg="O que quer fazer agora?", enable_search=False)


def _delete_downloaded_episode(
    service: LocalAnimeService,
    anime_title: str,
    episode_num: int,
    anilist_id: int | None,
) -> None:
    """Delete one downloaded episode and report the outcome."""
    try:
        if anilist_id is None:
            deleted = service.delete_episode(anime_title, episode_num)
        else:
            deleted = service.delete_episode(anime_title, episode_num, anilist_id=anilist_id)
    except Exception as exc:
        logger.warning(
            "⚠️  Erro ao apagar episódio %s de '%s': %r",
            episode_num,
            anime_title,
            exc,
            exc_info=True,
        )
        return

    if deleted:
        logger.info(f"🗑️  Episódio {episode_num} apagado")
    else:
        logger.info("❌ Episódio não encontrado para apagar")


def _run_episode_loop(
    service: LocalAnimeService,
    anime_title: str,
    *,
    anilist_id: int | None = None,
    selected_episode: int | None = None,
    continue_from: int | None = None,
    allow_online: bool = False,
    confirm_action: bool = True,
) -> bool:
    """Run the downloaded-episode selector and playback loop for one anime.

    Returns ``False`` only when the user asked to search online instead; the
    caller is then responsible for falling back to the online flow.
    """
    # Reuse one player for the whole session so autoplay toggled during
    # playback (Shift+A) survives episode transitions.
    player = VideoPlayer()

    while True:
        try:
            episodes = _episodes_for_anime(service, anime_title, anilist_id)
        except (FileNotFoundError, ValueError):
            logger.info(f"❌ Anime não encontrado: {anime_title}")
            return True

        if not episodes:
            logger.info(f"❌ Nenhum episódio encontrado para {anime_title}")
            return True

        episode_numbers = [ep_num for ep_num, _ in episodes]
        if selected_episode not in episode_numbers:
            selected_episode = None

        # Episode selection + per-episode menu
        if selected_episode is None:
            choice = _select_downloaded_episode(
                anime_title,
                episodes,
                continue_from=continue_from,
                allow_online=allow_online,
            )
            if choice is _ONLINE:
                return False
            if choice is None:
                return True
            selected_episode = choice

            if confirm_action:
                episode_action = _select_episode_action(anime_title, selected_episode)
                if not episode_action:
                    selected_episode = None
                    continue

                if episode_action == "🗑️  Apagar episódio":
                    _delete_downloaded_episode(service, anime_title, selected_episode, anilist_id)
                    selected_episode = None
                    continue

        ep_path = next(
            (file_path for ep_num, file_path in episodes if ep_num == selected_episode), None
        )
        if not ep_path:
            logger.info("❌ Episódio não encontrado")
            selected_episode = None
            continue

        file_url = f"file://{ep_path.resolve()}"
        local_episodes = [(ep_num, f"file://{path.resolve()}") for ep_num, path in episodes]

        logger.info(f"▶️  {anime_title} · Episódio {selected_episode}")
        logger.debug(f"   Arquivo: {ep_path}")

        playback_result = player.play_episode(
            url=file_url,
            anime_title=anime_title,
            episode_number=selected_episode,
            total_episodes=None,
            source="local",
            use_ipc=True,
            anilist_id=anilist_id,
            local_episodes=local_episodes,
        )

        exit_code = playback_result.exit_code if playback_result else 2
        playback_action = playback_result.action if playback_result else "quit"
        if playback_result and exit_code not in (0, 3):
            data = playback_result.data
            hint = data.get("error_hint") if isinstance(data, dict) else None
            logger.error(hint or "Não foi possível reproduzir o arquivo local.")

        final_episode = selected_episode
        if (
            playback_result
            and isinstance(playback_result.data, dict)
            and isinstance(playback_result.data.get("episode"), int)
        ):
            final_episode = playback_result.data["episode"]

        final_ep_path = next(
            (file_path for ep_num, file_path in episodes if ep_num == final_episode),
            ep_path,
        )

        if anilist_id is None:
            anilist_id = _discover_anilist_id(anime_title)

        from commands.anime import handle_post_playback_confirmation

        auto_next = playback_action == "auto-next" and exit_code == 0
        confirmed = handle_post_playback_confirmation(
            anime_title=anime_title,
            episode_number=final_episode,
            num_episodes=None,
            anilist_id=anilist_id,
            source="local",
            is_local=True,
            file_path=final_ep_path,
            auto_confirm=auto_next,
        )
        if confirmed:
            continue_from = max(continue_from or 0, final_episode)

        # A successful AniList sync may have removed the local file (and its
        # directory) automatically. Refresh before offering post-playback
        # actions so stale files are never shown as deletable or replayable.
        try:
            episodes = _episodes_for_anime(service, anime_title, anilist_id)
        except (FileNotFoundError, ValueError):
            logger.info(f"❌ Anime não encontrado: {anime_title}")
            return True

        if not episodes:
            # Cleanup removed the last download. Return to the calling menu.
            return True

        if auto_next and isinstance(final_episode, int):
            next_episode = next(
                (ep_num for ep_num, _ in episodes if ep_num > final_episode),
                None,
            )
            if next_episode is None:
                logger.info("✅ Último episódio assistido!")
                return True
            selected_episode = next_episode
            continue

        post_playback_action = _show_post_playback_menu(episodes, final_episode)
        current_idx = next(
            (i for i, (ep_num, _) in enumerate(episodes) if ep_num == final_episode),
            None,
        )

        if not post_playback_action:
            selected_episode = None
            continue

        if post_playback_action == "📂 Voltar à biblioteca local":
            return True

        if is_next(post_playback_action) and current_idx is not None:
            selected_episode = (
                episodes[current_idx + 1][0] if current_idx < len(episodes) - 1 else None
            )
            continue

        if is_prev(post_playback_action) and current_idx is not None:
            selected_episode = episodes[current_idx - 1][0] if current_idx > 0 else None
            continue

        if is_replay(post_playback_action):
            selected_episode = final_episode
            continue

        if post_playback_action == "📚 Voltar à biblioteca do anime":
            selected_episode = None
            continue

        if post_playback_action == "🗑️  Apagar episódio atual":
            _delete_downloaded_episode(service, anime_title, final_episode, anilist_id)
            selected_episode = None
            continue


def play_downloaded_episodes(
    anime_title: str,
    *,
    anilist_id: int | None = None,
    continue_from: int | None = None,
    allow_online: bool = False,
) -> bool:
    """Open the downloaded-episode selector for one anime.

    Returns ``True`` when the local flow handled the session. Returns ``False``
    when there are no downloaded episodes or the user chose to search online;
    callers should then fall back to the regular online playback flow.

    ``continue_from`` is the last watched episode number (1-indexed), used to
    offer "continue from where I left off" first.
    """
    service = LocalAnimeService()
    try:
        episodes = _episodes_for_anime(service, anime_title, anilist_id)
    except (FileNotFoundError, ValueError):
        return False
    if not episodes:
        return False

    return _run_episode_loop(
        service,
        anime_title,
        anilist_id=anilist_id,
        continue_from=continue_from,
        allow_online=allow_online,
        confirm_action=False,
    )


def handle_local_library_playback(args) -> None:
    """Handle local anime library browsing and playback.

    Allows users to:
    1. Select downloaded anime from library
    2. Select episode to play
    3. Play episode offline
    4. Navigate to next/previous episodes or replay
    5. Sync progress to AniList with offline queue fallback
    """
    while True:
        service = LocalAnimeService()
        anime_list = service.get_downloaded_anime_list()

        if not anime_list:
            logger.info(
                "Biblioteca Local vazia. Use “Baixar para assistir depois” no menu de reprodução."
            )
            return

        anime_list_with_counts = _format_anime_list(service, anime_list)
        selected = menu_navigate(
            anime_list_with_counts,
            msg="📂 Biblioteca Local - Selecione um anime",
        )
        if not selected:
            return

        selected_title = _extract_selected_title(selected)
        _run_episode_loop(service, selected_title)
