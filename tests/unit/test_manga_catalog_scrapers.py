from unittest.mock import patch

import httpx
from bs4 import BeautifulSoup

from manga_scrapers.loader import load_manga_plugins


@patch("scrapers.core.selenium_driver.SeleniumWebDriver")
def test_mangalivre_uses_beautifulsoup_attributes(browser):
    base = "https://mangalivre.blog"
    chapter = f"{base}/capitulo/one-piece-capitulo-1201/"
    images = "/wp-content/uploads/"
    browser.return_value.fetch.side_effect = [
        BeautifulSoup(html, "html.parser")
        for html in (
            f'<div class="manga-card"><a href="{base}/manga/one-piece/"><h3>One Piece</h3></a></div>',
            f'<li class="chapter-item"><a href="{chapter}">Capítulo 1201</a></li>',
            f'<img src="loading.gif" data-src="{images}01.webp"><img src="{images}02.jpg">',
        )
    ]
    scraper = load_manga_plugins()["mangalivre"]
    (manga,) = scraper.search_manga("One Piece")
    assert manga["title"] == "One Piece"
    (entry,) = scraper.get_chapters(manga["id"], manga["url"])
    assert entry["url"] == chapter
    assert scraper.get_chapter_pages(entry["id"], chapter) == [
        base + images + "01.webp",
        base + images + "02.jpg",
    ]


@patch("scrapers.plugins.utils.httpx.Client.request")
def test_mugiwaras_api_flow(request):
    manga = {
        "slug": "one-piece",
        "type": "manga",
        "title": "One Piece",
        "publicationStatus": "ongoing",
    }
    chapter = {"kind": "chapter", "id": "chp_1", "number": 1}
    pages = ["https://cdn.example/2.webp", "https://cdn.example/10.webp"]
    payloads = [
        {"data": [manga]},
        {
            "data": [dict(chapter, kind="spoiler", number=3), chapter],
            "meta": {"page": 1, "totalPages": 2},
        },
        {
            "data": [dict(chapter, id="chp_2", number=2), chapter],
            "meta": {"page": 2, "totalPages": 2},
        },
        {"data": [{"url": url} for url in pages]},
    ]

    def serve(method, url, **kwargs):
        return httpx.Response(200, json=payloads.pop(0), request=httpx.Request(method, url))

    request.side_effect = serve
    scraper = load_manga_plugins()["mugiwaras"]
    (result,) = scraper.search_manga("One Piece")
    assert "search?q=One+Piece" in request.call_args.args[1]
    assert result["url"] == "https://mugiwarasoficial.org/manga/one-piece"
    chapters = scraper.get_chapters(result["id"], result["url"])
    assert [entry["number"] for entry in chapters] == ["2", "1"]
    assert chapters[0]["url"] == result["url"] + "/2"
    assert scraper.get_chapter_pages("chp_2", chapters[0]["url"]) == pages
    assert request.call_args.args[1].endswith("/works/one-piece/chapters/2/pages")


@patch("manga_scrapers.plugins.mugiwaras.http_get_with_retry")
def test_mugiwaras_rejects_homepage_and_denied_reader(get):
    scraper = load_manga_plugins()["mugiwaras"]
    get.return_value = httpx.Response(200, text='<a href="/manga/one-piece">One Piece</a>')
    assert scraper.search_manga("Death Note") == []
    denied = httpx.Response(403, request=httpx.Request("GET", "https://example.org"))
    get.side_effect = httpx.HTTPStatusError("forbidden", request=denied.request, response=denied)
    assert scraper.get_chapter_pages("chp_2", scraper.base_url + "/manga/one-piece/2") == []
