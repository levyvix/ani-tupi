"""Tests for LocalAnimeService.

Uses real file I/O via tmp_path — no mocking of internal code.
Only external tools (video players, HTTP) would be mocked, but this
service has none, so everything runs against real temp directories.
"""

import json
from datetime import datetime
from pathlib import Path

import pytest

from models.models import (
    AnimeDownloadDatabase,
    AnimeDownloadHistory,
    DownloadedEpisode,
)
from services.anime.local_anime_service import LocalAnimeService


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_service(tmp_path: Path, monkeypatch) -> LocalAnimeService:
    """Return a LocalAnimeService wired to tmp_path directories."""
    download_dir = tmp_path / "downloads"
    download_dir.mkdir()
    db_path = tmp_path / "state" / "ani-tupi" / "anime_downloads.json"

    monkeypatch.setattr("models.config.settings.anime_download.download_directory", download_dir)

    svc = LocalAnimeService.__new__(LocalAnimeService)
    svc.download_dir = download_dir
    svc.db_path = db_path
    return svc


def _add_episode_file(
    anime_dir: Path, episode_num: int, ext: str = ".mkv", size_bytes: int = 1024 * 1024
) -> Path:
    """Create a dummy video file for an episode (default 1 MB)."""
    anime_dir.mkdir(parents=True, exist_ok=True)
    ep_file = anime_dir / f"{episode_num}{ext}"
    ep_file.write_bytes(b"x" * size_bytes)
    return ep_file


def _write_db(db_path: Path, db: AnimeDownloadDatabase) -> None:
    """Persist a database to disk."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with open(db_path, "w") as f:
        json.dump(db.model_dump(mode="json"), f, default=str)


def _make_episode_record(
    episode_number: int,
    file_path: Path,
    file_size_mb: float = 100.0,
    source: str = "test_source",
    status: str = "success",
) -> DownloadedEpisode:
    return DownloadedEpisode(
        episode_number=episode_number,
        file_path=file_path,
        file_size_mb=file_size_mb,
        source=source,
        downloaded_at=datetime.now(),
        status=status,
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def svc(tmp_path, monkeypatch):
    return _make_service(tmp_path, monkeypatch)


# ---------------------------------------------------------------------------
# get_downloaded_anime_list
# ---------------------------------------------------------------------------


class TestGetDownloadedAnimeList:
    def test_empty_download_dir_returns_empty_list(self, svc):
        result = svc.get_downloaded_anime_list()
        assert result == []

    def test_download_dir_does_not_exist_returns_empty_list(self, svc):
        svc.download_dir = svc.download_dir / "nonexistent"
        result = svc.get_downloaded_anime_list()
        assert result == []

    def test_returns_anime_with_video_files(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        _add_episode_file(anime_dir, 1)

        result = svc.get_downloaded_anime_list()
        assert result == ["Naruto"]

    def test_ignores_dirs_without_video_files(self, svc):
        empty_dir = svc.download_dir / "EmptyAnime"
        empty_dir.mkdir()
        (empty_dir / "notes.txt").write_text("not a video")

        result = svc.get_downloaded_anime_list()
        assert result == []

    def test_returns_sorted_list(self, svc):
        for name in ["Zoro", "Attack on Titan", "Bleach"]:
            _add_episode_file(svc.download_dir / name, 1)

        result = svc.get_downloaded_anime_list()
        assert result == ["Attack on Titan", "Bleach", "Zoro"]

    def test_all_video_extensions_recognised(self, svc):
        for ext in [".mkv", ".mp4", ".avi", ".webm"]:
            anime_name = f"Anime_{ext[1:]}"
            anime_dir = svc.download_dir / anime_name
            _add_episode_file(anime_dir, 1, ext=ext)

        result = svc.get_downloaded_anime_list()
        assert len(result) == 4


# ---------------------------------------------------------------------------
# get_downloaded_episodes
# ---------------------------------------------------------------------------


class TestGetDownloadedEpisodes:
    def test_raises_when_anime_dir_missing(self, svc):
        with pytest.raises(FileNotFoundError):
            svc.get_downloaded_episodes("NoSuchAnime")

    def test_returns_episodes_sorted(self, svc):
        anime_dir = svc.download_dir / "Bleach"
        for ep in [3, 1, 2]:
            _add_episode_file(anime_dir, ep)

        result = svc.get_downloaded_episodes("Bleach")
        assert [n for n, _ in result] == [1, 2, 3]

    def test_skips_files_with_non_numeric_names(self, svc):
        anime_dir = svc.download_dir / "Bleach"
        anime_dir.mkdir()
        _add_episode_file(anime_dir, 1)
        (anime_dir / "extra-stuff.mkv").write_bytes(b"data")

        result = svc.get_downloaded_episodes("Bleach")
        assert len(result) == 1
        assert result[0][0] == 1

    def test_non_video_files_ignored(self, svc):
        anime_dir = svc.download_dir / "Bleach"
        anime_dir.mkdir()
        _add_episode_file(anime_dir, 1)
        (anime_dir / "1.srt").write_text("subtitle")

        result = svc.get_downloaded_episodes("Bleach")
        assert len(result) == 1

    def test_empty_anime_dir_returns_empty_list(self, svc):
        anime_dir = svc.download_dir / "EmptyAnime"
        anime_dir.mkdir()

        result = svc.get_downloaded_episodes("EmptyAnime")
        assert result == []

    def test_invalid_title_raises_value_error(self, svc):
        with pytest.raises(ValueError):
            svc.get_downloaded_episodes("../etc/passwd")

    def test_returns_correct_paths(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        ep_file = _add_episode_file(anime_dir, 5)

        result = svc.get_downloaded_episodes("Naruto")
        assert result[0] == (5, ep_file)


# ---------------------------------------------------------------------------
# get_downloaded_episodes_by_identity
# ---------------------------------------------------------------------------


class TestGetDownloadedEpisodesByIdentity:
    def _record(self, episode_number: int, file_path: Path, anilist_id: int = 42):
        return DownloadedEpisode(
            episode_number=episode_number,
            file_path=file_path,
            file_size_mb=100.0,
            source="animefire",
            downloaded_at=datetime.now(),
            status="success",
            anilist_id=anilist_id,
        )

    def test_finds_airing_downloads_under_anilist_directory(self, svc):
        anime_dir = svc.download_dir / "anilist-42"
        ep5 = _add_episode_file(anime_dir, 5)
        ep6 = _add_episode_file(anime_dir, 6)

        db = AnimeDownloadDatabase()
        db.anime["Saved Title"] = AnimeDownloadHistory(
            anime_title="Saved Title",
            anilist_id=42,
            episodes={
                5: self._record(5, ep5),
                6: self._record(6, ep6),
            },
        )
        _write_db(svc.db_path, db)

        result = svc.get_downloaded_episodes_by_identity(42)

        assert [(number, path) for number, path in result] == [(5, ep5), (6, ep6)]

    def test_ignores_other_identities(self, svc):
        anime_dir = svc.download_dir / "anilist-42"
        ep1 = _add_episode_file(anime_dir, 1)

        db = AnimeDownloadDatabase()
        db.anime["Other"] = AnimeDownloadHistory(
            anime_title="Other",
            anilist_id=99,
            episodes={1: self._record(1, ep1, anilist_id=99)},
        )
        _write_db(svc.db_path, db)

        assert svc.get_downloaded_episodes_by_identity(42) == []

    def test_ignores_missing_or_invalid_files(self, svc):
        anime_dir = svc.download_dir / "anilist-42"
        anime_dir.mkdir()
        incomplete = anime_dir / "1.mkv"
        incomplete.write_bytes(b"x")  # below MIN_VALID_FILE_BYTES
        ep2 = _add_episode_file(anime_dir, 2)

        db = AnimeDownloadDatabase()
        db.anime["Saved Title"] = AnimeDownloadHistory(
            anime_title="Saved Title",
            anilist_id=42,
            episodes={
                1: self._record(1, incomplete),
                2: self._record(2, ep2),
            },
        )
        _write_db(svc.db_path, db)

        result = svc.get_downloaded_episodes_by_identity(42)

        assert [number for number, _ in result] == [2]

    def test_returns_empty_without_identity_or_title(self, svc):
        assert svc.get_downloaded_episodes_by_identity(None) == []


# ---------------------------------------------------------------------------
# get_episode_metadata
# ---------------------------------------------------------------------------


class TestGetEpisodeMetadata:
    def test_returns_none_when_db_empty(self, svc):
        result = svc.get_episode_metadata("Naruto", 1)
        assert result is None

    def test_returns_none_when_anime_not_in_db(self, svc, tmp_path):
        db = AnimeDownloadDatabase()
        _write_db(svc.db_path, db)

        result = svc.get_episode_metadata("Naruto", 1)
        assert result is None

    def test_returns_none_when_episode_not_in_db(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()
        ep_file = _add_episode_file(anime_dir, 1)

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={1: _make_episode_record(1, ep_file)},
        )
        _write_db(svc.db_path, db)

        result = svc.get_episode_metadata("Naruto", 99)
        assert result is None

    def test_returns_metadata_dict(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()
        ep_file = _add_episode_file(anime_dir, 1)

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={1: _make_episode_record(1, ep_file, file_size_mb=250.5, source="animefire")},
        )
        _write_db(svc.db_path, db)

        result = svc.get_episode_metadata("Naruto", 1)

        assert result is not None
        assert result["episode_number"] == 1
        assert result["file_size_mb"] == 250.5
        assert result["source"] == "animefire"
        assert result["status"] == "success"
        assert "downloaded_at" in result
        assert "file_path" in result


# ---------------------------------------------------------------------------
# get_anime_info
# ---------------------------------------------------------------------------


class TestGetAnimeInfo:
    def test_returns_zeros_when_anime_not_found(self, svc):
        result = svc.get_anime_info("NonExistent")
        assert result == {
            "title": "NonExistent",
            "total_episodes": 0,
            "total_size_mb": 0.0,
            "episode_numbers": [],
        }

    def test_returns_correct_episode_count(self, svc):
        anime_dir = svc.download_dir / "Bleach"
        for ep in [1, 2, 3]:
            _add_episode_file(anime_dir, ep)

        result = svc.get_anime_info("Bleach")
        assert result["total_episodes"] == 3
        assert result["episode_numbers"] == [1, 2, 3]
        assert result["title"] == "Bleach"

    def test_total_size_mb_is_nonzero_for_real_files(self, svc):
        anime_dir = svc.download_dir / "Bleach"
        _add_episode_file(anime_dir, 1)

        result = svc.get_anime_info("Bleach")
        assert result["total_size_mb"] > 0


# ---------------------------------------------------------------------------
# delete_episode
# ---------------------------------------------------------------------------


class TestDeleteEpisode:
    def test_does_not_delete_unrelated_title_for_missing_identity(self, svc):
        by_title = _add_episode_file(svc.download_dir / "Example", 1)
        by_id = _add_episode_file(svc.download_dir / "anilist-42", 1)
        assert not svc.delete_episode("Example", 1, anilist_id=42)
        assert by_title.exists() and by_id.exists()

    def test_deletes_by_identity_when_title_differs(self, svc):
        anime_dir = svc.download_dir / "anilist-42"
        ep_file = _add_episode_file(anime_dir, 11)

        db = AnimeDownloadDatabase()
        db.anime["Romaji Title Dublado"] = AnimeDownloadHistory(
            anime_title="Romaji Title Dublado",
            anilist_id=42,
            episodes={},
            total_size_mb=0.0,
        )
        db.anime["Romaji Title"] = AnimeDownloadHistory(
            anime_title="Romaji Title",
            anilist_id=42,
            episodes={11: _make_episode_record(11, ep_file)},
            total_size_mb=100.0,
        )
        _write_db(svc.db_path, db)

        assert svc.delete_episode("English Title", 11, anilist_id=42) is True
        assert not ep_file.exists()
        loaded = svc._load_database()
        history = loaded.anime.get("Romaji Title")
        assert history is None or 11 not in history.episodes

    def test_returns_false_when_anime_dir_missing(self, svc):
        result = svc.delete_episode("NoSuchAnime", 1)
        assert result is False

    def test_deletes_episode_file(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        ep_file = _add_episode_file(anime_dir, 1)

        assert ep_file.exists()
        result = svc.delete_episode("Naruto", 1)

        assert result is True
        assert not ep_file.exists()

    def test_removes_empty_directory_after_last_episode(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        _add_episode_file(anime_dir, 1)

        svc.delete_episode("Naruto", 1)

        assert not anime_dir.exists()

    def test_keeps_directory_when_other_episodes_remain(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        _add_episode_file(anime_dir, 1)
        _add_episode_file(anime_dir, 2)

        svc.delete_episode("Naruto", 1)

        assert anime_dir.exists()
        remaining = list(anime_dir.iterdir())
        assert len(remaining) == 1
        assert remaining[0].stem == "2"

    def test_returns_false_when_episode_file_not_found(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        _add_episode_file(anime_dir, 2)

        result = svc.delete_episode("Naruto", 99)
        assert result is False

    def test_updates_database_after_deletion(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        ep_file = _add_episode_file(anime_dir, 1)

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={1: _make_episode_record(1, ep_file, file_size_mb=100.0)},
            total_size_mb=100.0,
        )
        _write_db(svc.db_path, db)

        svc.delete_episode("Naruto", 1)

        loaded = svc._load_database()
        history = loaded.anime.get("Naruto")
        # Episode should be removed from db
        assert history is None or 1 not in history.episodes

    def test_invalid_title_raises_value_error(self, svc):
        with pytest.raises(ValueError):
            svc.delete_episode("../secret", 1)


# ---------------------------------------------------------------------------
# delete_after_watch
# ---------------------------------------------------------------------------
class TestDeleteAfterWatch:
    def test_newest_watched_deletes_older_episodes(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        files = {number: _add_episode_file(anime_dir, number) for number in (1, 2, 3)}

        deleted = svc.delete_after_watch("Naruto", 3)

        assert deleted == [1, 2, 3]
        assert not any(path.exists() for path in files.values())
        assert not anime_dir.exists()

    def test_older_watched_keeps_newer_episodes(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        older = _add_episode_file(anime_dir, 1)
        watched = _add_episode_file(anime_dir, 2)
        newer = _add_episode_file(anime_dir, 5)

        deleted = svc.delete_after_watch("Naruto", 2)

        assert deleted == [2]
        assert older.exists()
        assert not watched.exists()
        assert newer.exists()

    def test_older_cleanup_can_be_disabled(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        older = _add_episode_file(anime_dir, 1)
        watched = _add_episode_file(anime_dir, 2)

        deleted = svc.delete_after_watch("Naruto", 2, delete_older=False)

        assert deleted == [2]
        assert older.exists()
        assert not watched.exists()

    def test_watched_cleanup_can_be_disabled(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        older = _add_episode_file(anime_dir, 1)
        watched = _add_episode_file(anime_dir, 2)

        deleted = svc.delete_after_watch("Naruto", 2, delete_watched=False)

        assert deleted == [1]
        assert not older.exists()
        assert watched.exists()

    def test_ignores_non_video_and_non_numeric_files(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        older = _add_episode_file(anime_dir, 1)
        watched = _add_episode_file(anime_dir, 2, ext=".mp4")
        notes = anime_dir / "notes.txt"
        notes.write_text("keep me")
        extra = anime_dir / "extra.mkv"
        extra.write_bytes(b"x" * (1024 * 1024))

        deleted = svc.delete_after_watch("Naruto", 2)

        assert deleted == [1, 2]
        assert not older.exists() and not watched.exists()
        assert notes.exists() and extra.exists()

    def test_invalid_title_raises_value_error(self, svc):
        with pytest.raises(ValueError):
            svc.delete_after_watch("../secret", 1)

    def test_returns_empty_when_anime_dir_missing(self, svc):
        assert svc.delete_after_watch("NoSuchAnime", 1) == []


# ---------------------------------------------------------------------------
# delete_anime
# ---------------------------------------------------------------------------


class TestDeleteAnime:
    def test_returns_false_when_anime_dir_missing(self, svc):
        result = svc.delete_anime("NoSuchAnime")
        assert result is False

    def test_deletes_all_episode_files(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        files = [_add_episode_file(anime_dir, ep) for ep in [1, 2, 3]]

        svc.delete_anime("Naruto")

        for f in files:
            assert not f.exists()
        assert not anime_dir.exists()

    def test_returns_true_on_success(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        _add_episode_file(anime_dir, 1)

        result = svc.delete_anime("Naruto")
        assert result is True

    def test_removes_from_database(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        ep_file = _add_episode_file(anime_dir, 1)

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={1: _make_episode_record(1, ep_file)},
        )
        _write_db(svc.db_path, db)

        svc.delete_anime("Naruto")

        loaded = svc._load_database()
        assert "Naruto" not in loaded.anime

    def test_invalid_title_raises_value_error(self, svc):
        with pytest.raises(ValueError):
            svc.delete_anime("../../etc/passwd")


# ---------------------------------------------------------------------------
# clear_corrupted_episodes
# ---------------------------------------------------------------------------


class TestClearCorruptedEpisodes:
    def test_returns_empty_when_anime_not_in_db(self, svc):
        result = svc.clear_corrupted_episodes("Naruto")
        assert result == []

    def test_returns_empty_when_no_corrupted_episodes(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()
        ep_file = _add_episode_file(anime_dir, 1)

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={1: _make_episode_record(1, ep_file, status="success")},
        )
        _write_db(svc.db_path, db)

        result = svc.clear_corrupted_episodes("Naruto")
        assert result == []

    def test_clears_corrupted_episodes_from_db(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()
        ep1_file = anime_dir / "1.mkv"
        ep2_file = anime_dir / "2.mkv"
        ep1_file.write_bytes(b"data")
        ep2_file.write_bytes(b"data")

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={
                1: _make_episode_record(1, ep1_file, status="success"),
                2: _make_episode_record(2, ep2_file, status="corrupted"),
            },
        )
        _write_db(svc.db_path, db)

        result = svc.clear_corrupted_episodes("Naruto")
        assert result == [2]

        loaded = svc._load_database()
        assert 2 not in loaded.anime["Naruto"].episodes
        assert 1 in loaded.anime["Naruto"].episodes

    def test_clears_multiple_corrupted_episodes(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()

        episodes = {}
        for ep in [1, 2, 3]:
            ep_file = anime_dir / f"{ep}.mkv"
            ep_file.write_bytes(b"data")
            episodes[ep] = _make_episode_record(ep, ep_file, status="corrupted")

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(anime_title="Naruto", episodes=episodes)
        _write_db(svc.db_path, db)

        result = svc.clear_corrupted_episodes("Naruto")
        assert sorted(result) == [1, 2, 3]

        loaded = svc._load_database()
        assert loaded.anime["Naruto"].episodes == {}

    def test_recalculates_total_size_after_clearing(self, svc):
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()
        ep1_file = anime_dir / "1.mkv"
        ep2_file = anime_dir / "2.mkv"
        ep1_file.write_bytes(b"data")
        ep2_file.write_bytes(b"data")

        db = AnimeDownloadDatabase()
        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            total_size_mb=300.0,
            episodes={
                1: _make_episode_record(1, ep1_file, file_size_mb=200.0, status="success"),
                2: _make_episode_record(2, ep2_file, file_size_mb=100.0, status="corrupted"),
            },
        )
        _write_db(svc.db_path, db)

        svc.clear_corrupted_episodes("Naruto")

        loaded = svc._load_database()
        assert loaded.anime["Naruto"].total_size_mb == pytest.approx(200.0)


# ---------------------------------------------------------------------------
# _load_database / _save_database
# ---------------------------------------------------------------------------


class TestDatabasePersistence:
    def test_load_returns_empty_db_when_file_missing(self, svc):
        result = svc._load_database()
        assert isinstance(result, AnimeDownloadDatabase)
        assert result.anime == {}

    def test_save_then_load_roundtrip(self, svc):
        db = AnimeDownloadDatabase()
        anime_dir = svc.download_dir / "Naruto"
        anime_dir.mkdir()
        ep_file = _add_episode_file(anime_dir, 1)

        db.anime["Naruto"] = AnimeDownloadHistory(
            anime_title="Naruto",
            episodes={1: _make_episode_record(1, ep_file, file_size_mb=500.0)},
            total_size_mb=500.0,
        )

        svc._save_database(db)
        loaded = svc._load_database()

        assert "Naruto" in loaded.anime
        assert 1 in loaded.anime["Naruto"].episodes
        assert loaded.anime["Naruto"].episodes[1].file_size_mb == 500.0

    def test_load_returns_empty_db_on_corrupted_json(self, svc):
        svc.db_path.parent.mkdir(parents=True, exist_ok=True)
        svc.db_path.write_text("not valid json {{{")

        result = svc._load_database()
        assert isinstance(result, AnimeDownloadDatabase)
        assert result.anime == {}

    def test_save_creates_parent_directories(self, svc, tmp_path):
        deep_db_path = tmp_path / "a" / "b" / "c" / "db.json"
        svc.db_path = deep_db_path

        db = AnimeDownloadDatabase()
        svc._save_database(db)

        assert deep_db_path.exists()
