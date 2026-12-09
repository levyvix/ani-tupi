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

# The player playlist is the most reliable source: it is what jwplayer will
# actually play. performance entries and <video>/<source> elements are only a
# fallback, since they can include previews or ads that load first.
_JWPLAYER_SCRIPT = """
try {
    var pl = jwplayer().getPlaylist();
    if (pl && pl[0] && pl[0].sources)
        return pl[0].sources.map(function(s){ return s.file; });
} catch (e) { return null; }
return null;
"""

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


def _expired(deadline: float | None) -> bool:
    """Tell whether a monotonic deadline has passed."""
    return deadline is not None and time.monotonic() >= deadline


def _script_urls(raw: Any, script: str) -> list[str]:
    """Run a URL-collecting script on the current document."""
    try:
        result = raw.execute_script(script)
    except WebDriverException:
        return []
    if not result:
        return []
    return [str(url) for url in result if url]


def _collect_from_current_document(
    raw: Any,
    playlists: list[str],
    resources: list[str],
    depth: int,
    max_depth: int,
    deadline: float | None,
) -> None:
    """Append playlist and resource URLs from the current document and iframes.

    The caller is expected to have switched to the top-level document once;
    this helper only moves down and back up through frames. The deadline is
    re-checked before each frame probe so a slow tree walk cannot overrun it.
    """
    if _expired(deadline):
        return
    playlists.extend(_script_urls(raw, _JWPLAYER_SCRIPT))
    if _expired(deadline):
        return
    resources.extend(_script_urls(raw, _DOCUMENT_MEDIA_SCRIPT))
    if depth >= max_depth:
        return
    try:
        frames = list(raw.find_elements(By.CSS_SELECTOR, "iframe"))
    except WebDriverException:
        return
    for frame in frames:
        if _expired(deadline):
            return
        try:
            raw.switch_to.frame(frame)
        except WebDriverException:
            continue
        try:
            _collect_from_current_document(
                raw, playlists, resources, depth + 1, max_depth, deadline
            )
        finally:
            try:
                raw.switch_to.parent_frame()
            except WebDriverException:
                # A detached frame can leave the context inside it; go back to
                # the top-level document so the next poll starts clean.
                try:
                    raw.switch_to.default_content()
                except WebDriverException:
                    pass


def collect_frame_urls(driver: Any, max_depth: int = 1, deadline: float | None = None) -> list[str]:
    """Collect media URLs from a page and its nested iframes.

    Playlist URLs are returned before performance/resource URLs, so a preview
    or ad that loads first cannot win over the source jwplayer will play.

    Args:
        driver: A raw Selenium driver or ``SeleniumWebDriver`` wrapper.
        max_depth: How many iframe levels to descend into.
        deadline: Optional monotonic deadline; traversal stops once it passes.

    Returns:
        Every URL found in the traversed documents, playlist URLs first. Frames
        that detach during traversal are skipped instead of aborting collection.
    """
    raw = _raw_driver(driver)
    playlists: list[str] = []
    resources: list[str] = []
    try:
        raw.switch_to.default_content()
    except WebDriverException:
        return []
    _collect_from_current_document(raw, playlists, resources, 0, max_depth, deadline)
    return playlists + resources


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
    while time.monotonic() < deadline:
        if event is not None and event.is_set():
            return None, time.monotonic() - started
        for url in collect_frame_urls(driver, deadline=deadline):
            if is_media_candidate(url, regex, exclude):
                return url, time.monotonic() - started
        now = time.monotonic()
        if now >= deadline:
            break
        time.sleep(min(poll, deadline - now))
    return None, time.monotonic() - started
