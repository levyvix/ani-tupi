"""Short-lived negative cache for genuinely empty Searches."""

from threading import Event, Thread
from time import monotonic
from types import SimpleNamespace

from models.models import AnimeMetadata
from services.repository import search_repository
from services.repository.search_repository import SearchRepository


class _CountingSource:
    def __init__(self, name: str, results=None, *, fail: bool = False):
        self.name = name
        self.calls: list[str] = []
        self._results = results or []
        self._fail = fail

    def search_anime(self, query: str):
        self.calls.append(query)
        if self._fail:
            raise RuntimeError("source failed")
        return [
            AnimeMetadata(title=item.title, url=item.url, source=self.name, params=item.params)
            for item in self._results
        ]


def _reset_repo(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    monkeypatch.setattr(repo, "_try_cache", lambda _query, _verbose: (None, 0))
    return repo


def test_empty_search_is_negative_cached_after_progressive_attempts(monkeypatch):
    repo = _reset_repo(monkeypatch)
    plugin = _CountingSource("empty")
    repo.register(plugin)

    try:
        first = repo.search_anime("Missing Anime", verbose=False)
        second = repo.search_anime("missing anime", verbose=False)
    finally:
        SearchRepository.reset_singleton()

    assert first.get_anime_titles() == []
    assert plugin.calls == ["Missing Anime", "Missing"]
    assert second.get_anime_titles() == []
    assert second.query == "missing anime"
    assert second.metadata["source"] == "cache"
    assert second.metadata["cache_hit"] is True
    assert plugin.calls == ["Missing Anime", "Missing"]


def test_clear_search_cache_removes_negative_entry(monkeypatch):
    repo = _reset_repo(monkeypatch)
    plugin = _CountingSource("empty")
    repo.register(plugin)

    try:
        repo.search_anime("Missing", verbose=False)
        assert repo.clear_search_cache("missing") is True
        repo.search_anime("Missing", verbose=False)
    finally:
        SearchRepository.reset_singleton()

    assert plugin.calls == ["Missing", "Missing"]


def test_timed_out_search_is_not_negative_cached(monkeypatch):
    SearchRepository.reset_singleton()
    repo = SearchRepository()
    started = Event()
    release = Event()
    finished = Event()

    class SlowSource:
        name = "slow"

        def __init__(self) -> None:
            self.calls = 0

        def search_anime(self, _query: str):
            self.calls += 1
            started.set()
            try:
                release.wait(timeout=2)
            finally:
                finished.set()
            return []

    plugin = SlowSource()
    repo.register(plugin)
    monkeypatch.setattr(
        search_repository,
        "settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_timeout=0.01),
            plugins=SimpleNamespace(priority_order=["slow"]),
            cache=SimpleNamespace(
                search_cache_ttl_seconds=60,
                negative_search_cache_ttl_seconds=300,
            ),
        ),
    )
    monkeypatch.setattr(repo, "_try_cache", lambda _query, _verbose: (None, 0))

    try:
        began = monotonic()
        first = repo.search_anime("slow", verbose=False)
        duration = monotonic() - began
        assert duration < 0.8
        assert started.is_set()
        assert first.metadata["timed_out_sources"] == ["slow"]
        assert not repo._has_negative_cache("slow")

        release.set()
        assert finished.wait(timeout=1)
        repo.search_anime("slow", verbose=False)
    finally:
        release.set()
        SearchRepository.reset_singleton()

    assert plugin.calls >= 2


def test_cancelled_search_is_not_negative_cached(monkeypatch):
    repo = _reset_repo(monkeypatch)
    started = Event()
    release = Event()
    finished = Event()
    cancel_event = Event()

    class BlockingSource:
        name = "slow"

        def __init__(self) -> None:
            self.calls = 0

        def search_anime(self, _query: str):
            self.calls += 1
            started.set()
            try:
                release.wait(timeout=2)
            finally:
                finished.set()
            return []

    plugin = BlockingSource()
    repo.register(plugin)
    monkeypatch.setattr(
        search_repository,
        "settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_timeout=1),
            plugins=SimpleNamespace(priority_order=["slow"]),
            cache=SimpleNamespace(
                search_cache_ttl_seconds=60,
                negative_search_cache_ttl_seconds=300,
            ),
        ),
    )

    first_holder: dict = {}

    def run_search():
        first_holder["result"] = repo.search_anime(
            "cancel", verbose=False, cancel_event=cancel_event
        )

    try:
        search_thread = Thread(target=run_search)
        search_thread.start()
        assert started.wait(timeout=2)
        cancel_event.set()
        search_thread.join(timeout=2)
        assert not search_thread.is_alive()

        first = first_holder["result"]
        assert first.metadata["cancelled_sources"] == ["slow"]
        assert not repo._has_negative_cache("cancel")

        release.set()
        assert finished.wait(timeout=2)
        repo.search_anime("cancel", verbose=False)
    finally:
        release.set()
        SearchRepository.reset_singleton()

    assert plugin.calls == 2


def test_source_error_is_not_negative_cached(monkeypatch):
    repo = _reset_repo(monkeypatch)
    plugin = _CountingSource("broken", fail=True)
    repo.register(plugin)

    try:
        repo.search_anime("Broken", verbose=False)
        assert not repo._has_negative_cache("Broken")
        repo.search_anime("Broken", verbose=False)
    finally:
        SearchRepository.reset_singleton()

    assert plugin.calls == ["Broken", "Broken"]


def test_negative_cache_key_preserves_language_and_season_variants():
    from services.repository.search_repository import _negative_search_cache_key

    keys = {
        _negative_search_cache_key("Naruto Dublado"),
        _negative_search_cache_key("Naruto Legendado"),
        _negative_search_cache_key("Naruto"),
        _negative_search_cache_key("Naruto Season 2"),
    }

    assert len(keys) == 4


def test_distinct_language_variant_is_not_blocked_by_negative_cache(monkeypatch):
    repo = _reset_repo(monkeypatch)
    plugin = _CountingSource("empty")
    repo.register(plugin)

    try:
        repo.search_anime("Naruto Dublado", verbose=False)
        repo.search_anime("Naruto Legendado", verbose=False)
        repo.search_anime("Naruto Dublado", verbose=False)
    finally:
        SearchRepository.reset_singleton()

    assert plugin.calls.count("Naruto Dublado") == 1
    assert plugin.calls.count("Naruto Legendado") == 1
    assert plugin.calls.count("Naruto") == 2


def test_positive_search_is_not_blocked_by_other_variant_negative_cache(monkeypatch):
    repo = _reset_repo(monkeypatch)

    class VariantSource:
        name = "variant"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def search_anime(self, query: str):
            self.calls.append(query)
            if query == "Naruto Legendado":
                return [
                    AnimeMetadata(
                        title="Naruto Legendado",
                        url="https://example.test/naruto",
                        source=self.name,
                    )
                ]
            return []

    plugin = VariantSource()
    repo.register(plugin)

    try:
        repo.search_anime("Naruto Dublado", verbose=False)
        assert repo._has_negative_cache("Naruto Dublado")
        result = repo.search_anime("Naruto Legendado", verbose=False)
        assert repo._has_negative_cache("Naruto Legendado") is False
    finally:
        SearchRepository.reset_singleton()

    assert result.get_anime_titles() == ["Naruto Legendado"]
    assert plugin.calls == ["Naruto Dublado", "Naruto", "Naruto Legendado"]


def test_positive_save_invalidates_matching_negative_entry(monkeypatch):
    repo = _reset_repo(monkeypatch)

    try:
        repo._save_negative_cache("Consulta")
        assert repo._has_negative_cache("consulta") is True

        repo._save_cache("Consulta", verbose=False)

        assert repo._has_negative_cache("consulta") is False
    finally:
        SearchRepository.reset_singleton()


def test_negative_cache_disabled_when_ttl_is_zero(monkeypatch):
    from models.config import settings

    repo = _reset_repo(monkeypatch)
    plugin = _CountingSource("empty")
    repo.register(plugin)
    monkeypatch.setattr(settings.cache, "negative_search_cache_ttl_seconds", 0)

    try:
        repo.search_anime("Missing", verbose=False)
        repo.search_anime("Missing", verbose=False)
    finally:
        SearchRepository.reset_singleton()

    assert plugin.calls == ["Missing", "Missing"]
