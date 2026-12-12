"""Regression tests for the pure display-title helper.

``clean_title_for_display`` strips Portuguese availability suffixes and
collapses whitespace while preserving the original case, accents and
punctuation so the title stays presentable in the UI.
"""

from utils.title_utils import clean_title_for_display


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
