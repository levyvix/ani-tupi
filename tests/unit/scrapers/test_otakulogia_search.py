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
    ],
)
def test_sanitize_search_text(raw, expected):
    assert _sanitize_search_text(raw) == expected


def test_sanitize_search_text_normalizes_to_nfc():
    assert _sanitize_search_text("Cafe\u0301") == "Café"


def test_search_anime_sends_sanitized_search_text(monkeypatch):
    calls = []

    def fake_gql(query, variables):
        calls.append((query, variables))
        # Empty data for both SearchVideo and the slug fallback: no follow-up
        # catalog requests (threads) are triggered.
        return {}

    monkeypatch.setattr(otakulogia, "_gql", fake_gql)

    assert Otakulogia().search_anime("Fate/stay night") == []

    search_query, search_variables = calls[0]
    assert search_query == otakulogia.SEARCH_QUERY
    assert search_variables == {"input": {"searchText": "Fate stay night"}}


def test_search_anime_skips_the_api_when_sanitized_text_is_empty(monkeypatch):
    def fail_gql(query, variables):
        raise AssertionError("_gql must not be called for an empty search text")

    monkeypatch.setattr(otakulogia, "_gql", fail_gql)

    assert Otakulogia().search_anime("!!!") == []
