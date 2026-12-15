"""Anime title normalization and utility functions.

Consolidates all title normalization logic in a single module for consistency.
Used for improving search accuracy and handling title variations.
"""

import re
from functools import lru_cache

from utils.title_normalization import normalize_title_text


@lru_cache(maxsize=4096)
def normalize_title_for_search(title: str) -> str:
    """Normalize anime title for search operations.

    Removes common Portuguese suffixes and normalizes spacing. Character rules
    (case, whitespace, multiplication signs) come from
    :func:`utils.title_normalization.normalize_title_text`; punctuation and
    accents are intentionally preserved so the query stays close to what the
    user typed.

    Args:
        title: Original anime title (may contain suffixes like Dublado, Legendado)

    Returns:
        Normalized title for search

    Examples:
        "Tougen Anki (Dublado)" -> "tougen anki"
        "Dandadan 2ª Temporada Legendado" -> "dandadan 2ª temporada"
        "HUNTER×HUNTER" -> "hunter x hunter"
    """
    # Remove common Portuguese suffixes in parentheses
    title = re.sub(
        r"\s*\((Dublado|Legendado|Completo|Dual Audio|PT-BR)\)\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Remove standalone suffixes at the end
    title = re.sub(
        r"\s+(Dublado|Legendado|Completo|Dual Audio|PT-BR)\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Delegate case, whitespace and multiplication-sign folding to the shared
    # base. Search keeps punctuation and accents, so separator replacement is
    # disabled; the Portuguese suffixes above are the only text removed here.
    return normalize_title_text(
        title,
        keep_apostrophes=True,
        strip_accents=False,
        normalize_apostrophes=False,
        replace_separators=False,
    )


@lru_cache(maxsize=4096)
def normalize_title_for_filter(text: str) -> str:
    """Normalize a title for filtering/similarity comparisons.

    Delegates the character-level rules to
    :func:`utils.title_normalization.normalize_title_text`: lowercasing,
    multiplication-sign folding, separator replacement, and whitespace
    collapsing. The compatibility switches keep the legacy output identical
    apart from multiplication signs; the follow-up migration will align this
    layer with the canonical defaults.

    Args:
        text: Raw title or query string

    Returns:
        Lowercased, separator-normalized, whitespace-collapsed string

    Examples:
        "Jujutsu--Kaisen: Season 2!" -> "jujutsu kaisen season 2"
        "HUNTER × HUNTER" -> "hunter x hunter"
    """
    return normalize_title_text(
        text,
        keep_apostrophes=True,
        strip_accents=False,
        normalize_apostrophes=False,
        symbol_separators=False,
    )


def clean_title_for_display(title: str) -> str:
    """Clean title for display purposes (preserves case, removes only extra whitespace).

    Args:
        title: Original anime title

    Returns:
        Cleaned title with normalized whitespace
    """
    # Remove common Portuguese suffixes in parentheses
    title = re.sub(
        r"\s*\((Dublado|Legendado|Completo|Dual Audio|PT-BR)\)\s*",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Remove standalone suffixes at the end
    title = re.sub(
        r"\s+(Dublado|Legendado|Completo|Dual Audio|PT-BR)\s*$",
        "",
        title,
        flags=re.IGNORECASE,
    )
    # Normalize whitespace (keep case)
    title = re.sub(r"\s+", " ", title.strip())
    return title
