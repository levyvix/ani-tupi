"""Characterization contract for the title normalizers.

The literals below were captured from the implementation BEFORE the shared
``normalize_title_text`` extraction (branch ``fix/filter-title-x``). They are a
contract: the three semantic normalizers keep their behavior apart from the
intentional diffs listed below, and ``normalize_title_for_filter`` keeps the
output it had after the multiplication-sign fix.

Do not regenerate this table blindly. When a normalization change is
intentional, update the affected literals and explain the diff in the PR.

Intentional diffs after consolidating on ``normalize_title_text``:

- Multiplication signs (``×``, ``✕``, ``✖``, ``╳``) become ``x`` in every
  layer, not only in the filter. Dedup, anime and search literals for those
  rows change; the filter literals already reflected the fix.
- Anime-title normalization folds accents instead of splitting words, so
  ``Pokémon`` becomes ``pokemon`` (was ``pok mon``) and ``Café`` becomes
  ``cafe`` (was ``caf``).
- Anime-title normalization drops apostrophes without leaving a gap, so
  ``Hell's Paradise`` becomes ``hells paradise`` (was ``hell s paradise``).
- Greek final sigma: the base lowercases before folding separators, matching
  the filter's fix. Dedup used to lowercase last, so ``SAO:Σ`` was ``sao σ``
  and is now ``sao ς``; ``A.Σ,Σ`` was ``aσς`` and is now ``aςσ``. Search and
  anime outputs did not change.
"""

from utils.title_normalization import (
    dedup_signature,
    normalize_anime_title,
    normalize_title_for_dedup,
    normalize_title_text,
)
from utils.title_utils import normalize_title_for_filter, normalize_title_for_search

# (raw title, anime variations, dedup form, search form, filter form)
TITLE_CASES = [
    # Intentional accent-folding diff: anime titles no longer split the word.
    ("Pokémon", ["pokemon"], "pokemon", "pokémon", "pokémon"),
    # Intentional accent-folding diff: anime titles no longer split the word.
    ("Café", ["cafe"], "cafe", "café", "café"),
    (
        "Jujutsu--Kaisen: Season 2!",
        ["jujutsu kaisen 2", "jujutsu kaisen", "jujutsu"],
        "jujutsu kaisen season 2",
        "jujutsu--kaisen: season 2!",
        "jujutsu kaisen season 2",
    ),
    (
        "Kimetsu no Yaiba / Demon Slayer",
        ["demon slayer", "demon"],
        "kimetsu no yaiba demon slayer",
        "kimetsu no yaiba / demon slayer",
        "kimetsu no yaiba / demon slayer",
    ),
    (
        "Dandadan 2ª Temporada Legendado",
        ["dandadan 2 temporada legendado"],
        "dandadan 2a temporada legendado",
        "dandadan 2ª temporada",
        "dandadan 2ª temporada legendado",
    ),
    (
        "My Hero Academia 2nd Season Dublado",
        ["my hero academia 2"],
        "my hero academia 2nd season dublado",
        "my hero academia 2nd season",
        "my hero academia 2nd season dublado",
    ),
    # Intentional apostrophe diff: anime titles no longer leave a gap.
    (
        "Hell's Paradise: Jigokuraku",
        ["hells paradise jigokuraku", "hells paradise", "hells"],
        "hell's paradise jigokuraku",
        "hell's paradise: jigokuraku",
        "hell's paradise jigokuraku",
    ),
    # Intentional apostrophe diff: anime titles no longer leave a gap.
    (
        "Hell’s Paradise: Jigokuraku",
        ["hells paradise jigokuraku", "hells paradise", "hells"],
        "hell's paradise jigokuraku",
        "hell’s paradise: jigokuraku",
        "hell’s paradise jigokuraku",
    ),
    (
        "Re:Zero kara Hajimeru Isekai Seikatsu",
        ["re zero kara hajimeru isekai seikatsu"],
        "re zero kara hajimeru isekai seikatsu",
        "re:zero kara hajimeru isekai seikatsu",
        "re zero kara hajimeru isekai seikatsu",
    ),
    ("Dr. Stone", ["dr stone", "dr"], "dr stone", "dr. stone", "dr stone"),
    ("Steins;Gate", ["steins gate", "steins"], "steinsgate", "steins;gate", "steins;gate"),
    # Intentional × diff: dedup, anime and search fold the sign to ASCII ``x``.
    (
        "HUNTER × HUNTER",
        ["hunter x hunter", "hunter x", "hunter"],
        "hunter x hunter",
        "hunter x hunter",
        "hunter x hunter",
    ),
    # Intentional × diff: dedup, anime and search fold the sign to ASCII ``x``.
    (
        "HUNTER×HUNTER",
        ["hunter x hunter", "hunter x", "hunter"],
        "hunter x hunter",
        "hunter x hunter",
        "hunter x hunter",
    ),
    # Intentional × diff: dedup, anime and search fold the sign to ASCII ``x``.
    ("5×5", ["5 x 5", "5 x", "5"], "5 x 5", "5 x 5", "5 x 5"),
    # Intentional × diff: dedup, anime and search fold the sign to ASCII ``x``.
    ("A ✕ B", ["a x b", "a x", "a"], "a x b", "a x b", "a x b"),
    # Intentional × diff: dedup, anime and search fold the sign to ASCII ``x``.
    ("A ✖ B", ["a x b", "a x", "a"], "a x b", "a x b", "a x b"),
    # Intentional × diff: dedup, anime and search fold the sign to ASCII ``x``.
    ("A ╳ B", ["a x b", "a x", "a"], "a x b", "a x b", "a x b"),
    # Greek final sigma: the base lowercases before folding separators, so the
    # migrated layers agree with the filter. Dedup used to lowercase last and
    # produce medial sigma (σ) here; it now produces final sigma (ς).
    ("SAO:Σ", ["sao"], "sao ς", "sao:ς", "sao ς"),
    ("Vol.Σ", ["vol"], "volς", "vol.ς", "vol ς"),
    ("A:Σ", ["a"], "a ς", "a:ς", "a ς"),
    ("A.Σ", ["a"], "aς", "a.ς", "a ς"),
    ("A::Σ", ["a"], "a ς", "a::ς", "a ς"),
    ("A.:Σ", ["a"], "a ς", "a.:ς", "a ς"),
    ("A.Σ,Σ", ["a"], "aςσ", "a.ς,σ", "a ς σ"),
    ("Fate/Zero", ["fate zero", "fate"], "fate zero", "fate/zero", "fate/zero"),
    (
        "Sword Art Online | Alicization",
        ["sword art online alicization"],
        "sword art online alicization",
        "sword art online | alicization",
        "sword art online | alicization",
    ),
    (
        "Kaguya-sama: Love is War",
        ["kaguya sama love is war"],
        "kaguya sama love is war",
        "kaguya-sama: love is war",
        "kaguya sama love is war",
    ),
    (
        "Boku no Hero Academia (TV)",
        ["boku no hero academia tv"],
        "boku no hero academia tv",
        "boku no hero academia (tv)",
        "boku no hero academia tv",
    ),
    (
        "Mob Psycho 100 II",
        ["mob psycho 100 ii"],
        "mob psycho 100 ii",
        "mob psycho 100 ii",
        "mob psycho 100 ii",
    ),
    (
        "86 - Eighty Six",
        ["86 eighty six", "86 eighty", "86"],
        "86 eighty six",
        "86 - eighty six",
        "86 eighty six",
    ),
    (
        "Shingeki no Kyojin: The Final Season",
        ["shingeki no kyojin the"],
        "shingeki no kyojin the final season",
        "shingeki no kyojin: the final season",
        "shingeki no kyojin the final season",
    ),
    (
        "Tenkousaki no Seiso ga, Mukashi Danshi",
        ["tenkousaki no seiso ga mukashi danshi"],
        "tenkousaki no seiso ga mukashi danshi",
        "tenkousaki no seiso ga, mukashi danshi",
        "tenkousaki no seiso ga mukashi danshi",
    ),
    (
        "  Multiple    Spaces  ",
        ["multiple spaces", "multiple"],
        "multiple spaces",
        "multiple spaces",
        "multiple spaces",
    ),
    (
        "为什么老师会在这里",
        ["为什么老师会在这里"],
        "为什么老师会在这里",
        "为什么老师会在这里",
        "为什么老师会在这里",
    ),
    ("Anime 😀 Emoji", ["anime emoji", "anime"], "anime emoji", "anime 😀 emoji", "anime 😀 emoji"),
    (
        "Tougen Anki (Dublado)",
        ["tougen anki dublado", "tougen anki", "tougen"],
        "tougen anki dublado",
        "tougen anki",
        "tougen anki dublado",
    ),
    ("", [""], "", "", ""),
    ("   ", [""], "", "", ""),
]


def test_normalize_anime_title_contract():
    for title, anime, _dedup, _search, _filtered in TITLE_CASES:
        assert normalize_anime_title(title) == anime, title


def test_anime_title_folds_accents_without_splitting_words():
    assert normalize_anime_title("Pokémon")[0] == "pokemon"
    assert normalize_anime_title("Café")[0] == "cafe"


def test_anime_title_drops_romaji_apostrophe_without_a_gap():
    assert normalize_anime_title("Hell's Paradise")[0] == "hells paradise"


def test_normalize_title_for_dedup_contract():
    for title, _anime, dedup, _search, _filtered in TITLE_CASES:
        assert normalize_title_for_dedup(title) == dedup, title


def test_dedup_signature_folds_multiplication_sign():
    """Both spellings must reduce to the same merge signature."""
    assert dedup_signature("HUNTER×HUNTER") == dedup_signature("Hunter x Hunter")


def test_normalize_title_for_search_contract():
    for title, _anime, _dedup, search, _filtered in TITLE_CASES:
        assert normalize_title_for_search(title) == search, title


def test_normalize_title_for_filter_contract():
    for title, _anime, _dedup, _search, filtered in TITLE_CASES:
        assert normalize_title_for_filter(title) == filtered, title


def test_filter_keeps_masters_final_sigma():
    # Master lowercased before separator folding; ":" and "." are case-ignorable,
    # so Σ must stay final-sigma ("ς"), not become medial sigma ("σ").
    assert normalize_title_for_filter("SAO:Σ") == "sao ς"
    assert normalize_title_for_filter("A.Σ,Σ") == "a ς σ"


class TestNormalizeTitleTextContract:
    """The shared character base owns the canonical rules."""

    def test_defaults(self):
        assert normalize_title_text("Pokémon") == "pokemon"
        assert normalize_title_text("Hell's Paradise") == "hells paradise"
        assert normalize_title_text("HUNTER×HUNTER") == "hunter x hunter"
        assert normalize_title_text("5×5") == "5 x 5"
        assert normalize_title_text("Fate/Zero") == "fate zero"
        assert normalize_title_text("Jujutsu--Kaisen: Season 2!") == "jujutsu kaisen season 2"

    def test_keep_apostrophes(self):
        assert normalize_title_text("Hell's Paradise", keep_apostrophes=True) == "hell's paradise"
        assert normalize_title_text("Hell’s Paradise", keep_apostrophes=True) == "hell's paradise"


_MULTIPLICATION_SIGNS = ("×", "✕", "✖", "╳")


class TestNormalizationInvariants:
    """Properties every layer must hold after consolidation on the base."""

    def test_no_layer_emits_a_multiplication_sign(self):
        for title, *_ in TITLE_CASES:
            outputs = [
                normalize_title_for_dedup(title),
                normalize_title_for_search(title),
                normalize_title_for_filter(title),
                *normalize_anime_title(title),
            ]
            for output in outputs:
                assert not any(sign in output for sign in _MULTIPLICATION_SIGNS), (title, output)

    def test_normalize_title_text_is_idempotent(self):
        for title, *_ in TITLE_CASES:
            once = normalize_title_text(title)
            assert normalize_title_text(once) == once, title

    def test_dimension_style_title_gets_a_spaced_ascii_x(self):
        assert normalize_title_text("5×5") == "5 x 5"
