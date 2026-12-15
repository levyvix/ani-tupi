"""Memoization contracts for pure search-ranking helpers."""

from services.repository import search_repository_ranking
from services.repository.search_repository_ranking import SearchRankingMixin


def test_title_features_memoizes_and_returns_fresh_word_lists():
    search_repository_ranking._title_features_cached.cache_clear()

    norm, compact, words = SearchRankingMixin._title_features("Jujutsu Kaisen Dublado")
    assert (norm, compact, words) == (
        "jujutsu kaisen dublado",
        "jujutsukaisen",
        ["jujutsu", "kaisen"],
    )
    words.append("mutated")

    second = SearchRankingMixin._title_features("Jujutsu Kaisen Dublado")
    assert second == (
        "jujutsu kaisen dublado",
        "jujutsukaisen",
        ["jujutsu", "kaisen"],
    )
    info = search_repository_ranking._title_features_cached.cache_info()
    assert (info.hits, info.misses) == (1, 1)
    assert info.maxsize == 4096


def test_normalize_for_filter_helper_memoizes():
    search_repository_ranking._normalize_title_for_filter_cached.cache_clear()

    first = SearchRankingMixin._normalize_for_filter("Jujutsu--Kaisen: Season 2!")
    second = SearchRankingMixin._normalize_for_filter("Jujutsu--Kaisen: Season 2!")

    assert first == second == "jujutsu kaisen season 2"
    assert search_repository_ranking._normalize_title_for_filter_cached.cache_info().hits == 1


def test_fuzz_score_memoizes_and_ranking_output_is_unchanged():
    search_repository_ranking._fuzz_score_cached.cache_clear()

    first = SearchRankingMixin._fuzz_score("dandadan", "dandadan", "dandadan", "dandadan")
    second = SearchRankingMixin._fuzz_score("dandadan", "dandadan", "dandadan", "dandadan")
    assert first == second == 100
    info = search_repository_ranking._fuzz_score_cached.cache_info()
    assert (info.hits, info.misses) == (1, 1)
    assert info.maxsize == 4096

    ranked = SearchRankingMixin._rank_search_results(
        [("Dandadan", "u1"), ("Other Show", "u2"), ("Dandadan Dublado", "u3")],
        "dandadan",
    )
    assert [result[0] for result in ranked] == ["Dandadan", "Other Show", "Dandadan Dublado"]
