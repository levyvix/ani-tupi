"""Offline tests for the event-driven media URL wait."""

import re
from unittest.mock import MagicMock

import pytest
from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By

from scrapers.core import media_wait
from scrapers.core.media_wait import (
    collect_frame_urls,
    is_media_candidate,
    wait_for_media_url,
)

GOOGLEVIDEO_URL = "https://rr1---sn.googlevideo.com/videoplayback?id=abc"
PREVIEW_URL = "https://cdn.example/preview.m3u8"


class FakeFrame:
    """A document with its own playlist, resource URLs and nested iframes."""

    def __init__(
        self,
        urls: list[str] | None = None,
        playlist: list[str] | None = None,
        frames: list["FakeFrame"] | None = None,
    ):
        self.urls = list(urls or [])
        self.playlist = list(playlist or [])
        self.frames = list(frames or [])


class FakeSwitchTo:
    """Duck-typed ``driver.switch_to`` that tracks the current document."""

    def __init__(self, driver: "FakeDriver"):
        self._driver = driver

    def default_content(self) -> None:
        self._driver.default_content_calls += 1
        self._driver.current = self._driver.root
        self._driver.stack.clear()

    def frame(self, frame: FakeFrame) -> None:
        self._driver.frame_switches.append(frame)
        self._driver.stack.append(self._driver.current)
        self._driver.current = frame

    def parent_frame(self) -> None:
        self._driver.current = self._driver.stack.pop()


class FakeDriver:
    """Minimal Selenium driver exposing only what ``media_wait`` uses."""

    def __init__(self, root: FakeFrame, responses: list[list[str]] | None = None):
        self.root = root
        self.current = root
        self.stack: list[FakeFrame] = []
        self.switch_to = FakeSwitchTo(self)
        self.default_content_calls = 0
        self.frame_switches: list[FakeFrame] = []
        self.script_calls = 0
        self.scripts: list[str] = []
        self.responses = list(responses or [])
        self.clock: list[float] | None = None
        self.resource_cost = 0.0

    def find_elements(self, by: str, selector: str) -> list[FakeFrame]:
        assert by == By.CSS_SELECTOR
        assert selector == "iframe"
        return list(self.current.frames)

    def execute_script(self, script: str) -> list[str]:
        self.script_calls += 1
        if "jwplayer" in script:
            self.scripts.append("jwplayer")
            return list(self.current.playlist)
        self.scripts.append("resource")
        if self.clock is not None:
            self.clock[0] += self.resource_cost
        if self.responses:
            return self.responses.pop(0)
        return list(self.current.urls)


@pytest.fixture
def fake_clock(monkeypatch):
    """Replace the module clock so waits never sleep for real."""
    now = [100.0]
    sleeps: list[float] = []

    def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        now[0] += delay

    monkeypatch.setattr(media_wait.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(media_wait.time, "sleep", fake_sleep)
    return now, sleeps


def test_is_media_candidate_matches_and_skips_placeholders():
    regex = re.compile(r"(googlevideo\.com|\.m3u8)")

    assert is_media_candidate(GOOGLEVIDEO_URL, regex)
    assert is_media_candidate("https://cdn.example/live/index.m3u8", regex)
    assert not is_media_candidate("https://cdn.example/pro.mp4", regex, ("pro.mp4",))
    assert not is_media_candidate("https://cdn.example/poster.jpg", regex)


def test_wait_returns_as_soon_as_the_url_appears(fake_clock):
    driver = FakeDriver(FakeFrame([GOOGLEVIDEO_URL]))

    url, elapsed = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", timeout=20)

    assert url == GOOGLEVIDEO_URL
    assert elapsed == 0.0
    assert driver.script_calls == 2
    assert driver.scripts == ["jwplayer", "resource"]
    assert driver.default_content_calls == 1


def test_wait_matches_a_url_inside_an_iframe():
    child = FakeFrame([GOOGLEVIDEO_URL])
    driver = FakeDriver(FakeFrame([], frames=[child]))

    url, _ = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", timeout=20)

    assert url == GOOGLEVIDEO_URL
    assert driver.frame_switches == [child]
    assert driver.current is driver.root


def test_wait_ignores_placeholder_and_keeps_polling(fake_clock):
    now, sleeps = fake_clock
    driver = FakeDriver(
        FakeFrame(),
        responses=[
            ["https://cdn.example/pro.mp4"],
            ["https://cdn.example/pro.mp4"],
            [GOOGLEVIDEO_URL],
        ],
    )

    url, elapsed = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", timeout=20)

    assert url == GOOGLEVIDEO_URL
    assert elapsed == 1.0
    assert driver.script_calls == 6
    assert sleeps == [0.5, 0.5]
    assert now[0] == 101.0


def test_wait_prefers_jwplayer_source_over_earlier_resource():
    child = FakeFrame(playlist=[GOOGLEVIDEO_URL])
    driver = FakeDriver(FakeFrame([PREVIEW_URL], frames=[child]))

    urls = collect_frame_urls(driver)
    url, _ = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", timeout=20)

    assert urls == [GOOGLEVIDEO_URL, PREVIEW_URL]
    assert url == GOOGLEVIDEO_URL
    assert driver.scripts[0] == "jwplayer"


def test_wait_times_out_at_the_deadline(fake_clock):
    now, sleeps = fake_clock
    driver = FakeDriver(FakeFrame())

    url, elapsed = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", timeout=2)

    assert url is None
    assert elapsed == 2.0
    assert now[0] == 102.0
    assert sum(sleeps) == 2.0
    assert max(sleeps) <= 0.5
    assert driver.script_calls == 8


def test_wait_stops_frame_traversal_at_the_deadline(fake_clock):
    now, _sleeps = fake_clock
    first = FakeFrame(["https://cdn.example/tracker.js"])
    second = FakeFrame(["https://cdn.example/tracker.js"])
    driver = FakeDriver(FakeFrame(frames=[first, second]))
    driver.clock = now
    driver.resource_cost = 1.0

    url, elapsed = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", timeout=2)

    assert url is None
    assert elapsed == 2.0
    assert driver.frame_switches == [first]
    assert driver.script_calls == 4


def test_wait_aborts_immediately_when_event_is_set(fake_clock):
    now, sleeps = fake_clock
    event = MagicMock()
    event.is_set.return_value = True
    driver = FakeDriver(FakeFrame([GOOGLEVIDEO_URL]))

    url, elapsed = wait_for_media_url(driver, r"(googlevideo\.com|\.m3u8)", event=event)

    assert url is None
    assert elapsed == 0.0
    assert driver.script_calls == 0
    assert driver.default_content_calls == 0
    assert sleeps == []
    assert now[0] == 100.0


def test_collect_frame_urls_switches_to_default_content_once():
    child = FakeFrame(["https://cdn.example/child.js"])
    driver = FakeDriver(FakeFrame(["https://cdn.example/root.js"], frames=[child]))

    urls = collect_frame_urls(driver)

    assert urls == ["https://cdn.example/root.js", "https://cdn.example/child.js"]
    assert driver.default_content_calls == 1
    assert driver.current is driver.root


class FlakySwitchTo(FakeSwitchTo):
    """``parent_frame`` that fails once, as if the frame had detached."""

    def __init__(self, driver: "FakeDriver"):
        super().__init__(driver)
        self.failures = 1

    def parent_frame(self) -> None:
        if self.failures:
            self.failures -= 1
            raise WebDriverException("frame detached")
        super().parent_frame()


def test_collect_frame_urls_recovers_when_parent_frame_detaches():
    child = FakeFrame(["https://cdn.example/child.js"])
    driver = FakeDriver(FakeFrame(["https://cdn.example/root.js"], frames=[child]))
    driver.switch_to = FlakySwitchTo(driver)

    urls = collect_frame_urls(driver)

    assert urls == ["https://cdn.example/root.js", "https://cdn.example/child.js"]
    assert driver.default_content_calls == 2
    assert driver.current is driver.root
