"""Mugiwaras catalog and reader API."""

import re
from urllib.parse import urlencode, urlsplit

import httpx

from scrapers.plugins.utils import http_get_with_retry
from utils.logging import get_logger

logger = get_logger(__name__)

_API = "https://app.mugiwarasoficial.com/v1/www"
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_SLUG = re.compile(r"[\w-]+")


class MugiwarasOficial:
    name = "mugiwaras"
    base_url = "https://mugiwarasoficial.org"

    def _request(self, path: str) -> dict:
        try:
            response = http_get_with_retry(
                f"{_API}/{path}",
                headers={"Accept": "application/json", "Referer": f"{self.base_url}/"},
                timeout=15,
            )
            payload = response.json()
            return payload if isinstance(payload, dict) else {}
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403 and path.endswith("/pages"):
                logger.warning("Mugiwaras bloqueou a leitura (HTTP 403). Tente outra fonte.")
            else:
                logger.warning("Mugiwaras retornou HTTP %s", exc.response.status_code)
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Falha ao consultar o Mugiwaras: %s", type(exc).__name__)
        return {}

    def search_manga(self, query: str) -> list[dict]:
        if not query.strip():
            return []
        payload = self._request("search?" + urlencode({"q": query.strip(), "limit": 48}))
        data = payload.get("data")
        if not isinstance(data, list):
            return []
        results = []
        for item in data:
            if not isinstance(item, dict):
                continue
            slug, title, category = item.get("slug"), item.get("title"), item.get("type")
            if not (
                isinstance(title, str)
                and title.strip()
                and isinstance(slug, str)
                and _SLUG.fullmatch(slug)
                and isinstance(category, str)
                and _SLUG.fullmatch(category)
            ):
                continue
            results.append(
                {
                    "id": slug,
                    "title": title.strip(),
                    "url": f"{self.base_url}/{category}/{slug}",
                    "status": item.get("publicationStatus") or "ongoing",
                }
            )
        return results

    def get_chapters(self, manga_id: str, manga_url: str) -> list[dict]:
        if not _SLUG.fullmatch(manga_id):
            return []
        category = urlsplit(manga_url).path.strip("/").split("/")[0] or "manga"
        chapters = {}
        page = 1
        while True:
            payload = self._request(f"works/{manga_id}/chapters?limit=200&page={page}")
            data, meta = payload.get("data"), payload.get("meta")
            if not isinstance(data, list) or not isinstance(meta, dict) or meta.get("page") != page:
                return []
            for item in data:
                if (
                    not isinstance(item, dict)
                    or item.get("kind") != "chapter"
                    or item.get("isLocked")
                    or item.get("isPreview")
                    or item.get("isUpcoming")
                ):
                    continue
                number = str(item.get("number"))
                if not _NUMBER.fullmatch(number) or not item.get("id"):
                    continue
                chapters.setdefault(
                    number,
                    {
                        "id": item["id"],
                        "number": number,
                        "title": item.get("title"),
                        "url": f"{self.base_url}/{category}/{manga_id}/{number}",
                    },
                )
            total = meta.get("totalPages")
            if not data or not isinstance(total, int) or page >= total:
                break
            page += 1
        return [chapters[n] for n in sorted(chapters, key=float, reverse=True)]

    def get_chapter_pages(self, chapter_id: str, chapter_url: str) -> list[str]:
        parts = urlsplit(chapter_url).path.strip("/").split("/")
        if len(parts) != 3 or not _SLUG.fullmatch(parts[1]) or not _NUMBER.fullmatch(parts[2]):
            return []
        data = self._request(f"works/{parts[1]}/chapters/{parts[2]}/pages").get("data")
        if isinstance(data, dict):
            data = data.get("pages")
        if not isinstance(data, list):
            return []
        pages = []
        for page in data:
            url = page.get("url") if isinstance(page, dict) else page
            if not isinstance(url, str) or not url.startswith(("https://", "http://")):
                return []
            pages.append(url)
        return list(dict.fromkeys(pages))


def load() -> MugiwarasOficial:
    return MugiwarasOficial()
