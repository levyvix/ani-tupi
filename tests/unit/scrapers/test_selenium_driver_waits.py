"""Selenium navigation only sleeps when a challenge is actually rendered."""

from unittest.mock import MagicMock, patch

from scrapers.core import selenium_driver
from scrapers.core.selenium_driver import SeleniumWebDriver


def _make_driver(handle):
    with patch("scrapers.core.selenium_driver.webdriver.Chrome", return_value=handle):
        return SeleniumWebDriver()


def test_fetch_does_not_sleep_without_challenge(monkeypatch):
    handle = MagicMock()
    handle.title = "Example"
    handle.page_source = "<html><body>ready</body></html>"
    driver = _make_driver(handle)
    sleep = MagicMock()
    monkeypatch.setattr(selenium_driver, "sleep_with_search_deadline", sleep)

    page = driver.fetch("https://example.test")

    assert page.body is not None
    sleep.assert_not_called()


def test_fetch_still_waits_while_challenge_is_visible(monkeypatch):
    handle = MagicMock()
    handle.title = "Just a moment..."
    handle.page_source = "cf-turnstile"
    driver = _make_driver(handle)

    def clear_challenge(_delay):
        handle.title = "Example"
        handle.page_source = "<html><body>ready</body></html>"

    sleep = MagicMock(side_effect=clear_challenge)
    monkeypatch.setattr(selenium_driver, "sleep_with_search_deadline", sleep)

    page = driver.fetch("https://example.test")

    assert page.body is not None
    sleep.assert_called_once()


def test_fetch_json_referer_does_not_sleep_without_challenge(monkeypatch):
    handle = MagicMock()
    handle.title = "Example"
    handle.page_source = "<html><body>ready</body></html>"
    handle.execute_async_script.return_value = {"status": 200, "text": '{"ok":true}'}
    driver = _make_driver(handle)
    sleep = MagicMock()
    monkeypatch.setattr(selenium_driver, "sleep_with_search_deadline", sleep)

    result = driver.fetch_json("https://example.test/api", referer="https://example.test")

    assert result == {"ok": True}
    sleep.assert_not_called()
