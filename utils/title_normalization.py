"""Title normalization utilities for anime search.

Handles title cleaning, variation generation, and bilingual title processing
for improved search results across different anime sources.
"""

import re
import unicodedata
from functools import lru_cache
from typing import Literal

from thefuzz import fuzz


# Normalize typographic apostrophe variants to straight apostrophe before any processing
__all__ = [
    "are_language_version_markers_compatible",
    "are_season_markers_compatible",
    "canonical_title_for_ranking",
    "dedup_signature",
    "dedup_signature_fuzzy_key",
    "get_compact_normalized_title_key",
    "get_language_version_markers",
    "get_season_markers",
    "normalize_anime_title",
    "normalize_search_cache_key",
    "normalize_title_for_dedup",
    "normalize_title_text",
    "roman_to_int",
    "signature_prefix_tokens",
    "signatures_merge",
]


def _normalize_apostrophes(text: str) -> str:
    return text.replace("’", "'").replace("‘", "'").replace("ʼ", "'")


# Character-level rules shared by every semantic title normalizer. The switches
# only select which rules a layer wants; the rule sets themselves live here.
_APOSTROPHES = ("’", "‘", "ʼ")
_MULTIPLICATION_SIGNS = ("×", "✕", "✖", "╳")
# Separators already normalized by the filter today. A plain asterisk is
# deliberately absent: it is meaningful in some titles and not a safe separator.
_FILTER_SEPARATORS = ("-", ":", ",", "(", ")", "!", "?", ".", "–", "—")
# Extra symbol separators applied by the canonical rule set.
_SYMBOL_SEPARATORS = ("|", "/", "\\")
# Clause punctuation that hugs the surrounding words. The filter turns it into
# spaces; the dedup layer drops it outright so "A.B" stays one token.
_CLAUSE_PUNCTUATION = (",", "(", ")", "!", "?", ".")


def normalize_title_text(
    text: str,
    *,
    keep_apostrophes: bool = False,
    strip_accents: bool = True,
    normalize_apostrophes: bool = True,
    symbol_separators: bool = True,
    replace_separators: bool = True,
    drop_non_word_symbols: bool = False,
    ascii_only: bool = False,
    accent_decomposition: Literal["NFKD", "NFD"] = "NFKD",
) -> str:
    """Apply the shared character-level title normalization.

    This is the single owner of character-level rules: apostrophes, accents,
    multiplication signs, separator punctuation, case, and whitespace. Semantic
    layers decide *which* rules they want through the keyword switches; they
    must not reimplement the rules themselves.

    Contract (canonical defaults):

    - Lowercasing runs first, before separator folding, matching the legacy
      filter and preserving Greek final sigma (``"Σ:"`` → ``"ς"``, not ``"σ"``).
    - Typographic apostrophes (``’``, ``‘``, ``ʼ``) become ``'``; they are kept
      only when ``keep_apostrophes=True``.
    - NFKD decomposition removes accents (``Pokémon`` → ``pokemon``).
    - ``×`` (U+00D7), ``✕`` (U+2715), ``✖`` (U+2716) and ``╳`` (U+2573)
      become ``" x "``, including when the raw text has no spaces around them
      (``HUNTER×HUNTER`` → ``hunter x hunter``).
    - The filter separator set (``- : , ( ) ! ? . – —``) always becomes spaces;
      ``| / \\`` do too when ``symbol_separators=True``.
    - The result is whitespace-collapsed and stripped.

    The semantic layers select the rules they need; the rule sets themselves
    live only here:

    - The filter keeps accents and any punctuation outside the separator set;
      it still turns the separators themselves into spaces.
    - Dedup keeps apostrophes and drops every remaining symbol
      (``drop_non_word_symbols=True``); clause punctuation is dropped rather
      than turned into a space, so ``A.B`` stays ``ab``.
    - AniList titles keep only ASCII output (``ascii_only=True``) and fold
      canonical accents with NFD so compatibility characters such as ``ª`` are
      not rewritten (``accent_decomposition="NFD"``).
    - Search leaves separators untouched (``replace_separators=False``) so
      punctuation stays visible in the query.

    Args:
        text: Raw title or query string
        keep_apostrophes: Keep apostrophes instead of dropping them
        strip_accents: Remove combining marks after decomposition
        normalize_apostrophes: Fold typographic apostrophes to ``'``
        symbol_separators: Also replace ``|``, ``/`` and ``\\`` with spaces
        replace_separators: Replace separator punctuation with spaces
        drop_non_word_symbols: Drop symbols that are not alphanumeric, spaces,
            or kept apostrophes; clause punctuation is dropped, not spaced
        ascii_only: Replace every non-ASCII character with a space
        accent_decomposition: Unicode decomposition form used when
            ``strip_accents`` is enabled (``"NFKD"`` or ``"NFD"``)

    Returns:
        Normalized title text

    Examples:
        >>> normalize_title_text("Jujutsu--Kaisen: Season 2!")
        'jujutsu kaisen season 2'
        >>> normalize_title_text("Hell's Paradise")
        'hells paradise'
        >>> normalize_title_text("Hell's Paradise", keep_apostrophes=True)
        "hell's paradise"
        >>> normalize_title_text("Pokémon")
        'pokemon'
        >>> normalize_title_text("HUNTER×HUNTER")
        'hunter x hunter'
        >>> normalize_title_text("Fate/Zero")
        'fate zero'
    """
    # Lowercase first: Unicode's final-sigma rule depends on trailing
    # case-ignorable characters (":" "."), so folding separators first would
    # turn the legacy "sao ς" into "sao σ".
    text = text.lower()

    if normalize_apostrophes:
        text = _normalize_apostrophes(text)
    if not keep_apostrophes:
        for apostrophe in _APOSTROPHES + ("'",):
            text = text.replace(apostrophe, "")

    if strip_accents:
        text = unicodedata.normalize(accent_decomposition, text)
        text = "".join(character for character in text if unicodedata.category(character) != "Mn")

    for sign in _MULTIPLICATION_SIGNS:
        text = text.replace(sign, " x ")

    if replace_separators:
        separators = _FILTER_SEPARATORS + (_SYMBOL_SEPARATORS if symbol_separators else ())
        for separator in separators:
            if drop_non_word_symbols and separator in _CLAUSE_PUNCTUATION:
                continue
            text = text.replace(separator, " ")

    if drop_non_word_symbols:
        text = "".join(
            character
            for character in text
            if character.isalnum() or character.isspace() or (keep_apostrophes and character == "'")
        )

    if ascii_only:
        text = "".join(
            character
            if character.isascii()
            and (character.isalnum() or character.isspace() or character == "'")
            else " "
            for character in text
        )

    return " ".join(text.split())


_DUB_MARKERS = ("dublado", "dub", "dubbed")
_SUB_MARKERS = ("legendado", "legendadas", "sub", "subbed", "subtitles", "subtitle")

_SEASON_PATTERNS = (
    re.compile(r"\bseason\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"\b(\d+)(?:st|nd|rd|th)\s+season\b", re.IGNORECASE),
    re.compile(r"\btemporada\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"(?<=[\s])s(\d+)\b", re.IGNORECASE),
)
_PART_PATTERNS = (
    re.compile(r"\bpart\s+(\d+)(?:st|nd|rd|th)?\b", re.IGNORECASE),
    re.compile(r"\bcour\s+(\d+)\b", re.IGNORECASE),
)


@lru_cache(maxsize=4096)
def normalize_title_for_dedup(title: str) -> str:
    """Normalize title for deduplication across multiple sources.

    This normalization is designed for DISPLAY ONLY - converting to lowercase
    with only letters and numbers, while PRESERVING all meaningful information
    like language markers (Dublado, Legendado) and season indicators.

    Why separate from normalize_anime_title()?
    - normalize_anime_title(): For search queries (preserves flexibility for partial matches)
    - normalize_title_for_dedup(): For display normalization (clean format, lowercase)

    Handles:
    - Unicode normalization (accents: á → a, ç → c)
    - Separator normalization (: - | / \\ → space)
    - Case normalization to lowercase
    - Whitespace cleanup

    PRESERVES (not removed):
    - Language markers: Dublado, Legendado, Sub, Dub (these are important distinctions!)
    - Season information: Season 2, 2nd Season, Temporada 2 (part of title identity)
    - All meaningful content words

    Examples:
        "Anime A: Revolucao Dublado" → "anime a revolucao dublado"
        "Anime A - Revolucao Dublado" → "anime a revolucao dublado"
        "Jujutsu Kaisen Season 2 Dublado" → "jujutsu kaisen season 2 dublado"
        "My Hero Academia Part 6 Legendado" → "my hero academia part 6 legendado"
        "Hell's Paradise: Jigokuraku" → "hell's paradise jigokuraku"

    Args:
        title: Raw title from scraper (may include separators, accents, etc.)

    Returns:
        Normalized lowercase form with Unicode letters, numbers, spaces, and
        apostrophes only. Returns empty string if title becomes empty after
        normalization.
    """
    if not title or not title.strip():
        return ""

    # Early exit: a title with no alphanumeric content has no identity to dedup
    # on. The shared base itself would strip it to punctuation-only output.
    if not any(character.isalnum() for character in title):
        return ""

    return normalize_title_text(title, keep_apostrophes=True, drop_non_word_symbols=True)


def get_compact_normalized_title_key(normalized_title: str) -> str:
    """Return whitespace-insensitive key from normalized title."""
    return normalized_title.replace(" ", "")


def get_language_version_markers(normalized_title: str) -> set[str]:
    """Extract language/version markers from normalized title.

    Only matches 'sub'/'dub' markers as the LAST word (trailing suffix position)
    to avoid false positives like "Sub Zero" or "Subaru".
    """
    marker_set = set()
    words = normalized_title.split()
    if not words:
        return marker_set

    # Check full word set for multi-character unambiguous markers
    word_set = set(words)
    dub_full = {"dublado", "dubbed"}
    sub_full = {"legendado", "legendadas", "subbed", "subtitles", "subtitle"}

    if any(marker in word_set for marker in dub_full):
        marker_set.add("dub")
    elif words[-1] == "dub":
        marker_set.add("dub")

    if any(marker in word_set for marker in sub_full):
        marker_set.add("sub")
    elif words[-1] == "sub":
        marker_set.add("sub")

    return marker_set


def are_language_version_markers_compatible(title_a: str, title_b: str) -> bool:
    """Allow compact-key dedup only when language/version markers align."""
    return get_language_version_markers(title_a) == get_language_version_markers(title_b)


def get_season_markers(normalized_title: str) -> set[tuple[str, int]]:
    """Extract season/part markers from normalized title."""
    markers = set()

    for pattern in _SEASON_PATTERNS:
        for match in pattern.findall(normalized_title):
            markers.add(("season", int(match)))

    for pattern in _PART_PATTERNS:
        for match in pattern.findall(normalized_title):
            markers.add(("part", int(match)))

    return markers


def are_season_markers_compatible(title_a: str, title_b: str) -> bool:
    """Allow compact-key dedup only when season markers align."""
    return get_season_markers(title_a) == get_season_markers(title_b)


_SEASON_EXPLICIT_PATTERNS = (
    re.compile(r"\bseason\s+(\d+)\b"),
    # Ordinal is optional so "2 season" (goyabu) matches like "2nd season".
    re.compile(r"\b(\d+)(?:st|nd|rd|th)?\s+season\b"),
    re.compile(r"\btemporada\s+(\d+)\b"),
    re.compile(r"\bparte\s+(\d+)\b"),
    re.compile(r"\bpart\s+(\d+)\b"),
    re.compile(r"\bcour\s+(\d+)\b"),
    re.compile(r"(?<=\s)s(\d+)\b"),
)
_BARE_TRAILING_NUMBER = re.compile(r"\s(\d{1,2})$")
_LANGUAGE_WORDS = _DUB_MARKERS + _SUB_MARKERS

# Scraper boilerplate that carries no title identity (e.g. anitube's
# "... Todos os Episódios", MAL-style "(TV)" media tags). Stripped before season
# extraction so it never leaks into the base key. Accents are already removed by
# normalize_title_for_dedup, and parentheses collapsed to bare words.
# Kept deliberately narrow: a bare "online" would wrongly gut "Sword Art Online".
_JUNK_PHRASES = (
    re.compile(r"\btodos\s+(?:os\s+)?episodios?\b"),
    re.compile(r"\btv\b"),
)
# Cross-language synonyms canonicalized to one token so equivalent labels merge.
# We canonicalize rather than delete: dropping "movie" outright would collapse a
# film into its parent series (e.g. "Detective Conan Movie 1" -> the TV series).
_SYNONYMS = ((re.compile(r"\bfilme\b"), "movie"),)

# Roman numerals used as season/part markers (e.g. "Parte III", "Overlord III").
_ROMAN_VALUES = {
    "i": 1,
    "ii": 2,
    "iii": 3,
    "iv": 4,
    "v": 5,
    "vi": 6,
    "vii": 7,
    "viii": 8,
    "ix": 9,
    "x": 10,
    "xi": 11,
    "xii": 12,
    "xiii": 13,
    "xiv": 14,
    "xv": 15,
    "xvi": 16,
    "xvii": 17,
    "xviii": 18,
    "xix": 19,
    "xx": 20,
}
# Season/part keywords after which even a single-letter roman (Parte I / Parte V)
# is unambiguously a numeral. Outside this context single letters are left alone
# so titles like "Hunter x Hunter" survive untouched.
_SEASON_KEYWORD = r"(?:season|temporada|parte|part|cour)"
_KEYWORD_ROMAN_RE = re.compile(rf"\b({_SEASON_KEYWORD})\s+([ivx]+)\b", re.IGNORECASE)
# Standalone romans are only converted when at least two letters long.
_STANDALONE_ROMAN_RE = re.compile(r"\b([ivx]{2,})\b", re.IGNORECASE)

# Series numeral sitting between the base name and a subtitle separator
# ("Mushoku Tensei III: Isekai Ittara Honki Dasu"). Matched on the RAW title,
# because normalize_title_for_dedup() collapses separators into spaces and the
# separator is exactly what tells a season numeral apart from a numeral that
# belongs to the name ("Jujutsu Kaisen 0", "Mob Psycho 100", "86 Eighty-Six").
# Requirements encoded here: at least one preceding token (so "86: Eighty Six"
# is untouched), the numeral as a whole token, and a subtitle after the separator.
_MID_TITLE_SERIES_NUMERAL = re.compile(
    r"(?<=\S)\s+(\d{1,2}|[ivx]{2,})\s*(?=[:\-–—|]\s*\S)", re.IGNORECASE
)


def roman_to_int(token: str) -> int | None:
    """Return the integer value of a roman numeral token, or None if unknown."""
    return _ROMAN_VALUES.get(token.lower())


def _normalize_roman_seasons(text: str) -> str:
    """Rewrite roman-numeral season/part markers as arabic digits.

    Keyword-scoped conversion handles single-letter numerals ("Parte I" -> "parte 1");
    the standalone pass only touches multi-letter romans so ambiguous single letters
    (the "x" in "Hunter x Hunter") are preserved.
    """

    def _keyword(match: re.Match) -> str:
        value = roman_to_int(match.group(2))
        return f"{match.group(1)} {value}" if value is not None else match.group(0)

    def _standalone(match: re.Match) -> str:
        value = roman_to_int(match.group(1))
        return str(value) if value is not None else match.group(0)

    text = _KEYWORD_ROMAN_RE.sub(_keyword, text)
    return _STANDALONE_ROMAN_RE.sub(_standalone, text)


def _strip_mid_title_series_numeral(title: str) -> tuple[str, int | None]:
    """Pull a series numeral that precedes a subtitle separator out of the title.

    Returns the title without the numeral plus its value, or the title unchanged
    and ``None`` when there is no such numeral. A single-letter roman ("Mushoku
    Tensei I: ...") is deliberately not recognized, mirroring
    :data:`_STANDALONE_ROMAN_RE`: it is indistinguishable from a real word.
    """
    match = _MID_TITLE_SERIES_NUMERAL.search(title)
    if not match:
        return title, None

    token = match.group(1)
    value = int(token) if token.isdigit() else roman_to_int(token)
    if value is None or not (1 <= value <= 99):
        return title, None

    return title[: match.start()] + title[match.end() :], value


@lru_cache(maxsize=4096)
def _canonical_title_parts(title: str) -> tuple[str, int | None, frozenset[str]]:
    """Return (spaced base, season, dub markers) shared by dedup and ranking."""
    title, mid_title_season = _strip_mid_title_series_numeral(title)
    normalized = normalize_title_for_dedup(title)
    lang_markers = frozenset(get_language_version_markers(normalized)) & {"dub"}

    base = _normalize_roman_seasons(normalized)
    # Strip language words and scraper boilerplate first so a trailing season
    # number is exposed and junk never leaks into the base key.
    for word in _LANGUAGE_WORDS:
        base = re.sub(rf"\b{word}\b", " ", base)
    for junk in _JUNK_PHRASES:
        base = junk.sub(" ", base)
    for pattern, canonical in _SYNONYMS:
        base = pattern.sub(canonical, base)
    base = re.sub(r"\s+", " ", base).strip()

    season: int | None = None
    for pattern in _SEASON_EXPLICIT_PATTERNS:
        match = pattern.search(base)
        if match:
            season = int(match.group(1))
            base = pattern.sub(" ", base)
            break
    else:
        if mid_title_season is not None:
            season = mid_title_season
        else:
            match = _BARE_TRAILING_NUMBER.search(base)
            if match:
                candidate = int(match.group(1))
                if 2 <= candidate <= 99:
                    season = candidate
                    base = _BARE_TRAILING_NUMBER.sub("", base)

    if season == 1:
        season = None

    base = re.sub(r"\s+", " ", base).strip()
    return base, season, lang_markers


@lru_cache(maxsize=4096)
def dedup_signature(title: str) -> tuple[str, int | None, frozenset[str]]:
    """Reduce a title to a merge signature: (base_key, season_num, lang_markers).

    Titles from different sources merge iff their signatures are equal. Season is
    extracted from explicit wordings (season N / Nth season / temporada N / parte N
    / part N / cour N / sN, roman or arabic) or, failing that, a trailing bare
    number 2-99. Season 1 (or absent) normalizes to None. Language and season tokens
    are stripped from the base so wording differs but signatures match.

    "Legendado"/sub is the implicit default in the pt-br ecosystem: sources that omit
    a language marker are subtitled. Only an explicit dub distinguishes a release, so
    sub-marked and unmarked titles share a signature and merge.
    """
    base, season, lang_markers = _canonical_title_parts(title)
    return base.replace(" ", ""), season, lang_markers


@lru_cache(maxsize=4096)
def canonical_title_for_ranking(title: str) -> str:
    """Return a comparable title with equivalent season markers canonicalized.

    Sources spell the same season in many ways ("2nd Season", "Season 2",
    "Temporada 2", "II", "Part 2"). Ranking all of them as ``season N`` keeps a
    near-exact title from losing to an unrelated title that merely contains the
    same prefix and number.
    """
    base, season, _lang_markers = _canonical_title_parts(title)
    words = base.split()
    if season is not None:
        words.extend(("season", str(season)))
    return " ".join(words)


# Guards for the fuzzy cross-source merge fallback. Sources transliterate romaji
# inconsistently ("Caramelise" vs "Carameliser"), so base keys that differ only by
# minor spelling variance never merge under exact matching and the fallback stays
# disabled. The length floor keeps short titles on exact matching (where a single
# edit is proportionally huge), and the ratio was calibrated so real variants score
# ~98 while distinct titles stay <=80.
_FUZZY_MERGE_MIN_LEN = 8
_FUZZY_MERGE_THRESHOLD = 90
# Digits inside a base key carry series identity (season numeral left in place,
# "Jujutsu Kaisen 0", "Mob Psycho 100"). The longer the title, the cheaper a
# one-digit difference looks to fuzz.ratio — so numeric tokens are compared
# exactly instead of being left to the ratio.
_DIGIT_RUN_RE = re.compile(r"\d+")

# Conservative ratio used when deriving candidate-pruning bounds. The real
# threshold is 90 and ``fuzz.ratio`` rounds to the nearest integer (so an 89.5
# score can still become 90); staying below that keeps pruning exact.
_FUZZY_BOUND_RATIO = 89
# Prefix-filter token lengths. Trigram tokens cover short titles (and the
# boundary band around 11 chars); titles >= 11 also use 4-gram tokens, whose
# much larger token space dramatically reduces accidental candidate collisions.
# Any title shorter than 11 can only merge with another title up to length 12
# (2 * min / (len_a + len_b) >= 0.89), so titles >= 13 cannot merge with them.
_FUZZY_Q4_MIN_LEN = 11
_FUZZY_Q3_MAX_LEN = (111 * (_FUZZY_Q4_MIN_LEN - 1)) // 89
# Tokens are ordered rarest-first so prefix-filter buckets hold the most
# discriminating tokens. Common letters receive larger ranks and sort later,
# keeping shared prefixes like "anime" out of most indexed prefixes.
_GRAM_LETTER_RANK = {letter: rank for rank, letter in enumerate("zqxjvkbpgywfmcudlhrsnioate")}
_GRAM_UNKNOWN_LETTER_RANK = max(_GRAM_LETTER_RANK.values(), default=0) + 1


def _ceil_div(numerator: int, denominator: int) -> int:
    return -(-numerator // denominator)


@lru_cache(maxsize=4096)
def dedup_signature_fuzzy_key(
    signature: tuple[str, int | None, frozenset[str]],
) -> tuple[int | None, frozenset[str], tuple[str, ...]]:
    """Return the exact prerequisites every fuzzy merge pair must share."""
    base, season, lang_markers = signature
    return season, lang_markers, tuple(_DIGIT_RUN_RE.findall(base))


def _gram_score(gram: str) -> int:
    return sum(_GRAM_LETTER_RANK.get(character, _GRAM_UNKNOWN_LETTER_RANK) for character in gram)


def _gram_token_sort_key(token: tuple[str, int]) -> tuple[int, str, int]:
    gram, occurrence = token
    return _gram_score(gram), gram, occurrence


def _gram_prefix_tokens(base: str, gram_size: int, min_overlap: int) -> list[tuple[str, int]]:
    occurrence_counts: dict[str, int] = {}
    tokens: list[tuple[str, int]] = []
    for index in range(len(base) - gram_size + 1):
        gram = base[index : index + gram_size]
        occurrence = occurrence_counts.get(gram, 0) + 1
        occurrence_counts[gram] = occurrence
        tokens.append((gram, occurrence))
    tokens.sort(key=_gram_token_sort_key)
    prefix_len = max(1, len(tokens) - min_overlap + 1)
    return tokens[:prefix_len]


def _min_gram_overlap(total_len: int, gram_size: int) -> int:
    """Conservative lower bound on shared q-gram occurrences for a merge."""
    # An LCS of length M leaves >= (2q - 1)M - (q - 1)S - q + 1 shared
    # q-gram occurrences in two strings of total length S. At the conservative
    # 0.89 ratio M >= 0.445S, giving a linear lower bound in S.
    if gram_size == 4:
        return max(1, _ceil_div(115 * total_len - 3000, 1000))
    return max(1, _ceil_div(225 * total_len - 2000, 1000))


def _min_candidate_len(length: int, floor: int = _FUZZY_MERGE_MIN_LEN) -> int:
    # 2 * min_len / (len_a + len_b) >= 0.89 => len_b >= 0.89 * len_a / 1.11.
    return max(floor, (_FUZZY_BOUND_RATIO * length + 110) // 111)


def _gram_multiset_overlap(first: str, second: str, gram_size: int) -> int:
    counts: dict[str, int] = {}
    for index in range(len(first) - gram_size + 1):
        gram = first[index : index + gram_size]
        counts[gram] = counts.get(gram, 0) + 1
    overlap = 0
    for index in range(len(second) - gram_size + 1):
        gram = second[index : index + gram_size]
        available = counts.get(gram, 0)
        if available:
            overlap += 1
            counts[gram] = available - 1
    return overlap


@lru_cache(maxsize=4096)
def signature_prefix_tokens(
    signature: tuple[str, int | None, frozenset[str]],
) -> tuple[tuple[str, int], ...]:
    """Return a sound prefix-filter token set for a dedup signature.

    Any signature pair that can pass the fuzzy fallback must share at least one
    token between their prefixes. Tokens are ``(q-gram, occurrence_index)``
    pairs so set intersection equals q-gram multiset overlap. The prefix length
    comes from a conservative lower bound on overlap for a merge at threshold
    90; callers can therefore use this as a candidate index without changing
    merge results.
    """
    base = signature[0]
    length = len(base)
    if length < _FUZZY_MERGE_MIN_LEN:
        return ()

    tokens: list[tuple[str, int]] = []
    if length >= _FUZZY_Q4_MIN_LEN:
        min_total = length + _min_candidate_len(length, _FUZZY_Q4_MIN_LEN)
        tokens.extend(_gram_prefix_tokens(base, 4, _min_gram_overlap(min_total, 4)))
    if length <= _FUZZY_Q3_MAX_LEN:
        min_total = length + _min_candidate_len(length)
        tokens.extend(_gram_prefix_tokens(base, 3, _min_gram_overlap(min_total, 3)))
    return tuple(tokens)


def signatures_merge(
    sig_a: tuple[str, int | None, frozenset[str]],
    sig_b: tuple[str, int | None, frozenset[str]],
) -> bool:
    """Return True when two dedup signatures should merge into one entry.

    Exact equality always merges. As a fallback, base keys that differ only by
    minor transliteration variance merge — but ONLY when season, language markers
    and numeric tokens are identical, so the dub/leg/season separation that
    :func:`dedup_signature` encodes is never collapsed.
    """
    if sig_a == sig_b:
        return True

    base_a, season_a, lang_a = sig_a
    base_b, season_b, lang_b = sig_b
    if season_a != season_b or lang_a != lang_b:
        return False
    if _DIGIT_RUN_RE.findall(base_a) != _DIGIT_RUN_RE.findall(base_b):
        return False
    len_a = len(base_a)
    len_b = len(base_b)
    if len_a < _FUZZY_MERGE_MIN_LEN or len_b < _FUZZY_MERGE_MIN_LEN:
        return False
    total_len = len_a + len_b
    # fuzz.ratio is bounded above by 200 * min_len / (len_a + len_b). Reject
    # when even that upper bound is below the conservative 89 score.
    if 200 * min(len_a, len_b) < _FUZZY_BOUND_RATIO * total_len:
        return False
    # Cheap q-gram pre-filter before the ratio call: a merge pair shares at
    # least the q-gram overlap lower bound, so a lower overlap cannot score 90.
    min_lcs = _ceil_div(_FUZZY_BOUND_RATIO * total_len, 200)
    required_overlap = max(1, 5 * min_lcs - 2 * total_len - 2)
    if _gram_multiset_overlap(base_a, base_b, 3) < required_overlap:
        return False
    return fuzz.ratio(base_a, base_b) >= _FUZZY_MERGE_THRESHOLD


def normalize_anime_title(title: str, is_english: bool = False) -> list[str]:
    """Generate sensible title variations for searching.

    For AniList titles with format "Romaji / English", extracts just the english part.
    Example: "Kimetsu no Yaiba: Hashira Geiko-hen / Demon Slayer: Hashira Training Arc"
             → ["demon slayer hashira training arc", "demon slayer hashira training", "demon slayer hashira", "demon slayer"]

    Args:
        title: Title to normalize
        is_english: If True, preserves apostrophes (for English titles like "Hell's Paradise")

    Returns variations in lowercase, from most specific to most generic.
    """
    return list(_normalize_anime_title_variations(title, is_english))


@lru_cache(maxsize=4096)
def _normalize_anime_title_variations(title: str, is_english: bool = False) -> tuple[str, ...]:
    """Cached tuple implementation behind :func:`normalize_anime_title`."""
    # 1. Handle AniList bilingual format "Romaji / English"
    # Take only the english part (after the " / ")
    if " / " in title:
        parts = title.split(" / ")
        # Use english if available (after " / "), otherwise keep original
        title = parts[1] if len(parts) > 1 else parts[0]
        is_english = True  # Auto-detect: if we split, second part is English

    # 2. Extract season numbers BEFORE removing season patterns
    # This preserves "2" from "2nd Season" or "Season 2"
    extracted_season = None
    season_match = re.search(
        r"(?:Season\s+|Temporada\s+)(\d+)|(\d+)(?:st|nd|rd|th)?\s+Season",
        title,
        re.IGNORECASE,
    )
    if season_match:
        extracted_season = season_match.group(1) or season_match.group(2)

    # 3. Remove season/part/episode suffixes
    season_patterns = [
        r"\s+Season\s+\d+",
        r"\s+\d+(?:st|nd|rd|th)\s+Season",
        r"\s+Temporada\s+\d+",
        r"\s+S\d+",
        r"\s+Part\s+\d+",
        r"\s+Cour\s+\d+",
        r"\s+Arc\s+[^:]+",
        r"\s+Final\s+Season",
        r"\s+2nd\s+Season",
        r"[:−-]\s*Season\s+\d+",
        r"\s+Dublado.*$",
    ]

    cleaned = title
    for pattern in season_patterns:
        cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)

    # If we extracted a season number, append it to preserve it
    if extracted_season:
        cleaned = f"{cleaned} {extracted_season}"

    # 4. Apply the shared character rules and keep only ASCII output. NFD folds
    # canonical accents (Pokémon → pokemon) without rewriting compatibility
    # characters such as "ª", which the ASCII pass then drops.
    cleaned = normalize_title_text(
        cleaned,
        keep_apostrophes=is_english,
        normalize_apostrophes=False,
        ascii_only=True,
        accent_decomposition="NFD",
    )

    if not cleaned:
        return (title.strip().lower(),)  # fallback

    # 5. Get words
    words = cleaned.split()

    # 6. Generate variations intelligently
    # For AniList with progressive search: only use full query
    # Let progressive search handle the word reduction automatically
    variations = []

    if len(words) > 0:
        # Always include full query first
        variations.append(" ".join(words))

    # Only generate shorter variations if disabled (for compatibility)
    # With progressive search enabled, let the search function handle word count
    use_progressive_search = len(words) > 3  # Same logic as repository

    if not use_progressive_search:
        # Then progressively shorter versions (fallback for short queries)
        if len(words) > 3:
            # Medium: try 3 words
            variations.append(" ".join(words[:3]))
        if len(words) > 2:
            # Shorter: try 2 words
            variations.append(" ".join(words[:2]))
        if len(words) > 1:
            # Minimal: try 1 word
            variations.append(" ".join(words[:1]))

    # Remove duplicates while preserving order
    seen = set()
    result = []
    for v in variations:
        if v not in seen:
            seen.add(v)
            result.append(v)

    return tuple(result)


@lru_cache(maxsize=4096)
def normalize_search_cache_key(query: str, language: str = "pt-br") -> str:
    """Normalize query into a consistent cache key.

    Ensures that different variations of the same query produce identical cache keys.
    This enables:
    - "jigokuraku 2" == "Jigokuraku 2nd Season" == "JIGOKURAKU 2"
    - Multi-language support with separate cache entries
    - Consistent cache hits across different search attempts

    Args:
        query: Raw search query from user
        language: Language code (default: "pt-br")

    Returns:
        Normalized cache key in format: "search:{normalized}:{language}"

    Examples:
        >>> normalize_search_cache_key("jigokuraku 2")
        "search:jigokuraku-pt-br"
        >>> normalize_search_cache_key("Jigokuraku 2nd Season", "pt-br")
        "search:jigokuraku-pt-br"
        >>> normalize_search_cache_key("DANDADAN", "en-us")
        "search:dandadan-en-us"
    """
    if not query or not query.strip():
        return f"search:empty-{language}"

    # Normalize typographic apostrophes before unicode normalization
    query = _normalize_apostrophes(query)

    # Step 1: Normalize unicode (decompose accents, etc.)
    normalized = unicodedata.normalize("NFKD", query)
    # Remove combining marks (accents)
    normalized = "".join(c for c in normalized if unicodedata.category(c) != "Mn")

    # Step 2: Convert to lowercase
    normalized = normalized.lower()

    # Step 3: Extract season numbers BEFORE removing season patterns
    # This preserves "2" from "2nd Season" or "Season 2"
    # For bare 's', require preceding whitespace to avoid matching start of title
    extracted_season = None
    season_match = re.search(
        r"(?:season\s+|temporada\s+|(?<=\s)s)(\d+)|(\d+)(?:st|nd|rd|th)?\s+season",
        normalized,
        re.IGNORECASE,
    )
    if season_match:
        extracted_season = season_match.group(1) or season_match.group(2)

    # Step 4: Remove season/part/episode/language suffixes
    season_patterns = [
        r"\s+season\s+\d+",
        r"\s+\d+(?:st|nd|rd|th)?\s+season",
        r"\s+temporada\s+\d+",
        r"\s+s\d+",
        r"\s+part\s+\d+(?:st|nd|rd|th)?",
        r"\s+cour\s+\d+",
        r"\s+arc\s+[^:]+",
        r"\s+final\s+season",
        r"\s+dublado.*$",
        r"\s+legendad[oa]s?\b.*$",
        r"\s+(?:sub|subbed|subtitles?)\b.*$",
    ]

    for pattern in season_patterns:
        normalized = re.sub(pattern, "", normalized, flags=re.IGNORECASE)

    # Step 5: If we extracted a season number, append it to preserve it
    if extracted_season:
        normalized = f"{normalized} {extracted_season}"

    # Step 6: Keep only letters, numbers, spaces, and apostrophes
    normalized = re.sub(r"[^a-z0-9\s']", " ", normalized)

    # Step 7: Remove multiple spaces and strip
    normalized = re.sub(r"\s+", " ", normalized).strip()

    # Step 8: Replace remaining spaces with dashes
    normalized = normalized.replace(" ", "-")

    # Fallback: if everything was removed, use original query hash
    if not normalized:
        normalized = "empty"

    return f"search:{normalized}:{language}"
