"""AniBunker HTML catalog and JSON episode/player endpoints."""

import re
from threading import Event
from urllib.parse import urlencode, urlsplit

import httpx
from bs4 import BeautifulSoup

from models.models import AnimeMetadata, ScrapedEpisodes
from scrapers.core.blogger_resolver import resolve_blogger_streams
from scrapers.plugins.utils import (
    DEFAULT_HEADERS,
    http_get_with_retry,
    http_request_with_retry,
    load_plugin,
    log_scraper_http_failure,
    store_player_source,
)
from utils.logging import get_logger

logger = get_logger(__name__)
BASE = "https://anibunker.com"
FORM = {**DEFAULT_HEADERS, "Content-Type": "application/x-www-form-urlencoded", "Origin": BASE}
AUDIO = {"dublado": "0", "legendado": "1"}


def _page(url: str, audio: str | None = None) -> BeautifulSoup:
    try:
        if audio in AUDIO:
            response = http_request_with_retry(
                "POST", url, headers=FORM, data=urlencode({"type": AUDIO[audio]})
            )
        else:
            response = http_get_with_retry(url, headers=DEFAULT_HEADERS)
        html = response.text
    except httpx.HTTPError as exc:
        log_scraper_http_failure(logger, "anibunker", "page", exc)
        html = ""
    return BeautifulSoup(html, "html.parser")


def _post(endpoint: str, referer: str, *, data: dict | None = None, payload: dict | None = None):
    headers = FORM if data else DEFAULT_HEADERS
    try:
        return http_request_with_retry(
            "POST",
            f"{BASE}/php/{endpoint}.php",
            headers={**headers, "Referer": referer},
            data=urlencode(data) if data else None,
            json=payload,
        ).json()
    except httpx.HTTPError as exc:
        log_scraper_http_failure(logger, "anibunker", endpoint, exc)
    except ValueError:
        logger.debug("AniBunker returned invalid JSON for %s", endpoint)
    return None


def _paged_episodes(page: BeautifulSoup, url: str) -> dict[int, str]:
    pages = len(page.select("#pagination select option"))
    if pages < 2:
        return {}
    fields = {
        str(node.get("id")): str(node.get("value")) for node in page.select("input[id][value]")
    }
    audio = fields.get("subtitled")
    size = fields.get("vpp", "")
    if not fields.get("idContent") or audio not in ("0", "1") or not size.isdecimal():
        return {}
    # geteps.js uses vpp as the page size and constructs links from the episode number.
    rows = _post(
        "geteps",
        url,
        payload={
            "id": fields["idContent"],
            "subtitled": audio,
            "currentPG": 1,
            "vpp": str(pages * int(size)),
            "order": "1",
        },
    )
    if not isinstance(rows, list):
        return {}
    suffix = "legendado" if audio == "1" else "dublado"
    return {
        int(row["number"]): f"{url}-episodio-{row['number']}-{suffix}"
        for row in rows
        if isinstance(row, dict) and str(row.get("number")).isdecimal()
    }


def _player_url(player: str, video_id: str, url: str) -> str:
    result = _post(
        "loader",
        url,
        data={
            "player_id": player,
            "video_id": video_id,
            "user_agent": DEFAULT_HEADERS["User-Agent"],
        },
    )
    if not isinstance(result, dict) or result.get("success") is not True:
        return ""
    value = result.get("url")
    return value.strip() if isinstance(value, str) else ""


class AniBunker:
    name = "anibunker"

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        title, _, suffix = query.strip().rpartition(" ")
        audio = suffix.lower() if title and suffix.lower() in AUDIO else None
        term = title.strip() if audio else query.strip()
        if not term:
            return []
        page = _page(f"{BASE}/search?{urlencode({'q': term})}")
        results = {}
        for link in page.select('a[href^="/anime/"]'):
            card = link.select_one(".perfil--content[title]")
            if card and (name := str(card["title"]).strip()):
                url = BASE + str(link["href"])
                results[url] = AnimeMetadata(
                    title=name,
                    url=url,
                    source=self.name,
                    params={"audio": audio} if audio else None,
                )
        return list(results.values())

    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[ScrapedEpisodes]:
        page = _page(url, (params or {}).get("audio"))
        episodes = _paged_episodes(page, url)
        for link in page.select('.eps-display a[href^="/anime/"]'):
            label = link.select_one(".ep_number")
            if label and (number := label.get_text(strip=True)).isdecimal():
                episodes[int(number)] = BASE + str(link["href"])
        if not episodes:
            return []
        numbers = sorted(episodes)
        return [
            ScrapedEpisodes(
                titles=[str(n) for n in numbers],
                urls=[episodes[n] for n in numbers],
                source=self.name,
            )
        ]

    def search_player_src(self, url: str, container: list, event: Event) -> None:
        page = _page(url)
        video = page.select_one("#videoContainer[data-video-id]")
        if not video or not (video_id := str(video["data-video-id"])).isdecimal():
            return
        players = dict.fromkeys(
            str(b["data-player-id"]) for b in page.select("button[data-player-id]")
        )
        found = False
        for player in sorted(players, key=lambda p: p != "native"):
            if player != "native" and not re.fullmatch(r"url_hd(?:_\d+)?", player):
                continue
            candidate = _player_url(player, video_id, url)
            if not candidate.startswith(("https://", "http://")):
                continue
            # MaximaImg HLS requires the site’s external proxy, not a direct URL.
            if "maximaimg" in candidate:
                continue
            if player == "native" or urlsplit(candidate).path.lower().endswith(
                (".mp4", ".bin", ".m3u8")
            ):
                store_player_source(container, event, candidate)
                found = True
        if not found and "token" in players and (token := _player_url("token", video_id, url)):
            try:
                # loader.js restores the fixed prefix before opening Blogger.
                for stream in resolve_blogger_streams("AD6v5d" + token):
                    store_player_source(container, event, stream)
            except (httpx.HTTPError, ValueError) as exc:
                logger.debug("AniBunker Blogger resolution failed: %s", type(exc).__name__)


def load(register) -> None:
    load_plugin(AniBunker, register)
