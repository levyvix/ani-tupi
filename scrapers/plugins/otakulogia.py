"""Otakulogia scraper — GraphQL API backed search, episodes and playback.

Unlike the HTML scrapers, otakulogia.com is a SPA that talks to a public
GraphQL API (``https://api.otakulogia.com/graphql``). Video URLs come back as
direct, unsigned MP4 links in the JSON payload — no iframe hop or Blogger token
resolution required.

API surface used:

* ``searchAnimes({query,limit})`` -> catalog entries (``upstreamCid``, ``name``,
  ``slug``); the legacy ``SearchVideo`` operation no longer returns results.
* ``animeCatalogDetail({upstreamCid,upstreamTid?})`` -> seasons and episodes
  (``upstreamTid``, ``upstreamId``, ``title``).
* ``animeBySlug({slug})`` -> exact-title lookup used as a search fallback.
* ``SingleVideo({videoId})`` -> single episode, resolved at playback time. This
  one still returns a JSON scalar wrapped in a random key, so the array is
  located by scanning the object values.
"""

from __future__ import annotations

import json
import re
import unicodedata
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher

import httpx

from models.models import AnimeMetadata, ScrapedEpisodes
from scrapers.plugins.utils import (
    DEFAULT_HEADERS,
    get_shared_http_client,
    http_request_with_retry,
    load_plugin,
    store_player_source,
)
from utils.title_normalization import roman_to_int
from utils.logging import get_logger

logger = get_logger(__name__)

BASE_URL = "https://otakulogia.com"
API_URL = "https://api.otakulogia.com/graphql"
REQUEST_TIMEOUT = 20
SEARCH_RESULT_LIMIT = 20
# Token fallback bounds: a normalized prefix such as "re zero" misses the API
# even when "zero" finds the catalog, but token searches can be broader than
# the user asked for, so both the attempts and the catalogs we expand are capped.
TOKEN_SEARCH_LIMIT = 2
TOKEN_CATALOG_LIMIT = 5
TOKEN_MIN_LENGTH = 3

HEADERS = {
    **DEFAULT_HEADERS,
    "Content-Type": "application/json",
    "Origin": BASE_URL,
    "Referer": f"{BASE_URL}/",
}

SEARCH_ANIMES_QUERY = """query SearchAnimes($input: SearchAnimesInput) {
    searchAnimes(input: $input) {
        total
        items { upstreamCid name slug year status audioMix hasNewEpisode }
    }
}"""
ANIME_BY_SLUG_QUERY = """query AnimeBySlug($slug: String!) {
    animeBySlug(slug: $slug) {
        id upstreamCid name slug nameEn year status synopsis posterUrl audioMix hasNewEpisode
    }
}"""
ANIME_SEASONS_QUERY = """query AnimeCatalogDetail($upstreamCid: Int!, $upstreamTid: Int) {
    animeCatalogDetail(upstreamCid: $upstreamCid, upstreamTid: $upstreamTid) {
        anime { id upstreamCid name slug }
        seasons { upstreamTid name audioType }
    }
}"""
ANIME_CATALOG_DETAIL_QUERY = """query AnimeCatalogDetail($upstreamCid: Int!, $upstreamTid: Int) {
    animeCatalogDetail(upstreamCid: $upstreamCid, upstreamTid: $upstreamTid) {
        anime { id upstreamCid name slug }
        seasons { upstreamTid name slug audioType }
        episodes {
            id upstreamId title slug episodeNumber upstreamTempId
            videoUrl videoUrlFhd videoUrlSd videoType audioType
        }
    }
}"""
SINGLE_QUERY = "query SingleVideo($input: SingleVideoInput!){ SingleVideo(input: $input) }"

_WATCH_RE = re.compile(r"/watch/(\d+)")
_EP_NUM_RE = re.compile(r"\bEP\.?\s*(\d+)", re.IGNORECASE)
_SEASON_NAME_RE = re.compile(r"(?:temporada|\bt)\s*0*(\d+)", re.IGNORECASE)
_PART_NAME_RE = re.compile(r"\bparte\s+([ivx]+|\d+)\b", re.IGNORECASE)


def _gql(query: str, variables: dict) -> dict | None:
    """Execute a GraphQL query, returning the ``data`` object (or None)."""
    response = http_request_with_retry(
        "POST",
        API_URL,
        headers=HEADERS,
        json={"query": query, "variables": variables},
        timeout=REQUEST_TIMEOUT,
        client=get_shared_http_client(),
    )
    payload = response.json()
    if payload.get("errors"):
        logger.debug(f"Otakulogia GraphQL errors: {payload['errors'][:1]}")
    return payload.get("data")


def _unwrap(raw) -> list[dict]:
    """Locate the record array inside a JSON-scalar response.

    Responses look like ``{"FAG_ab12": [ {...}, ... ]}`` — the wrapping key is
    random, so the first list of objects among the values is returned.
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return []
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        for value in raw.values():
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    return []


def _episode_number(label: str, fallback: int) -> int:
    """Parse the episode number from a label (e.g. "EP 51 | LEG")."""
    match = _EP_NUM_RE.search(label)
    return int(match.group(1)) if match else fallback


def _resolve_cid(url: str, params: dict | None) -> str | None:
    """Recover the catalog id from params first, then the synthetic URL."""
    if isinstance(params, dict) and params.get("cid"):
        return str(params["cid"])
    match = re.search(r"/anime/(\d+)", url)
    return match.group(1) if match else None


def _language_of(name: str) -> str:
    """Return the display language suffix parsed from a temporada name."""
    lowered = name.lower()
    if "dublado" in lowered:
        return "Dublado"
    if "legendado" in lowered:
        return "Legendado"
    return ""


def _effective_season(name: str) -> int | None:
    """Return the user-facing season number parsed from a temporada name.

    Otakulogia splits catalogs either into numbered seasons ("Temporada 02") or
    into parts within a season ("T01: Parte III"). Parts are the progression users
    think of as seasons, so a part number takes precedence; otherwise the temporada
    number is used. Returns None for entries with neither (movies, OVAs, specials).
    """
    part_match = _PART_NAME_RE.search(name)
    if part_match:
        token = part_match.group(1)
        return int(token) if token.isdigit() else roman_to_int(token)
    season_match = _SEASON_NAME_RE.search(name)
    return int(season_match.group(1)) if season_match else None


def _flat_entry(cid: str, slug: str, title: str) -> AnimeMetadata:
    """Build the single entry used when a catalog exposes no seasons."""
    return AnimeMetadata(
        title=title,
        url=f"{BASE_URL}/anime/{slug}",
        source=Otakulogia.name,
        params={"cid": cid, "slug": slug},
    )


def _season_entry(cid: str, slug: str, title: str, season_data: dict) -> AnimeMetadata | None:
    """Build one AnimeMetadata for a single catalog season (or movie)."""
    tid = season_data.get("upstreamTid")
    if tid is None:
        return None

    name = str(season_data.get("name") or "").strip()
    language = _language_of(name)
    season = _effective_season(name)
    if season is None:
        display_title = name or title
    else:
        # Always anchor on the catalog title: part names like "T01: Parte III"
        # carry no anime name of their own and would otherwise isolate the source.
        if season == 1 and language == "Legendado":
            display_title = title
        else:
            display_title = f"{title} Temporada {season}"
        if language and display_title != title:
            display_title = f"{display_title} {language}"

    params = {"cid": cid, "slug": slug, "tid": int(tid)}
    if season:
        params["season"] = season
    return AnimeMetadata(
        title=display_title,
        url=f"{BASE_URL}/anime/{slug}",
        source=Otakulogia.name,
        params=params,
    )


def _metadata_from_seasons(
    cid: str, slug: str, title: str, seasons: list | None
) -> list[AnimeMetadata]:
    """Expand a catalog into one entry per season, or a flat entry when none."""
    entries = []
    for season_data in seasons or []:
        if not isinstance(season_data, dict):
            continue
        entry = _season_entry(cid, slug, title, season_data)
        if entry is not None:
            entries.append(entry)
    return entries or [_flat_entry(cid, slug, title)]


def _slugify_title(title: str) -> str:
    """Build the public anime route slug used by Otakulogia's current catalog."""
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_title.lower()).strip("-")


def _normalized_words(text: str) -> str:
    """Casefold and strip accents, keeping only words for similarity ranking."""
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", ascii_text.casefold()))


def _token_candidates(query: str) -> list[str]:
    """Return at most two long-enough query tokens, longest first."""
    seen: set[str] = set()
    tokens = []
    for raw in query.split():
        token = re.sub(r"^\W+|\W+$", "", raw)
        if len(token) < TOKEN_MIN_LENGTH or token.casefold() in seen:
            continue
        seen.add(token.casefold())
        tokens.append(token)
    tokens.sort(key=len, reverse=True)
    return tokens[:TOKEN_SEARCH_LIMIT]


def _catalogs_from_items(items: list | None) -> list[tuple[str, str, str]]:
    """Extract usable ``(cid, slug, title)`` catalogs from search items."""
    catalogs: list[tuple[str, str, str]] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        cid = item.get("upstreamCid")
        title = str(item.get("name") or "").strip()
        slug = str(item.get("slug") or "").strip()
        if not cid or int(cid) <= 0 or not title or not slug:
            continue
        catalogs.append((str(cid), slug, title))
    return catalogs


def _rank_catalogs(catalogs: list[tuple[str, str, str]], query: str) -> list[tuple[str, str, str]]:
    """Order token results by title similarity to the original query."""
    query_text = _normalized_words(query)
    query_words = set(query_text.split())

    def score(catalog: tuple[str, str, str]) -> float:
        title_text = _normalized_words(catalog[2])
        similarity = SequenceMatcher(None, query_text, title_text).ratio()
        if query_words and query_words <= set(title_text.split()):
            similarity += 0.5
        return similarity

    return sorted(catalogs, key=score, reverse=True)


def _search_catalogs(query: str) -> list[tuple[str, str, str]]:
    """Run one ``searchAnimes`` call and return its usable catalogs."""
    data = _gql(
        SEARCH_ANIMES_QUERY,
        {"input": {"query": query, "limit": SEARCH_RESULT_LIMIT}},
    )
    items = ((data or {}).get("searchAnimes") or {}).get("items") or []
    return _catalogs_from_items(items)


def _token_fallback_catalogs(query: str) -> list[tuple[str, str, str]]:
    """Retry an empty search with up to two query tokens, best matches first."""
    for token in _token_candidates(query):
        try:
            catalogs = _search_catalogs(token)
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            logger.debug(f"Otakulogia token search failed for {token!r}: {exc}")
            continue
        if not catalogs:
            continue

        ranked_catalogs = _rank_catalogs(catalogs, query)
        deduped: list[tuple[str, str, str]] = []
        seen_cids: set[str] = set()
        for catalog in ranked_catalogs:
            if catalog[0] in seen_cids:
                continue
            seen_cids.add(catalog[0])
            deduped.append(catalog)

        logger.debug(f"Otakulogia search used token {token!r} for {query!r}")
        return deduped[:TOKEN_CATALOG_LIMIT]
    return []


def _expand_catalogs(catalogs: list[tuple[str, str, str]]) -> list[AnimeMetadata]:
    """Expand each catalog into seasons, resolving them in parallel.

    A catalog that still raises unexpectedly is skipped instead of discarding
    the results already collected from the other catalogs.
    """
    results: list[AnimeMetadata] = []
    if not catalogs:
        return results

    with ThreadPoolExecutor(max_workers=min(len(catalogs), 8)) as executor:
        futures = [
            executor.submit(context.run, _metadata_from_catalog, *catalog)
            for context, catalog in zip((copy_context() for _ in catalogs), catalogs, strict=True)
        ]
        for future, catalog in zip(futures, catalogs, strict=True):
            try:
                results.extend(future.result())
            except Exception as exc:
                logger.warning(
                    "Otakulogia catalogue expansion failed for %r: %r",
                    catalog,
                    exc,
                    exc_info=True,
                )
    return results


def _metadata_from_catalog(cid: str, slug: str, title: str) -> list[AnimeMetadata]:
    """Resolve the seasons of one searched catalog through the catalog API.

    Never raises: a per-catalog failure is isolated (logged at debug and
    degraded to a flat entry) so one bad catalog cannot abort the whole search.
    """
    try:
        data = _gql(ANIME_SEASONS_QUERY, {"upstreamCid": int(cid)})
    except Exception as exc:
        logger.warning(
            "Otakulogia season lookup failed for cid %s (%s): %r",
            cid,
            title,
            exc,
            exc_info=True,
        )
        return [_flat_entry(cid, slug, title)]

    catalog = (data or {}).get("animeCatalogDetail")
    seasons = catalog.get("seasons") if isinstance(catalog, dict) else None
    return _metadata_from_seasons(cid, slug, title, seasons)


def _metadata_from_slug_search(query: str) -> list[AnimeMetadata]:
    """Resolve an exact title through the slug-based catalog API.

    Used when ``searchAnimes`` finds nothing, so an exact romaji title still
    resolves to its catalog entries.
    """
    slug = _slugify_title(query)
    if not slug:
        return []

    try:
        data = _gql(ANIME_BY_SLUG_QUERY, {"slug": slug})
        anime = (data or {}).get("animeBySlug")
        if not isinstance(anime, dict):
            return []

        cid = anime.get("upstreamCid")
        title = str(anime.get("name") or "").strip()
        anime_slug = str(anime.get("slug") or slug).strip()
        if not cid or not title or not anime_slug:
            return []

        return _metadata_from_catalog(str(cid), anime_slug, title)
    except (httpx.HTTPError, TypeError, ValueError) as exc:
        logger.debug(f"Otakulogia slug search failed for {query!r}: {exc}")
        return []


class Otakulogia:
    name = "otakulogia"
    base_url = BASE_URL

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        """Search catalogs through ``searchAnimes`` and expand each into seasons.

        An empty search tries the exact slug first: it resolves the requested
        title in a couple of calls, while the token fallback can surface
        unrelated catalogs that share a word with the query.
        """
        catalogs: list[tuple[str, str, str]] = []
        try:
            catalogs = _search_catalogs(query)
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            logger.debug(f"Otakulogia search_anime failed for {query!r}: {exc}")

        if not catalogs:
            slug_results = _metadata_from_slug_search(query)
            if slug_results:
                return slug_results
            catalogs = _token_fallback_catalogs(query)

        return _expand_catalogs(catalogs)

    def _pick_temporada(self, cid: str, requested_season: int | None) -> tuple[int | None, int]:
        """Return ``(tid, season)`` for the catalog, honoring a requested season.

        Falls back to the first season (inferred from its name) when the catalog
        is split into seasons; returns ``(None, 1)`` for flat catalogs. The
        ``tid`` must be an ``int`` — the API rejects a string-typed season id.
        """
        data = _gql(ANIME_SEASONS_QUERY, {"upstreamCid": int(cid)})
        catalog = (data or {}).get("animeCatalogDetail")
        seasons = catalog.get("seasons") if isinstance(catalog, dict) else None
        candidates = [
            season
            for season in seasons or []
            if isinstance(season, dict) and season.get("upstreamTid") is not None
        ]
        if not candidates:
            return None, 1

        def season_of(season: dict) -> int:
            return _effective_season(str(season.get("name") or "")) or 1

        if requested_season is not None:
            for season in candidates:
                if season_of(season) == requested_season:
                    return int(season["upstreamTid"]), requested_season

        first = candidates[0]
        return int(first["upstreamTid"]), season_of(first)

    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[ScrapedEpisodes]:
        cid = _resolve_cid(url, params)
        if not cid:
            logger.debug(f"Otakulogia: could not resolve cid from {url!r}")
            return []

        requested_season = None
        tid_param = None
        if isinstance(params, dict):
            if params.get("season"):
                requested_season = int(params["season"])
            if params.get("tid") is not None:
                tid_param = int(params["tid"])

        try:
            if tid_param is not None:
                tid, season = tid_param, (requested_season or 1)
            else:
                tid, season = self._pick_temporada(cid, requested_season)
            return self._fetch_catalog_episodes(cid, tid, season)
        except (httpx.HTTPError, TypeError, ValueError) as exc:
            logger.debug(f"Otakulogia search_episodes failed for {anime!r}: {exc}")
            return []

    def _fetch_catalog_episodes(
        self, cid: str, tid: int | None, season: int
    ) -> list[ScrapedEpisodes]:
        """Load episode URLs from the catalog API, rebased to start at episode 1."""
        variables = {"upstreamCid": int(cid)}
        if tid is not None:
            variables["upstreamTid"] = int(tid)
        data = _gql(ANIME_CATALOG_DETAIL_QUERY, variables)
        catalog = (data or {}).get("animeCatalogDetail")
        if not isinstance(catalog, dict):
            return []

        episodes_by_number: dict[int, str] = {}
        for index, episode in enumerate(catalog.get("episodes") or []):
            if not isinstance(episode, dict):
                continue
            video_id = episode.get("upstreamId")
            title = str(episode.get("title") or "")
            if video_id is None:
                continue
            number = _episode_number(title, fallback=index + 1)
            episodes_by_number.setdefault(number, f"{BASE_URL}/watch/{video_id}")

        if not episodes_by_number:
            return []

        # Otakulogia keeps a continuous episode count across seasons/parts
        # (e.g. season 3 starts at "EP 25"). Rebase to the local minimum so
        # each temporada begins at episode 1, as the UI expects.
        ordered = sorted(episodes_by_number.items())
        offset = ordered[0][0] - 1
        titles = [f"Episódio {number - offset}" for number, _ in ordered]
        urls = [episode_url for _, episode_url in ordered]
        return [ScrapedEpisodes(titles=titles, urls=urls, source=self.name, season=season)]

    def search_player_src(self, url: str, container: list, event) -> None:
        try:
            match = _WATCH_RE.search(url)
            if not match:
                raise ValueError(f"URL de episódio inválida: {url}")
            video_id = match.group(1)

            data = _gql(SINGLE_QUERY, {"input": {"videoId": video_id}})
            records = _unwrap((data or {}).get("SingleVideo"))
            if not records:
                raise ValueError(f"SingleVideo não retornou vídeo para {video_id}")

            video = records[0]
            candidates = [
                video.get("video_url_fhd"),
                video.get("video_url"),
                video.get("video_url_sd"),
            ]
            stored = False
            for candidate in candidates:
                if candidate and str(candidate).startswith("http"):
                    if store_player_source(container, event, str(candidate)):
                        stored = True
            if not stored:
                raise ValueError(f"Nenhuma fonte reproduzível para {video_id}")
        except Exception as exc:
            logger.debug("Otakulogia extraction failed for %s: %r", url, exc, exc_info=True)
            raise type(exc)(f"Otakulogia: {exc}") from exc


def load(register) -> None:
    load_plugin(Otakulogia, register)
