import base64
import json
import re
import urllib.parse

import httpx
from bs4 import BeautifulSoup

from models.models import AnimeMetadata, ScrapedEpisodes
from scrapers.core.search_deadline import bounded_timeout
from scrapers.plugins.utils import (
    DEFAULT_HEADERS,
    get_shared_http_client,
    http_get_with_retry,
    load_plugin,
    log_scraper_http_failure,
    store_player_source,
)
from utils.logging import get_logger
from utils.playback_hints import DEFAULT_STREAM_USER_AGENT

logger = get_logger(__name__)

BASE_URL = "https://animesonline.io"
HEADERS = DEFAULT_HEADERS
REQUEST_TIMEOUT = 20

_IFRAME_SRC_RE = re.compile(r'<iframe[^>]+src=["\']((?:https?:)?//[^"\']+)["\']', re.I)
_URL_RE = re.compile(r"^(?:https?:)?//", re.I)
# juicycodes-style loader call: _fn([<b64 pieces>], [<indices>], "<b64 xor key>")
_JUICY_CALL_RE = re.compile(r'\}\w+\((\[.*?\]),(\[[\d,\s]*\]),"([^"]+)"\)', re.S)
_JW_SOURCES_RE = re.compile(r"sources:\s*(\[.*?\])\s*,?\n")
# AniDrivePlayerConfig embeds sources as JSON: "sources":[{...}],"tracks"
_ANIDRIVE_SOURCES_RE = re.compile(r'"sources":(\[.*?\]),"tracks"', re.S)


class AnimesOnlineIO:
    name = "animesonlineio"
    base_url = BASE_URL

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        results = []
        try:
            url = f"{BASE_URL}/search/{urllib.parse.quote(query)}"
            r = http_get_with_retry(
                url, headers=HEADERS, timeout=REQUEST_TIMEOUT, follow_redirects=True
            )
            soup = BeautifulSoup(r.text, "html.parser")
            for article in soup.select("article.bs"):
                a = article.select_one("a[href*='/anime/']")
                if not a:
                    continue
                title = str(a.get("title", "")) or a.get_text(strip=True)
                link = str(a.get("href", ""))
                if title and link:
                    results.append(AnimeMetadata(title=title, url=link, source=self.name))
        except httpx.HTTPError as e:
            log_scraper_http_failure(logger, "AnimesOnlineIO", "search_anime", e)
        return results

    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[ScrapedEpisodes]:
        _ = params
        try:
            r = http_get_with_retry(
                url, headers=HEADERS, timeout=REQUEST_TIMEOUT, follow_redirects=True
            )
            soup = BeautifulSoup(r.text, "html.parser")

            episodes = []
            seen = set()
            for li in soup.select(".eplister ul li"):
                a = li.find("a")
                if not a:
                    continue
                ep_url = str(a.get("href", ""))
                if not ep_url.startswith("http") or ep_url in seen:
                    continue
                seen.add(ep_url)
                num_el = li.select_one(".epl-num")
                title_el = li.select_one(".epl-title")
                num_text = num_el.get_text(strip=True) if num_el else ""
                try:
                    num = float(num_text)
                except ValueError:
                    num = 0.0
                title = (
                    title_el.get_text(strip=True) if title_el else f"Episódio {num_text}".strip()
                )
                episodes.append((num, title, ep_url))

            # The site lists episodes newest-first; playback expects ascending order
            episodes.sort(key=lambda ep: ep[0])
            if episodes:
                titles = [ep[1] for ep in episodes]
                urls = [ep[2] for ep in episodes]
                return [ScrapedEpisodes(titles=titles, urls=urls, source=self.name)]
            return []
        except httpx.HTTPError as e:
            log_scraper_http_failure(logger, "AnimesOnlineIO", "search_episodes", e)
            return []

    def search_player_src(self, url: str, container: list, event) -> None:
        try:
            response = http_get_with_retry(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        except httpx.HTTPError as exc:
            log_scraper_http_failure(logger, "AnimesOnlineIO", "search_player_src", exc)
            return
        soup = BeautifulSoup(response.text, "html.parser")
        for embed in self._extract_embed_urls(soup):
            try:
                streams = self._resolve_embed_streams(embed, referer=url)
            except httpx.HTTPStatusError as exc:
                logger.debug("AniDrive embed returned HTTP %s", exc.response.status_code)
                continue
            except httpx.HTTPError as exc:
                logger.debug("Embed request failed: %s", type(exc).__name__)
                continue
            for stream in streams:
                store_player_source(container, event, stream)

    def _extract_embed_urls(self, soup: BeautifulSoup) -> list[str]:
        urls = []

        # Player tabs carry the embed as base64 (iframe HTML or bare URL)
        for li in soup.select(".tabs_videos li"):
            raw = ""
            for attr in ("value", "data-value", "data-embed", "data-src"):
                raw = str(li.get(attr, "") or "")
                if raw:
                    break
            if not raw:
                continue
            if embed_url := self._decode_embed(raw):
                urls.append(embed_url)

        # Fallback: lazy-loaded iframe in the player area
        for iframe in soup.select("iframe[data-src]"):
            src = self._normalize_url(str(iframe.get("data-src", "")))
            if src and "a-ads.com" not in src:
                urls.append(src)

        # Preserve order, drop duplicates
        return list(dict.fromkeys(urls))

    def _decode_embed(self, raw: str) -> str | None:
        value = raw
        try:
            decoded = base64.b64decode(raw).decode("utf-8")
            if "<" in decoded or _URL_RE.match(decoded):
                value = decoded
        except (ValueError, UnicodeDecodeError):
            pass

        if m := _IFRAME_SRC_RE.search(value):
            return self._normalize_url(m.group(1))
        if _URL_RE.match(value):
            return self._normalize_url(value)
        return None

    def _resolve_embed_streams(self, embed_url: str, referer: str | None = None) -> list[str]:
        """Resolve an anidrive-style embed to playable stream URLs.

        The ``?prime`` embed serves AniDrive HLS (``static.anidrive.click``);
        the plain token serves blogger ``redirector.googlevideo.com`` MP4s.
        """
        response = http_get_with_retry(
            embed_url,
            # AniDrive rejects a plain GET even with the correct Referer.
            headers={
                **HEADERS,
                "Referer": referer or f"{BASE_URL}/",
                "Sec-Fetch-Dest": "iframe",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "cross-site",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
            timeout=REQUEST_TIMEOUT,
        )
        streams = []
        for payload in self._decode_all_juicy_payloads(response.text):
            for source in self._extract_sources_from_payload(payload):
                url = source.get("file")
                if isinstance(url, str) and url.startswith(("https://", "http://")):
                    if resolved := self._follow_redirector(url):
                        streams.append(resolved)
        return streams

    @staticmethod
    def _extract_sources_from_payload(payload: str) -> list[dict]:
        """Extract ``[{file, ...}]`` source dicts from a decoded payload.

        Supports the legacy ``sources: [...]`` jwplayer setup and the current
        ``AniDrivePlayerConfig`` JSON (``"sources":[...],"tracks"``).
        """
        for pattern in (_ANIDRIVE_SOURCES_RE, _JW_SOURCES_RE):
            match = pattern.search(payload)
            if not match:
                continue
            try:
                sources = json.loads(match.group(1))
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(sources, list):
                return [s for s in sources if isinstance(s, dict)]
        return []

    @staticmethod
    def _decode_all_juicy_payloads(html: str) -> list[str]:
        """Decode every XOR+base64 obfuscated script block in *html*."""
        payloads = []
        for m in _JUICY_CALL_RE.finditer(html):
            try:
                pieces = json.loads(m.group(1))
                indices = json.loads(m.group(2))
                data = base64.b64decode("".join(pieces[i] for i in indices))
                key = base64.b64decode(m.group(3))
                payloads.append(
                    bytes(b ^ key[i % len(key)] for i, b in enumerate(data)).decode("utf-8")
                )
            except (ValueError, UnicodeDecodeError, IndexError, KeyError):
                continue
        return payloads

    @staticmethod
    def _decode_juicy_payload(html: str) -> str:
        """Decode the XOR+base64 obfuscated jwplayer setup script.

        The embed page now ships several obfuscated blocks (segment worker +
        player config). Returns the first block holding video sources so legacy
        callers keep working; raises when no block decodes.
        """
        payloads = AnimesOnlineIO._decode_all_juicy_payloads(html)
        if not payloads:
            raise ValueError("No obfuscated payload in embed page")
        for payload in payloads:
            if AnimesOnlineIO._extract_sources_from_payload(payload):
                return payload
        return payloads[0]

    @staticmethod
    def _follow_redirector(url: str) -> str | None:
        """Check the signed destination without downloading the entire video."""
        if urllib.parse.urlsplit(url).hostname != "redirector.googlevideo.com":
            return url
        try:
            with get_shared_http_client().stream(
                "GET",
                url,
                headers={
                    "User-Agent": DEFAULT_STREAM_USER_AGENT,
                    "Referer": "https://anidrive.click/",
                    "Range": "bytes=0-",
                },
                timeout=bounded_timeout(REQUEST_TIMEOUT),
                follow_redirects=True,
            ) as response:
                if response.status_code in (200, 206) and response.headers.get(
                    "content-type", ""
                ).startswith("video/"):
                    return str(response.url)
                logger.debug("Google Video rejected media request (HTTP %s)", response.status_code)
        except httpx.HTTPError as exc:
            logger.debug("Google Video request failed: %s", type(exc).__name__)
        return None

    @staticmethod
    def _normalize_url(url: str) -> str:
        return f"https:{url}" if url.startswith("//") else url


def load(register) -> None:
    load_plugin(AnimesOnlineIO, register)
