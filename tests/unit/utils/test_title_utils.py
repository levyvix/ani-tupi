"""Regression tests for the pure display-title helper.

``clean_title_for_display`` strips Portuguese availability suffixes and
collapses whitespace while preserving the original case, accents and
punctuation so the title stays presentable in the UI.
"""

import pytest

from utils.title_utils import clean_title_for_display

SUFFIXES = ["Dublado", "Legendado", "Completo", "Dual Audio", "PT-BR"]


class TestCleanTitleForDisplay:
    """Suffix removal and whitespace normalization for display titles."""

    def test_removes_suffix_in_parentheses(self):
        """A parenthesized language marker is dropped."""
        assert clean_title_for_display("Tougen Anki (Dublado)") == "Tougen Anki"

    def test_removes_trailing_suffix(self):
        """A standalone language marker at the end is dropped."""
        assert clean_title_for_display("Dandadan Legendado") == "Dandadan"

    def test_collapses_whitespace(self):
        """Repeated and surrounding whitespace collapses to single spaces."""
        assert clean_title_for_display("  Hunter   x  Hunter  ") == "Hunter x Hunter"

    def test_preserves_case_and_accents(self):
        """Case and accented characters survive suffix removal untouched."""
        assert clean_title_for_display("  Ação   Dublado ") == "Ação"

    def test_keeps_title_without_suffix(self):
        """A title without an availability marker is returned unchanged."""
        assert clean_title_for_display("Fate/Zero") == "Fate/Zero"

    def test_preserves_punctuation_before_removed_suffix(self):
        """Punctuation inside the title survives the parenthesized suffix removal."""
        assert clean_title_for_display("Re:Zero (Dublado)") == "Re:Zero"

    @pytest.mark.parametrize("suffix", SUFFIXES)
    def test_removes_every_supported_parenthesized_suffix(self, suffix):
        """Each marker accepted by the regex is dropped from parentheses."""
        assert clean_title_for_display(f"Tougen Anki ({suffix})") == "Tougen Anki"

    @pytest.mark.parametrize("suffix", SUFFIXES)
    def test_removes_every_supported_trailing_suffix(self, suffix):
        """Each marker accepted by the regex is dropped from the end."""
        assert clean_title_for_display(f"Dandadan {suffix}") == "Dandadan"
