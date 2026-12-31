from models.anime import AnimeSearchResult, SearchResults
from utils.title_normalization import normalize_title_for_dedup


def _snapshot(*titles: str) -> SearchResults:
    return SearchResults(
        query="query",
        results=tuple(
            AnimeSearchResult(
                title=title,
                normalized_title=normalize_title_for_dedup(title),
                sources=((f"https://example.test/{index}", "source", {}),),
            )
            for index, title in enumerate(titles)
        ),
    )


def test_get_sources_for_title_prefers_exact_match():
    results = _snapshot("Alpha", "Beta")

    assert results.get_sources_for_title("Beta") == [("https://example.test/1", "source", {})]


def test_get_sources_for_title_matches_case_and_punctuation_variants():
    results = _snapshot("Tensei shitara Slime Datta Ken Dublado")

    assert results.get_sources_for_title("Tensei Shitara Slime Datta Ken Dublado") == [
        ("https://example.test/0", "source", {})
    ]


def test_get_sources_for_title_matches_fuzzy_transliteration_variant():
    results = _snapshot("Otome Kaijuu Carameliser Dublado")

    assert results.get_sources_for_title("Otome Kaijuu Caramelise Dublado") == [
        ("https://example.test/0", "source", {})
    ]


def test_get_sources_for_title_keeps_dub_and_sub_separate():
    results = _snapshot("Tensei Shitara Slime Datta Ken", "Tensei Shitara Slime Datta Ken Dublado")

    assert results.get_sources_for_title("Tensei Shitara Slime Datta Ken Legendado") == [
        ("https://example.test/0", "source", {})
    ]


def test_get_sources_for_title_returns_empty_for_unrelated_title():
    results = _snapshot("Alpha")

    assert results.get_sources_for_title("Completely Different") == []
