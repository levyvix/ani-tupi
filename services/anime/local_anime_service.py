"""Local anime library service for offline viewing.

Scans and manages locally downloaded anime episodes.
Provides episode discovery, file listing, and metadata tracking.
"""

import json
from contextlib import contextmanager
from utils.logging import get_logger
from pathlib import Path

from models.config import get_data_path, settings
from models.models import (
    AnimeDownloadDatabase,
)
from services.anime.download_catalog import (
    DownloadCatalog,
    atomic_write_json,
    catalog_lock,
    history_key,
    is_valid_media_file,
    stable_anime_directory,
)

__all__ = ["LocalAnimeService"]

logger = get_logger(__name__)


class LocalAnimeService:
    """Manages the local anime library.

    Scans the download directory for downloaded episodes and provides
    interfaces to browse, list, and play them.
    """

    def __init__(self):
        """Initialize local anime service."""
        self.download_dir = settings.anime_download.download_directory
        self.db_path = get_data_path() / "anime_downloads.json"

    def _catalog(self) -> DownloadCatalog:
        """Build a catalog using the service's possibly test-overridden paths."""
        return DownloadCatalog(self.db_path, self.download_dir)

    def find_episode(
        self,
        anilist_id: int | None,
        episode_number: int,
        *,
        season: int | None = 1,
        variant: str | None = None,
        anime_title: str | None = None,
    ):
        """Return a valid catalog record matching the exact local identity."""
        return self._catalog().find_episode(
            anilist_id,
            episode_number,
            season=season,
            variant=variant,
            anime_title=anime_title,
        )

    def get_episode_by_identity(self, *args, **kwargs):
        """Compatibility alias for callers that use lookup terminology."""
        return self.find_episode(*args, **kwargs)

    def get_downloaded_episodes_by_identity(
        self,
        anilist_id: int | None,
        *,
        anime_title: str | None = None,
        season: int | None = None,
        variant: str | None = None,
    ) -> list[tuple[int, Path]]:
        """Return valid downloaded episodes resolved by AniList identity.

        Unlike :meth:`get_downloaded_episodes`, this does not depend on the
        library directory being named after the title, so downloads stored
        under ``anilist-<id>`` (for example the airing monitor's output) are
        found even when the AniList search title differs from the saved one.
        """
        catalog = self._catalog()
        records = catalog.list_episodes(
            anilist_id,
            anime_title=anime_title,
            season=season,
            variant=variant,
        )
        return [(record.episode_number, catalog.episode_path(record)) for record in records]

    def list_playable_episodes(
        self,
        anilist_id: int | None,
        anime_title: str | None,
        *,
        season: int | None = None,
        variant: str | None = None,
    ) -> list[tuple[int, Path]]:
        """Return valid downloaded episodes, preferring the AniList identity."""
        if anilist_id is not None:
            episodes = self.get_downloaded_episodes_by_identity(
                anilist_id,
                anime_title=anime_title,
                season=season,
                variant=variant,
            )
            if episodes:
                return episodes
        if not anime_title:
            return []
        try:
            return self.get_downloaded_episodes(anime_title)
        except FileNotFoundError:
            return []

    def find_episode_path(
        self,
        anilist_id: int | None,
        episode_number: int,
        *,
        season: int | None = 1,
        variant: str | None = None,
        anime_title: str | None = None,
    ) -> Path | None:
        record = self.find_episode(
            anilist_id,
            episode_number,
            season=season,
            variant=variant,
            anime_title=anime_title,
        )
        if record is None:
            return None
        path = self._catalog().episode_path(record)
        return path if is_valid_media_file(path) else None

    def path_for_record(self, record) -> Path:
        """Resolve a catalog record to its physical path."""
        return self._catalog().episode_path(record)

    def get_downloaded_anime_list(self) -> list[str]:
        """Get list of all downloaded anime titles.

        Returns:
            Sorted list of anime titles that have downloaded episodes
        """
        if not self.download_dir.exists():
            return []

        anime_list = []
        database = self._load_database()
        titles_by_identity = {
            f"anilist-{history.anilist_id}": title
            for title, history in database.anime.items()
            if history.anilist_id is not None
        }
        for anime_dir in self.download_dir.iterdir():
            if anime_dir.is_dir() and self._has_video_files(anime_dir):
                anime_list.append(titles_by_identity.get(anime_dir.name, anime_dir.name))

        return sorted(anime_list)

    def get_downloaded_episodes(self, anime_title: str) -> list[tuple[int, Path]]:
        """Get list of downloaded episodes for an anime.

        Args:
            anime_title: Title of the anime

        Returns:
            List of (episode_number, file_path) tuples, sorted by episode number

        Raises:
            FileNotFoundError: If anime directory doesn't exist
        """
        safe_title = Path(anime_title).name
        if not safe_title or safe_title != anime_title:
            raise ValueError("Título de anime inválido")
        anime_dir = self.download_dir / safe_title
        if not anime_dir.exists():
            history = self._load_database().anime.get(anime_title)
            if history and history.anilist_id is not None:
                anime_dir = self.download_dir / f"anilist-{history.anilist_id}"
        if not anime_dir.exists():
            raise FileNotFoundError(f"Anime directory not found: {anime_title}")

        episodes = []
        video_extensions = (".mkv", ".mp4", ".avi", ".webm")

        for file_path in anime_dir.iterdir():
            if file_path.is_file() and file_path.suffix.lower() in video_extensions:
                try:
                    # Try to parse episode number from filename
                    ep_num = int(file_path.stem)
                    episodes.append((ep_num, file_path))
                except ValueError:
                    logger.warning(f"Skipping file with invalid name: {file_path.name}")
                    continue

        # Sort by episode number
        return sorted(episodes, key=lambda x: x[0])

    def get_episode_metadata(self, anime_title: str, episode_num: int) -> dict | None:
        """Get metadata for a downloaded episode.

        Args:
            anime_title: Title of the anime
            episode_num: Episode number (1-indexed)

        Returns:
            Dictionary with episode metadata (file_size_mb, downloaded_at, source)
            or None if episode not found in database
        """
        db = self._load_database()
        history = db.anime.get(anime_title)

        if not history:
            return None

        episode = history.episodes.get(episode_num)
        if not episode:
            return None

        return {
            "episode_number": episode.episode_number,
            "file_path": str(episode.file_path),
            "file_size_mb": episode.file_size_mb,
            "source": episode.source,
            "downloaded_at": episode.downloaded_at.isoformat(),
            "status": episode.status,
            "anilist_id": episode.anilist_id,
            "season": episode.season,
            "variant": episode.variant,
            "episode_url": episode.episode_url,
        }

    def get_anime_info(self, anime_title: str) -> dict:
        """Get information about downloaded anime.

        Args:
            anime_title: Title of the anime

        Returns:
            Dictionary with anime info: total_episodes, total_size_mb, episodes_list
        """
        try:
            episodes = self.get_downloaded_episodes(anime_title)
            total_size_mb = sum(ep_path.stat().st_size / (1024 * 1024) for _, ep_path in episodes)

            return {
                "title": anime_title,
                "total_episodes": len(episodes),
                "total_size_mb": round(total_size_mb, 2),
                "episode_numbers": [ep_num for ep_num, _ in episodes],
            }
        except FileNotFoundError:
            return {
                "title": anime_title,
                "total_episodes": 0,
                "total_size_mb": 0.0,
                "episode_numbers": [],
            }

    def _history_key_for(
        self,
        database: AnimeDownloadDatabase,
        anime_title: str,
        anilist_id: int | None,
        episode_number: int | None = None,
    ) -> str:
        """Resolve the stored title key, falling back to the AniList identity.

        Callers such as the post-playback cleanup may only know the search or
        display title, which can differ from the title used when the episode
        was downloaded (for example after switching the preferred language).
        The AniList ID is authoritative, so use it when the supplied title is
        not present in the catalog. When multiple keys share the identity,
        prefer the one that actually holds the episode.
        """
        key = history_key(database, anime_title, anilist_id)
        if anilist_id is None or key in database.anime or anime_title in database.anime:
            return key
        matches = [
            (candidate_key, history)
            for candidate_key, history in database.anime.items()
            if history.anilist_id == anilist_id
        ]
        for candidate_key, history in matches:
            if episode_number is not None and episode_number in history.episodes:
                return candidate_key
        return matches[0][0] if matches else key

    @contextmanager
    def _locked_anime(
        self,
        title: str,
        anilist_id: int | None = None,
        episode_number: int | None = None,
    ):
        """Take destination then catalog locks in the same order as transfers."""
        snapshot = self._load_database()
        key = self._history_key_for(snapshot, title, anilist_id, episode_number)
        previous = snapshot.anime.get(key)
        identity = previous.anilist_id if previous else anilist_id
        directory = stable_anime_directory(self.download_dir, title, identity)
        with catalog_lock(directory), catalog_lock(self.db_path):
            # Recheck identity after waiting, as the title key may have changed.
            db = self._load_database()
            key = self._history_key_for(db, title, anilist_id, episode_number)
            current = db.anime.get(key)
            if (current.anilist_id if current else None) != identity:
                yield None
            else:
                yield db, key, directory

    def delete_episode(
        self, anime_title: str, episode_num: int, *, anilist_id: int | None = None
    ) -> bool:
        """Delete a downloaded episode.

        Args:
            anime_title: Title of the anime
            episode_num: Episode number to delete

        Returns:
            True if deleted successfully, False if not found

        This function:
        - Deletes the video file
        - Updates the download database
        - Cleans up empty anime directories
        """
        safe_title = Path(anime_title).name
        if not safe_title or safe_title != anime_title:
            raise ValueError("Título de anime inválido")
        with self._locked_anime(safe_title, anilist_id, episode_num) as locked:
            if locked is None:
                return False
            db, key, anime_dir = locked
            history = db.anime.get(key)
            if not anime_dir.exists():
                return False
            video_extensions = (".mkv", ".mp4", ".avi", ".webm")
            deleted = False
            for file_path in anime_dir.iterdir():
                if file_path.is_file() and file_path.suffix.lower() in video_extensions:
                    try:
                        if int(file_path.stem) == episode_num:
                            file_path.unlink()
                            deleted = True
                            logger.debug(f"Deleted episode {episode_num}: {file_path}")
                            break
                    except ValueError:
                        continue

            if not deleted:
                return False
            if history and episode_num in history.episodes:
                del history.episodes[episode_num]
                history.total_size_mb = sum(ep.file_size_mb for ep in history.episodes.values())
                db.anime[key] = history
                self._save_database_unlocked(db)
            if not any(anime_dir.iterdir()):
                anime_dir.rmdir()
                logger.debug(f"Removed empty directory: {anime_dir}")
            return True

    @staticmethod
    def _video_episode_numbers(anime_dir: Path) -> list[int]:
        """Return episode numbers that have a playable video file in *anime_dir*."""
        video_extensions = (".mkv", ".mp4", ".avi", ".webm")
        numbers = []
        for file_path in anime_dir.iterdir():
            if not file_path.is_file() or file_path.suffix.lower() not in video_extensions:
                continue
            try:
                numbers.append(int(file_path.stem))
            except ValueError:
                continue
        return sorted(numbers)

    def delete_after_watch(
        self,
        anime_title: str,
        episode_number: int,
        *,
        anilist_id: int | None = None,
        delete_watched: bool = True,
        delete_older: bool = True,
    ) -> list[int]:
        """Delete a watched episode and, when it is the newest one, older ones.

        The watched episode only counts as newest while it is still the
        highest-numbered video in the anime directory. Therefore older
        episodes are only removed once the user has caught up with the latest
        download; nothing newer than the watched episode is ever touched.

        Returns:
            Deleted episode numbers, sorted ascending.
        """
        safe_title = Path(anime_title).name
        if not safe_title or safe_title != anime_title:
            raise ValueError("Título de anime inválido")
        with self._locked_anime(safe_title, anilist_id, episode_number) as locked:
            if locked is None:
                return []
            _, _, anime_dir = locked
            if not anime_dir.exists():
                return []
            numbers = self._video_episode_numbers(anime_dir)

        if not numbers:
            return []
        watched_is_newest = episode_number == numbers[-1]
        targets: set[int] = set()
        if delete_watched and episode_number in numbers:
            targets.add(episode_number)
        if delete_older and watched_is_newest:
            targets.update(number for number in numbers if number < episode_number)

        deleted = []
        for number in sorted(targets):
            if self.delete_episode(safe_title, number, anilist_id=anilist_id):
                deleted.append(number)
        return deleted

    def delete_anime(self, anime_title: str) -> bool:
        """Delete all episodes of an anime.

        Args:
            anime_title: Title of the anime to delete

        Returns:
            True if deleted successfully
        """
        safe_title = Path(anime_title).name
        if not safe_title or safe_title != anime_title:
            raise ValueError("Título de anime inválido")
        try:
            with self._locked_anime(safe_title) as locked:
                if locked is None:
                    return False
                db, _, anime_dir = locked
                if not anime_dir.exists():
                    return False

                # Delete all files in directory
                for file_path in anime_dir.iterdir():
                    if file_path.is_file():
                        file_path.unlink()
                anime_dir.rmdir()
                logger.debug(f"Deleted anime directory: {anime_dir}")
                if anime_title in db.anime:
                    del db.anime[anime_title]
                    self._save_database_unlocked(db)
                return True
        except (OSError, ValueError, TypeError, KeyError) as exc:
            logger.error(
                "Failed to delete anime %s: %r",
                anime_title,
                exc,
                exc_info=True,
            )
            return False

    def clear_corrupted_episodes(self, anime_title: str) -> list[int]:
        """Clear episodes marked as corrupted in database.

        Args:
            anime_title: Title of the anime

        Returns:
            List of cleared episode numbers
        """
        with catalog_lock(self.db_path):
            db = self._load_database()
            history = db.anime.get(anime_title)

            if not history:
                return []

            corrupted = [
                ep_num for ep_num, ep in history.episodes.items() if ep.status == "corrupted"
            ]

            for ep_num in corrupted:
                del history.episodes[ep_num]

            if corrupted:
                history.total_size_mb = sum(ep.file_size_mb for ep in history.episodes.values())
                db.anime[anime_title] = history
                self._save_database_unlocked(db)
                logger.info(f"Cleared {len(corrupted)} corrupted episodes from {anime_title}")

            return corrupted

    def _has_video_files(self, directory: Path) -> bool:
        """Check if directory contains any video files.

        Args:
            directory: Directory to check

        Returns:
            True if directory contains video files
        """
        video_extensions = (".mkv", ".mp4", ".avi", ".webm")
        try:
            for file_path in directory.iterdir():
                if file_path.is_file() and file_path.suffix.lower() in video_extensions:
                    return True
        except (OSError, PermissionError):
            pass
        return False

    def _load_database(self) -> AnimeDownloadDatabase:
        """Load download history from disk.

        Returns:
            AnimeDownloadDatabase (empty if not found)
        """
        if not self.db_path.exists():
            return AnimeDownloadDatabase()

        try:
            with open(self.db_path) as f:
                data = json.load(f)
                return AnimeDownloadDatabase.model_validate(data)
        except (OSError, ValueError, TypeError) as exc:
            logger.error(
                "Failed to load download database %s: %r",
                self.db_path,
                exc,
                exc_info=True,
            )
            return AnimeDownloadDatabase()

    def _save_database(self, db: AnimeDownloadDatabase) -> None:
        """Save download history to disk.

        Args:
            db: Database to save
        """
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.db_path, "w") as f:
                json.dump(db.model_dump(mode="json"), f, indent=2, default=str)
            logger.debug(f"Saved download database: {self.db_path}")
        except (OSError, TypeError, ValueError) as exc:
            logger.error(
                "Failed to save download database %s: %r",
                self.db_path,
                exc,
                exc_info=True,
            )

    def _save_database_unlocked(self, db: AnimeDownloadDatabase) -> None:
        """Persist a database while the caller already owns the catalog lock."""
        atomic_write_json(self.db_path, db.model_dump(mode="json"))
