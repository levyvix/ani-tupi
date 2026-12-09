"""Characterization contract for the title normalizers.

The literals below were captured from the implementation BEFORE the shared
``normalize_title_text`` extraction (branch ``fix/filter-title-x``). They are a
contract: the three semantic normalizers must not change, and
``normalize_title_for_filter`` must keep the same output it had after the
multiplication-sign fix.

Do not regenerate this table blindly. When a normalization change is
intentional, update the affected literals and explain the diff in the PR.
"""

from utils.title_normalization import (
    normalize_anime_title,
    normalize_title_for_dedup,
    normalize_title_text,
)
from utils.title_utils import normalize_title_for_filter, normalize_title_for_search

# (raw title, anime variations, dedup form, search form, filter form)
TITLE_CASES = [
    ("Pokémon", ["pok mon", "pok"], "pokemon", "pokémon", "pokémon"),
    ("Café", ["caf"], "cafe", "café", "café"),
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
    (
        "Hell's Paradise: Jigokuraku",
        ["hell s paradise jigokuraku"],
        "hell's paradise jigokuraku",
        "hell's paradise: jigokuraku",
        "hell's paradise jigokuraku",
    ),
    (
        "Hell’s Paradise: Jigokuraku",
        ["hell s paradise jigokuraku"],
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
    (
        "HUNTER × HUNTER",
        ["hunter hunter", "hunter"],
        "hunter hunter",
        "hunter × hunter",
        "hunter x hunter",
    ),
    (
        "HUNTER×HUNTER",
        ["hunter hunter", "hunter"],
        "hunterhunter",
        "hunter×hunter",
        "hunter x hunter",
    ),
    ("5×5", ["5 5", "5"], "55", "5×5", "5 x 5"),
    ("A ✕ B", ["a b", "a"], "a b", "a ✕ b", "a x b"),
    ("A ✖ B", ["a b", "a"], "a b", "a ✖ b", "a x b"),
    ("A ╳ B", ["a b", "a"], "a b", "a ╳ b", "a x b"),
    ("SAO:Σ", ["sao"], "sao σ", "sao:ς", "sao ς"),
    ("Vol.Σ", ["vol"], "volς", "vol.ς", "vol ς"),
    ("A:Σ", ["a"], "a σ", "a:ς", "a ς"),
    ("A.Σ", ["a"], "aς", "a.ς", "a ς"),
    ("A::Σ", ["a"], "a σ", "a::ς", "a ς"),
    ("A.:Σ", ["a"], "a σ", "a.:ς", "a ς"),
    ("A.Σ,Σ", ["a"], "aσς", "a.ς,σ", "a ς σ"),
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


def test_normalize_title_for_dedup_contract():
    for title, _anime, dedup, _search, _filtered in TITLE_CASES:
        assert normalize_title_for_dedup(title) == dedup, title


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
