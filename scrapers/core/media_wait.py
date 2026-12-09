"""Event-driven waiting for media URLs exposed by a Selenium page.

Some players only publish the real media URL after a Cloudflare challenge and
the player bootstrap finish. Polling the page for that URL lets callers stop as
soon as it appears instead of paying a fixed sleep, while still enforcing a
hard deadline when the URL never shows up (bot placeholder).
"""

import re
import time
from typing import Any

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By

# Loaded resources and <video>/<source> elements are the two places a player
# publishes the URL it will actually play.
_DOCUMENT_MEDIA_SCRIPT = """
try {
    var urls = performance.getEntriesByType('resource').map(function(e){ return e.name; });
    document.querySelectorAll('video, source').forEach(function(el) {
        if (el.src) urls.push(el.src);
        if (el.currentSrc) urls.push(el.currentSrc);
    });
    return urls;
} catch (e) { return []; }
"""


def _raw_driver(driver: Any) -> Any:
    """Return the underlying Selenium driver for a wrapper or a raw handle.

    Args:
        driver: A raw Selenium driver or ``SeleniumWebDriver`` wrapper.

    Returns:
        The raw Selenium driver.
    """
    return getattr(driver, "driver", driver)


def is_media_candidate(url: str, regex: re.Pattern[str], exclude: tuple[str, ...] = ()) -> bool:
    """Tell whether a URL looks like the real media source.

    Args:
        url: Candidate URL collected from the page.
        regex: Pattern the URL must match.
        exclude: Substrings that mark placeholder URLs (e.g. ``pro.mp4``).

    Returns:
        ``True`` when the URL matches and contains no excluded substring.
    """
    if not url or any(token in url for token in exclude):
        return False
    return regex.search(url) is not None


def _document_urls(raw: Any) -> list[str]:
    """Collect resource and media element URLs from the current document."""
    try:
        result = raw.execute_script(_DOCUMENT_MEDIA_SCRIPT)
    except WebDriverException:
        return []
    if not result:
        return []
    return [str(url) for url in result if url]


def _collect_from_current_document(raw: Any, urls: list[str], depth: int, max_depth: int) -> None:
    """Append URLs from the current document and, recursively, its iframes.

    The caller is expected to have switched to the top-level document once;
    this helper only moves down and back up through frames.
    """
    urls.extend(_document_urls(raw))
    if depth >= max_depth:
        return
    try:
        frames = list(raw.find_elements(By.CSS_SELECTOR, "iframe"))
    except WebDriverException:
        return
    for frame in frames:
        try:
            raw.switch_to.frame(frame)
        except WebDriverException:
            continue
        try:
            _collect_from_current_document(raw, urls, depth + 1, max_depth)
        finally:
            try:
                raw.switch_to.parent_frame()
            except WebDriverException:
                pass


def collect_frame_urls(driver: Any, max_depth: int = 1) -> list[str]:
    """Collect resource and media URLs from a page and its nested iframes.

    Args:
        driver: A raw Selenium driver or ``SeleniumWebDriver`` wrapper.
        max_depth: How many iframe levels to descend into.

    Returns:
        Every URL found in the traversed documents. Frames that detach during
        traversal are skipped instead of aborting the collection.
    """
    raw = _raw_driver(driver)
    urls: list[str] = []
    try:
        raw.switch_to.default_content()
    except WebDriverException:
        return urls
    _collect_from_current_document(raw, urls, 0, max_depth)
    return urls


def wait_for_media_url(
    driver: Any,
    pattern: str | re.Pattern[str],
    *,
    timeout: float = 20.0,
    poll: float = 0.5,
    exclude: tuple[str, ...] = ("pro.mp4",),
    event: Any = None,
) -> tuple[str | None, float]:
    """Wait until the page exposes a media URL matching ``pattern``.

    Args:
        driver: A raw Selenium driver or ``SeleniumWebDriver`` wrapper.
        pattern: Regex (or string regex) the media URL must match.
        timeout: Hard deadline in seconds.
        poll: Seconds to sleep between collection attempts.
        exclude: Substrings that mark placeholder URLs.
        event: Optional threading event; when set, the wait aborts.

    Returns:
        A tuple of the first matching URL (or ``None`` on timeout) and the
        elapsed seconds.
    """
    regex = re.compile(pattern) if isinstance(pattern, str) else pattern
    started = time.monotonic()
    deadline = started + timeout
    while True:
        if event is not None and event.is_set():
            return None, time.monotonic() - started
        for url in collect_frame_urls(driver):
            if is_media_candidate(url, regex, exclude):
                return url, time.monotonic() - started
        now = time.monotonic()
        if now >= deadline:
            return None, now - started
        time.sleep(min(poll, deadline - now))
