"""Interactive AniList watch/download actions and source context helpers."""

from typing import Any

from models.config import settings
from services.anilist.client import anilist_client
from services.repository import rep
from services.core import ui_bridge
from services.core.history_service import mark_episode_watched
from utils.logging import get_logger
from services.anime.download_catalog import record_confirmed_remote_playback
from services.anime.local_anime_service import LocalAnimeService
from models.download import AiringSourceBinding
from services.anilist.anilist_service import offer_sequel_and_continue

__all__ = [
    "available_episode_count",
    "confirm_watch_or_download",
    "delete_local_episode_after_watch",
    "download_episodes",
    "maybe_offer_sequel_on_finish",
    "record_playback_source",
    "source_context_for_playback",
]

logger = get_logger(__name__)


def _confirm_watch_or_download(
    selected_anime: str,
    episode_list: list,
    start_episode_idx: int,
    num_episodes: int,
    source: str | None,
    *,
    anilist_id: int | None = None,
    total_episodes_anilist: int | None = None,
    season: int | None = 1,
    variant: str | None = None,
) -> int | None:
    """Ask whether to watch now or download; run download loop if chosen.

    Returns the 0-indexed episode to watch, or ``None`` if the user chose
    download/back/cancel (nothing further to play).
    """
    current_episode_idx = start_episode_idx

    while True:
        episode_number = current_episode_idx + 1
        action = ui_bridge.menu_navigate(
            [
                "▶️ Assistir agora",
                "✅ Marcar como assistido",
                "📥 Baixar para assistir depois",
                "🔙 Voltar",
            ],
            msg=f"O que deseja fazer com o episódio {episode_number}?",
        )

        if action == "🔙 Voltar":
            new_idx = ui_bridge.menu_navigate_episodes(episode_list)
            if not isinstance(new_idx, int):
                return None
            current_episode_idx = new_idx
            continue

        if action == "📥 Baixar para assistir depois":
            _download_episodes(
                selected_anime,
                episode_number,
                num_episodes,
                source,
                anilist_id=anilist_id,
                season=season,
                variant=variant,
            )
            return None

        if action == "✅ Marcar como assistido":
            mark_episode_watched(
                anime=selected_anime,
                episode_idx=current_episode_idx,
                anilist_id=anilist_id,
                source=source,
                total_episodes=num_episodes,
                total_episodes_anilist=total_episodes_anilist,
            )
            logger.info(f"✅ Episódio {episode_number} marcado como assistido.")
            return None

        if action == "▶️ Assistir agora":
            return current_episode_idx

        return None


def _download_episodes(
    selected_anime: str,
    episode_number: int,
    num_episodes: int,
    source: str | None,
    *,
    anilist_id: int | None = None,
    season: int | None = 1,
    variant: str | None = None,
) -> None:
    """Prompt for an episode range and download it."""
    from services.anime.download_service import AnimeDownloadService
    from utils.range_parser import parse_episode_range, RangeParseError

    logger.info(f"📥 Baixar episódios: {selected_anime}")
    logger.info(f"   Total de episódios: {num_episodes}")

    default_range = f"{episode_number}-"
    logger.info(f"   Padrão: {default_range} (do episódio {episode_number} até o fim)\n")

    try:
        range_input = ui_bridge.prompt("Qual intervalo? (pressione Enter para padrão): ").strip()
        if not range_input:
            range_input = default_range
            logger.info(f"   Usando: {range_input}")
        episodes = parse_episode_range(range_input, num_episodes)
    except RangeParseError as e:
        logger.info(f"❌ {e}")
        return

    service = AnimeDownloadService()

    def get_episode_url_for_download(episode_num: int):
        """Get episode URL for download."""
        player_url = rep.search_player(selected_anime, episode_num)
        if player_url:
            return (player_url, source or "unknown")
        return None

    def get_episode_candidates_for_download(episode_num: int):
        """Get alternative URL/source candidates for a failed download."""
        from services.anime.playback_service import get_episode_player_candidates

        return get_episode_player_candidates(selected_anime, episode_num)

    logger.info(f"⏳ Baixando {len(episodes)} episódio(s)...")
    try:
        with ui_bridge.loading(f"Baixando {len(episodes)} episódio(s)..."):
            result = service.download_episodes(
                anime_title=selected_anime,
                range_input=range_input,
                total_episodes=num_episodes,
                get_episode_url=get_episode_url_for_download,
                get_episode_url_candidates=get_episode_candidates_for_download,
                anilist_id=anilist_id,
                season=season,
                source=source,
                variant=variant,
            )

        logger.info(f"{result.summary}")

        if result.successful > 0:
            logger.info(f"✅ {result.successful} episódio(s) baixado(s) com sucesso!")
            logger.info(f"   Localização: {service.download_dir / selected_anime}")
    except Exception as exc:
        logger.warning(
            "❌ Erro ao baixar '%s' (fonte %s): %r",
            selected_anime,
            source,
            exc,
            exc_info=True,
        )


def _available_episode_count(anime_info) -> int | None:
    """Episodes that have actually aired, or None when it can't be determined.

    The "more episodes in other sources" hint only makes sense when we know how
    many episodes actually exist somewhere. For a currently-airing anime AniList
    exposes the next *unaired* episode via ``nextAiringEpisode.episode`` (aired ==
    episode - 1); the ``episodes`` field is the PLANNED total and counts unaired
    episodes too. For a FINISHED anime every planned episode has aired. When
    neither is known we return None so the caller stays silent — "na dúvida, nem
    mostra nada".
    """
    total = anime_info.episodes
    next_airing = getattr(anime_info, "nextAiringEpisode", None)
    if isinstance(next_airing, dict) and next_airing.get("episode"):
        aired = next_airing["episode"] - 1
        return min(aired, total) if total else aired
    if getattr(anime_info, "status", None) == "FINISHED":
        return total
    return None


def _maybe_offer_sequel_on_finish(
    anilist_id: int,
    args,
    current_episode: int,
) -> bool:
    """Offer a sequel when the final episode is reached. Returns True if handled."""
    anilist_episodes = None
    if anilist_id:
        anime_info = anilist_client.get_anime_by_id(anilist_id)
        if anime_info:
            anilist_episodes = _available_episode_count(anime_info)

    return offer_sequel_and_continue(
        anilist_id,
        args,
        current_episode=current_episode,
        anilist_episodes=anilist_episodes,
    )


def _source_context_for_playback(
    anime_title: str,
    source: str | None,
    configured_binding: AiringSourceBinding | None = None,
) -> dict[str, Any]:
    """Return the catalog page context for a successfully played source."""
    if source:
        bindings = []
        if configured_binding is not None:
            bindings = [configured_binding, *configured_binding.alternatives]
        for binding in bindings:
            if binding.source == source:
                return {
                    "anime_url": binding.anime_url,
                    "params": binding.params,
                    "season": None,
                    "variant": binding.variant,
                }

        anime_to_urls = getattr(rep, "anime_to_urls", {})
        if isinstance(anime_to_urls, dict):
            for candidate in anime_to_urls.get(anime_title, ()):
                if not isinstance(candidate, (tuple, list)) or len(candidate) < 3:
                    continue
                anime_url, candidate_source, params = candidate[:3]
                if candidate_source != source or not isinstance(anime_url, str):
                    continue
                return {
                    "anime_url": anime_url,
                    "params": params if isinstance(params, dict) else {},
                    "season": None,
                    "variant": None,
                }

    return {"anime_url": None, "params": {}, "season": None, "variant": None}


def _record_playback_source(
    anilist_id: int,
    anime_title: str,
    source: str,
    episode_number: int,
    *,
    configured_binding: AiringSourceBinding | None = None,
    season: int | None = 1,
    variant: str | None = None,
) -> None:
    """Record confirmed remote playback using the source's catalog context."""
    context = _source_context_for_playback(anime_title, source, configured_binding)
    record_confirmed_remote_playback(
        anilist_id,
        anime_title,
        source,
        context["anime_url"],
        season=context["season"] or season,
        variant=context["variant"] if context["variant"] is not None else variant,
        episode_number=episode_number,
        params=context["params"],
    )


def _delete_local_episode_after_watch(
    local_service: LocalAnimeService,
    anime_title: str,
    episode: int,
    anilist_id: int,
) -> None:
    """Remove a local episode after it has been marked as watched.

    If the watched episode is the newest downloaded one, older local episodes
    are removed as well when that behavior is enabled.
    """
    delete_watched = settings.offline_sync.delete_after_watch
    delete_older = settings.offline_sync.delete_older_after_watch
    if not (delete_watched or delete_older):
        return
    try:
        deleted = local_service.delete_after_watch(
            anime_title,
            episode,
            anilist_id=anilist_id,
            delete_watched=delete_watched,
            delete_older=delete_older,
        )
        if episode in deleted:
            logger.info(f"🗑️  Arquivo local deletado (episódio {episode})")
        older = [number for number in deleted if number != episode]
        if older:
            logger.info(f"🗑️  Episódios antigos apagados: {', '.join(map(str, older))}")
    except Exception as exc:
        logger.warning(
            "⚠️  Erro ao deletar arquivo local de '%s' ep %s: %r",
            anime_title,
            episode,
            exc,
            exc_info=True,
        )


confirm_watch_or_download = _confirm_watch_or_download
download_episodes = _download_episodes
available_episode_count = _available_episode_count
maybe_offer_sequel_on_finish = _maybe_offer_sequel_on_finish
source_context_for_playback = _source_context_for_playback
record_playback_source = _record_playback_source
delete_local_episode_after_watch = _delete_local_episode_after_watch
