from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
import urllib.parse

import httpx
from bs4 import BeautifulSoup

from models.models import AnimeMetadata, ScrapedEpisodes
from scrapers.plugins.utils import (
    DEFAULT_HEADERS,
    extract_anivideo_hls,
    get_shared_http_client,
    http_get_with_retry,
    load_plugin,
    store_player_source,
)
from utils.logging import get_logger

logger = get_logger(__name__)

REQUEST_TIMEOUT = 30

HEADERS = DEFAULT_HEADERS


class AniTube:
    name = "anitube"
    base_url = "https://www.anitube.zip"

    def search_anime(self, query: str) -> list[AnimeMetadata]:
        def _do_search(q: str, client) -> list[AnimeMetadata]:
            collected: list[AnimeMetadata] = []
            try:
                url = f"{self.base_url}/wp-json/wp/v2/posts?search={urllib.parse.quote(q)}&per_page=20"
                response = http_get_with_retry(
                    url, headers=HEADERS, timeout=REQUEST_TIMEOUT, client=client
                )
                posts = response.json()
            except (httpx.HTTPError, ValueError) as e:
                logger.debug(f"AniTube search request failed for '{q}': {e}")
                return collected
            if not isinstance(posts, list):
                logger.debug(f"AniTube returned unexpected search payload for '{q}'")
                return collected
            for post in posts:
                if not isinstance(post, dict):
                    continue
                title = post.get("title", {}).get("rendered", "")
                if not isinstance(title, str):
                    title = ""
                link = post.get("link", "")
                if title and link:
                    lower_title = title.lower()
                    if "episódio" in lower_title and "todos" not in lower_title:
                        if " – ep" in lower_title or "episódio " in lower_title:
                            continue
                    title = (
                        title.replace(" – Todos os Episódios", "")
                        .replace(" – Todos Episódios", "")
                        .replace(" todos os episodios", "")
                        .replace(" todos episodios", "")
                        .replace("&#8211;", "–")
                    )
                    collected.append(AnimeMetadata(title=title.strip(), url=link, source=self.name))
            return collected

        queries = (query, f"{query} todos os episodios")
        client = get_shared_http_client()
        with ThreadPoolExecutor(max_workers=len(queries)) as executor:
            futures = [
                executor.submit(copy_context().run, _do_search, search_query, client)
                for search_query in queries
            ]
            collected = [result for future in futures for result in future.result()]
        return collected

    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[ScrapedEpisodes]:
        _ = params
        try:
            separator = "&" if "?" in url else "?"
            episodes_url = f"{url}{separator}ord=1"

            response = http_get_with_retry(episodes_url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            page = BeautifulSoup(response.text, "html.parser")

            episode_links = page.select("a[title*='Episódio']")
            titles = []
            urls = []
            for a in episode_links:
                href = a.get("href")
                title = a.get("title")
                if href and title and href.startswith("http"):
                    titles.append(title.strip())
                    urls.append(href)

            if not titles:
                return []
            return [ScrapedEpisodes(titles=titles, urls=urls, source=self.name)]
        except httpx.HTTPError as e:
            logger.debug(f"AniTube episode fetch failed for '{anime}': {e}")
            return []

    def search_player_src(self, url: str, container: list, event) -> None:
        try:
            response = http_get_with_retry(
                url, headers=HEADERS, timeout=REQUEST_TIMEOUT, follow_redirects=True
            )
            html = response.text

            if hls_url := extract_anivideo_hls(html):
                store_player_source(container, event, hls_url)

            if container:
                return

            raise Exception("No playable video source found in AniTube episode page")
        except httpx.HTTPError as e:
            raise Exception(f"Could not extract video from AniTube: {e}") from e


def load(register) -> None:
    load_plugin(AniTube, register)
