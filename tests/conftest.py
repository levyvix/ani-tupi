"""Pytest configuration and fixtures for ani-tupi tests.

This module provides real service instances for integration testing,
avoiding excessive mocks in favor of testing actual behavior.
"""

import tempfile
from pathlib import Path

import pytest

from services.repository import Repository


@pytest.fixture
def temp_dir():
    """Provide a temporary directory for test storage.

    Automatically cleaned up after test completes.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def test_settings(temp_dir, monkeypatch):
    """Provide real AppSettings configured for testing.

    Injects test-specific paths into the persisted-settings model.
    """
    from models.config import settings

    monkeypatch.setattr(settings.cache, "cache_dir", temp_dir / "cache")
    monkeypatch.setattr(settings.anime_download, "download_directory", temp_dir / "downloads")
    return settings


@pytest.fixture
def repository(test_settings):
    """Provide a real Repository instance with real plugins loaded.

    This loads actual scraper plugins from scrapers/plugins/ directory.
    Cache is reset before each test to ensure isolation.
    """
    Repository.reset_singleton()
    repo = Repository()

    yield repo

    # Cleanup
    Repository.reset_singleton()


@pytest.fixture(autouse=True)
def reset_repository(monkeypatch):
    """Isolate repository state and source preferences from the user cache."""
    from utils import cache

    monkeypatch.setattr(cache, "_global_cache", cache.MemoryCache())
    Repository.reset_singleton()
    yield
    Repository.reset_singleton()


@pytest.fixture(autouse=True)
def block_desktop_notifications(monkeypatch):
    """Never send real desktop notifications during a test run."""
    from services.anime import airing_notifications

    monkeypatch.setattr(airing_notifications, "_find_notify_send", lambda _name: None)


@pytest.fixture(autouse=True)
def reset_shared_executors():
    """Shut down shared search pools so tests never leave worker threads behind."""
    from services import shared_executors

    yield
    shared_executors.shutdown_shared_executors(wait=True)


@pytest.fixture
def anilist_http(monkeypatch):
    """Patch the AniList HTTP boundary with a fake transport.

    The client executes GraphQL via
    ``scrapers.plugins.utils.http_request_with_retry("POST", url, json=..., ...)``,
    so we patch that single external boundary; the real ``AniListClient`` and its
    operation mixins run against the enqueued responses. Enqueue payloads with
    the builders in ``tests.fixtures.anilist``::

        anilist_http.enqueue(graphql_response({"Viewer": viewer()}))
    """
    from tests.fixtures.anilist import FakeAniListTransport

    transport = FakeAniListTransport()
    monkeypatch.setattr("scrapers.plugins.utils.http_request_with_retry", transport)
    return transport


@pytest.fixture
def anilist_client(temp_dir, monkeypatch):
    """Provide an authenticated ``AniListClient`` backed by a temp token file.

    The token file lives under ``temp_dir`` so persistence uses ``tmp_path``
    semantics. Combine with ``anilist_http`` to drive GraphQL responses.
    """
    from services.anilist.client import AniListClient

    token_file = temp_dir / "anilist_token.json"
    monkeypatch.setattr("services.anilist.client.settings.anilist.token_file", token_file)
    monkeypatch.setattr(
        "services.anilist.client.settings.anilist.api_url",
        "https://graphql.anilist.co",
    )
    client = AniListClient()
    client.token = "test-token"
    client.user_id = 42
    return client


@pytest.fixture
def state_dir(temp_dir):
    """Provide a temp directory standing in for the app state dir.

    Services persist JSON under a module-global :class:`JSONStore`; tests can
    repoint those stores at this directory to exercise real persistence without
    touching the user's real state. Returns the path (auto-cleaned)."""
    state = temp_dir / "state"
    state.mkdir(parents=True, exist_ok=True)
    return state


@pytest.fixture
def console_messages():
    """Capture INFO and higher messages with the default logging configuration."""
    from loguru import logger
    from utils.logging import configure_logging

    configure_logging()
    messages = []
    sink = logger.add(lambda msg: messages.append(msg.record["message"]), level="INFO")
    try:
        yield messages
    finally:
        logger.remove(sink)
