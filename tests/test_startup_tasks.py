"""Offline startup and concurrency checks with real storage and blocked HTTP."""

import os
import subprocess
import sys
from threading import Event

from tests.fixtures.anilist import anilist_data, media_entry


def test_local_opens_without_scrapers_or_startup_tasks(tmp_path):
    script = """
import sys
import main
main.cli()
assert 'services.core.update_check_service' not in sys.modules
assert 'services.anime.offline_sync_service' not in sys.modules
assert 'scrapers.loader' not in sys.modules
"""
    env = dict(os.environ, HOME=str(tmp_path))
    for key in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        env[key] = str(tmp_path / key)
    result = subprocess.run(
        [sys.executable, "-c", script, "--local"],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "Biblioteca Local" in result.stderr


def test_sources_are_loaded_once(repository, monkeypatch):
    from services.core.startup import ensure_anime_sources

    monkeypatch.setattr("services.repository.rep", repository)
    assert not repository.get_active_sources()
    ensure_anime_sources()
    sources = dict(repository.sources)
    assert sources
    ensure_anime_sources()
    assert repository.sources == sources


def test_background_tasks_do_not_block_or_lose_offline_updates(
    tmp_path, monkeypatch, anilist_client, anilist_http
):
    from models.config import settings
    from services.anime import offline_sync_service as offline
    from services.core.startup import start_background_tasks

    monkeypatch.setattr(settings.offline_sync, "enable_auto_retry", True)
    monkeypatch.setattr(settings.updates, "enabled", True)
    monkeypatch.setattr(offline, "get_data_path", lambda: tmp_path)
    monkeypatch.setattr("services.anime.playback_sync.anilist_client", anilist_client)
    offline.add_to_queue("Show", 3, 15)
    release = Event()
    updating = Event()
    syncing = Event()

    def check_updates():
        updating.set()
        release.wait(5)

    def send_request(*args, **kwargs):
        syncing.set()
        release.wait(5)
        return anilist_http(*args, **kwargs)

    monkeypatch.setattr("scrapers.plugins.utils.http_request_with_retry", send_request)
    anilist_http.enqueue(
        anilist_data({"Media": media_entry(15)}),
        anilist_data({"MediaList": {"id": 23}}),
        anilist_data({"MediaList": {"id": 23, "progress": 4, "status": "CURRENT"}}),
    )
    workers = start_background_tasks(check_updates)
    try:
        assert updating.wait(2) and syncing.wait(2)
        assert all(worker.is_alive() for worker in workers)
        offline.add_to_queue("Show", 5, 15)
    finally:
        release.set()
        for worker in workers:
            worker.join(timeout=5)
    assert [entry.episode_number for entry in offline._load_queue().entries] == [5]
    assert all("mutation" not in call["json"]["query"] for call in anilist_http.calls)


def test_disabled_startup_checks_create_no_threads(monkeypatch):
    from models.config import settings
    from services.core.startup import start_background_tasks

    monkeypatch.setattr(settings.offline_sync, "enable_auto_retry", False)
    monkeypatch.setattr(settings.updates, "enabled", False)
    assert start_background_tasks(lambda: None) == []


def test_default_logging_keeps_debug_in_file_with_caller(tmp_path):
    script = """
from models.config import get_data_path
from utils.logging import get_logger

def play():
    get_logger(__name__).debug("episode=%d", 25)

play()
print((get_data_path() / "ani-tupi.log").read_text())
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path)),
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    assert "episode=25" not in result.stderr
    assert "DEBUG" in result.stdout
    assert "__main__:play:" in result.stdout
    assert "episode=25" in result.stdout
