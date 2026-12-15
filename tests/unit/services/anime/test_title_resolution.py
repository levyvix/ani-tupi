"""Tests for manual anime title resolution and fallback search flow."""

from __future__ import annotations

import threading
from argparse import Namespace
from concurrent.futures import Future
from contextlib import nullcontext
from time import monotonic
from unittest.mock import ANY, Mock, patch

import pytest
from pydantic import ValidationError

from models.config import SearchSettings
from models.models import (
    AniListAnime,
    AniListTitle,
    AnimeSearchResult,
    AnimeTitleResolution,
    ScraperCacheData,
    SearchResults,
)
from services.anime.search_service import (
    ContextualSearchResults,
    DualSearchResults,
    IncrementalSearchState,
    ManualSearchSelection,
    search_anime_flow,
)
from services.anime.title_resolution import AniListTitleResolver, AnimeTitleResolver


class FakeCache:
    """Small in-memory cache for resolver tests."""

    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def set(self, key, value, ttl=None):
        self.data[key] = value


def _completed_future(value) -> Future:
    future: Future = Future()
    future.set_result(value)
    return future


class StaticProvider:
    """Static resolver provider for deterministic tests."""

    def __init__(self, name: str, result: AnimeTitleResolution | None):
        self.name = name
        self.result = result
        self.calls = 0

    def resolve(self, query: str) -> AnimeTitleResolution | None:
        self.calls += 1
        return self.result


def make_state(
    results: list[str], query: str = "query", word_count: int = 1
) -> IncrementalSearchState:
    """Create search state with a single result set."""
    state = IncrementalSearchState()
    if results:
        state.add_result(word_count=word_count, query=query, results=results, used_query=query)
    return state


def build_args(query: str, episode: int = 1, season=None) -> Namespace:
    """Build argparse namespace for manual search flow tests."""
    return Namespace(query=query, episode=episode, season=season)


def test_anilist_title_resolver_prefers_romaji_title():
    """AniList resolver should return romaji title and aliases when confidence is good."""
    result = AniListAnime(
        id=1,
        title=AniListTitle(
            romaji="Boku no Hero Academia",
            english="My Hero Academia",
            native="僕のヒーローアカデミア",
        ),
    )

    with patch(
        "services.anime.title_resolution.anilist_client.search_anime", return_value=[result]
    ):
        resolution = AniListTitleResolver().resolve("my hero")

    assert resolution is not None
    assert resolution.resolved_title == "Boku no Hero Academia"
    assert resolution.provider == "anilist"
    assert "My Hero Academia" in resolution.aliases


def test_anime_title_resolver_falls_back_to_jikan_and_caches():
    """Resolver should use Jikan when AniList yields nothing and cache the accepted result."""
    cache = FakeCache()
    weak_provider = StaticProvider("anilist", None)
    jikan_result = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="jikan",
        confidence=92,
        aliases=("Boku no Hero Academia", "My Hero Academia"),
    )
    fallback_provider = StaticProvider("jikan", jikan_result)
    resolver = AnimeTitleResolver(providers=[weak_provider, fallback_provider], cache=cache)

    resolution = resolver.resolve("my hero")

    assert resolution == jikan_result
    assert weak_provider.calls == 1
    assert fallback_provider.calls == 1
    assert cache.data


def test_anime_title_resolver_reuses_cache_without_calling_provider():
    """Cached title resolutions should bypass provider calls on repeated queries."""
    cache = FakeCache()
    cached_result = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="anilist",
        confidence=90,
        aliases=("Boku no Hero Academia",),
    )
    cache.set("title-resolution:anime:search:my-hero:any", cached_result.model_dump())
    provider = StaticProvider("anilist", None)
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)

    resolution = resolver.resolve("my hero")

    assert resolution == cached_result
    assert provider.calls == 0


def test_anime_title_resolver_ignores_weak_match():
    """The resolver should still use the best-matching provider result."""
    cache = FakeCache()
    weak_result = AnimeTitleResolution(
        original_query="abc",
        resolved_title="Completely Different Title",
        provider="anilist",
        confidence=30,
        aliases=("Completely Different Title",),
    )
    provider = StaticProvider("anilist", weak_result)
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)

    resolution = resolver.resolve("abc")

    assert resolution == weak_result
    assert provider.calls == 1
    assert cache.data


@patch(
    "services.anime.search_service.ui_bridge.loading",
    side_effect=lambda *args, **kwargs: nullcontext(),
)
@patch(
    "services.anime.search_queries._resolve_search_query",
    return_value=AnimeTitleResolution(
        original_query="Dandadan",
        resolved_title="Dandadan Kanzenban",
        provider="jikan",
        confidence=94,
        aliases=("Dandadan Kanzenban", "Dandadan"),
    ),
)
@patch("services.anilist.anilist_service.get_scraper_cache")
def test_search_anime_flow_cache_hit_prefers_original_query_before_jikan_resolution(
    mock_get_cache,
    mock_resolve_query,
    mock_loading,
):
    """Cache hits should use the original query first without forcing Jikan title replacement."""
    mock_get_cache.return_value = ScraperCacheData(
        episode_urls=["https://example.com/ep1"],
        episode_count=1,
        timestamp=0,
    )

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch(
            "services.anime.search_queries.run_dual_contextual_search",
            return_value=DualSearchResults(
                user_query="Dandadan",
                user_results=ContextualSearchResults(
                    state=make_state(["Dandadan [animefire]"], query="dandadan", word_count=1),
                    titles_with_sources=["Dandadan [animefire]"],
                    used_query="dandadan",
                ),
                official_query="Dandadan Kanzenban",
                official_results=ContextualSearchResults(
                    state=make_state([], query="dandadan", word_count=1),
                    titles_with_sources=[],
                    used_query="dandadan",
                ),
            ),
        ),
        patch(
            "services.anime.search_incremental._select_from_dual_search_results",
            return_value=ManualSearchSelection(
                selected_anime="Dandadan",
                source="animefire",
                was_cancelled=False,
            ),
        ),
    ):
        result = search_anime_flow(build_args("Dandadan"))

    assert result == ("Dandadan", 0, "animefire")
    mock_rep.search_episodes.assert_called_once_with(
        "Dandadan",
        search_results=mock_rep.search_anime.return_value,
        on_partial_results=ANY,
    )
    mock_resolve_query.assert_called_once_with("Dandadan")


@patch(
    "services.anime.search_service.ui_bridge.loading",
    side_effect=lambda *args, **kwargs: nullcontext(),
)
@patch(
    "services.anime.search_service.ui_bridge.menu_navigate",
    return_value="Boku no Hero Academia [animefire]",
)
@patch(
    "services.anime.search_queries._resolve_search_query",
    return_value=AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="jikan",
        confidence=91,
        aliases=("Boku no Hero Academia", "My Hero Academia"),
    ),
)
@patch("services.anilist.anilist_service.get_scraper_cache", return_value=None)
@patch(
    "services.anime.search_queries.submit_contextual_search",
    side_effect=lambda *_args: _completed_future(
        ContextualSearchResults(
            state=make_state(["Boku no Hero Academia [animefire]"], query="boku no", word_count=2),
            titles_with_sources=["Boku no Hero Academia [animefire]"],
            used_query="boku no",
        )
    ),
)
@patch(
    "services.anime.search_incremental._select_from_dual_search_results",
    return_value=ManualSearchSelection(
        selected_anime="Boku no Hero Academia",
        source="animefire",
        was_cancelled=False,
        search_query_used="boku no",
    ),
)
def test_search_anime_flow_retries_with_resolved_title(
    mock_dual_select,
    mock_submit_official,
    mock_get_cache,
    mock_resolve_query,
    mock_menu,
    mock_loading,
):
    """Manual search should present user and official-title results together when resolution exists."""

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            return_value=ContextualSearchResults(
                state=make_state(["My Hero Academia [animefire]"], query="my hero", word_count=2),
                titles_with_sources=["My Hero Academia [animefire]"],
                used_query="my hero",
            ),
        ),
    ):
        result = search_anime_flow(build_args("my hero"))

    assert result == ("Boku no Hero Academia", 0, "animefire")
    mock_resolve_query.assert_called_once_with("my hero")
    mock_submit_official.assert_called_once_with("Boku no Hero Academia", "Boku no Hero Academia")


@patch(
    "services.anime.search_service.ui_bridge.loading",
    side_effect=lambda *args, **kwargs: nullcontext(),
)
@patch(
    "services.anime.search_queries._resolve_search_query",
    return_value=AnimeTitleResolution(
        original_query="angel next door",
        resolved_title="Otonari no Tenshi-sama",
        provider="jikan",
        confidence=90,
        aliases=("Otonari no Tenshi-sama", "The Angel Next Door Spoils Me Rotten"),
    ),
)
@patch("services.anilist.anilist_service.get_scraper_cache", return_value=None)
@patch(
    "services.anime.search_queries.submit_contextual_search",
    side_effect=lambda *_args: _completed_future(
        ContextualSearchResults(
            state=make_state(
                ["Otonari no Tenshi-sama [animefire]"], query="otonari no", word_count=2
            ),
            titles_with_sources=["Otonari no Tenshi-sama [animefire]"],
            used_query="otonari no",
        )
    ),
)
@patch(
    "services.anime.search_incremental._select_from_dual_search_results",
    return_value=ManualSearchSelection(
        selected_anime="Otonari no Tenshi-sama",
        source="animefire",
        was_cancelled=False,
        search_query_used="otonari no",
    ),
)
def test_search_anime_flow_retries_with_resolved_title_when_original_results_are_weak(
    mock_dual_select,
    mock_submit_official,
    mock_get_cache,
    mock_resolve_query,
    mock_loading,
):
    """Resolved title should be searched alongside the user query and shown in the same chooser."""
    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]
    mock_rep.search_episodes.return_value = None

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            return_value=ContextualSearchResults(
                state=make_state(["Angel Beats! [animefire]"], query="angel", word_count=1),
                titles_with_sources=["Angel Beats! [animefire]"],
                used_query="angel",
            ),
        ),
    ):
        result = search_anime_flow(build_args("angel next door"))

    assert result == ("Otonari no Tenshi-sama", 0, "animefire")
    mock_submit_official.assert_called_once_with("Otonari no Tenshi-sama", "Otonari no Tenshi-sama")


@patch(
    "services.anime.search_service.ui_bridge.loading",
    side_effect=lambda *args, **kwargs: nullcontext(),
)
@patch(
    "services.anime.search_service.ui_bridge.menu_navigate",
    return_value="Otonari no Tenshi-sama Season 2 [animefire]",
)
@patch(
    "services.anime.search_queries._resolve_search_query",
    return_value=AnimeTitleResolution(
        original_query="angel next door",
        resolved_title="Otonari no Tenshi-sama",
        provider="jikan",
        confidence=90,
        aliases=("Otonari no Tenshi-sama", "The Angel Next Door Spoils Me Rotten"),
    ),
)
@patch("services.anilist.anilist_service.get_scraper_cache", return_value=None)
@patch(
    "services.anime.search_queries.submit_contextual_search",
    side_effect=lambda *_args: _completed_future(
        ContextualSearchResults(
            state=make_state(
                ["Otonari no Tenshi-sama Season 2 [animefire]"],
                query="otonari no",
                word_count=2,
            ),
            titles_with_sources=["Otonari no Tenshi-sama Season 2 [animefire]"],
            used_query="otonari no",
        )
    ),
)
@patch(
    "services.anime.search_incremental._select_from_dual_search_results",
    return_value=ManualSearchSelection(
        selected_anime="Otonari no Tenshi-sama Season 2",
        source="animefire",
        was_cancelled=False,
        search_query_used="otonari no",
    ),
)
def test_search_anime_flow_retries_with_resolved_title_when_season_missing(
    mock_dual_select,
    mock_submit_official,
    mock_get_cache,
    mock_resolve_query,
    mock_menu,
    mock_loading,
):
    """Season filtering should not force Jikan resolution if scraper-first search already found a match."""
    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1, 2]
    mock_rep.get_episode_list.return_value = [f"Episode {i}" for i in range(1, 13)]
    mock_rep.search_episodes.return_value = None

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            return_value=ContextualSearchResults(
                state=make_state(
                    ["Angel Next Door [animefire]"], query="angel next door", word_count=3
                ),
                titles_with_sources=["Angel Next Door [animefire]"],
                used_query="angel next door",
            ),
        ),
    ):
        result = search_anime_flow(build_args("angel next door", episode=4, season=2))

    assert result == ("Otonari no Tenshi-sama Season 2", 3, "animefire")
    assert mock_resolve_query.call_count == 1
    mock_submit_official.assert_called_once_with("Otonari no Tenshi-sama", "Otonari no Tenshi-sama")


@patch(
    "services.anime.search_service.ui_bridge.loading",
    side_effect=lambda *args, **kwargs: nullcontext(),
)
@patch(
    "services.anime.search_service.ui_bridge.menu_navigate",
    return_value="Otonari no Tenshi-sama Season 2 [animefire]",
)
@patch(
    "services.anime.search_queries._resolve_search_query",
    return_value=AnimeTitleResolution(
        original_query="angel next door",
        resolved_title="Otonari no Tenshi-sama",
        provider="jikan",
        confidence=90,
        aliases=("Otonari no Tenshi-sama", "The Angel Next Door Spoils Me Rotten"),
    ),
)
@patch(
    "services.anilist.anilist_service.get_scraper_cache",
    return_value=ScraperCacheData(
        episode_urls=["https://example.com/ep1"],
        episode_count=1,
        timestamp=0,
    ),
)
@patch(
    "services.anime.search_queries.run_dual_contextual_search",
    return_value=DualSearchResults(
        user_query="angel next door",
        user_results=ContextualSearchResults(
            state=make_state(
                ["Angel Next Door [animefire]"], query="angel next door", word_count=3
            ),
            titles_with_sources=["Angel Next Door [animefire]"],
            used_query="angel next door",
        ),
        official_query="Otonari no Tenshi-sama",
        official_results=ContextualSearchResults(
            state=make_state(
                ["Otonari no Tenshi-sama Season 2 [animefire]"],
                query="otonari no",
                word_count=2,
            ),
            titles_with_sources=["Otonari no Tenshi-sama Season 2 [animefire]"],
            used_query="otonari no",
        ),
    ),
)
@patch(
    "services.anime.search_incremental._select_from_dual_search_results",
    return_value=ManualSearchSelection(
        selected_anime="Otonari no Tenshi-sama Season 2",
        source="animefire",
        was_cancelled=False,
        search_query_used="otonari no",
    ),
)
def test_search_anime_flow_cache_path_prefers_original_query_when_cached(
    mock_dual_select,
    mock_run_dual,
    mock_get_cache,
    mock_resolve_query,
    mock_menu,
    mock_loading,
):
    """Dual search should still allow selecting the official-title result when caches exist."""

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1, 2]
    mock_rep.get_episode_list.return_value = [f"Episode {i}" for i in range(1, 13)]
    mock_rep.search_episodes.return_value = None

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
    ):
        result = search_anime_flow(build_args("angel next door", episode=4, season=2))

    assert result == ("Otonari no Tenshi-sama Season 2", 3, "animefire")
    assert mock_resolve_query.call_count == 1
    mock_run_dual.assert_called_once_with("angel next door", "Otonari no Tenshi-sama")


@patch(
    "services.anime.search_service.ui_bridge.loading",
    side_effect=lambda *args, **kwargs: nullcontext(),
)
@patch("services.anime.search_queries._resolve_search_query", return_value=None)
@patch("services.anilist.anilist_service.get_scraper_cache", return_value=None)
@patch(
    "services.anime.search_queries.incremental_search_anime",
    return_value=(IncrementalSearchState(), []),
)
def test_search_anime_flow_fails_cleanly_when_resolution_fails(
    mock_incremental_search,
    mock_get_cache,
    mock_resolve_query,
    mock_loading,
):
    """Manual search should return cleanly when neither direct nor resolved search finds results."""
    mock_rep = Mock()

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
    ):
        result = search_anime_flow(build_args("unknown title"))

    assert result == (None, None, None)
    mock_resolve_query.assert_called_once_with("unknown title")


def test_search_anime_flow_reuses_dual_search_results_without_research():
    """Selecting a dual-search title must not re-run scrapers to hydrate state."""
    snapshot = SearchResults(
        query="dandadan",
        results=(
            AnimeSearchResult(
                title="Dandadan",
                normalized_title="dandadan",
                sources=(("https://example.test/dandadan", "animefire", {}),),
            ),
        ),
    )
    dual = DualSearchResults(
        user_query="Dandadan",
        user_results=ContextualSearchResults(
            state=make_state(["Dandadan [animefire]"], query="dandadan", word_count=1),
            titles_with_sources=["Dandadan [animefire]"],
            used_query="dandadan",
            search_results=snapshot,
        ),
        official_query="Dandadan Kanzenban",
        official_results=ContextualSearchResults(
            state=make_state([], query="dandadan", word_count=1),
            titles_with_sources=[],
            used_query="dandadan",
        ),
    )
    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    with (
        patch("services.anime.search_service.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch("services.anime.search_service.ui_bridge.loading", nullcontext),
        patch(
            "services.anime.search_service.ui_bridge.menu_navigate",
            return_value="Dandadan [animefire]",
        ),
        patch(
            "services.anime.search_queries._resolve_search_query",
            return_value=AnimeTitleResolution(
                original_query="Dandadan",
                resolved_title="Dandadan Kanzenban",
                provider="jikan",
                confidence=94,
                aliases=("Dandadan Kanzenban", "Dandadan"),
            ),
        ),
        patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
        patch(
            "services.anime.search_queries.run_dual_contextual_search",
            return_value=dual,
        ),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            return_value=dual.user_results,
        ),
        patch("services.anime.search_queries._find_anime_search_results") as mock_find,
    ):
        result = search_anime_flow(build_args("Dandadan"))

    assert result == ("Dandadan", 0, "animefire")
    mock_find.assert_not_called()
    mock_rep.search_anime.assert_not_called()
    mock_rep.search_episodes.assert_called_once_with(
        "Dandadan", search_results=snapshot, on_partial_results=ANY
    )


def _search_snapshot(query: str, title: str, source: str = "animefire") -> SearchResults:
    return SearchResults(
        query=query,
        results=(
            AnimeSearchResult(
                title=title,
                normalized_title=title.casefold(),
                sources=((f"https://example.test/{source}", source, {}),),
            ),
        ),
    )


class _RecordingCache(FakeCache):
    def __init__(self):
        super().__init__()
        self.ttls = {}

    def set(self, key, value, ttl=None):
        super().set(key, value, ttl=ttl)
        self.ttls[key] = ttl


class _BlockingProvider:
    def __init__(self, name: str, result=None, *, gate: threading.Event | None = None):
        self.name = name
        self.result = result
        self.gate = gate
        self.calls = 0

    def resolve(self, query: str) -> AnimeTitleResolution | None:
        self.calls += 1
        if self.gate is not None:
            self.gate.wait(timeout=2)
        return self.result


def test_anime_title_resolver_caches_negative_result_with_short_ttl():
    """Unknown titles should not hit providers on every repeated search."""
    cache = _RecordingCache()
    provider = StaticProvider("anilist", None)
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)

    assert resolver.resolve("unknown title") is None
    assert provider.calls == 1
    assert cache.data
    key = next(iter(cache.data))
    assert 0 < cache.ttls[key] <= 10 * 60
    assert cache.data[key] != {}

    assert resolver.resolve("unknown title") is None
    assert provider.calls == 1


def test_anime_title_resolver_runs_providers_concurrently():
    """A blocking fallback provider must not serialize provider execution."""
    barrier = threading.Barrier(2)

    class _BarrierProvider:
        def __init__(self, name: str, result):
            self.name = name
            self.result = result
            self.calls = 0

        def resolve(self, query: str):
            self.calls += 1
            barrier.wait(timeout=2)
            return self.result

    fallback = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="tenrai",
        confidence=90,
        aliases=("Boku no Hero Academia",),
    )
    first = _BarrierProvider("anilist", None)
    second = _BarrierProvider("tenrai", fallback)
    resolver = AnimeTitleResolver(providers=[first, second], cache=FakeCache())

    assert resolver.resolve("my hero") == fallback
    assert first.calls == 1
    assert second.calls == 1


def test_anime_title_resolver_prefers_higher_priority_provider():
    """A valid result from the earlier provider should win over a fallback."""
    gate = threading.Event()
    preferred = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="anilist",
        confidence=95,
        aliases=("Boku no Hero Academia",),
    )
    fallback = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="My Hero Academia",
        provider="tenrai",
        confidence=90,
        aliases=("My Hero Academia",),
    )

    class _GateReleasingProvider:
        name = "tenrai"

        def resolve(self, query: str):
            gate.set()
            return fallback

    resolver = AnimeTitleResolver(
        providers=[
            _BlockingProvider("anilist", preferred, gate=gate),
            _GateReleasingProvider(),
        ],
        cache=FakeCache(),
    )

    assert resolver.resolve("my hero") == preferred


def test_anime_title_resolver_timeout_returns_completed_fallback(monkeypatch):
    """One shared timeout bounds resolution and still returns completed fallbacks."""
    release = threading.Event()
    fallback = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="tenrai",
        confidence=90,
        aliases=("Boku no Hero Academia",),
    )
    slow = _BlockingProvider("anilist", None, gate=release)
    fast = StaticProvider("tenrai", fallback)
    resolver = AnimeTitleResolver(providers=[slow, fast], cache=FakeCache())
    monkeypatch.setattr(
        "services.anime.title_resolution.settings.search.title_resolution_timeout_seconds",
        0.1,
    )

    began = monotonic()
    try:
        result = resolver.resolve("my hero")
    finally:
        release.set()
    elapsed = monotonic() - began

    assert result == fallback
    assert elapsed < 0.35
    assert slow.calls == 1
    assert fast.calls == 1


def test_anime_title_resolver_applies_single_shared_timeout(monkeypatch):
    """Concurrent providers share one deadline instead of multiplying the timeout."""
    release = threading.Event()
    first = _BlockingProvider("anilist", None, gate=release)
    second = _BlockingProvider("tenrai", None, gate=release)
    resolver = AnimeTitleResolver(providers=[first, second], cache=FakeCache())
    monkeypatch.setattr(
        "services.anime.title_resolution.settings.search.title_resolution_timeout_seconds",
        0.12,
    )

    began = monotonic()
    try:
        result = resolver.resolve("unknown title")
    finally:
        release.set()
    elapsed = monotonic() - began

    assert result is None
    assert elapsed < 0.4
    assert first.calls == 1
    assert second.calls == 1


def test_anime_title_resolver_returns_preferred_without_waiting_lower_provider():
    """Once the top-priority provider succeeds, slower fallbacks are abandoned."""
    release = threading.Event()
    preferred = AnimeTitleResolution(
        original_query="dandadan",
        resolved_title="Dandadan",
        provider="anilist",
        confidence=100,
        aliases=("Dandadan",),
    )
    slow = _BlockingProvider("tenrai", None, gate=release)
    resolver = AnimeTitleResolver(
        providers=[StaticProvider("anilist", preferred), slow],
        cache=FakeCache(),
    )

    began = monotonic()
    try:
        result = resolver.resolve("dandadan")
    finally:
        release.set()

    assert result == preferred
    assert monotonic() - began < 0.35


def test_search_anime_flow_overlaps_resolution_with_user_search_and_prefers_official_selection():
    """Scraper search starts while resolution is pending; dual selection still wins."""
    search_started = threading.Event()
    overlap = {"ok": False}
    resolution_calls = []
    resolution = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="anilist",
        confidence=94,
        aliases=("Boku no Hero Academia", "My Hero Academia"),
    )

    def fake_resolve(query):
        resolution_calls.append(query)
        overlap["ok"] = search_started.wait(timeout=1.5)
        return resolution

    user_snapshot = _search_snapshot("my hero", "My Hero Academia")
    official_snapshot = _search_snapshot("boku no", "Boku no Hero Academia")
    calls = []
    calls_lock = threading.Lock()

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        with calls_lock:
            calls.append(query)
        if query == "my hero":
            search_started.set()
            return ContextualSearchResults(
                state=make_state(["My Hero Academia [animefire]"], query="my hero", word_count=2),
                titles_with_sources=["My Hero Academia [animefire]"],
                used_query="my hero",
                search_results=user_snapshot,
            )
        assert query == "Boku no Hero Academia"
        return ContextualSearchResults(
            state=make_state(["Boku no Hero Academia [animefire]"], query="boku no", word_count=2),
            titles_with_sources=["Boku no Hero Academia [animefire]"],
            used_query="boku no",
            search_results=official_snapshot,
        )

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    with (
        patch("services.anime.search_queries._resolve_search_query", side_effect=fake_resolve),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            side_effect=fake_contextual,
        ),
        patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
        patch(
            "services.anime.search_incremental._select_from_dual_search_results",
            return_value=ManualSearchSelection(
                selected_anime="Boku no Hero Academia",
                source="animefire",
                was_cancelled=False,
                search_query_used="boku no",
                search_results=official_snapshot,
            ),
        ) as mock_select,
        patch("services.anime.search_flow.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
    ):
        result = search_anime_flow(build_args("my hero"))

    assert result == ("Boku no Hero Academia", 0, "animefire")
    assert overlap["ok"] is True
    assert resolution_calls == ["my hero"]
    assert calls.count("my hero") == 1
    assert calls.count("Boku no Hero Academia") == 1
    dual_results = mock_select.call_args.args[0]
    assert dual_results.user_results.search_results is user_snapshot
    assert dual_results.official_results.search_results is official_snapshot


def test_search_anime_flow_overlaps_resolution_without_official_title():
    """When resolution yields no official title, the initial user results are used."""
    search_started = threading.Event()
    overlap = {"ok": False}

    def fake_resolve(query):
        overlap["ok"] = search_started.wait(timeout=1.5)
        return None

    user_snapshot = _search_snapshot("dandadan", "Dandadan")
    user_results = ContextualSearchResults(
        state=make_state(["Dandadan [animefire]"], query="dandadan", word_count=1),
        titles_with_sources=["Dandadan [animefire]"],
        used_query="dandadan",
        search_results=user_snapshot,
    )

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        search_started.set()
        return user_results

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    with (
        patch("services.anime.search_queries._resolve_search_query", side_effect=fake_resolve),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            side_effect=fake_contextual,
        ),
        patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
        patch("services.anime.search_queries.run_dual_contextual_search") as mock_run_dual,
        patch(
            "services.anime.search_incremental._select_from_manual_search_results",
            return_value=ManualSearchSelection(
                selected_anime="Dandadan",
                source="animefire",
                was_cancelled=False,
                search_query_used="dandadan",
                search_results=user_snapshot,
            ),
        ) as mock_select,
        patch("services.anime.search_flow.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
    ):
        result = search_anime_flow(build_args("Dandadan"))

    assert result == ("Dandadan", 0, "animefire")
    assert overlap["ok"] is True
    mock_run_dual.assert_not_called()
    mock_select.assert_called_once()
    assert mock_select.call_args.args[0] is user_results


def test_search_anime_flow_partial_selection_short_circuits_blocked_resolution():
    """Selecting a partial result must return promptly without awaiting resolution."""
    resolver_started = threading.Event()
    release_resolver = threading.Event()
    seen = {}
    user_snapshot = _search_snapshot("fast", "Fast anime")

    def fake_resolve(query):
        resolver_started.set()
        release_resolver.wait(timeout=2)
        return None

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        seen["cancel_event"] = cancel_event
        on_partial_results(
            ["Fast anime"],
            {
                "used_query": "fast",
                "total_sources": 2,
                "completed_sources": ["fast"],
                "pending_sources": ["slow"],
                "titles_with_sources": ["Fast anime [animefire]"],
                "search_results": user_snapshot,
            },
        )
        return ContextualSearchResults(
            state=make_state(["Fast anime [animefire]"], query="fast", word_count=1),
            titles_with_sources=["Fast anime [animefire]"],
            used_query="fast",
            search_results=user_snapshot,
        )

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    began = monotonic()
    try:
        with (
            patch(
                "services.anime.search_queries._resolve_search_query",
                side_effect=fake_resolve,
            ),
            patch(
                "services.anime.search_queries.contextual_incremental_search",
                side_effect=fake_contextual,
            ),
            patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
            patch(
                "services.anime.search_flow.ui_bridge.menu_navigate",
                return_value="Fast anime [animefire]",
            ),
            patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
            patch("services.anime.search_flow.rep", mock_rep),
            patch("services.anime.search_queries.rep", mock_rep),
        ):
            result = search_anime_flow(build_args("fast"))
        elapsed = monotonic() - began
    finally:
        release_resolver.set()

    assert result == ("Fast anime", 0, "animefire")
    assert elapsed < 0.5
    assert resolver_started.wait(timeout=1)
    assert seen["cancel_event"].is_set()


def test_search_anime_flow_partial_cancel_short_circuits_blocked_resolution():
    """Cancelling the partial-results menu cancels the flow without resolver wait."""
    release_resolver = threading.Event()
    seen = {}
    user_snapshot = _search_snapshot("fast", "Fast anime")

    def fake_resolve(query):
        release_resolver.wait(timeout=2)
        return None

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        seen["cancel_event"] = cancel_event
        on_partial_results(
            ["Fast anime"],
            {
                "used_query": "fast",
                "total_sources": 2,
                "completed_sources": ["fast"],
                "pending_sources": ["slow"],
                "titles_with_sources": ["Fast anime [animefire]"],
                "search_results": user_snapshot,
            },
        )
        return ContextualSearchResults(
            state=make_state(["Fast anime [animefire]"], query="fast", word_count=1),
            titles_with_sources=["Fast anime [animefire]"],
            used_query="fast",
            search_results=user_snapshot,
        )

    began = monotonic()
    try:
        with (
            patch(
                "services.anime.search_queries._resolve_search_query",
                side_effect=fake_resolve,
            ),
            patch(
                "services.anime.search_queries.contextual_incremental_search",
                side_effect=fake_contextual,
            ),
            patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
            patch(
                "services.anime.search_flow.ui_bridge.menu_navigate",
                return_value=None,
            ),
            patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
        ):
            result = search_anime_flow(build_args("fast"))
        elapsed = monotonic() - began
    finally:
        release_resolver.set()

    assert result == (None, None, None)
    assert elapsed < 0.5
    assert seen["cancel_event"].is_set()


def test_search_anime_flow_starts_official_search_while_user_search_is_still_running():
    """Official-title fan-out must overlap a blocked user search, not wait for it."""
    official_started = threading.Event()
    user_finished = threading.Event()
    calls: list[str] = []
    calls_lock = threading.Lock()
    resolution = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="anilist",
        confidence=94,
        aliases=("Boku no Hero Academia",),
    )
    user_snapshot = _search_snapshot("my hero", "My Hero Academia")
    official_snapshot = _search_snapshot("boku no", "Boku no Hero Academia")

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        with calls_lock:
            calls.append(query)
        if query == "my hero":
            # Wait until the official search has started; if the implementation
            # serializes them, this times out and the overlap assertion fails.
            assert official_started.wait(timeout=2), "official search did not overlap user search"
            user_finished.set()
            return ContextualSearchResults(
                state=make_state(["My Hero Academia [animefire]"], query="my hero", word_count=2),
                titles_with_sources=["My Hero Academia [animefire]"],
                used_query="my hero",
                search_results=user_snapshot,
            )
        assert query == "Boku no Hero Academia"
        official_started.set()
        return ContextualSearchResults(
            state=make_state(["Boku no Hero Academia [animefire]"], query="boku no", word_count=2),
            titles_with_sources=["Boku no Hero Academia [animefire]"],
            used_query="boku no",
            search_results=official_snapshot,
        )

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    with (
        patch(
            "services.anime.search_queries._resolve_search_query",
            return_value=resolution,
        ),
        patch(
            "services.anime.search_queries.contextual_incremental_search",
            side_effect=fake_contextual,
        ),
        patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
        patch(
            "services.anime.search_incremental._select_from_dual_search_results",
            return_value=ManualSearchSelection(
                selected_anime="Boku no Hero Academia",
                source="animefire",
                was_cancelled=False,
                search_query_used="boku no",
                search_results=official_snapshot,
            ),
        ) as mock_select,
        patch("services.anime.search_flow.rep", mock_rep),
        patch("services.anime.search_queries.rep", mock_rep),
        patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
    ):
        result = search_anime_flow(build_args("my hero"))

    assert result == ("Boku no Hero Academia", 0, "animefire")
    assert official_started.is_set()
    assert user_finished.is_set()
    assert calls.count("my hero") == 1
    assert calls.count("Boku no Hero Academia") == 1
    dual_results = mock_select.call_args.args[0]
    assert dual_results.user_results.search_results is user_snapshot
    assert dual_results.official_results.search_results is official_snapshot


def test_anime_title_resolver_does_not_cache_provider_timeout_as_negative(monkeypatch):
    """A timeout is transient and must be retried instead of cached as not found."""
    release = threading.Event()
    provider = _BlockingProvider("slow", None, gate=release)
    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)
    monkeypatch.setattr(
        "services.anime.title_resolution.settings.search.title_resolution_timeout_seconds",
        0.1,
    )

    try:
        assert resolver.resolve("unknown title") is None
    finally:
        release.set()

    assert provider.calls == 1
    assert cache.data == {}


def test_anime_title_resolver_does_not_cache_provider_exception_as_negative():
    """Provider exceptions are transient and must not create a negative cache entry."""

    class ExplodingProvider:
        name = "exploding"

        def __init__(self):
            self.calls = 0

        def resolve(self, query: str):
            self.calls += 1
            raise TimeoutError("provider timeout")

    provider = ExplodingProvider()
    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)

    assert resolver.resolve("unknown title") is None
    assert resolver.resolve("unknown title") is None
    assert provider.calls == 2
    assert cache.data == {}


def test_anime_title_resolver_does_not_negative_cache_tenrai_timeout(monkeypatch):
    """Tenrai converts timeouts to [] internally; the resolver must still treat it as transient."""
    import httpx

    from services.anime.title_resolution import TenraiTitleResolver

    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[TenraiTitleResolver()], cache=cache)
    with patch(
        "services.anime.metadata_provider.http_get_with_retry",
        side_effect=httpx.TimeoutException("timed out"),
    ):
        assert resolver.resolve("unknown title") is None

    assert cache.data == {}


def test_anime_title_resolver_negative_caches_confirmed_tenrai_absence():
    """A clean empty provider response is a confirmed miss and may be cached."""
    from services.anime.title_resolution import TenraiTitleResolver

    response = Mock()
    response.json.return_value = {"data": []}
    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[TenraiTitleResolver()], cache=cache)
    with patch(
        "services.anime.metadata_provider.http_get_with_retry",
        return_value=response,
    ):
        assert resolver.resolve("unknown title") is None

    assert cache.data
    key = next(iter(cache.data))
    assert cache.ttls[key] == 300


def test_negative_cache_ttl_setting_defaults_and_validates():
    assert SearchSettings().title_resolution_negative_cache_ttl_seconds == 300
    assert (
        SearchSettings(
            title_resolution_negative_cache_ttl_seconds=0
        ).title_resolution_negative_cache_ttl_seconds
        == 0
    )
    with pytest.raises(ValidationError):
        SearchSettings(title_resolution_negative_cache_ttl_seconds=-1)


def test_anime_title_resolver_uses_configured_negative_cache_ttl(monkeypatch):
    cache = _RecordingCache()
    provider = StaticProvider("anilist", None)
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)
    monkeypatch.setattr(
        "services.anime.title_resolution.settings.search.title_resolution_negative_cache_ttl_seconds",
        42,
    )

    assert resolver.resolve("unknown title") is None
    key = next(iter(cache.data))
    assert cache.ttls[key] == 42


def test_anime_title_resolver_zero_negative_cache_ttl_disables_cache(monkeypatch):
    cache = _RecordingCache()
    provider = StaticProvider("anilist", None)
    resolver = AnimeTitleResolver(providers=[provider], cache=cache)
    monkeypatch.setattr(
        "services.anime.title_resolution.settings.search.title_resolution_negative_cache_ttl_seconds",
        0,
    )

    assert resolver.resolve("unknown title") is None
    assert resolver.resolve("unknown title") is None
    assert provider.calls == 2
    assert cache.data == {}


def test_search_anime_flow_partial_selection_cancels_running_official_search():
    """Choosing a partial result early must not leave an official search orphaned."""
    official_started = threading.Event()
    official_release = threading.Event()
    official_finished = threading.Event()
    user_snapshot = _search_snapshot("fast", "Fast anime")
    official_snapshot = _search_snapshot("official", "Official anime")
    resolution = AnimeTitleResolution(
        original_query="fast",
        resolved_title="Official anime",
        provider="anilist",
        confidence=90,
        aliases=("Official anime",),
    )

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        if query == "fast":
            assert official_started.wait(timeout=2)
            on_partial_results(
                ["Fast anime"],
                {
                    "used_query": "fast",
                    "total_sources": 2,
                    "completed_sources": ["fast"],
                    "pending_sources": ["slow"],
                    "titles_with_sources": ["Fast anime [animefire]"],
                    "search_results": user_snapshot,
                },
            )
            return ContextualSearchResults(
                state=make_state(["Fast anime [animefire]"], query="fast", word_count=1),
                titles_with_sources=["Fast anime [animefire]"],
                used_query="fast",
                search_results=user_snapshot,
            )
        official_started.set()
        try:
            official_release.wait(timeout=2)
            return ContextualSearchResults(
                state=make_state(["Official anime [animefire]"], query="official", word_count=1),
                titles_with_sources=["Official anime [animefire]"],
                used_query="official",
                search_results=official_snapshot,
            )
        finally:
            official_finished.set()

    mock_rep = Mock()
    mock_rep.get_available_seasons.return_value = [1]
    mock_rep.get_episode_list.return_value = ["Episode 1"]

    try:
        with (
            patch(
                "services.anime.search_queries._resolve_search_query",
                return_value=resolution,
            ),
            patch(
                "services.anime.search_queries.contextual_incremental_search",
                side_effect=fake_contextual,
            ),
            patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
            patch(
                "services.anime.search_flow.ui_bridge.menu_navigate",
                return_value="Fast anime [animefire]",
            ),
            patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
            patch("services.anime.search_flow.rep", mock_rep),
            patch("services.anime.search_queries.rep", mock_rep),
        ):
            result = search_anime_flow(build_args("fast"))
    finally:
        official_release.set()

    assert result == ("Fast anime", 0, "animefire")
    assert official_finished.wait(timeout=2)


@pytest.mark.parametrize("error_type", [RuntimeError, KeyboardInterrupt])
def test_search_anime_flow_user_search_failure_closes_submitted_official_search(error_type):
    """An exception during user search must cancel/isolate an already-started official search."""
    from services import shared_executors

    official_started = threading.Event()
    official_release = threading.Event()
    official_finished = threading.Event()
    resolution = AnimeTitleResolution(
        original_query="my hero",
        resolved_title="Boku no Hero Academia",
        provider="anilist",
        confidence=94,
        aliases=("Boku no Hero Academia",),
    )
    official_snapshot = _search_snapshot("boku no", "Boku no Hero Academia")

    def fake_contextual(
        query,
        reference_title=None,
        english_title=None,
        romaji_title=None,
        on_partial_results=None,
        cancel_event=None,
    ):
        if query == "my hero":
            assert official_started.wait(timeout=2)
            raise error_type("user search failed")
        official_started.set()
        try:
            official_release.wait(timeout=2)
            return ContextualSearchResults(
                state=make_state(
                    ["Boku no Hero Academia [animefire]"], query="boku no", word_count=2
                ),
                titles_with_sources=["Boku no Hero Academia [animefire]"],
                used_query="boku no",
                search_results=official_snapshot,
            )
        finally:
            official_finished.set()

    mock_rep = Mock()
    old_pool = shared_executors.get_shared_executor(shared_executors.DUAL_POOL)
    try:
        with (
            patch(
                "services.anime.search_queries._resolve_search_query",
                return_value=resolution,
            ),
            patch(
                "services.anime.search_queries.contextual_incremental_search",
                side_effect=fake_contextual,
            ),
            patch("services.anilist.anilist_service.get_scraper_cache", return_value=None),
            patch("services.anime.search_flow.ui_bridge.loading", nullcontext),
            patch("services.anime.search_flow.rep", mock_rep),
            patch("services.anime.search_queries.rep", mock_rep),
        ):
            with pytest.raises(error_type):
                search_anime_flow(build_args("my hero"))

        # The blocked official worker was abandoned on the old executor, so the
        # shared pool was retired and a fresh call runs without waiting for it.
        assert shared_executors.get_shared_executor(shared_executors.DUAL_POOL) is not old_pool
        assert (
            shared_executors.submit_shared(shared_executors.DUAL_POOL, lambda: "fresh").result(
                timeout=1
            )
            == "fresh"
        )
    finally:
        official_release.set()
    assert official_finished.wait(timeout=2)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"unexpected": []},
        {"Page": {"media": "not-a-list"}},
        {"Page": {"media": [{"id": "not-an-int", "title": {}}]}},
    ],
    ids=["none_data", "missing_page", "media_not_list", "invalid_media_item"],
)
def test_anime_title_resolver_does_not_negative_cache_malformed_anilist_payload(payload):
    """Malformed AniList payloads are transient failures, not confirmed misses."""
    from services.anime.title_resolution import AniListTitleResolver

    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[AniListTitleResolver()], cache=cache)
    with patch("services.anime.title_resolution.anilist_client._query", return_value=payload):
        assert resolver.resolve("unknown title") is None
    assert cache.data == {}


def test_anime_title_resolver_negative_caches_confirmed_anilist_empty_page():
    """A clean AniList page with no media is a confirmed miss and may be cached."""
    from services.anime.title_resolution import AniListTitleResolver

    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[AniListTitleResolver()], cache=cache)
    with patch(
        "services.anime.title_resolution.anilist_client._query",
        return_value={"Page": {"media": []}},
    ):
        assert resolver.resolve("unknown title") is None
    assert cache.data


@pytest.mark.parametrize(
    "payload",
    [
        ["not", "an", "object"],
        {"data": "not-a-list"},
        {"data": [{"mal_id": "not-an-int"}]},
    ],
    ids=["non_object", "data_not_list", "invalid_item"],
)
def test_anime_title_resolver_does_not_negative_cache_malformed_tenrai_payload(payload):
    """Malformed/invalid Tenrai payloads are transient failures, not confirmed misses."""
    from services.anime.title_resolution import TenraiTitleResolver

    response = Mock()
    response.json.return_value = payload
    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[TenraiTitleResolver()], cache=cache)
    with patch(
        "services.anime.metadata_provider.http_get_with_retry",
        return_value=response,
    ):
        assert resolver.resolve("unknown title") is None
    assert cache.data == {}


def test_anime_title_resolver_uses_valid_items_in_mixed_tenrai_payload():
    """A mixed valid+invalid Tenrai payload must still resolve with the valid entry."""
    from services.anime.title_resolution import TenraiTitleResolver

    response = Mock()
    response.json.return_value = {
        "data": [
            {"mal_id": "not-an-int"},
            {"mal_id": 1, "title": "Naruto", "title_english": "Naruto"},
        ]
    }
    cache = _RecordingCache()
    resolver = AnimeTitleResolver(providers=[TenraiTitleResolver()], cache=cache)
    with patch(
        "services.anime.metadata_provider.http_get_with_retry",
        return_value=response,
    ):
        resolution = resolver.resolve("naruto")

    assert resolution is not None
    assert resolution.resolved_title == "Naruto"
    assert resolution.provider == "tenrai"
    assert cache.data
    key = next(iter(cache.data))
    assert cache.data[key] != {"__negative__": True}
    assert cache.ttls[key] == SearchSettings().title_resolution_cache_ttl_seconds
