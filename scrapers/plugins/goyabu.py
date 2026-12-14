import json
from utils.logging import get_logger
import re
import urllib.parse

import httpx
from bs4 import BeautifulSoup

from scrapers.core.blogger_resolver import resolve_blogger_token
from scrapers.plugins.utils import (
    DEFAULT_HEADERS,
    http_get_with_retry,
    load_plugin,
    log_scraper_http_failure,
    store_player_source,
)
from models.models import AnimeMetadata, ScrapedEpisodes

logger = get_logger(__name__)

BASE_URL = "https://goyabu.io"
HEADERS = DEFAULT_HEADERS
REQUEST_TIMEOUT = 15

_ALL_EPISODES_RE = re.compile(r"allEpisodes\s*=\s*(\[.*?\])\s*;", re.DOTALL)
_PLAYERS_DATA_RE = re.compile(r"var\s+playersData\s*=\s*(\[.*?\])\s*;", re.DOTALL)
_TOKEN_RE = re.compile(r"token=([^&\s]+)")


class Goyabu:
    name = "goyabu"
    base_url = BASE_URL

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        results = []
        try:
            url = f"{BASE_URL}/?s={urllib.parse.quote(query)}"
            response = http_get_with_retry(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            soup = BeautifulSoup(response.text, "html.parser")
            for article in soup.select("article.boxAN"):
                a = article.select_one("a[href*='/anime/']")
                title_el = article.select_one("div.title")
                if not a or not title_el:
                    continue
                title = title_el.get_text(strip=True)
                link = a.get("href", "").strip()
                if title and link:
                    results.append(AnimeMetadata(title=title, url=link, source=self.name))
        except httpx.HTTPError as e:
            log_scraper_http_failure(logger, "Goyabu", "search_anime", e)
        return results

    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[ScrapedEpisodes]:
        _ = params
        try:
            response = http_get_with_retry(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)

            match = _ALL_EPISODES_RE.search(response.text)
            if not match:
                return []

            episodes = json.loads(match.group(1))
            titles = []
            urls = []
            for ep in episodes:
                ep_num = ep.get("episodio", "")
                ep_name = ep.get("episode_name", "")
                link = ep.get("link", "")
                if not link or ep_num == "":
                    continue
                label = f"Episódio {ep_num}"
                if ep_name:
                    label = f"{label} - {ep_name}"
                ep_url = f"{BASE_URL}{link}" if link.startswith("/") else link
                titles.append(label)
                urls.append(ep_url)

            if titles and urls:
                return [ScrapedEpisodes(titles=titles, urls=urls, source=self.name)]
            return []
        except httpx.HTTPError as e:
            log_scraper_http_failure(logger, "Goyabu", "search_episodes", e)
            return []
        except (json.JSONDecodeError, ValueError):
            return []

    def search_player_src(self, url: str, container: list, event) -> None:
        try:
            response = http_get_with_retry(
                url, headers=HEADERS, timeout=REQUEST_TIMEOUT, follow_redirects=True
            )

            # Extract playersData JSON from script
            match = _PLAYERS_DATA_RE.search(response.text)
            if not match:
                raise ValueError("No playersData found in Goyabu episode page")

            players = json.loads(match.group(1))
            for player in players:
                # Extract token from the direct blogger URL (blogger_token is base64-encoded)
                player_url = player.get("url", "")
                m = _TOKEN_RE.search(player_url)
                token = m.group(1) if m else ""

                if token:
                    video_url = resolve_blogger_token(token)
                    if video_url:
                        store_player_source(container, event, video_url)

            if container:
                return

            raise ValueError("No playable video source found in Goyabu episode")
        except Exception as exc:
            logger.debug("Goyabu extraction failed for %s: %r", url, exc, exc_info=True)
            raise type(exc)(f"Goyabu: {exc}") from exc


def load(register) -> None:
    load_plugin(Goyabu, register)
