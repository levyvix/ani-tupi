"""Per-invocation query deduplication in the manual anime search flow."""

from argparse import Namespace
from contextlib import nullcontext

from models.models import AnimeTitleResolution
from services.anime import search_flow, search_incremental, search_queries
from services.repository.search_repository import SearchRepository


def test_search_flow_runs_each_unique_query_once_and_tries_novel_aliases(monkeypatch):
    """Dual-search queries and fallback duplicates must not fan out again."""

    class EmptyPlugin:
        name = "empty"

        def __init__(self) -> None:
            self.calls: list[str] = []

        def search_anime(self, query: str):
            self.calls.append(query)
            return []

    SearchRepository.reset_singleton()
    repo = SearchRepository()
    plugin = EmptyPlugin()
    repo.register(plugin)

    resolution = AnimeTitleResolution(
        original_query="foo",
        resolved_title="bar",
        provider="test",
        confidence=90,
        aliases=("bar", "baz", "foo"),
    )
    contextual_calls: list[str] = []
    original_contextual = search_queries.contextual_incremental_search

    def spy_contextual(query: str, **kwargs):
        contextual_calls.append(query)
        return original_contextual(query, **kwargs)

    monkeypatch.setattr(search_flow, "rep", repo)
    monkeypatch.setattr(search_queries, "rep", repo)
    monkeypatch.setattr(search_incremental, "rep", repo)
    monkeypatch.setattr(search_flow.ui_bridge, "loading", lambda *_a, **_k: nullcontext())
    monkeypatch.setattr("services.anilist.anilist_service.get_scraper_cache", lambda _q: None)
    monkeypatch.setattr(
        "services.anilist.anilist_service.auto_discover_anilist_id", lambda _q: None
    )
    monkeypatch.setattr(search_queries, "_resolve_search_query", lambda _q: resolution)
    monkeypatch.setattr(search_queries, "contextual_incremental_search", spy_contextual)

    try:
        result = search_flow.search_anime_flow(Namespace(query="foo", episode=1, season=None))
    finally:
        SearchRepository.reset_singleton()

    assert result == (None, None, None)
    # "foo" and "bar" came from the dual search; "baz" is the only novel alias.
    # Repeated "foo"/"bar" aliases must be skipped instead of searched again.
    assert contextual_calls.count("foo") == 1
    assert contextual_calls.count("bar") == 1
    assert contextual_calls.count("baz") == 1
    assert sorted(plugin.calls) == ["bar", "baz", "foo"]
