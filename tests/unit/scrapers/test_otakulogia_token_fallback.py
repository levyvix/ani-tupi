"""Tests for the Otakulogia slug/token fallback in ``search_anime``.

Offline: only the GraphQL boundary (``_gql``) and catalog expansion
(``_metadata_from_catalog``) are monkeypatched. The fallback ordering,
token selection, ranking, dedupe, capping and slug fallback all run for real.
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
        self.calls: list[tuple[str, str]] = []
        self.search_queries: list[str] = []
        self.slug_queries: list[str] = []

    def __call__(self, query: str, variables: dict):
        if "SearchAnimes" in query:
            term = variables["input"]["query"]
            self.calls.append(("search", term))
            self.search_queries.append(term)
            return {"searchAnimes": {"items": self.search.get(term, [])}}
        if "AnimeBySlug" in query:
            slug = variables["slug"]
            self.calls.append(("slug", slug))
            self.slug_queries.append(slug)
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


def test_empty_search_misses_slug_then_falls_back_to_a_token(monkeypatch):
    title = "Re:Zero kara Hajimeru Isekai Seikatsu"
    api = FakeApi({"re zero": [], "zero": [_item(1, title, "re-zero")]})
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("re zero")

    assert api.calls == [("search", "re zero"), ("slug", "re-zero"), ("search", "zero")]
    assert expanded == [("1", "re-zero", title)]
    assert [result.title for result in results] == [title]


def test_main_search_hit_never_calls_slug_or_token_fallback(monkeypatch):
    api = FakeApi(
        {
            "naruto": [_item(8160, "Naruto SD", "naruto-sd")],
            "naruto-sd": [_item(999, "Should Not Be Used")],
        }
    )
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("naruto")

    assert api.calls == [("search", "naruto")]
    assert expanded == [("8160", "naruto-sd", "Naruto SD")]
    assert [result.title for result in results] == ["Naruto SD"]


def test_exact_slug_hit_wins_before_any_token_search(monkeypatch):
    api = FakeApi(
        {"dr stone": [], "stone": [_item(1, "Inazuma Eleven GO: Chrono Stone")]},
        slug={"upstreamCid": 42, "name": "Dr. STONE", "slug": "dr-stone"},
    )
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("dr stone")

    assert api.calls == [("search", "dr stone"), ("slug", "dr-stone")]
    assert api.search_queries == ["dr stone"]
    assert expanded == [("42", "dr-stone", "Dr. STONE")]
    assert [result.title for result in results] == ["Dr. STONE"]


def test_empty_slug_and_empty_token_return_nothing(monkeypatch):
    api = FakeApi({"dr stone": [], "stone": []})
    expanded = _patch(monkeypatch, api)

    assert Otakulogia().search_anime("dr stone") == []
    assert api.calls == [
        ("search", "dr stone"),
        ("slug", "dr-stone"),
        ("search", "stone"),
    ]
    assert expanded == []


def test_token_results_are_ranked_and_capped_at_five_catalogs(monkeypatch):
    best = "Re:Zero kara Hajimeru Isekai Seikatsu"
    items = [
        _item(1, "Inazuma Eleven GO: Chrono Stone"),
        _item(2, "Jing Cui Xian Zun"),
        _item(3, "Zero no Tsukaima"),
        _item(4, "Unrelated Catalog Four"),
        _item(5, "Unrelated Catalog Five"),
        _item(6, "Unrelated Catalog Six"),
        _item(7, "Unrelated Catalog Seven"),
        _item(8, best, "re-zero"),  # best match deliberately last
    ]
    api = FakeApi({"re zero": [], "zero": items})
    expanded = _patch(monkeypatch, api)

    Otakulogia().search_anime("re zero")

    cids = [cid for cid, _, _ in expanded]
    assert len(cids) == 5
    # Ranking runs before the cap, so the best match (last in the API payload)
    # survives and comes first.
    assert cids[0] == "8"
    assert expanded[0] == ("8", "re-zero", best)


def test_duplicate_upstream_cid_is_expanded_once(monkeypatch):
    api = FakeApi(
        {
            "re zero": [],
            "zero": [
                _item(7, "Duplicated Catalog", "duplicated-one"),
                _item(7, "Duplicated Catalog Renamed", "duplicated-two"),
            ],
        }
    )
    expanded = _patch(monkeypatch, api)

    Otakulogia().search_anime("re zero")

    assert len(expanded) == 1
    assert expanded[0][0] == "7"


def test_short_tokens_do_not_trigger_the_fallback(monkeypatch):
    api = FakeApi()
    expanded = _patch(monkeypatch, api)

    results = Otakulogia().search_anime("a b c")

    assert api.calls == [("search", "a b c"), ("slug", "a-b-c")]
    assert expanded == []
    assert results == []


def test_punctuation_is_stripped_from_tokens(monkeypatch):
    api = FakeApi({"dr stone:": [], "stone": [_item(3, "Dr. STONE", "dr-stone")]})
    expanded = _patch(monkeypatch, api)

    Otakulogia().search_anime("dr stone:")

    assert api.calls == [
        ("search", "dr stone:"),
        ("slug", "dr-stone"),
        ("search", "stone"),
    ]
    assert expanded == [("3", "dr-stone", "Dr. STONE")]


def test_fallback_tries_at_most_two_tokens_without_recursion(monkeypatch):
    api = FakeApi()
    _patch(monkeypatch, api)

    assert Otakulogia().search_anime("one two three four") == []

    # Main query, exact slug, then the two longest tokens, each exactly once.
    assert api.search_queries == ["one two three four", "three", "four"]
    assert api.slug_queries == ["one-two-three-four"]


def test_failing_catalog_does_not_discard_the_others(monkeypatch):
    api = FakeApi(
        {
            "naruto": [
                _item(1, "Broken Catalog", "broken"),
                _item(2, "Healthy Catalog", "healthy"),
            ]
        }
    )
    monkeypatch.setattr(otakulogia, "_gql", api)

    def fake_expand(cid: str, slug: str, title: str):
        if cid == "1":
            raise RuntimeError("unexpected catalog failure")
        return [_entry(cid, slug, title)]

    monkeypatch.setattr(otakulogia, "_metadata_from_catalog", fake_expand)

    results = Otakulogia().search_anime("naruto")

    assert [result.title for result in results] == ["Healthy Catalog"]
