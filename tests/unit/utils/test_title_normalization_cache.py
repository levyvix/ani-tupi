"""Memoization contracts for pure title-normalization helpers."""

from utils import title_normalization
from utils import title_utils


def test_normalize_title_for_dedup_memoizes_and_preserves_semantics():
    title_normalization.normalize_title_for_dedup.cache_clear()

    first = title_normalization.normalize_title_for_dedup("Hell's Paradise: Jigokuraku")
    second = title_normalization.normalize_title_for_dedup("Hell's Paradise: Jigokuraku")

    assert first == second == "hell's paradise jigokuraku"
    info = title_normalization.normalize_title_for_dedup.cache_info()
    assert (info.hits, info.misses) == (1, 1)
    assert info.maxsize == 4096


def test_normalize_title_for_dedup_caches_edge_cases():
    title_normalization.normalize_title_for_dedup.cache_clear()

    assert title_normalization.normalize_title_for_dedup("") == ""
    assert title_normalization.normalize_title_for_dedup("   ") == ""
    assert title_normalization.normalize_title_for_dedup("!!!***@@@") == ""
    info = title_normalization.normalize_title_for_dedup.cache_info()
    assert info.misses == 3
    assert title_normalization.normalize_title_for_dedup("") == ""
    assert title_normalization.normalize_title_for_dedup("   ") == ""
    assert title_normalization.normalize_title_for_dedup("!!!***@@@") == ""
    assert title_normalization.normalize_title_for_dedup.cache_info().hits == 3


def test_dedup_signature_helpers_memoize_and_return_immutable_results():
    title_normalization.dedup_signature.cache_clear()
    title_normalization.dedup_signature_fuzzy_key.cache_clear()
    title_normalization.signature_prefix_tokens.cache_clear()

    first = title_normalization.dedup_signature("Otome Kaijuu Caramelise 2 Dublado")
    second = title_normalization.dedup_signature("Otome Kaijuu Caramelise 2 Dublado")
    assert first == second
    assert isinstance(first, tuple)
    assert isinstance(first[2], frozenset)
    assert title_normalization.dedup_signature.cache_info().hits == 1

    fuzzy_first = title_normalization.dedup_signature_fuzzy_key(first)
    fuzzy_second = title_normalization.dedup_signature_fuzzy_key(first)
    assert fuzzy_first == fuzzy_second == (2, frozenset({"dub"}), ())
    assert title_normalization.dedup_signature_fuzzy_key.cache_info().hits == 1

    prefix_first = title_normalization.signature_prefix_tokens(first)
    prefix_second = title_normalization.signature_prefix_tokens(first)
    assert prefix_first == prefix_second
    assert isinstance(prefix_first, tuple)
    assert title_normalization.signature_prefix_tokens.cache_info().hits == 1


def test_normalize_anime_title_memoizes_and_returns_fresh_lists():
    title_normalization._normalize_anime_title_variations.cache_clear()

    first = title_normalization.normalize_anime_title("Kimetsu no Yaiba / Demon Slayer")
    first.append("mutated")
    second = title_normalization.normalize_anime_title("Kimetsu no Yaiba / Demon Slayer")

    assert second == ["demon slayer", "demon"]
    assert "mutated" not in second
    info = title_normalization._normalize_anime_title_variations.cache_info()
    assert (info.hits, info.misses) == (1, 1)
    assert info.maxsize == 4096


def test_normalize_anime_title_fallback_and_english_flag_stay_correct():
    title_normalization._normalize_anime_title_variations.cache_clear()

    assert title_normalization.normalize_anime_title("Pokémon") == ["pokemon"]
    assert title_normalization.normalize_anime_title("Hell's Paradise", is_english=True) == [
        "hell's paradise",
        "hell's",
    ]
    assert title_normalization.normalize_anime_title("!!!") == ["!!!"]
    info = title_normalization._normalize_anime_title_variations.cache_info()
    assert info.misses == 3


def test_normalize_search_cache_key_memoizes_across_languages():
    title_normalization.normalize_search_cache_key.cache_clear()

    assert title_normalization.normalize_search_cache_key("Jigokuraku 2nd Season") == (
        "search:jigokuraku-2:pt-br"
    )
    assert title_normalization.normalize_search_cache_key("Jigokuraku 2nd Season") == (
        "search:jigokuraku-2:pt-br"
    )
    assert title_normalization.normalize_search_cache_key("Jigokuraku 2nd Season", "en-us") == (
        "search:jigokuraku-2:en-us"
    )
    info = title_normalization.normalize_search_cache_key.cache_info()
    assert (info.hits, info.misses) == (1, 2)
    assert info.maxsize == 4096


def test_title_utils_normalizers_memoize():
    title_utils.normalize_title_for_filter.cache_clear()
    title_utils.normalize_title_for_search.cache_clear()

    assert title_utils.normalize_title_for_filter("Jujutsu--Kaisen: Season 2!") == (
        "jujutsu kaisen season 2"
    )
    assert title_utils.normalize_title_for_filter("Jujutsu--Kaisen: Season 2!") == (
        "jujutsu kaisen season 2"
    )
    assert title_utils.normalize_title_for_filter.cache_info().hits == 1

    assert title_utils.normalize_title_for_search("Tougen Anki (Dublado)") == "tougen anki"
    assert title_utils.normalize_title_for_search("Tougen Anki (Dublado)") == "tougen anki"
    assert title_utils.normalize_title_for_search.cache_info().hits == 1
