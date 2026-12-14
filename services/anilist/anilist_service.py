# ruff: noqa: F401  # compatibility patch points retained for extracted collaborators
"""AniList service layer - discovery, sequels, progress sync and scraper cache.

Transport lives in ``services.anilist.client``; this module holds the business
logic built on top of it.

Seções:
- Descoberta de IDs do AniList
- Cache de scraper indexado por AniList
- Sincronização de progresso
- Sequências
"""

import functools
from dataclasses import dataclass

from pydantic import ValidationError
from thefuzz import fuzz

from models.config import settings
from services.repository.episode_cache import cached_anilist_id, episode_ttl, ttl_for_status
from models.models import AniListAnime, AniListSearchResult, Status
from services.anilist.client import anilist_client
from services.core import ui_bridge
from utils.cache import get_cache, clear_cache_by_prefix
from utils.logging import get_logger
from utils.title_utils import normalize_title_for_search

from services.anilist import anilist_discovery
from services.anilist.anilist_discovery import AniListDiscoveryResult

__all__ = [
    "AniListDiscoveryResult",
    "auto_discover_anilist_id",
    "clear_discovery_cache",
    "discover_anilist_info",
    "get_anilist_id_from_title",
    "get_anilist_id_with_interactive_fallback",
    "get_anilist_metadata",
    "get_scraper_cache",
    "set_scraper_cache",
    "sync_anilist_progress",
    "offer_sequel_and_continue",
]

logger = get_logger(__name__)

_SUBMODULES = (anilist_discovery,)


def _sync_submodules() -> None:
    """Propagate legacy module-level patch points into extracted collaborators."""
    namespace = globals()
    for module in _SUBMODULES:
        for name in tuple(module.__dict__):
            if not name.startswith("__") and name in namespace:
                setattr(module, name, namespace[name])


def _wrap(implementation):
    @functools.wraps(implementation)
    def wrapper(*args, **kwargs):
        _sync_submodules()
        return implementation(*args, **kwargs)

    return wrapper


auto_discover_anilist_id = _wrap(anilist_discovery.auto_discover_anilist_id)
get_anilist_id_from_title = _wrap(anilist_discovery.get_anilist_id_from_title)
get_anilist_id_with_interactive_fallback = _wrap(
    anilist_discovery.get_anilist_id_with_interactive_fallback
)
clear_discovery_cache = _wrap(anilist_discovery.clear_discovery_cache)
get_anilist_metadata = _wrap(anilist_discovery.get_anilist_metadata)
discover_anilist_info = _wrap(anilist_discovery.discover_anilist_info)


# === Cache de scraper indexado por AniList ===


def get_scraper_cache(anime_title: str):
    """Get cached scraper data for an anime.

    Args:
        anime_title: Normalized anime title

    Returns:
        ScraperCacheData with episode_urls and episode_count or None if not found
    """
    from models.models import ScraperCacheData

    # Check if episodes cache is enabled
    if not settings.cache.episodes_cache_enabled:
        return None

    try:
        anilist_id = cached_anilist_id(anime_title)

        if anilist_id:
            cache_key = f"episodes:{anilist_id}"
        else:
            cache_key = f"episodes:{anime_title}"

        # Get from unified cache system
        cache_obj = get_cache()
        cached_urls = cache_obj.get(cache_key)

        if cached_urls and isinstance(cached_urls, list):
            return ScraperCacheData(
                episode_urls=cached_urls,  # type: ignore[arg-type]  # unified cache returns Any
                episode_count=len(cached_urls),
                timestamp=0,  # Not used in new system
            )

        return None

    except Exception:
        return None


def set_scraper_cache(anime_title: str, episode_count: int, episode_urls: list[str]) -> None:
    """Save scraper results to cache.

    Args:
        anime_title: Normalized anime title
        episode_count: Number of episodes found
        episode_urls: List of episode URLs
    """
    # Check if episodes cache is enabled
    if not settings.cache.episodes_cache_enabled:
        return

    try:
        cache_obj = get_cache()

        anilist_id = cached_anilist_id(anime_title)

        if anilist_id:
            cache_key = f"episodes:{anilist_id}"
        else:
            cache_key = f"episodes:{anime_title}"

        # Save to unified cache system
        cache_obj.set(cache_key, episode_urls, ttl=episode_ttl(anilist_id))

    except Exception:
        pass  # Silent fail - cache is optional


# === Sincronização de progresso ===


def sync_anilist_progress(
    anilist_id: int,
    episode: int,
    num_episodes: int,
    total_episodes: int | None = None,
) -> None:
    """Sync watched episode progress to AniList and update status if needed.

    Handles PLANNING → CURRENT promotion, CURRENT → COMPLETED on last episode.
    Logs warnings on failure without raising.

    Args:
        anilist_id: AniList media ID
        episode: Episode number just watched (1-indexed)
        num_episodes: Total episodes available (from scrapers)
        total_episodes: Total episodes known by AniList, when available
    """
    if not anilist_client.is_authenticated() or not anilist_id:
        return

    if not anilist_client.is_in_any_list(anilist_id):
        logger.info("📝 Adicionando à sua lista do AniList...")
        anilist_client.add_to_list(anilist_id, Status.CURRENT)
    else:
        entry = anilist_client.get_media_list_entry(anilist_id)
        if entry:
            if entry.status == "PLANNING":
                logger.info("📝 Movendo de 'Planejo Assistir' para 'Assistindo'...")
                anilist_client.add_to_list(anilist_id, Status.CURRENT)
            elif (
                entry.status == "CURRENT"
                and total_episodes is not None
                and total_episodes > 0
                and episode >= total_episodes
            ):
                logger.info("✅ Marcando como 'Completo'...")
                anilist_client.change_status(anilist_id, Status.COMPLETED)

    logger.info(f"🔄 Sincronizando progresso com AniList (Ep {episode})...")
    success = anilist_client.update_progress(anilist_id, episode)
    if success:
        logger.info("✅ Progresso salvo no AniList!")
    else:
        viewer = anilist_client.get_viewer_info()
        if not viewer:
            logger.info("⚠️  Token do AniList expirou")
            logger.info("   Execute: ani-tupi anilist auth")
        else:
            logger.info("⚠️  Não foi possível salvar no AniList (continuando...)")


# === Sequências ===


def _is_anime_released(anime_node) -> bool:
    """Check if an anime has started airing or is finished.

    Args:
        anime_node: AniListRelationNode with status and startDate

    Returns:
        True if anime has started airing (RELEASING or FINISHED), False if not yet released
    """
    if not anime_node:
        return True  # Assume released if no data

    # Check status field
    if hasattr(anime_node, "status"):
        status = anime_node.status
        if status == "NOT_YET_RELEASED":
            return False
        if status in ("RELEASING", "FINISHED"):
            return True

    return True  # Default to released if status is unknown


def offer_sequel_and_continue(
    anilist_id: int,
    args,
    current_episode: int | None = None,
    anilist_episodes: int | None = None,
) -> bool:
    """Check for sequels when last episode is watched and offer to continue.

    Args:
        anilist_id: AniList ID of the anime just watched
        args: Command line arguments
        current_episode: Current episode number (for checking if series is truly complete)
        anilist_episodes: Total episodes on AniList (if known)

    Returns:
        True if user accepted sequel and it started playback, False otherwise
    """
    # Import here to avoid circular dependency
    from services.anime.anilist_integration import anilist_anime_flow

    # Only offer sequels if authenticated
    if not anilist_client.is_authenticated():
        return False

    # `anilist_episodes` here is the count of episodes that have ACTUALLY aired
    # (see _available_episode_count). If the current source stopped before the
    # last aired episode, the gap already exists somewhere — hint at other
    # sources. We never claim certainty (the episode "should" be there) and we
    # stay silent when the aired count is unknown ("na dúvida, nem mostra nada").
    if anilist_episodes and current_episode:
        if current_episode < anilist_episodes:
            next_ep = current_episode + 1
            if anilist_episodes - current_episode == 1:
                logger.info(
                    f"\n💡 Sua fonte vai até o episódio {current_episode}, mas o episódio "
                    f"{next_ep} já foi lançado — deve estar disponível em outra fonte."
                )
            else:
                logger.info(
                    f"\n💡 Sua fonte vai até o episódio {current_episode}, mas os episódios "
                    f"{next_ep} a {anilist_episodes} já foram lançados — devem estar "
                    f"disponíveis em outras fontes."
                )
            return False

    # Get sequels from AniList
    sequels = anilist_client.get_sequels(anilist_id)

    if not sequels:
        return False  # No sequels found

    # Format sequel options
    if len(sequels) == 1:
        sequel = sequels[0]
        sequel_title = anilist_client.format_title(sequel.title)
        is_released = _is_anime_released(sequel)

        # Single sequel: offer multiple options (but suggest Planning if not yet released)
        if is_released:
            menu_options = [
                "▶️ Procurar episódios",
                "📋 Adicionar à 'Planejo Assistir'",
                "❌ Não, parar aqui",
            ]
        else:
            menu_options = ["📋 Adicionar à 'Planejo Assistir'", "❌ Não, parar aqui"]
            sequel_title += " ⏳ (ainda não lançado)"

        choice = ui_bridge.menu_navigate(
            menu_options,
            msg=f"Deseja continuar com a sequência?\n\n→ {sequel_title}",
        )

        if choice == "▶️ Procurar episódios":
            # Get sequel info and start playback
            anilist_anime_flow(
                sequel_title,
                sequel.id,
                args,
                anilist_progress=0,
                display_title=sequel_title,
                total_episodes=sequel.episodes,
            )
            return True
        elif choice == "📋 Adicionar à 'Planejo Assistir'":
            # Add to Planning list without searching for episodes
            success = anilist_client.add_to_list(sequel.id, Status.PLANNING)
            if success:
                logger.info(f"✅ {sequel_title} adicionado à sua lista de 'Planejo Assistir'!")
            else:
                logger.info(f"❌ Erro ao adicionar {sequel_title} à sua lista.")
            return False
    else:
        # Multiple sequels: let user choose and then ask what to do
        sequel_options = []
        for s in sequels:
            title = anilist_client.format_title(s.title)
            is_released = _is_anime_released(s)
            if not is_released:
                title += " ⏳"
            sequel_options.append(title)

        choice = ui_bridge.menu_navigate(
            sequel_options + ["❌ Não, parar aqui"],
            msg="Qual sequência deseja assistir?",
        )

        if choice and choice != "❌ Não, parar aqui":
            # Find selected sequel (removing the ⏳ indicator if present)
            choice_clean = choice.replace(" ⏳", "")
            selected_sequel = next(
                (s for s in sequels if anilist_client.format_title(s.title) == choice_clean),
                None,
            )
            if selected_sequel:
                sequel_title = anilist_client.format_title(selected_sequel.title)
                is_released = _is_anime_released(selected_sequel)

                # Ask what user wants to do (but suggest Planning if not yet released)
                if is_released:
                    action_options = [
                        "▶️ Procurar episódios",
                        "📋 Adicionar à 'Planejo Assistir'",
                        "❌ Cancelar",
                    ]
                else:
                    action_options = [
                        "📋 Adicionar à 'Planejo Assistir'",
                        "❌ Cancelar",
                    ]
                    sequel_title += " ⏳ (ainda não lançado)"

                action_choice = ui_bridge.menu_navigate(
                    action_options,
                    msg=f"O que deseja fazer com {sequel_title}?",
                )

                if action_choice == "▶️ Procurar episódios":
                    anilist_anime_flow(
                        sequel_title,
                        selected_sequel.id,
                        args,
                        anilist_progress=0,
                        display_title=sequel_title,
                        total_episodes=selected_sequel.episodes,
                    )
                    return True
                elif action_choice == "📋 Adicionar à 'Planejo Assistir'":
                    # Add to Planning list without searching for episodes
                    success = anilist_client.add_to_list(selected_sequel.id, Status.PLANNING)
                    if success:
                        logger.info(
                            f"\n✅ {sequel_title} adicionado à sua lista de 'Planejo Assistir'!"
                        )
                    else:
                        logger.info(f"❌ Erro ao adicionar {sequel_title} à sua lista.")
                    return False

    return False
