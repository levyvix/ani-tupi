"""Offline tests for the content-validated ``fetch_html`` helper."""

import time
from unittest.mock import MagicMock

import httpx
import pytest

from scrapers.core import selenium_driver
from scrapers.core.search_deadline import SearchDeadlineExceeded, use_search_deadline
from scrapers.plugins import utils


def make_response(status_code: int = 200, text: str = "") -> MagicMock:
    """Build a fake ``httpx.Response`` with the attributes used by fetch_html."""
    response = MagicMock()
    response.status_code = status_code
    response.text = text
    return response


@pytest.fixture
def http(monkeypatch):
    """Replace the HTTP rung, recording calls and serving a scripted response."""
    state: dict = {"response": None, "error": None, "calls": 0, "kwargs": None}

    def fake_get(url, **kwargs):
        state["calls"] += 1
        state["kwargs"] = kwargs
        if state["error"] is not None:
            raise state["error"]
        return state["response"]

    monkeypatch.setattr(utils, "http_get_with_retry", fake_get)
    monkeypatch.setattr(utils, "get_shared_http_client", lambda: object())
    return state


@pytest.fixture
def browser(monkeypatch):
    """Replace the Selenium rung, recording calls and serving a scripted body."""
    state: dict = {"body": "", "error": None, "calls": 0}

    class FakeDriver:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def fetch(self, url):
            state["calls"] += 1
            if state["error"] is not None:
                raise state["error"]
            return state["body"]

    monkeypatch.setattr(selenium_driver, "SeleniumWebDriver", FakeDriver)
    return state


def test_marker_present_uses_httpx_and_skips_browser(http, browser):
    http["response"] = make_response(200, "<div class='item_ep'>1</div>")

    result = utils.fetch_html("https://example.test/series", marker="item_ep")

    assert result.ok is True
    assert result.via == "httpx"
    assert result.status == 200
    assert "item_ep" in result.body
    assert result.attempts == ("httpx:200",)
    assert browser["calls"] == 0


def test_no_marker_accepts_any_non_empty_body(http, browser):
    http["response"] = make_response(200, "<html>qualquer coisa</html>")

    result = utils.fetch_html("https://example.test/series")

    assert result.ok is True
    assert result.via == "httpx"
    assert browser["calls"] == 0


def test_marker_missing_falls_back_to_browser(http, browser):
    http["response"] = make_response(200, "<html>sem episódios</html>")
    browser["body"] = "<div class='item_ep'>1</div>"

    result = utils.fetch_html("https://example.test/series", marker="item_ep")

    assert result.ok is True
    assert result.via == "selenium"
    assert result.status is None
    assert "item_ep" in result.body
    assert result.attempts[0] == "httpx:marker_missing"
    assert browser["calls"] == 1


def test_http_403_falls_back_to_browser(http, browser):
    request = httpx.Request("GET", "https://example.test/series")
    rejected = httpx.Response(403, request=request)
    http["error"] = httpx.HTTPStatusError("403", request=request, response=rejected)
    browser["body"] = "<div class='item_ep'>1</div>"

    result = utils.fetch_html("https://example.test/series", marker="item_ep")

    assert result.ok is True
    assert result.via == "selenium"
    assert result.attempts[0] == "httpx:403"
    assert browser["calls"] == 1


def test_both_rungs_failing_returns_result_without_raising(http, browser):
    http["error"] = httpx.ConnectError("connection refused")
    browser["error"] = RuntimeError("browser crashed")

    result = utils.fetch_html("https://example.test/series", marker="item_ep")

    assert result.ok is False
    assert result.via == "selenium"
    assert result.error == "RuntimeError"
    assert len(result.attempts) == 2
    assert result.attempts[0].startswith("httpx:")
    assert result.attempts[1] == "selenium:RuntimeError"


def test_marker_missing_on_both_rungs_is_not_ok(http, browser):
    http["response"] = make_response(200, "<html>sem episódios</html>")
    browser["body"] = "<html>também sem episódios</html>"

    result = utils.fetch_html("https://example.test/series", marker="item_ep")

    assert result.ok is False
    assert result.error == "marker_missing"
    assert result.attempts == ("httpx:marker_missing", "selenium:marker_missing")


def test_empty_body_falls_back_to_browser(http, browser):
    http["response"] = make_response(200, "")
    browser["body"] = "<div class='item_ep'>1</div>"

    result = utils.fetch_html("https://example.test/series", marker="item_ep")

    assert result.ok is True
    assert result.via == "selenium"
    assert result.attempts[0] == "httpx:empty_body"
    assert browser["calls"] == 1


def test_browser_for_false_skips_browser_on_404(http, browser):
    request = httpx.Request("GET", "https://example.test/series-dublado")
    missing = httpx.Response(404, request=request)
    http["error"] = httpx.HTTPStatusError("404", request=request, response=missing)

    def browser_for(failed):
        return failed.status not in (404, 410)

    result = utils.fetch_html(
        "https://example.test/series-dublado",
        marker="item_ep",
        browser_for=browser_for,
    )

    assert result.ok is False
    assert result.via == "httpx"
    assert result.status == 404
    assert result.error == "404"
    assert result.attempts == ("httpx:404",)
    assert browser["calls"] == 0


def test_browser_for_true_still_falls_back_on_transport_error(http, browser):
    http["error"] = httpx.ConnectError("connection refused")
    browser["body"] = "<div class='item_ep'>1</div>"

    def browser_for(failed):
        return failed.status not in (404, 410)

    result = utils.fetch_html(
        "https://example.test/series", marker="item_ep", browser_for=browser_for
    )

    assert result.ok is True
    assert result.via == "selenium"
    assert browser["calls"] == 1


def test_browser_deadline_error_propagates(http, browser):
    http["error"] = httpx.ConnectError("connection refused")
    browser["error"] = SearchDeadlineExceeded("Anime source search deadline exceeded")

    with use_search_deadline(time.monotonic() + 60):
        with pytest.raises(SearchDeadlineExceeded):
            utils.fetch_html("https://example.test/series", marker="item_ep")

    assert browser["calls"] == 1


def test_expired_deadline_skips_browser_launch(http, browser):
    http["error"] = httpx.ConnectError("connection refused")

    with use_search_deadline(time.monotonic() - 1):
        with pytest.raises(SearchDeadlineExceeded):
            utils.fetch_html("https://example.test/series", marker="item_ep")

    assert browser["calls"] == 0


def test_collect_slug_results_forwards_options_and_merges_only_ok(monkeypatch):
    from scrapers.plugins import animesdigital

    calls: list[dict] = []
    responses = [
        utils.FetchResult(
            url="", status=200, body="<div class='item_ep'>", via="httpx", elapsed=0.0
        ),
        utils.FetchResult(url="", status=404, body="", via="httpx", elapsed=0.0, error="404"),
    ]

    def fake_fetch(url, **kwargs):
        calls.append({"url": url, **kwargs})
        return responses[len(calls) - 1]

    monkeypatch.setattr(animesdigital, "fetch_html", fake_fetch)

    all_anime = animesdigital.AnimesDigital()._collect_slug_results("One Piece")

    assert len(calls) == 2
    assert calls[0]["url"].endswith("/anime/a/one-piece?odr=1")
    assert calls[1]["url"].endswith("/anime/a/one-piece-dublado?odr=1")
    for call in calls:
        assert call["marker"] == animesdigital.EPISODE_CARD_MARKER
        assert call["headers"] is animesdigital.BROWSER_HEADERS
        assert call["timeout"] == animesdigital.REQUEST_TIMEOUT
        assert call["browser_for"] is animesdigital._should_open_browser_for_slug

    merged = all_anime["One Piece"]
    assert merged["legendado"] == calls[0]["url"]
    assert merged["dublado"] is None
