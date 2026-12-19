"""AniList anime operations."""

from pydantic import ValidationError

from models.models import AniListMediaListEntry, AniListRelationEdge, AniListRelationNode
from services.anilist.anime_catalog_operations import AnimeCatalogOperationsMixin
from services.anilist.client_protocol import AiringWatchQueryResult
from services.anime.airing_grace import is_monitor_eligible
from utils.logging import get_logger

__all__ = ["AnimeOperationsMixin"]

logger = get_logger(__name__)


class AnimeOperationsMixin(AnimeCatalogOperationsMixin):
    """Mixin providing anime-specific AniList operations."""

    def is_in_any_list(self, anime_id: int) -> bool:
        """Check if anime is in any of the user's lists.

        Args:
            anime_id: AniList anime ID

        Returns:
            True if anime is in any list, False otherwise

        """
        if not self.is_authenticated():
            return False

        # Ensure we have user_id
        if not self.user_id:
            user_info = self.get_viewer_info()
            if user_info:
                self.user_id = user_info.id
            else:
                return False

        query = """
        query ($userId: Int, $mediaId: Int) {
            MediaList(userId: $userId, mediaId: $mediaId) {
                id
                status
            }
        }
        """

        variables = {"userId": self.user_id, "mediaId": anime_id}

        try:
            result = self._query(query, variables)
            return result is not None and "MediaList" in result and result["MediaList"] is not None
        except (KeyError, TypeError, ValidationError):
            return False

    def add_to_list(self, anime_id: int, status: str = "CURRENT") -> bool:
        """Add anime to user's list.

        Args:
            anime_id: AniList anime ID
            status: List status (CURRENT, PLANNING, COMPLETED, PAUSED, DROPPED, REPEATING)

        Returns:
            True if successful

        """
        mutation = """
        mutation ($mediaId: Int, $status: MediaListStatus) {
            SaveMediaListEntry(mediaId: $mediaId, status: $status) {
                id
                status
                media {
                    id
                    idMal
                    title {
                        romaji
                    }
                }
            }
        }
        """

        variables = {"mediaId": anime_id, "status": status}

        try:
            result = self._query(mutation, variables)
            if result and "SaveMediaListEntry" in result:
                return True
            return False
        except (KeyError, TypeError, ValidationError):
            return False

    def get_anime_relations(self, anime_id: int) -> list[AniListRelationEdge]:
        """Get anime relations (sequels, prequels, related, etc).

        Args:
            anime_id: AniList anime ID

        Returns:
            List of relation edges with node metadata (id, title, type, status, startDate)
        """
        query = """
        query ($id: Int) {
            Media(id: $id, type: ANIME) {
                relations {
                    edges {
                        relationType
                        node {
                            id
                            idMal
                            type
                            title {
                                romaji
                                english
                                native
                            }
                            episodes
                            status
                            startDate {
                                year
                                month
                                day
                            }
                        }
                    }
                }
            }
        }
        """

        variables = {"id": anime_id}

        try:
            result = self._query(query, variables)
            if result and "Media" in result and "relations" in result["Media"]:
                edges = result["Media"]["relations"]["edges"]
                return [AniListRelationEdge.model_validate(edge) for edge in edges]
            return []
        except (KeyError, TypeError, ValidationError):
            return []

    def get_sequels(self, anime_id: int) -> list[AniListRelationNode]:
        """Get direct sequels of an anime.

        Args:
            anime_id: AniList anime ID

        Returns:
            List of sequel anime nodes with: id, title, episodes
        """
        relations = self.get_anime_relations(anime_id)

        # Filter for SEQUEL type relations and ANIME type nodes
        sequels = [
            edge.node
            for edge in relations
            if edge.relationType == "SEQUEL" and edge.node.type == "ANIME"
        ]

        return sequels

    def get_media_list_entry(self, anime_id: int) -> AniListMediaListEntry | None:
        """Get user's media list entry for an anime.

        Args:
            anime_id: AniList anime ID

        Returns:
            MediaList entry with: id, status, progress, score, or None if not in list
        """
        if not self.is_authenticated():
            return None

        # Ensure we have user_id
        if not self.user_id:
            user_info = self.get_viewer_info()
            if user_info:
                self.user_id = user_info.id
            else:
                return None

        query = """
        query ($userId: Int, $mediaId: Int) {
            MediaList(userId: $userId, mediaId: $mediaId) {
                id
                status
                progress
                score
                startedAt {
                    year
                    month
                    day
                }
                completedAt {
                    year
                    month
                    day
                }
            }
        }
        """

        variables = {"userId": self.user_id, "mediaId": anime_id}

        try:
            result = self._query(query, variables)
            if result and "MediaList" in result and result["MediaList"]:
                return AniListMediaListEntry.model_validate(result["MediaList"])
            return None
        except (KeyError, TypeError, ValidationError):
            return None

    def get_airing_episodes_for_watching(self) -> list[dict]:
        """Get user's watching anime with next airing episode info.

        Fetches anime from CURRENT list with airing episode data to support
        the "Novos Episódios" (New Episodes) tab feature.

        Returns:
            List of raw API entries with: progress, media (id, title, nextAiringEpisode, averageScore)
            or empty list if not authenticated or no data available
        """
        if not self.is_authenticated():
            return []

        # Ensure we have user_id
        if not self.user_id:
            user_info = self.get_viewer_info()
            if user_info:
                self.user_id = user_info.id
            else:
                return []

        query = """
        query ($userId: Int) {
            MediaListCollection(userId: $userId, type: ANIME, status: CURRENT) {
                lists {
                    entries {
                        progress
                        media {
                            id
                            idMal
                            title {
                                romaji
                                english
                                native
                            }
                            averageScore
                            status
                            episodes
                            endDate {
                                year
                                month
                                day
                            }
                            nextAiringEpisode {
                                episode
                                airingAt
                            }
                        }
                    }
                }
            }
        }
        """

        variables = {"userId": self.user_id}

        try:
            result = self._query(query, variables)
            if result and "MediaListCollection" in result:
                # Flatten the lists structure
                entries = []
                for list_group in result["MediaListCollection"]["lists"]:
                    entries.extend(list_group["entries"])
                return entries
            return []
        except (KeyError, TypeError, ValidationError):
            return []

    def get_watching_releasing_entries(self) -> AiringWatchQueryResult:
        """Fetch the monitor's current, releasing anime list.

        This method deliberately has a result type because ``[]`` can mean a
        valid empty list. It filters the API's ``CURRENT`` collection to media
        whose own status is ``RELEASING`` and removes duplicate media IDs.
        """
        if not self.is_authenticated():
            return AiringWatchQueryResult([], "authentication", "AniList authentication is missing")

        if not self.user_id:
            try:
                viewer_result = self._query(
                    "query { Viewer { id name } }",
                    {},
                )
            except Exception as exc:
                logger.warning(
                    "Failed to authenticate AniList viewer for airing monitor: %r",
                    exc,
                    exc_info=True,
                )
                return AiringWatchQueryResult([], "api", str(exc))
            viewer = viewer_result.get("Viewer") if viewer_result else None
            if isinstance(viewer, dict) and isinstance(viewer.get("id"), int):
                self.user_id = viewer["id"]
            else:
                return AiringWatchQueryResult(
                    [], "authentication", "AniList viewer could not be authenticated"
                )

        query = """
        query ($userId: Int) {
            MediaListCollection(userId: $userId, type: ANIME, status: CURRENT) {
                lists {
                    entries {
                        progress
                        status
                        media {
                            id
                            title {
                                romaji
                                english
                                native
                            }
                            status
                            episodes
                            endDate {
                                year
                                month
                                day
                            }
                            nextAiringEpisode {
                                episode
                                airingAt
                            }
                        }
                    }
                }
            }
        }
        """

        try:
            result = self._query(query, {"userId": self.user_id})
            collection = result.get("MediaListCollection") if result else None
            if not isinstance(collection, dict) or "lists" not in collection:
                return AiringWatchQueryResult(
                    [], "api", "AniList returned no usable Watching collection"
                )
            lists = collection["lists"]
            if not isinstance(lists, list):
                return AiringWatchQueryResult([], "api", "AniList returned an invalid list shape")

            entries: list[dict] = []
            seen_ids: set[int] = set()
            for list_group in lists:
                if not isinstance(list_group, dict) or not isinstance(
                    list_group.get("entries"), list
                ):
                    return AiringWatchQueryResult(
                        [], "api", "AniList returned an invalid Watching entry group"
                    )
                for entry in list_group["entries"]:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("status") not in (None, "CURRENT"):
                        continue
                    media = entry.get("media")
                    if not isinstance(media, dict) or not is_monitor_eligible(media):
                        continue
                    media_id = media.get("id")
                    if not isinstance(media_id, int) or media_id <= 0 or media_id in seen_ids:
                        continue
                    seen_ids.add(media_id)
                    entries.append(entry)
            return AiringWatchQueryResult(entries)
        except Exception as exc:
            logger.warning(
                "Failed to query AniList Watching airing entries: %s",
                exc,
                exc_info=True,
            )
            message = str(exc)
            lowered = message.lower()
            auth_markers = ("unauthorized", "forbidden", "invalid token", "not authorized")
            error_kind = (
                "authentication" if any(marker in lowered for marker in auth_markers) else "api"
            )
            return AiringWatchQueryResult([], error_kind, message)

    # Descriptive aliases keep the monitor API easy to discover without
    # changing the legacy method's exception behavior.
    get_airing_episodes_for_watching_result = get_watching_releasing_entries
    get_current_releasing_watching = get_watching_releasing_entries
