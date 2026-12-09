"""Offline tests for the Otakulogia search text sanitizer.

``SearchVideo`` rejects any ``searchText`` outside
``^[\\p{L}\\p{N}\\s'.:,-]+$`` with ``data.SearchVideo = null``, which used to
look like "no results". These tests cover the sanitizer and the wiring inside
``search_anime`` without any network access.
"""

import pytest

from scrapers.plugins import otakulogia
from scrapers.plugins.otakulogia import Otakulogia, _sanitize_search_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Real production failures: parentheses, slashes, exclamation and ampersand.
        ("tempal: item no chikara (overgeared)", "tempal: item no chikara overgeared"),
        ("Fate/stay night", "Fate stay night"),
        ("Kaguya-sama wa Kokurasetai!", "Kaguya-sama wa Kokurasetai"),
        ("Dr. Stone & Friends", "Dr. Stone Friends"),
        # Allowed punctuation and accents must survive.
        ("Pokémon: Ação, Drama", "Pokémon: Ação, Drama"),
        # Underscores are rejected by the API and become word breaks.
        ("Dr_Stone", "Dr Stone"),
        # Whitespace runs collapse and the result is stripped.
        ("  Fate---stay   night  ", "Fate---stay night"),
        # Only disallowed characters leaves nothing to search for.
        ("( ) / ! & ?", ""),
        # Unicode whitespace, scripts and digits accepted by the API.
        ("Fate\u00a0stay", "Fate stay"),
        ("進撃の巨人", "進撃の巨人"),
        ("١٢٣", "١٢٣"),
        ("Naruto 😀 Shippuden", "Naruto Shippuden"),
        # Combining marks are category M, which the API regex does not accept:
        # the base survives with no separating space, so words stay assembled.
        ("Z\u0308", "Z"),
        ("हिन्दी", "हनद"),
    ],
)
def test_sanitize_search_text(raw, expected):
    assert _sanitize_search_text(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "Fate/stay night",
        "Fate\u200bstay night",
        "Z\u0308",
        "हिन्दी",
        "Naruto 😀 Shippuden",
        "Pokémon: Ação, Drama",
        "Dr_Stone",
        "١٢٣",
    ],
)
def test_sanitize_search_text_is_idempotent(raw):
    once = _sanitize_search_text(raw)
    assert _sanitize_search_text(once) == once


def test_sanitize_search_text_normalizes_to_nfc():
    assert _sanitize_search_text("Cafe\u0301") == "Café"


@pytest.mark.parametrize("query", ["Fate/stay night", "Fate\u200bstay night"])
def test_search_anime_sends_sanitized_search_text(query, monkeypatch):
    calls = []

    def fake_gql(query, variables):
        calls.append((query, variables))
        # Empty data for both SearchVideo and the slug fallback: no follow-up
        # catalog requests (threads) are triggered.
        return {}

    monkeypatch.setattr(otakulogia, "_gql", fake_gql)

    assert Otakulogia().search_anime(query) == []

    search_query, search_variables = calls[0]
    assert search_query == otakulogia.SEARCH_QUERY
    assert search_variables == {"input": {"searchText": "Fate stay night"}}


@pytest.mark.parametrize(
    ("query", "expected_query"),
    [
        # Raw 101+ characters stay on the exact slug search even though
        # sanitizing would make them shorter than the legacy limit.
        ("A" * 104, otakulogia.ANIME_BY_SLUG_QUERY),
        ("A" * 100 + "(", otakulogia.ANIME_BY_SLUG_QUERY),
        ("A" * 100, otakulogia.SEARCH_QUERY),
    ],
)
def test_search_anime_length_gate_uses_the_raw_query(query, expected_query, monkeypatch):
    calls = []

    def fake_gql(query, variables):
        calls.append((query, variables))
        return {}

    monkeypatch.setattr(otakulogia, "_gql", fake_gql)

    assert Otakulogia().search_anime(query) == []
    assert calls[0][0] == expected_query


def test_search_anime_skips_the_api_when_sanitized_text_is_empty(monkeypatch):
    def fail_gql(query, variables):
        raise AssertionError("_gql must not be called for an empty search text")

    monkeypatch.setattr(otakulogia, "_gql", fail_gql)

    assert Otakulogia().search_anime("!!!") == []
