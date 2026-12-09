"""Title filtering treats multiplication signs as the ASCII letter ``x``.

Some catalogs spell "HUNTER × HUNTER" with U+00D7 while users search for
"hunter x hunter". Both spellings must normalize to the same string.
"""

from services.anime.search_ranking import filter_anime_results
from utils.title_normalization import get_compact_normalized_title_key
from utils.title_utils import normalize_title_for_filter


class TestMultiplicationSignFiltering:
    """Filtering keeps results regardless of how the multiplication sign is typed."""

    def test_unicode_title_matches_ascii_query(self):
        titles = ["HUNTER × HUNTER (2011) [otakulogia]"]
        assert filter_anime_results(titles, "hunter x hunter") == titles

    def test_ascii_title_matches_unicode_query(self):
        titles = ["Hunter x Hunter [animefire]"]
        assert filter_anime_results(titles, "hunter × hunter") == titles

    def test_unicode_title_matches_its_own_query(self):
        titles = ["HUNTER × HUNTER [otakulogia]"]
        assert filter_anime_results(titles, "hunter × hunter") == titles

    def test_dimension_like_titles_are_equivalent(self):
        assert filter_anime_results(["5×5 [src]"], "5x5") == ["5×5 [src]"]
        assert filter_anime_results(["5x5 [src]"], "5×5") == ["5x5 [src]"]

    def test_title_without_multiplication_sign_is_unaffected(self):
        titles = ["Hunter x Hunter [src]"]
        assert filter_anime_results(titles, "hunter x hunter") == titles

    def test_normalized_string_uses_ascii_x(self):
        assert normalize_title_for_filter("HUNTER × HUNTER") == "hunter x hunter"

    def test_compact_key_does_not_duplicate_the_x(self):
        normalized = normalize_title_for_filter("HUNTER × HUNTER")
        assert get_compact_normalized_title_key(normalized) == "hunterxhunter"
