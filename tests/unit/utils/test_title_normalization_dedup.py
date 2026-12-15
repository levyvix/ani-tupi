"""Unit tests for normalize_title_for_dedup() function.

Tests the display normalization algorithm designed to normalize separators
and formatting while PRESERVING all meaningful content (language markers, seasons, etc).

Purpose: Normalize anime display by:
1. Converting to lowercase
2. Normalizing separators (: - | / \\ → space)
3. Removing accents
4. Keeping only letters, numbers, spaces, apostrophes

PRESERVES (does NOT remove):
- Language markers: Dublado, Legendado, Sub, Dub
- Season information: Season 2, 2nd Season, Temporada 2
- All meaningful content words
"""

from utils.title_normalization import (
    are_language_version_markers_compatible,
    are_season_markers_compatible,
    dedup_signature,
    dedup_signature_fuzzy_key,
    get_compact_normalized_title_key,
    normalize_title_for_dedup,
    signature_prefix_tokens,
    signatures_merge,
)


class TestSeparatorNormalization:
    """Test that all separator types are normalized to spaces."""

    def test_preserve_unicode_letters_and_numbers(self):
        """Non-Latin anime titles remain valid normalized values."""
        assert normalize_title_for_dedup("为什么老师会在这里") == "为什么老师会在这里"

    def test_colon_separator(self):
        """Colon is normalized to space."""
        assert normalize_title_for_dedup("Anime A: Title") == "anime a title"

    def test_dash_separator(self):
        """Hyphen dash is normalized to space."""
        assert normalize_title_for_dedup("Anime A - Title") == "anime a title"

    def test_en_dash_separator(self):
        """En-dash is normalized to space."""
        assert normalize_title_for_dedup("Anime A – Title") == "anime a title"

    def test_em_dash_separator(self):
        """Em-dash is normalized to space."""
        assert normalize_title_for_dedup("Anime A — Title") == "anime a title"

    def test_pipe_separator(self):
        """Pipe is normalized to space."""
        assert normalize_title_for_dedup("Anime A | Title") == "anime a title"

    def test_forward_slash_separator(self):
        """Forward slash is normalized to space."""
        assert normalize_title_for_dedup("Anime A / Title") == "anime a title"

    def test_backslash_separator(self):
        """Backslash is normalized to space."""
        assert normalize_title_for_dedup("Anime A \\ Title") == "anime a title"

    def test_multiple_different_separators(self):
        """Multiple different separators all normalize to the same result."""
        result1 = normalize_title_for_dedup("Anime A: Title")
        result2 = normalize_title_for_dedup("Anime A - Title")
        result3 = normalize_title_for_dedup("Anime A | Title")
        result4 = normalize_title_for_dedup("Anime A / Title")

        assert result1 == result2 == result3 == result4
        assert result1 == "anime a title"

    def test_mixed_separators(self):
        """Mixed separators normalize to same result."""
        result1 = normalize_title_for_dedup("Anime A: Title - Dublado")
        result2 = normalize_title_for_dedup("Anime A | Title / Dublado")
        assert result1 == result2 == "anime a title dublado"


class TestLanguageMarkerPreservation:
    """Test that language markers (Dublado, Legendado, etc) are PRESERVED."""

    def test_preserve_dublado(self):
        """Dublado is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Dublado")
        assert "dublado" in result
        assert result == "anime a dublado"

    def test_preserve_legendado(self):
        """Legendado is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Legendado")
        assert "legendado" in result
        assert result == "anime a legendado"

    def test_preserve_legendadas(self):
        """Legendadas is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Legendadas")
        assert "legendadas" in result
        assert result == "anime a legendadas"

    def test_preserve_longas(self):
        """Longas is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Longas")
        assert "longas" in result
        assert result == "anime a longas"

    def test_preserve_sub(self):
        """Sub is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Sub")
        assert "sub" in result
        assert result == "anime a sub"

    def test_preserve_subtitles(self):
        """Subtitles is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Subtitles")
        assert "subtitles" in result
        assert result == "anime a subtitles"

    def test_preserve_dub(self):
        """Dub is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Dub")
        assert "dub" in result
        assert result == "anime a dub"

    def test_preserve_dubbed(self):
        """Dubbed is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime A Dubbed")
        assert "dubbed" in result
        assert result == "anime a dubbed"

    def test_language_marker_case_insensitive(self):
        """Language markers normalized to lowercase."""
        result1 = normalize_title_for_dedup("Anime A DUBLADO")
        result2 = normalize_title_for_dedup("Anime A dublado")
        result3 = normalize_title_for_dedup("Anime A Dublado")
        assert result1 == result2 == result3 == "anime a dublado"

    def test_language_markers_with_separators(self):
        """Language markers preserved even with separators."""
        result1 = normalize_title_for_dedup("Anime A: Dublado")
        result2 = normalize_title_for_dedup("Anime A - Dublado")
        assert result1 == result2 == "anime a dublado"


class TestSeasonPreservation:
    """Test that season information is PRESERVED."""

    def test_season_keyword_with_number(self):
        """Season keyword and number are preserved."""
        result = normalize_title_for_dedup("Anime Season 2")
        assert "season" in result
        assert "2" in result
        assert result == "anime season 2"

    def test_season_ordinal_format(self):
        """Season ordinal format preserved."""
        result = normalize_title_for_dedup("Anime 2nd Season")
        assert "2nd" in result
        assert "season" in result
        assert result == "anime 2nd season"

    def test_season_temporal_format(self):
        """Temporada format preserved."""
        result = normalize_title_for_dedup("Anime Temporada 2")
        assert "temporada" in result
        assert "2" in result
        assert result == "anime temporada 2"

    def test_season_short_format(self):
        """Season short format preserved."""
        result = normalize_title_for_dedup("Anime S2")
        assert result == "anime s2"

    def test_season_variations_all_preserved(self):
        """All season format variations are kept (not normalized to same)."""
        result1 = normalize_title_for_dedup("Anime Season 2")
        result2 = normalize_title_for_dedup("Anime 2nd Season")
        result3 = normalize_title_for_dedup("Anime Temporada 2")
        # They're all different formats, all should be preserved as-is
        assert "season" in result1
        assert "2nd" in result2
        assert "temporada" in result3

    def test_season_with_language_marker(self):
        """Season and language markers both preserved."""
        result = normalize_title_for_dedup("Anime Season 2 Dublado")
        assert "season" in result
        assert "2" in result
        assert "dublado" in result
        assert result == "anime season 2 dublado"

    def test_part_format_preserved(self):
        """Part format is preserved (not removed)."""
        result = normalize_title_for_dedup("Anime Part 2")
        assert "part" in result
        assert result == "anime part 2"

    def test_part_ordinal_preserved(self):
        """Part ordinal format preserved."""
        result = normalize_title_for_dedup("Anime Part 2nd")
        assert "part" in result
        assert result == "anime part 2nd"

    def test_cour_format_preserved(self):
        """Cour format preserved."""
        result = normalize_title_for_dedup("Anime Cour 2")
        assert "cour" in result
        assert result == "anime cour 2"

    def test_arc_format_preserved(self):
        """Arc format preserved."""
        result = normalize_title_for_dedup("Anime Arc Name Here")
        assert "arc" in result
        assert result == "anime arc name here"


class TestUnicodeHandling:
    """Test that unicode characters (accents) are normalized."""

    def test_acute_accent_removed(self):
        """Acute accent normalized."""
        assert normalize_title_for_dedup("Café") == "cafe"

    def test_grave_accent_removed(self):
        """Grave accent normalized."""
        assert normalize_title_for_dedup("Grave") == "grave"

    def test_circumflex_removed(self):
        """Circumflex normalized."""
        assert normalize_title_for_dedup("Têrça") == "terca"

    def test_tilde_removed(self):
        """Tilde normalized."""
        assert normalize_title_for_dedup("Ação") == "acao"

    def test_cedilla_removed(self):
        """Cedilla normalized."""
        assert normalize_title_for_dedup("Açúcar") == "acucar"

    def test_diaeresis_removed(self):
        """Diaeresis normalized."""
        assert normalize_title_for_dedup("Düsseldorf") == "dusseldorf"

    def test_full_title_with_accents(self):
        """Full title with accents normalized."""
        result = normalize_title_for_dedup("Café Terça Temporada 2")
        assert result == "cafe terca temporada 2"


class TestApostropheHandling:
    """Test that apostrophes in English titles are preserved."""

    def test_apostrophe_preserved(self):
        """Apostrophe in title is preserved."""
        result = normalize_title_for_dedup("Hell's Paradise")
        assert "'" in result
        assert result == "hell's paradise"

    def test_apostrophe_in_middle(self):
        """Apostrophe in middle of words preserved."""
        result = normalize_title_for_dedup("Don't Look Up")
        assert "'" in result
        assert result == "don't look up"

    def test_apostrophe_with_separators(self):
        """Apostrophe preserved even with separators."""
        result = normalize_title_for_dedup("Hell's Paradise: Jigokuraku")
        assert "'" in result
        assert result == "hell's paradise jigokuraku"


class TestEdgeCases:
    """Test edge cases and boundary conditions."""

    def test_empty_string(self):
        """Empty string returns empty."""
        assert normalize_title_for_dedup("") == ""

    def test_whitespace_only(self):
        """Whitespace-only string returns empty."""
        assert normalize_title_for_dedup("   ") == ""

    def test_only_symbols(self):
        """Only symbols returns empty string (no alphanumeric content to dedup by)."""
        result = normalize_title_for_dedup("!!!***@@@")
        assert result == ""

    def test_only_language_markers(self):
        """Only language markers preserved."""
        result = normalize_title_for_dedup("Dublado")
        assert result == "dublado"

    def test_single_word(self):
        """Single word normalized."""
        assert normalize_title_for_dedup("Anime") == "anime"

    def test_very_long_title(self):
        """Very long title handled correctly."""
        long_title = "A Very Long Anime Title With Many Words And Season 2 Dublado"
        result = normalize_title_for_dedup(long_title)
        assert "season" in result
        assert "2" in result
        assert "dublado" in result
        assert result == "a very long anime title with many words and season 2 dublado"

    def test_multiple_consecutive_spaces(self):
        """Multiple consecutive spaces collapsed."""
        assert normalize_title_for_dedup("Anime    A") == "anime a"

    def test_leading_trailing_spaces(self):
        """Leading and trailing spaces stripped."""
        assert normalize_title_for_dedup("   Anime A   ") == "anime a"

    def test_numeric_only_part(self):
        """Numbers preserved."""
        assert normalize_title_for_dedup("Anime 123") == "anime 123"

    def test_mixed_case_input(self):
        """Mixed case normalized to lowercase."""
        assert normalize_title_for_dedup("AnImE a TiTlE") == "anime a title"


class TestComplexScenarios:
    """Test real-world complex scenarios."""

    def test_anilist_bilingual_style_first_part(self):
        """AniList bilingual titles handled correctly."""
        result = normalize_title_for_dedup("Kimetsu no Yaiba")
        assert result == "kimetsu no yaiba"

    def test_multiple_season_indicators(self):
        """Multiple season-like indicators all preserved."""
        result = normalize_title_for_dedup("Anime Season 2 Part 3")
        assert "season" in result
        assert "2" in result
        assert "part" in result
        assert "3" in result

    def test_complex_dubbed_subtitle_example(self):
        """Complex title with Dublado preserved."""
        result = normalize_title_for_dedup("Anime A: Revolucao Dublado")
        assert "dublado" in result
        assert result == "anime a revolucao dublado"

    def test_my_hero_academia_example(self):
        """My Hero Academia seasons handled correctly."""
        result1 = normalize_title_for_dedup("My Hero Academia Season 5")
        result2 = normalize_title_for_dedup("My Hero Academia 5th Season")
        # Both preserve season info, but in different formats
        assert "season" in result1
        assert "5" in result1
        assert "5th" in result2
        assert "season" in result2

    def test_re_zero_example(self):
        """Re:Zero with separator and season handled."""
        result = normalize_title_for_dedup("Re:Zero Season 3")
        # Colon becomes space, so "Re:Zero" → "re zero"
        assert result == "re zero season 3"

    def test_hell_paradise_example(self):
        """Hell's Paradise with apostrophe and separator."""
        result = normalize_title_for_dedup("Hell's Paradise: Jigokuraku")
        assert "hell's" in result
        assert "paradise" in result
        assert "jigokuraku" in result
        assert result == "hell's paradise jigokuraku"


class TestDeterminism:
    """Test that normalization is deterministic."""

    def test_same_input_same_output(self):
        """Same input always produces same output."""
        input_title = "Anime: Title Dublado Season 2"
        results = [normalize_title_for_dedup(input_title) for _ in range(5)]
        assert all(r == results[0] for r in results)

    def test_multiple_calls_identical(self):
        """Multiple calls with same title are identical."""
        title = "Complex: Anime Title - With Everything Dublado Temporada 2"
        result1 = normalize_title_for_dedup(title)
        result2 = normalize_title_for_dedup(title)
        assert result1 == result2


class TestDubladoVsLegendado:
    """Test that Dublado and Legendado versions are kept separate."""

    def test_dubbed_and_subtitled_different(self):
        """Dublado and Legendado versions should NOT merge."""
        result_dub = normalize_title_for_dedup("Death Note Dublado")
        result_legend = normalize_title_for_dedup("Death Note Legendado")
        # Both preserve the language marker, so they're different
        assert result_dub != result_legend
        assert result_dub == "death note dublado"
        assert result_legend == "death note legendado"

    def test_multiple_versions_distinct(self):
        """Multiple language versions are all distinct."""
        base = "Anime Title"
        dubbed = normalize_title_for_dedup(f"{base} Dublado")
        subtitled = normalize_title_for_dedup(f"{base} Legendado")
        english_dub = normalize_title_for_dedup(f"{base} English Dub")

        # All three should be different
        assert dubbed != subtitled
        assert subtitled != english_dub
        assert dubbed != english_dub


class TestCompactFallbackHelpers:
    """Test helper functions used by compact fallback dedup logic."""

    def test_compact_key_removes_whitespace_only(self):
        """Compact key removes spaces while preserving remaining characters."""
        normalized = normalize_title_for_dedup("aaa b b cc")
        assert normalized == "aaa b b cc"
        assert get_compact_normalized_title_key(normalized) == "aaabbcc"

    def test_language_compatibility_equal_markers(self):
        """Same language markers are compatible."""
        left = normalize_title_for_dedup("Anime A Dublado")
        right = normalize_title_for_dedup("Anime A - Dublado")
        assert are_language_version_markers_compatible(left, right) is True

    def test_language_compatibility_incompatible_markers(self):
        """Different language markers are incompatible."""
        left = normalize_title_for_dedup("Anime A Dublado")
        right = normalize_title_for_dedup("Anime A Legendado")
        assert are_language_version_markers_compatible(left, right) is False

    def test_season_compatibility_equal_markers(self):
        """Equal season markers are compatible."""
        left = normalize_title_for_dedup("Anime A Season 2")
        right = normalize_title_for_dedup("Anime A - Season 2")
        assert are_season_markers_compatible(left, right) is True

    def test_season_compatibility_different_markers(self):
        """Different season markers are incompatible."""
        left = normalize_title_for_dedup("Anime A Season 2")
        right = normalize_title_for_dedup("Anime A Season 3")
        assert are_season_markers_compatible(left, right) is False


class TestDedupSignature:
    def test_explicit_wordings_share_signature(self):
        a = dedup_signature("Jujutsu Kaisen Temporada 3 Dublado")
        b = dedup_signature("Jujutsu Kaisen Season 3 Dublado")
        c = dedup_signature("Jujutsu Kaisen 3rd Season Dublado")
        assert a == b == c
        assert a == ("jujutsukaisen", 3, frozenset({"dub"}))

    def test_bare_trailing_number_is_season(self):
        assert dedup_signature("Jujutsu Kaisen 3 Dublado") == (
            "jujutsukaisen",
            3,
            frozenset({"dub"}),
        )

    def test_bare_and_explicit_share_signature(self):
        assert dedup_signature("Jujutsu Kaisen 3 Dublado") == dedup_signature(
            "Jujutsu Kaisen Temporada 3 Dublado"
        )

    def test_season_one_normalizes_to_none(self):
        assert dedup_signature("One Piece Season 1")[1] is None
        assert dedup_signature("One Piece Temporada 1")[1] is None
        assert dedup_signature("One Piece")[1] is None

    def test_no_season_matches_season_one(self):
        assert dedup_signature("One Piece") == dedup_signature("One Piece Season 1")

    def test_number_ge_100_is_not_season(self):
        base, season, _ = dedup_signature("Mob Psycho 100")
        assert season is None
        assert base == "mobpsycho100"

    def test_pure_numeric_title_is_not_season(self):
        base, season, _ = dedup_signature("86")
        assert season is None
        assert base == "86"

    def test_different_seasons_differ(self):
        assert dedup_signature("Anime A 3") != dedup_signature("Anime A 4")

    def test_dub_separates_from_default(self):
        dub = dedup_signature("Anime A Temporada 3 Dublado")
        sub = dedup_signature("Anime A Temporada 3 Legendado")
        assert dub != sub
        assert dub[2] == frozenset({"dub"})
        # "Legendado"/sub is the implicit default: it carries no distinguishing marker.
        assert sub[2] == frozenset()

    def test_sub_merges_with_unmarked_default(self):
        # A source that omits the language marker is subtitled by default, so it
        # must share a signature with an explicit "Legendado" entry.
        assert dedup_signature("Jujutsu Kaisen Temporada 2 Legendado") == dedup_signature(
            "Jujutsu Kaisen 2"
        )

    def test_parte_shares_signature_with_season_and_bare_number(self):
        base = dedup_signature("Anime A 3")
        assert dedup_signature("Anime A Parte 3") == base
        assert dedup_signature("Anime A Temporada 3") == base

    def test_roman_numeral_part_normalizes_to_arabic(self):
        assert dedup_signature("Anime A Parte III") == dedup_signature("Anime A 3")
        assert dedup_signature("Anime A Parte II Legendado") == dedup_signature("Anime A 2")

    def test_standalone_roman_numeral_is_season(self):
        assert dedup_signature("Overlord III") == dedup_signature("Overlord 3")

    def test_single_letter_roman_is_not_mangled(self):
        # The lone "x" in "Hunter x Hunter" must not be read as a numeral.
        base, season, _ = dedup_signature("Hunter x Hunter")
        assert base == "hunterxhunter"
        assert season is None

    def test_number_before_season_word_is_recognized(self):
        # "2 Season" (goyabu) must match "2nd Season" and "Season 2".
        base = dedup_signature("Jujutsu Kaisen 2nd Season")
        assert dedup_signature("Jujutsu Kaisen 2 Season") == base
        assert base == ("jujutsukaisen", 2, frozenset())

    def test_all_episodes_boilerplate_is_stripped(self):
        # anitube's "Todos os Episódios" tail must not leak into the base key.
        assert dedup_signature("Jujutsu Kaisen 2 Todos Episodios") == dedup_signature(
            "Jujutsu Kaisen 2"
        )
        assert dedup_signature("Jujutsu Kaisen Todos os Episodios") == dedup_signature(
            "Jujutsu Kaisen"
        )

    def test_online_in_title_is_preserved(self):
        # A bare "online" strip would wrongly gut "Sword Art Online".
        base, _, _ = dedup_signature("Sword Art Online")
        assert base == "swordartonline"

    def test_tv_media_tag_is_stripped(self):
        # animefire's "(TV)" media tag must not isolate the entry.
        assert dedup_signature("Jujutsu Kaisen (TV)") == dedup_signature("Jujutsu Kaisen")
        assert dedup_signature("Jujutsu Kaisen (TV) (Dublado)") == dedup_signature(
            "Jujutsu Kaisen Dublado"
        )

    def test_mid_title_series_numeral_is_season(self):
        # Numeral between the base name and the subtitle ("Mushoku Tensei III: ...")
        # must land in `season`, not inside the base key.
        assert dedup_signature("Mushoku Tensei III: Isekai Ittara Honki Dasu Dublado") == (
            "mushokutenseiisekaiittarahonkidasu",
            3,
            frozenset({"dub"}),
        )
        assert dedup_signature("Mushoku Tensei II: Isekai Ittara Honki Dasu Dublado") == (
            "mushokutenseiisekaiittarahonkidasu",
            2,
            frozenset({"dub"}),
        )
        assert dedup_signature("Mushoku Tensei: Isekai Ittara Honki Dasu Dublado") == (
            "mushokutenseiisekaiittarahonkidasu",
            None,
            frozenset({"dub"}),
        )

    def test_mid_title_arabic_numeral_is_season(self):
        assert dedup_signature("Mushoku Tensei 3: Isekai Ittara Honki Dasu") == dedup_signature(
            "Mushoku Tensei III: Isekai Ittara Honki Dasu"
        )
        # Numeral 1 is the first season, which normalizes to None.
        assert dedup_signature("Mushoku Tensei 1: Isekai Ittara Honki Dasu") == dedup_signature(
            "Mushoku Tensei: Isekai Ittara Honki Dasu"
        )

    def test_numeral_belonging_to_the_name_survives_a_separator(self):
        # A numeral that is the last semantic word is part of the name, even when
        # scraper boilerplate adds a separator right after it.
        assert dedup_signature("Mob Psycho 100 - Todos os Episodios")[0] == "mobpsycho100"
        assert dedup_signature("Steins;Gate 0 - Todos os Episodios")[0] == "steinsgate0"
        assert dedup_signature("86 - Eighty Six")[0] == "86eightysix"
        assert all(
            dedup_signature(title)[1] is None
            for title in (
                "Mob Psycho 100 - Todos os Episodios",
                "Steins;Gate 0 - Todos os Episodios",
                "86 - Eighty Six",
            )
        )

    def test_filme_and_movie_are_synonyms(self):
        # Cross-language movie labels merge; the film is not merged into the series.
        assert dedup_signature("Jujutsu Kaisen 0 Filme") == dedup_signature(
            "Jujutsu Kaisen 0 Movie"
        )
        assert dedup_signature("Jujutsu Kaisen 0 Movie") != dedup_signature("Jujutsu Kaisen 0")


class TestSignaturesMerge:
    """Fuzzy cross-source merge fallback for transliteration variance."""

    def test_exact_signatures_merge(self):
        sig = dedup_signature("Otome Kaijuu Caramelise")
        assert signatures_merge(sig, sig)

    def test_transliteration_variance_merges(self):
        # otakulogia "Caramelise" vs other sources "Carameliser" — the real case.
        otakulogia = dedup_signature("Otome Kaijuu Caramelise Temporada 1 Legendado")
        others = dedup_signature("Otome Kaijuu Carameliser")
        assert otakulogia != others  # exact match fails
        assert signatures_merge(otakulogia, others)  # fuzzy fallback bridges it

    def test_transliteration_variance_merges_with_matching_dub(self):
        otakulogia = dedup_signature("Otome Kaijuu Caramelise Temporada 1 Dublado")
        others = dedup_signature("Otome Kaijuu Carameliser Dublado")
        assert signatures_merge(otakulogia, others)

    def test_different_language_markers_never_merge(self):
        # A dub and a sub release must stay separate even with identical base keys.
        dub = dedup_signature("Otome Kaijuu Caramelise Dublado")
        sub = dedup_signature("Otome Kaijuu Carameliser Legendado")
        assert not signatures_merge(dub, sub)

    def test_different_seasons_never_merge(self):
        s1 = dedup_signature("Otome Kaijuu Caramelise")
        s2 = dedup_signature("Otome Kaijuu Carameliser 2")
        assert not signatures_merge(s1, s2)

    def test_distinct_titles_do_not_merge(self):
        # Different animes sharing season/language must not be fused.
        assert not signatures_merge(dedup_signature("Death Note"), dedup_signature("Death March"))
        assert not signatures_merge(dedup_signature("One Piece"), dedup_signature("One Punch Man"))

    def test_mushoku_tensei_seasons_never_merge(self):
        # The reported defect: base keys differing by a single digit inside a long
        # title scored ~97 on fuzz.ratio and fused S1/S2/S3 into one entry.
        s3 = dedup_signature("Mushoku Tensei III: Isekai Ittara Honki Dasu Dublado")
        s2 = dedup_signature("Mushoku Tensei II: Isekai Ittara Honki Dasu Dublado")
        s1 = dedup_signature("Mushoku Tensei: Isekai Ittara Honki Dasu Dublado")
        assert not signatures_merge(s3, s2)
        assert not signatures_merge(s3, s1)
        assert not signatures_merge(s2, s1)
        # Order of insertion must not change the verdict.
        assert not signatures_merge(s1, s3)

    def test_differing_numeric_tokens_block_fuzzy_merge(self):
        # Same season and language markers, but the numerals live in the base key.
        left = dedup_signature("Yu Gi Oh 5Ds")
        right = dedup_signature("Yu Gi Oh 6Ds")
        assert left[1] == right[1] and left[2] == right[2]
        assert not signatures_merge(left, right)

    def test_matching_numeric_tokens_still_allow_fuzzy_merge(self):
        left = dedup_signature("Otome Kaijuu Caramelise 100")
        right = dedup_signature("Otome Kaijuu Carameliser 100")
        assert signatures_merge(left, right)

    def test_dub_and_default_never_merge(self):
        # "Legendado" (and the unmarked default) must stay apart from a dub.
        for sub_title in (
            "Mushoku Tensei III: Isekai Ittara Honki Dasu",
            "Mushoku Tensei III: Isekai Ittara Honki Dasu Legendado",
        ):
            assert not signatures_merge(
                dedup_signature("Mushoku Tensei III: Isekai Ittara Honki Dasu Dublado"),
                dedup_signature(sub_title),
            )
        assert not signatures_merge(
            dedup_signature("Otome Kaijuu Caramelise (Dub)"),
            dedup_signature("Otome Kaijuu Carameliser"),
        )

    def test_short_base_keys_stay_on_exact_match(self):
        # Below the length floor a single edit is proportionally huge — no fuzzy merge.
        assert not signatures_merge(dedup_signature("Naruto"), dedup_signature("Boruto"))

    def test_fuzzy_key_requires_matching_prerequisites(self):
        base_sig = dedup_signature("Otome Kaijuu Caramelise 100 Dublado")
        variant_sig = dedup_signature("Otome Kaijuu Carameliser 100 Dublado")
        assert dedup_signature_fuzzy_key(base_sig) == dedup_signature_fuzzy_key(variant_sig)
        assert dedup_signature_fuzzy_key(base_sig) == (None, frozenset({"dub"}), ("100",))
        assert dedup_signature_fuzzy_key(base_sig) != dedup_signature_fuzzy_key(
            dedup_signature("Otome Kaijuu Caramelise 200 Dublado")
        )
        assert dedup_signature_fuzzy_key(base_sig) != dedup_signature_fuzzy_key(
            dedup_signature("Otome Kaijuu Caramelise 100 Legendado")
        )
        assert dedup_signature_fuzzy_key(base_sig) != dedup_signature_fuzzy_key(
            dedup_signature("Otome Kaijuu Caramelise 100 Dublado 2")
        )

    def test_prefix_tokens_intersect_for_fuzzy_merge_candidates(self):
        left = dedup_signature("Otome Kaijuu Caramelise")
        right = dedup_signature("Otome Kaijuu Carameliser")
        assert set(signature_prefix_tokens(left)) & set(signature_prefix_tokens(right))
        # Every fuzzy merge pair, including an insertion-shifted edge case at
        # the threshold, must share at least one indexed token.
        short = ("abcdefghi", None, frozenset())
        shifted = ("abcxdefyghi", None, frozenset())
        assert signatures_merge(short, shifted)
        assert set(signature_prefix_tokens(short)) & set(signature_prefix_tokens(shifted))
