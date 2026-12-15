"""Catalog, search, status and progress operations for the AniList client."""

from contextvars import ContextVar

from pydantic import ValidationError

from models.models import (
    AniListActivity,
    AniListAnime,
    AniListMediaListEntry,
    Status,
)
from services.anilist.client_protocol import ClientOperationsRequired
from utils.logging import get_logger

__all__ = [
    "AnimeCatalogOperationsMixin",
    "consume_anilist_search_status",
    "reset_anilist_search_status",
]

logger = get_logger(__name__)

# Tracks whether the most recent AniList search response was malformed/transient
# rather than a clean empty result. Context-scoped for concurrent resolutions.
_anilist_search_transient_failure: ContextVar[bool | None] = ContextVar(
    "anilist_search_transient_failure", default=None
)


def reset_anilist_search_status() -> None:
    """Clear the transient-failure marker before invoking AniList search."""
    _anilist_search_transient_failure.set(None)


def consume_anilist_search_status() -> bool | None:
    """Return and clear the transient-failure marker for the current context."""
    status = _anilist_search_transient_failure.get()
    _anilist_search_transient_failure.set(None)
    return status


class AnimeCatalogOperationsMixin(ClientOperationsRequired):  # type: ignore[misc]
    """Catalog, search and progress operations for the AniList client."""

    def get_trending(
        self,
        page: int = 1,
        per_page: int = 20,
        year: int | None = None,
        season: str | None = None,
    ) -> list[AniListAnime]:
        """Get trending anime with optional filters.

        Args:
            page: Page number
            per_page: Items per page
            year: Filter by year (None = all years)
            season: Filter by season (WINTER, SPRING, SUMMER, FALL, or None = all seasons)

        Returns list of anime with: id, title, episodes, coverImage
        """
        query = """
        query ($page: Int, $perPage: Int, $seasonYear: Int, $season: MediaSeason) {
            Page(page: $page, perPage: $perPage) {
                media(type: ANIME, sort: TRENDING_DESC, seasonYear: $seasonYear, season: $season) {
                    id
                    idMal
                    title {
                        romaji
                        english
                        native
                    }
                    episodes
                    averageScore
                    seasonYear
                    season
                }
            }
        }
        """

        variables: dict[str, int | str] = {"page": page, "perPage": per_page}
        if year:
            variables["seasonYear"] = year
        if season:
            variables["season"] = season

        try:
            result = self._query(query, variables)
            media_list = result["Page"]["media"] if result else []
            return [AniListAnime.model_validate(item) for item in media_list]
        except (KeyError, TypeError, ValidationError):
            return []

    def get_user_list(
        self, status: str, page: int = 1, per_page: int = 50
    ) -> list[AniListMediaListEntry]:
        """Get authenticated user's anime list by status.

        Args:
            status: CURRENT, PLANNING, COMPLETED, DROPPED, PAUSED, REPEATING
            page: Page number
            per_page: Items per page

        Returns list with: anime data + progress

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

        # Use MediaListCollection with explicit userId
        query = """
        query ($userId: Int, $status: MediaListStatus) {
            MediaListCollection(userId: $userId, type: ANIME, status: $status) {
                lists {
                    entries {
                        id
                        status
                        progress
                        createdAt
                        media {
                            id
                            idMal
                            title {
                                romaji
                                english
                                native
                            }
                            episodes
                            averageScore
                            seasonYear
                            status
                        }
                    }
                }
            }
        }
        """

        variables = {"userId": self.user_id, "status": status}

        try:
            result = self._query(query, variables)
            if result and "MediaListCollection" in result:
                # Flatten the lists structure
                entries = []
                for list_group in result["MediaListCollection"]["lists"]:
                    entries.extend(list_group["entries"])

                # Sort by createdAt descending (most recent first)
                entries.sort(key=lambda x: x.get("createdAt", 0), reverse=True)

                return [AniListMediaListEntry.model_validate(entry) for entry in entries]
            return []
        except (KeyError, TypeError, ValidationError):
            return []

    def change_status(self, anime_id: int, status: Status) -> bool:
        """Change anime list status.

        Args:
            anime_id: AniList anime ID
            status: New status (Status.CURRENT, Status.PLANNING, Status.COMPLETED, Status.PAUSED, Status.DROPPED, Status.REPEATING)

        Returns:
            True if successful
        """
        if not self.is_authenticated():
            return False

        mutation = """
        mutation ($mediaId: Int, $status: MediaListStatus) {
            SaveMediaListEntry(mediaId: $mediaId, status: $status) {
                id
                status
            }
        }
        """

        variables = {"mediaId": anime_id, "status": Status(status).value}

        try:
            result = self._query(mutation, variables)
            if result and "SaveMediaListEntry" in result:
                return True
            return False
        except (KeyError, TypeError, ValidationError):
            return False

    def update_progress(self, anime_id: int, episode: int) -> bool:
        """Update anime progress.

        Args:
            anime_id: AniList anime ID
            episode: Episode number (1-indexed)

        Returns:
            True if successful

        """
        if not self.is_authenticated():
            return False

        query = """
        mutation ($mediaId: Int, $progress: Int) {
            SaveMediaListEntry(mediaId: $mediaId, progress: $progress) {
                id
                progress
            }
        }
        """

        variables = {"mediaId": anime_id, "progress": episode}

        try:
            result = self._query(query, variables)
            # Check if mutation succeeded
            if result and "SaveMediaListEntry" in result:
                return True
            logger.warning(
                "SaveMediaListEntry mutation failed for anime_id=%d, episode=%d. Result: %s",
                anime_id,
                episode,
                result,
            )
            return False
        except Exception as e:
            # KEPT GENERIC: Exception message content is critical to determine retry/ignore behavior
            # "completed"/"finished" → silent recovery; "progress"/"exceed" → warn; others → error
            error_msg = str(e)
            error_lower = error_msg.lower()

            # Check for specific error conditions
            if "completed" in error_lower or "finished" in error_lower:
                logger.info(
                    "Anime anime_id=%d is already COMPLETED on AniList. Ignoring sync request.",
                    anime_id,
                )
                # Return True because this is not an error - anime is already complete
                return True
            elif "progress" in error_lower and "exceed" in error_lower:
                logger.warning(
                    "Cannot update anime_id=%d ep=%d: "
                    "Episode number exceeds total episodes. "
                    "Check if anilist_id is correct.",
                    anime_id,
                    episode,
                )
            else:
                logger.error(
                    "Failed to update progress for anime_id=%d ep=%d: %s",
                    anime_id,
                    episode,
                    error_msg,
                )
            return False

    def search_anime(self, query_text: str) -> list[AniListAnime]:
        """Search anime by title.

        Returns list of anime matching query
        """
        query = """
        query ($search: String) {
            Page(perPage: 10) {
                media(type: ANIME, search: $search) {
                    id
                    idMal
                    title {
                        romaji
                        english
                        native
                    }
                    episodes
                    averageScore
                    seasonYear
                }
            }
        }
        """

        variables = {"search": query_text}

        try:
            result = self._query(query, variables)
            if result is None:
                logger.warning("AniList search returned no data for '%s'", query_text)
                _anilist_search_transient_failure.set(True)
                return []
            media_list = result["Page"]["media"]
            if not isinstance(media_list, list):
                raise TypeError("AniList search media payload is not a list")
            validated = [AniListAnime.model_validate(item) for item in media_list]
            _anilist_search_transient_failure.set(False)
            return validated
        except (KeyError, TypeError, ValidationError) as exc:
            logger.warning(
                "AniList search returned malformed payload for '%s': %r",
                query_text,
                exc,
                exc_info=True,
            )
            _anilist_search_transient_failure.set(True)
            return []

    def get_anime_by_id(self, anime_id: int) -> AniListAnime | None:
        """Get anime info by AniList ID.

        Args:
            anime_id: AniList anime ID

        Returns:
            Anime data with id, title, episodes, status, startDate, etc. or None if not found

        """
        query = """
        query ($id: Int) {
            Media(id: $id, type: ANIME) {
                id
                idMal
                title {
                    romaji
                    english
                    native
                }
                episodes
                coverImage {
                    medium
                }
                averageScore
                seasonYear
                status
                startDate {
                    year
                    month
                    day
                }
                nextAiringEpisode {
                    episode
                }
            }
        }
        """

        variables = {"id": anime_id}

        try:
            result = self._query(query, variables)
            media_data = result.get("Media") if result else None
            if media_data:
                return AniListAnime.model_validate(media_data)
            return None
        except (KeyError, TypeError, ValidationError):
            return None

    def get_recent_activities(self, limit: int = 5) -> list[AniListActivity]:
        """Get user's recent anime list activities.

        Args:
            limit: Number of recent activities to fetch (default 5)

        Returns:
            List of activity dicts with: type, status, progress, media info, createdAt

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
        query ($userId: Int, $page: Int, $perPage: Int) {
            Page(page: $page, perPage: $perPage) {
                activities(userId: $userId, type: ANIME_LIST, sort: ID_DESC) {
                    ... on ListActivity {
                        id
                        status
                        progress
                        createdAt
                        media {
                            id
                            idMal
                            title {
                                romaji
                                english
                            }
                            episodes
                        }
                    }
                }
            }
        }
        """

        variables = {"userId": self.user_id, "page": 1, "perPage": limit}

        try:
            result = self._query(query, variables)
            activities = result["Page"]["activities"] if result else []
            return [AniListActivity.model_validate(activity) for activity in activities]
        except (KeyError, TypeError, ValidationError):
            return []
