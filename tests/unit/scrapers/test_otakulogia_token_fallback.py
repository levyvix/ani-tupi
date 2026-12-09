"""Tests for the Otakulogia token fallback in ``search_anime``.

Offline: only the GraphQL boundary (``_gql``) and catalog expansion
(``_metadata_from_catalog``) are monkeypatched. The fallback selection,
ranking, capping and slug fallback all run for real.
"""

from models.models import AnimeMetadata
from scrapers.plugins import otakulogia
from scrapers.plugins.otakulogia import Otakulogia


def _item(cid: int, name: str, slug: str | None = None) -> dict:
    return {"upstreamCid": cid, "name": name, "slug": slug or f"slug-{cid}"}


def _entry(cid: str, slug: str, title: str) -> AnimeMetadata:
    return AnimeMetadata(
        title=title,
        url=f"https://otakulogia.com/anime/{slug}",
        source="otakulogia",
    )


class FakeApi:
    """Stands in for ``_gql``: search results keyed by query, plus slug lookup."""

    def __init__(self, search: dict | None = None, slug: dict | None = None):
        self.search = search or {}
        self.slug = slug
        self.search_queries: list[str] = []
        self.slug_queries: list[str] = []

    def __call__(self, query: str, variables: dict):
        if "SearchAnimes" in query:
            term = variables["input"]["query"]
            self.search_queries.append(term)
            return {"searchAnimes": {"items": self.search.get(term, [])}}
        if "AnimeBySlug" in query:
            self.slug_queries.append(variables["slug"])
            return {"animeBySlug": self.slug}
        raise AssertionError(f"unexpected query: {query}")


def _patch(monkeypatch, api: FakeApi) -> list[tuple[str, str, str]]:
    """Patch the GraphQL boundary and record catalog expansions."""
    expanded: list[tuple[str, str, str]] = []

    def fake_expand(cid: str, slug: str, title: str):
        expanded.append((cid, slug, title))
        return [_entry(cid, slug, title)]

    monkeypatch.setattr(otakulogia, "_gql", api)
    monkeypatch.setattr(otakulogia, "_metadata_from_catalog", fake_expand)
    return expanded


def test_empty_search_falls_back_to_a_token(monkeypatch):
    title = "Re:Zero kara Hajimeru Isekai Seikatsu"
    api = FakeApi({"re zero": [], "zero": [_item(1, title, "re-zero")]})
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("re zero")

    assert api.search_queries == ["re zero", "zero"]
    assert expanded == [("1", "re-zero", title)]
    assert [result.title for result in results] == [title]
    # The token hit is enough; the slug fallback must not run.
    assert api.slug_queries == []


def test_main_search_hit_never_calls_the_token_fallback(monkeypatch):
    api = FakeApi(
        {
            "naruto": [_item(8160, "Naruto SD", "naruto-sd")],
            "naruto-sd": [_item(999, "Should Not Be Used")],
        }
    )
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("naruto")

    assert api.search_queries == ["naruto"]
    assert expanded == [("8160", "naruto-sd", "Naruto SD")]
    assert [result.title for result in results] == ["Naruto SD"]


def test_token_without_results_still_uses_the_slug_fallback(monkeypatch):
    api = FakeApi(
        {"dr stone": [], "stone": []},
        slug={"upstreamCid": 42, "name": "Dr. Stone", "slug": "dr-stone"},
    )
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("dr stone")

    assert api.search_queries == ["dr stone", "stone"]
    assert api.slug_queries == ["dr-stone"]
    assert expanded == [("42", "dr-stone", "Dr. Stone")]
    assert [result.title for result in results] == ["Dr. Stone"]


def test_token_results_are_capped_at_five_catalogs(monkeypatch):
    items = [_item(100 + index, f"Unrelated Catalog {index}") for index in range(8)]
    api = FakeApi({"re zero": [], "zero": items})
    expanded = _patch(monkeypatch, api)

    Otakulogia().search_anime("re zero")

    assert len(expanded) == 5
    assert len({cid for cid, _, _ in expanded}) == 5
    assert {cid for cid, _, _ in expanded} <= {str(100 + index) for index in range(8)}


def test_short_tokens_do_not_trigger_the_fallback(monkeypatch):
    api = FakeApi()
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("a b c")

    assert api.search_queries == ["a b c"]
    assert expanded == []
    assert results == []


def test_fallback_tries_at_most_two_tokens_without_recursion(monkeypatch):
    api = FakeApi()
    _patch(monkeypatch, api)

    assert Otakulogia().search_anime("one two three four") == []

    # Main query plus the two longest tokens, each attempted exactly once.
    assert api.search_queries == ["one two three four", "three", "four"]
