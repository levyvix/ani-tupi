"""Relevance ranking helpers for anime search repository results."""

import re
from functools import lru_cache

from models.anime import AnimeSearchResult
from utils.title_normalization import (
    canonical_title_for_ranking,
    get_compact_normalized_title_key,
)
from utils.title_utils import normalize_title_for_filter

__all__ = ["SearchRankingMixin"]


@lru_cache(maxsize=4096)
def _normalize_title_for_filter_cached(text: str) -> str:
    return normalize_title_for_filter(text)


@lru_cache(maxsize=4096)
def _strip_dublado_cached(text: str) -> str:
    return text.replace(" dublado ", " ").replace(" dublado", "").replace("dublado ", "")


@lru_cache(maxsize=4096)
def _title_features_cached(title: str) -> tuple[str, str, tuple[str, ...]]:
    norm = _normalize_title_for_filter_cached(title)
    stripped = _strip_dublado_cached(norm)
    compact = get_compact_normalized_title_key(stripped)
    return norm, compact, tuple(stripped.split())


@lru_cache(maxsize=4096)
def _ranking_features_cached(title: str) -> tuple[str, str, tuple[str, ...]]:
    canonical = canonical_title_for_ranking(title)
    return canonical, get_compact_normalized_title_key(canonical), tuple(canonical.split())


@lru_cache(maxsize=4096)
def _fuzz_score_cached(norm_a: str, compact_a: str, norm_b: str, compact_b: str) -> int:
    from thefuzz import fuzz

    return max(
        fuzz.ratio(norm_a, norm_b),
        fuzz.partial_ratio(norm_a, norm_b),
        fuzz.token_sort_ratio(norm_a, norm_b),
        fuzz.ratio(compact_a, compact_b),
    )


class SearchRankingMixin:
    """Pure title similarity and ranking helpers."""

    @staticmethod
    def _strip_dublado(text: str) -> str:
        return _strip_dublado_cached(text)

    @staticmethod
    def _normalize_for_similarity(text: str) -> str:
        text = SearchRankingMixin._normalize_for_filter(text)
        return get_compact_normalized_title_key(SearchRankingMixin._strip_dublado(text))

    @staticmethod
    def _normalize_words_for_similarity(text: str) -> list[str]:
        text = SearchRankingMixin._normalize_for_filter(text)
        return list(_strip_dublado_cached(text).split())

    @staticmethod
    def _contains_word_sequence(haystack: list[str], needle: list[str]) -> bool:
        if not needle:
            return True
        it = iter(haystack)
        return all(any(word == candidate for candidate in it) for word in needle)

    @staticmethod
    def _extract_numeric_tokens(text: str) -> list[str]:
        return re.findall(r"\d+", text)

    @staticmethod
    def _extract_result_title(result) -> str:
        return result.title if hasattr(result, "title") else result[1]

    @staticmethod
    def _title_features(title: str) -> tuple[str, str, list[str]]:
        norm, compact, words = _title_features_cached(title)
        return norm, compact, list(words)

    @staticmethod
    def _ranking_features(title: str) -> tuple[str, str, list[str]]:
        norm, compact, words = _ranking_features_cached(title)
        return norm, compact, list(words)

    @staticmethod
    def _fuzz_score(norm_a: str, compact_a: str, norm_b: str, compact_b: str) -> int:
        return _fuzz_score_cached(norm_a, compact_a, norm_b, compact_b)

    @staticmethod
    def _apply_word_count_adjustment(score: int, title_words: list, ref_words: list) -> int:
        if len(title_words) < len(ref_words):
            if title_words == ref_words[: len(title_words)]:
                return 0
            return max(0, score - 50)
        elif len(title_words) > len(ref_words):
            return min(100, score + min(30, (len(title_words) - len(ref_words)) * 5))
        return score

    @staticmethod
    def _rank_search_results(
        results: list[AnimeSearchResult], query: str
    ) -> list[AnimeSearchResult]:
        """Rank search results by similarity to query."""
        norm_query, compact_query, query_words = SearchRankingMixin._title_features(query)

        scored = []
        for result in results:
            title = SearchRankingMixin._extract_result_title(result)
            norm_title, compact_title, title_words = SearchRankingMixin._title_features(title)

            score = SearchRankingMixin._fuzz_score(
                norm_query, compact_query, norm_title, compact_title
            )

            if query_words and title_words[: len(query_words)] == query_words:
                score = min(100, score + 45)
            elif query_words and all(w in title_words for w in query_words):
                score = min(100, score + 25)
            elif norm_query in norm_title:
                score = min(100, score + 15)
            elif compact_query in compact_title:
                score = min(100, score + 10)

            score = SearchRankingMixin._apply_word_count_adjustment(score, title_words, query_words)
            is_prefix = int(bool(query_words and title_words[: len(query_words)] == query_words))
            scored.append((result, score, is_prefix, len(title_words), title))

        scored.sort(key=lambda x: (-x[1], -x[2], x[3], x[4]))
        return [x[0] for x in scored]

    @staticmethod
    def _rank_search_results_with_reference(
        results: list[AnimeSearchResult | tuple[str, str]], reference_title: str
    ) -> list[AnimeSearchResult | tuple[str, str]]:
        """Rank results using a canonical reference title."""
        reference_title = reference_title.split(" / ")[0]
        ref_norm, ref_compact, ref_words = SearchRankingMixin._ranking_features(reference_title)
        ref_numbers = SearchRankingMixin._extract_numeric_tokens(ref_norm)

        scored = []
        for result in results:
            title = SearchRankingMixin._extract_result_title(result)
            norm_title, compact_title, title_words = SearchRankingMixin._ranking_features(title)
            title_numbers = SearchRankingMixin._extract_numeric_tokens(norm_title)

            score = SearchRankingMixin._fuzz_score(ref_norm, ref_compact, norm_title, compact_title)

            if ref_words and title_words[: len(ref_words)] == ref_words:
                score = min(100, score + 40)
            elif ref_norm in norm_title:
                score = min(100, score + 20)
            elif ref_compact in compact_title:
                score = min(100, score + 10)

            if SearchRankingMixin._contains_word_sequence(title_words, ref_words):
                score = min(100, score + 25)
            else:
                score = max(0, score - 25)

            if ref_numbers:
                if all(n in title_numbers for n in ref_numbers):
                    score = min(100, score + 25)
                elif any(n in title_numbers for n in ref_numbers):
                    score = min(100, score + 10)
                else:
                    score = max(0, score - 15)

            score = SearchRankingMixin._apply_word_count_adjustment(score, title_words, ref_words)
            scored.append((result, score, len(title_words), title))

        scored.sort(key=lambda x: (-x[1], x[2], x[3]))
        return [x[0] for x in scored]

    @staticmethod
    def _normalize_for_filter(text: str) -> str:
        return _normalize_title_for_filter_cached(text)

    @staticmethod
    def _matches_filter_query(title: str, filter_by_query: str) -> bool:
        query_norm = SearchRankingMixin._normalize_for_filter(filter_by_query)
        title_norm = SearchRankingMixin._normalize_for_filter(title)
        query_compact = get_compact_normalized_title_key(query_norm)
        title_compact = get_compact_normalized_title_key(title_norm)
        query_words = query_norm.split()
        title_words = title_norm.split()
        return (
            query_norm in title_norm
            or query_compact in title_compact
            or all(w in title_words for w in query_words)
        )
