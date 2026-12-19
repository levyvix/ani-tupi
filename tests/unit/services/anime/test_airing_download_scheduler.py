"""Focused tests for the one-shot airing monitor."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from models.anime import ScrapedEpisodes
from models.download import AiringSourceBinding, AiringSourceCandidate
from services.anime.airing_download_scheduler import (
    AiringDownloadScheduler,
    AiringDownloadSettings,
    _CycleLock,
)
from services.anime.airing_notifications import DownloadNotice


class RecordingNotifier:
    def __init__(self):
        self.notices = []

    def notify(self, notices):
        self.notices.append(list(notices))
        return True


def _entry(anilist_id: int, title: str, status: str = "RELEASING") -> dict:
    return {
        "progress": 3,
        "media": {
            "id": anilist_id,
            "status": status,
            "title": {"romaji": title, "english": None},
        },
    }


class FakeClient:
    def __init__(self, entries):
        self.entries = entries

    def is_authenticated(self):
        return True

    def get_airing_episodes_for_watching(self):
        return self.entries


def test_settings_default_and_allowed_intervals():
    assert AiringDownloadSettings().poll_interval_minutes == 30
    assert (
        AiringDownloadSettings.from_application({"poll_interval_minutes": 60}).poll_interval_minutes
        == 60
    )

    with pytest.raises(ValueError):
        AiringDownloadSettings(poll_interval_minutes=7)


def test_cycle_deduplicates_ids_isolates_failures_and_persists_state(tmp_path: Path):
    entries = [_entry(1, "One"), _entry(1, "One duplicate"), _entry(2, "Two")]

    def process(entry, _binding):
        if entry["media"]["id"] == 1:
            raise RuntimeError("source unavailable")
        return {"status": "completed", "successful": 2, "failed": 0, "skipped": 0}

    notifier = RecordingNotifier()
    scheduler = AiringDownloadScheduler(
        client=FakeClient(entries),
        binding_resolver={1: {"source": "a"}, 2: {"source": "b"}},
        processor=process,
        notifier=notifier,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.exit_code == 1
    assert [item["anilist_id"] for item in result.animes] == [1, 2]
    assert result.animes[0]["status"] == "failed"
    assert result.animes[1]["successful"] == 2
    saved = json.loads((tmp_path / "state.json").read_text())
    assert saved["status"] == "failed"
    assert saved["animes"][1]["anilist_id"] == 2
    assert notifier.notices == [[DownloadNotice("Two", (), 2)]]


def test_cycle_skip_notification_when_disabled_or_nothing_new(tmp_path: Path):
    disabled_notifier = RecordingNotifier()
    scheduler = AiringDownloadScheduler(
        client=FakeClient([_entry(1, "One")]),
        binding_resolver={1: {"source": "a"}},
        processor=lambda *_: {"status": "completed", "successful": 1, "downloaded": [4]},
        settings_obj=AiringDownloadSettings(notify_on_download=False),
        notifier=disabled_notifier,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )
    scheduler.run_once()
    assert disabled_notifier.notices == []

    quiet_notifier = RecordingNotifier()
    scheduler = AiringDownloadScheduler(
        client=FakeClient([_entry(2, "Two")]),
        binding_resolver={2: {"source": "a"}},
        processor=lambda *_: {
            "status": "skipped",
            "reason": "already_downloaded",
            "skipped": 1,
        },
        notifier=quiet_notifier,
        state_path=tmp_path / "state2.json",
        lock_path=tmp_path / "lock2",
        log_path=tmp_path / "monitor2.log",
    )
    scheduler.run_once()
    assert quiet_notifier.notices == []


def test_cycle_notifies_each_anime_downloaded_episodes(tmp_path: Path):
    notifier = RecordingNotifier()

    def process(entry, _binding):
        if entry["media"]["id"] == 1:
            return {
                "status": "completed",
                "successful": 2,
                "downloaded": [4, 5],
                "failed": 0,
                "skipped": 0,
            }
        return {"status": "completed", "successful": 1, "downloaded": [7]}

    scheduler = AiringDownloadScheduler(
        client=FakeClient([_entry(1, "One"), _entry(2, "Two")]),
        binding_resolver={1: {"source": "a"}, 2: {"source": "b"}},
        processor=process,
        notifier=notifier,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.successful == 3
    assert notifier.notices == [[DownloadNotice("One", (4, 5), 2), DownloadNotice("Two", (7,), 1)]]


def test_cycle_notification_failure_does_not_fail_cycle(tmp_path: Path):
    class BrokenNotifier:
        def notify(self, _notices):
            raise RuntimeError("notification daemon offline")

    scheduler = AiringDownloadScheduler(
        client=FakeClient([_entry(1, "One")]),
        binding_resolver={1: {"source": "a"}},
        processor=lambda *_: {"status": "completed", "successful": 1, "downloaded": [4]},
        notifier=BrokenNotifier(),
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.exit_code == 0
    assert result.successful == 1
    assert (tmp_path / "state.json").exists()


def test_cycle_lock_reports_active_without_running_client(tmp_path: Path):
    lock_path = tmp_path / "lock"
    held = _CycleLock(lock_path)
    assert held.acquire() is True
    try:
        scheduler = AiringDownloadScheduler(
            client=FakeClient([]),
            state_path=tmp_path / "state.json",
            lock_path=lock_path,
            log_path=tmp_path / "monitor.log",
        )
        result = scheduler.run_once()
    finally:
        held.release()

    assert result.exit_code == 0
    assert result.active is True
    assert not (tmp_path / "state.json").exists()


def test_state_write_failure_returns_failed_result_and_releases_lock(tmp_path: Path, monkeypatch):
    scheduler = AiringDownloadScheduler(
        client=FakeClient([]),
        binding_resolver={},
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    def fail_write(_result):
        raise OSError("disk unavailable")

    monkeypatch.setattr(scheduler, "_write_state", fail_write)
    result = scheduler.run_once()

    assert result.exit_code == 1
    assert result.status == "failed"
    assert result.error is not None
    assert "disk unavailable" in result.error
    assert "state persistence failed" in (tmp_path / "monitor.log").read_text()

    lock = _CycleLock(tmp_path / "lock")
    assert lock.acquire() is True
    lock.release()


def test_cycle_skips_non_releasing_and_unconfigured_anime(tmp_path: Path):
    scheduler = AiringDownloadScheduler(
        client=FakeClient([_entry(1, "Finished", "FINISHED"), _entry(2, "Missing")]),
        binding_resolver={},
        processor=lambda *_: pytest.fail("processor should not run"),
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.exit_code == 0
    assert [item["reason"] for item in result.animes] == ["not_releasing", "source_not_configured"]
    assert result.skipped == 2


def test_cycle_processes_finished_anime_within_grace_period(tmp_path: Path):
    from datetime import UTC, datetime, timedelta

    recent = datetime.now(tz=UTC) - timedelta(days=5)
    entry = _entry(1, "Finished Recently", "FINISHED")
    entry["progress"] = 11
    entry["media"]["episodes"] = 12
    entry["media"]["endDate"] = {"year": recent.year, "month": recent.month, "day": recent.day}

    scheduler = AiringDownloadScheduler(
        client=FakeClient([entry]),
        binding_resolver={1: {"source": "a"}},
        processor=lambda *_: {"status": "completed", "successful": 1, "downloaded": [12]},
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.exit_code == 0
    assert result.total_releasing == 1
    assert result.animes[0]["downloaded"] == [12]
    assert result.successful == 1


def test_cycle_finished_in_grace_caught_up_skips_source_lookup(tmp_path: Path):
    from datetime import UTC, datetime, timedelta

    recent = datetime.now(tz=UTC) - timedelta(days=5)
    entry = _entry(1, "Finished Recently", "FINISHED")
    entry["progress"] = 12
    entry["media"]["episodes"] = 12
    entry["media"]["endDate"] = {"year": recent.year, "month": recent.month, "day": recent.day}
    lookups = []

    scheduler = AiringDownloadScheduler(
        client=FakeClient([entry]),
        binding_resolver=lookups.append,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.exit_code == 0
    assert result.caught_up == 1
    assert lookups == []
    assert result.animes == []


def test_mapped_source_episode_uses_source_number_for_storage(tmp_path: Path):
    binding = AiringSourceBinding(
        title="Mapped Anime",
        source="source-a",
        anime_url="https://example.test/anime",
        episode_number_offset=1,
        season=1,
    )

    class Plugin:
        def search_episodes(self, title, url, params):
            return [
                ScrapedEpisodes(
                    titles=["Episode 4"],
                    urls=["https://example.test/episode-4"],
                    source="source-a",
                    season=1,
                )
            ]

    download_calls = []

    class Downloader:
        def download_episodes(self, **kwargs):
            download_calls.append(kwargs)
            return SimpleNamespace(successful=1, skipped=[])

    repository = SimpleNamespace(
        sources={"source-a": Plugin()},
        search_player_from_page=lambda _url, _source: ["https://video.test/4"],
    )
    source_store = SimpleNamespace(effective=lambda _id: SimpleNamespace(binding=binding))
    scheduler = AiringDownloadScheduler(
        repository=repository,
        download_service=Downloader(),
        binding_resolver=source_store,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler._process_anime(_entry(7, "Mapped Anime"), binding, "Mapped Anime")

    assert result["successful"] == 1
    assert result["downloaded"] == [5]
    assert download_calls[0]["range_input"] == "4"
    assert download_calls[0]["total_episodes"] == 4
    assert download_calls[0]["catalog_episode_number"] == 5


def test_aggregated_source_download_falls_back_to_next_playable_source(tmp_path: Path):
    binding = AiringSourceBinding(
        title="Fallback Anime",
        source="source-a",
        anime_url="https://source-a.example/anime",
        alternatives=[
            AiringSourceCandidate(
                title="Fallback Anime",
                source="source-b",
                anime_url="https://source-b.example/anime",
            )
        ],
    )

    class Plugin:
        def __init__(self, source):
            self.source = source

        def search_episodes(self, title, url, params):
            return [
                ScrapedEpisodes(
                    titles=["Episode 4"],
                    urls=[f"https://{self.source}.example/episode-4"],
                    source=self.source,
                    season=1,
                )
            ]

    download_calls = []

    class Downloader:
        def download_episodes(self, **kwargs):
            download_calls.append(kwargs)
            return SimpleNamespace(successful=1, skipped=[])

    repository = SimpleNamespace(
        sources={"source-a": Plugin("source-a"), "source-b": Plugin("source-b")},
        search_player_from_page=lambda _url, source: (
            [] if source == "source-a" else ["https://video.example/4"]
        ),
    )
    source_store = SimpleNamespace(effective=lambda _id: SimpleNamespace(binding=binding))
    scheduler = AiringDownloadScheduler(
        repository=repository,
        download_service=Downloader(),
        binding_resolver=source_store,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler._process_anime(_entry(7, "Fallback Anime"), binding, "Fallback Anime")

    assert result["successful"] == 1
    assert result["downloaded"] == [4]
    assert download_calls[0]["source"] == "source-b"


@pytest.mark.parametrize(
    ("progress", "episode", "airing_at", "expected_ids"),
    [
        (3, 4, 4_000_000_000, []),
        (4, 4, 4_000_000_000, []),
        (0, 1, 4_000_000_000, []),
        (3, 5, 4_000_000_000, [1]),
        (3, 4, 1, [1]),
        (3, 4, None, [1]),
    ],
)
def test_cycle_filters_caught_up_before_source_lookup(
    tmp_path, progress, episode, airing_at, expected_ids
):
    entry = _entry(1, "One")
    entry["progress"] = progress
    entry["media"]["nextAiringEpisode"] = {"episode": episode, "airingAt": airing_at}
    lookups = []
    scheduler = AiringDownloadScheduler(
        client=FakeClient([entry]),
        binding_resolver=lookups.append,
        state_path=tmp_path / "state.json",
        lock_path=tmp_path / "lock",
        log_path=tmp_path / "monitor.log",
    )

    result = scheduler.run_once()

    assert result.exit_code == 0
    assert lookups == expected_ids
    assert [record["anilist_id"] for record in result.animes] == expected_ids


def test_parallel_cycle_reuses_catalog_and_skips_alternative_players(
    tmp_path, monkeypatch, repository, test_settings
):
    """Exercise both pools and a repeat cycle with no external media requests."""
    from threading import Barrier

    import httpx

    from scrapers.loader import load_plugins
    from services.anime.airing_sources import AiringSourceStore
    from services.anime.download_catalog import DownloadCatalog
    from services.anime.download_service import AnimeDownloadService

    monkeypatch.setattr(test_settings.anime_download, "skip_already_downloaded", True)
    monkeypatch.setattr(test_settings.anime_download, "max_parallel_downloads", 2)
    service = AnimeDownloadService()
    service.db_path = tmp_path / "downloads.json"
    store = AiringSourceStore(tmp_path / "bindings.json")
    catalog = DownloadCatalog(service.db_path, service.download_dir)
    entries = [_entry(1, "Same title"), _entry(2, "Same title"), _entry(3, "Current")]
    for entry in entries:
        media = entry["media"]
        anime_id = media["id"]
        media["nextAiringEpisode"] = {"episode": 6, "airingAt": 4_000_000_000}
        if anime_id == 3:
            entry["progress"] = 5
            continue
        store.save_binding(
            anime_id,
            AiringSourceBinding(
                title="Same title",
                source="sushianimes",
                anime_url=f"https://example.test/{anime_id}/primary",
                alternatives=[
                    AiringSourceCandidate(
                        title="Same title",
                        source="sushianimes",
                        anime_url=f"https://example.test/{anime_id}/alternative",
                    )
                ],
            ),
        )
        path = tmp_path / f"{anime_id}.mkv"
        path.write_bytes(b"x" * (2 * 1024 * 1024))
        catalog.register_episode("Same title", 4, path, anilist_id=anime_id, source="sushianimes")

    notifier = RecordingNotifier()
    pages = []
    listings = Barrier(4, timeout=5)
    transfers = Barrier(2, timeout=5)

    def get(url, **kwargs):
        pages.append(url)
        if "/anime/" in url:
            return httpx.Response(200, text='<div data-embed="123"></div>')
        listings.wait()
        return httpx.Response(
            200,
            text=f"""
            <div class="episodes tab-content"><div class="tab-pane" id="season-1">
            <a href="{url}/anime/4" title="Episode 4"></a>
            <a href="{url}/anime/5" title="Episode 5"></a>
            </div></div>
        """,
        )

    def transfer(ydl, urls):
        transfers.wait()
        Path(ydl.params["outtmpl"]["default"].replace("%(ext)s", "mp4")).write_bytes(
            b"x" * (2 * 1024 * 1024)
        )

    monkeypatch.setattr("scrapers.plugins.sushianimes.http_get_with_retry", get)
    monkeypatch.setattr(
        "scrapers.plugins.sushianimes.http_request_with_retry",
        lambda *args, **kwargs: httpx.Response(200, text='{"file":"https://video.test/5.mp4"}'),
    )
    monkeypatch.setattr("yt_dlp.YoutubeDL.download", transfer)
    loads = []

    def load():
        loads.append(True)
        load_plugins(repository.register, plugins=["sushianimes"])

    def cycle():
        return AiringDownloadScheduler(
            client=FakeClient(entries),
            repository=repository,
            download_service=service,
            binding_resolver=store,
            ensure_sources=load,
            notifier=notifier,
            settings_obj=AiringDownloadSettings(
                max_parallel_anime=2, max_parallel_sources=2, max_attempts=1
            ),
            state_path=tmp_path / "state.json",
            lock_path=tmp_path / "lock",
            log_path=tmp_path / "monitor.log",
        ).run_once()

    first = cycle()
    assert first.successful == 2, first.animes
    assert first.total_releasing == 3
    assert first.caught_up == 1
    assert first.pending == 0
    assert [item["anilist_id"] for item in first.animes] == [1, 2]
    assert sorted(page for page in pages if "/anime/" in page) == [
        "https://example.test/1/primary/anime/5",
        "https://example.test/2/primary/anime/5",
    ]
    assert len(pages) == 6
    pages.clear()
    assert notifier.notices == [
        [DownloadNotice("Same title", (5,), 1), DownloadNotice("Same title", (5,), 1)]
    ]
    second = cycle()
    assert second.already_downloaded == 2
    assert second.pending == 0
    assert not pages
    assert loads == [True]
    assert len(notifier.notices) == 1
