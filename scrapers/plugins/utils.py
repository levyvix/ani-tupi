import atexit
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

import httpx
from scrapers.core.search_deadline import (
    SearchDeadlineExceeded,
    bounded_timeout,
    remaining_search_time,
    sleep_with_search_deadline,
)
from utils.logging import get_logger

logger = get_logger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0",
    "Accept-Language": "pt-BR,pt;q=0.9",
}

_shared_http_client: httpx.Client | None = None
_shared_http_client_lock = threading.Lock()


def get_shared_http_client() -> httpx.Client:
    """Return the process-wide pooled client used by multi-request scrapers."""
    global _shared_http_client
    if _shared_http_client is None:
        with _shared_http_client_lock:
            if _shared_http_client is None:
                from models.config import settings

                performance = settings.performance
                _shared_http_client = httpx.Client(
                    limits=httpx.Limits(
                        max_connections=performance.http_pool_maxsize,
                        max_keepalive_connections=min(
                            performance.http_pool_connections,
                            performance.http_pool_maxsize,
                        ),
                    )
                )
                atexit.register(_shared_http_client.close)
    return _shared_http_client


class CloudflareChallengeError(httpx.HTTPStatusError):
    """Raised when Cloudflare requires an interactive browser challenge."""


def _raise_for_cloudflare_challenge(response: httpx.Response, method: str, url: str) -> None:
    if response.status_code != 403:
        return
    if response.headers.get("cf-mitigated", "").lower() != "challenge":
        return

    try:
        request = response.request
    except RuntimeError:
        request = httpx.Request(method, url)

    raise CloudflareChallengeError(
        f"Automated access to {url} requires a browser challenge from Cloudflare",
        request=request,
        response=response,
    )


def log_scraper_http_failure(
    logger, plugin_name: str, operation: str, error: httpx.HTTPError
) -> None:
    """Log Cloudflare denials visibly while keeping transient HTTP errors debug-only."""
    response = getattr(error, "response", None)
    headers = response.headers if response is not None else {}
    is_cloudflare_denial = (
        response is not None
        and response.status_code == 403
        and (
            "cloudflare" in headers.get("server", "").lower()
            or "cf-ray" in headers
            or "cf-mitigated" in headers
        )
    )

    if is_cloudflare_denial:
        logger.warning(
            f"{plugin_name} {operation} was denied by Cloudflare (HTTP 403); "
            "the source is unavailable from this network"
        )
        return

    logger.debug(f"{plugin_name} {operation} failed: {error}")


def http_request_with_retry(
    method: str,
    url: str,
    *,
    headers: dict | None = None,
    json: dict | None = None,
    data: bytes | str | None = None,
    params: dict | None = None,
    timeout: float = 30,
    follow_redirects: bool = True,
    max_retries: int = 3,
    backoff_base: float = 0.5,
    expected_status_codes: set[int] | None = None,
    client: httpx.Client | None = None,
    use_shared_client: bool = True,
) -> httpx.Response:
    """Perform an HTTP request with retry/backoff for transient failures.

    Retries on rate limiting (HTTP 429), server errors (>= 500), timeouts,
    and transport/connection errors. For a 429 response the ``Retry-After``
    header is honored when present; otherwise exponential backoff is used.
    Other 4xx errors (except 429) raise immediately without retrying.

    When no ``client`` is supplied, the process-wide pooled client from
    :func:`get_shared_http_client` is used by default so sequential requests
    reuse connections. Pass ``use_shared_client=False`` for an isolated,
    non-pooled ``httpx.request``.

    Args:
        method: HTTP method (GET, POST, HEAD, PUT, DELETE, PATCH).
        url: The URL to request.
        headers: Optional request headers.
        json: Optional JSON payload (for POST, PUT, PATCH).
        data: Optional request body (bytes or str).
        params: Optional query parameters.
        timeout: Per-request timeout in seconds.
        follow_redirects: Whether to follow redirects.
        max_retries: Maximum number of retry attempts after the first request.
        backoff_base: Base seconds for exponential backoff.
        expected_status_codes: Additional response status codes to return without
            calling ``raise_for_status``. Useful when the caller needs to inspect a
            redirect response directly.
        client: Optional ``httpx.Client`` to use (takes precedence over the pool).
        use_shared_client: Use the shared pooled client when ``client`` is None.
            Set to ``False`` to force an isolated ``httpx.request`` call.

    Returns:
        The successful ``httpx.Response`` (status verified via raise_for_status).
    """

    def _do_request() -> httpx.Response:
        request_timeout = bounded_timeout(timeout)
        active_client = client
        if active_client is None and use_shared_client:
            active_client = get_shared_http_client()
        if active_client is not None:
            return active_client.request(
                method,
                url,
                headers=headers,
                json=json,
                data=data,
                params=params,
                timeout=request_timeout,
                follow_redirects=follow_redirects,
            )
        return httpx.request(
            method,
            url,
            headers=headers,
            json=json,
            data=data,
            params=params,
            timeout=request_timeout,
            follow_redirects=follow_redirects,
        )

    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            response = _do_request()
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt >= max_retries:
                raise
            delay = backoff_base * 2**attempt
            logger.debug(
                f"http_request_with_retry retry {attempt + 1}/{max_retries} for {method} {url} "
                f"(reason: {type(exc).__name__}), sleeping {delay:.2f}s"
            )
            sleep_with_search_deadline(delay)
            continue

        _raise_for_cloudflare_challenge(response, method, url)

        status = getattr(response, "status_code", None)
        if isinstance(status, int) and (status == 429 or status >= 500):
            last_exc = None
            if attempt >= max_retries:
                response.raise_for_status()
                return response
            if status == 429 and (retry_after := response.headers.get("Retry-After")):
                try:
                    delay = float(retry_after)
                except ValueError:
                    delay = backoff_base * 2**attempt
            else:
                delay = backoff_base * 2**attempt
            logger.debug(
                f"http_request_with_retry retry {attempt + 1}/{max_retries} for {method} {url} "
                f"(reason: HTTP {status}), sleeping {delay:.2f}s"
            )
            sleep_with_search_deadline(delay)
            continue

        if status in (expected_status_codes or set()):
            return response

        response.raise_for_status()
        return response

    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"http_request_with_retry exhausted retries for {method} {url}")


def http_get_with_retry(
    url: str,
    *,
    headers: dict | None = None,
    timeout: float = 30,
    follow_redirects: bool = True,
    max_retries: int = 3,
    backoff_base: float = 0.5,
    client: httpx.Client | None = None,
    use_shared_client: bool = True,
) -> httpx.Response:
    """Perform an HTTP GET with retry/backoff for transient failures.

    This is a convenience wrapper around http_request_with_retry for GET requests.
    See http_request_with_retry for details on retry behavior.

    Args:
        url: The URL to fetch.
        headers: Optional request headers.
        timeout: Per-request timeout in seconds.
        follow_redirects: Whether to follow redirects.
        max_retries: Maximum number of retry attempts after the first request.
        backoff_base: Base seconds for exponential backoff.
        client: Optional ``httpx.Client`` to use (mainly for testability).
        use_shared_client: Use the shared pooled client when ``client`` is None.

    Returns:
        The successful ``httpx.Response`` (status verified via raise_for_status).
    """
    return http_request_with_retry(
        "GET",
        url,
        headers=headers,
        timeout=timeout,
        follow_redirects=follow_redirects,
        max_retries=max_retries,
        backoff_base=backoff_base,
        client=client,
        use_shared_client=use_shared_client,
    )


@dataclass(frozen=True)
class FetchResult:
    """Outcome of a content-validated HTML fetch.

    Attributes:
        url: The URL that was requested.
        status: HTTP status from the HTTP rung, or ``None`` when unknown (the
            Selenium rung does not expose one).
        body: HTML body returned by the last successful rung, or ``""``.
        via: Rung that produced the result (``"httpx"`` or ``"selenium"``).
        elapsed: Total wall-clock seconds spent fetching.
        error: Reason the result is unusable, or ``None`` on success.
        attempts: One ``"<via>:<reason>"`` entry per rung that was tried.
    """

    url: str
    status: int | None
    body: str
    via: str
    elapsed: float
    error: str | None = None
    attempts: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """Whether the fetch produced a usable, non-empty body without errors."""
        return self.error is None and bool(self.body)


def fetch_html(
    url: str,
    *,
    marker: str | None = None,
    headers: dict | None = None,
    timeout: float = 30,
    browser_for: Callable[[FetchResult], bool] | None = None,
) -> FetchResult:
    """Fetch an HTML page, validating it by content before paying for a browser.

    The cheap rung is a pooled HTTP GET. A response is accepted only when its
    body is non-empty and, when ``marker`` is given, the marker appears in the
    body — status alone is not trusted. If that rung misses, a Selenium browser
    is launched as fallback. HTTP and browser failures are reported through the
    returned :class:`FetchResult`; only cooperative search-deadline errors and
    invalid URLs propagate.

    Args:
        url: The URL to fetch.
        marker: Optional substring that must appear in the body to accept it.
        headers: Request headers for the HTTP rung (defaults to
            ``DEFAULT_HEADERS``).
        timeout: Per-request timeout in seconds.
        browser_for: Optional predicate receiving the HTTP failure; returning
            ``False`` ends the fetch without launching a browser (for example
            on a definitive 404). Defaults to always falling back.

    Returns:
        The first successful ``FetchResult``, or the last failure when every
        rung fails (``ok`` is ``False`` and ``attempts`` lists each reason).
    """
    started = time.perf_counter()
    attempts: list[str] = []

    try:
        response = http_get_with_retry(
            url,
            headers=headers or DEFAULT_HEADERS,
            timeout=timeout,
            client=get_shared_http_client(),
        )
        body = response.text or ""
        if not body:
            reason = "empty_body"
        elif marker is not None and marker not in body:
            reason = "marker_missing"
        else:
            attempts.append(f"httpx:{response.status_code}")
            return FetchResult(
                url=url,
                status=response.status_code,
                body=body,
                via="httpx",
                elapsed=time.perf_counter() - started,
                attempts=tuple(attempts),
            )
        httpx_failure = FetchResult(
            url=url,
            status=response.status_code,
            body=body,
            via="httpx",
            elapsed=time.perf_counter() - started,
            error=reason,
        )
    except httpx.HTTPStatusError as exc:
        reason = str(exc.response.status_code)
        httpx_failure = FetchResult(
            url=url,
            status=exc.response.status_code,
            body="",
            via="httpx",
            elapsed=time.perf_counter() - started,
            error=reason,
        )
    except httpx.HTTPError as exc:
        reason = type(exc).__name__
        httpx_failure = FetchResult(
            url=url,
            status=None,
            body="",
            via="httpx",
            elapsed=time.perf_counter() - started,
            error=reason,
        )
    attempts.append(f"httpx:{httpx_failure.error}")

    if browser_for is not None and not browser_for(httpx_failure):
        return replace(httpx_failure, attempts=tuple(attempts))

    # Raises SearchDeadlineExceeded when the search budget is already spent.
    remaining_search_time()

    reason = "unknown"
    try:
        from scrapers.core.selenium_driver import SeleniumWebDriver

        with SeleniumWebDriver() as driver:
            tree = driver.fetch(url)
        body = str(tree)
        if not body:
            reason = "empty_body"
        elif marker is not None and marker not in body:
            reason = "marker_missing"
        else:
            attempts.append("selenium:200")
            return FetchResult(
                url=url,
                status=None,
                body=body,
                via="selenium",
                elapsed=time.perf_counter() - started,
                attempts=tuple(attempts),
            )
    except SearchDeadlineExceeded:
        raise
    except Exception as exc:
        from scrapers.core.selenium_driver import SeleniumUnavailableError

        if isinstance(exc, SeleniumUnavailableError):
            raise
        logger.debug(
            "Selenium fetch failed for %s: %r",
            url,
            exc,
            exc_info=True,
        )
        body = ""
        reason = type(exc).__name__

    attempts.append(f"selenium:{reason}")
    return FetchResult(
        url=url,
        status=None,
        body=body,
        via="selenium",
        elapsed=time.perf_counter() - started,
        error=reason,
        attempts=tuple(attempts),
    )


def http_head_with_fallback(
    url: str,
    *,
    headers: dict | None = None,
    timeout: float = 5,
    fallback_to_get: bool = True,
    follow_redirects: bool = True,
    max_retries: int = 3,
    backoff_base: float = 0.5,
    client: httpx.Client | None = None,
    use_shared_client: bool = True,
) -> httpx.Response:
    """Perform an HTTP HEAD with fallback to GET for CDN rejections.

    Useful for checking URL validity/headers when some CDNs reject HEAD requests.
    First attempts HEAD; if that fails with 403/405, falls back to GET with
    Range header to minimize bandwidth.

    Args:
        url: The URL to check.
        headers: Optional request headers.
        timeout: Per-request timeout in seconds.
        fallback_to_get: If True and HEAD fails with 403/405, try GET.
        follow_redirects: Whether to follow redirects.
        max_retries: Maximum number of retry attempts.
        backoff_base: Base seconds for exponential backoff.
        client: Optional ``httpx.Client`` to use.
        use_shared_client: Use the shared pooled client when ``client`` is None.

    Returns:
        The ``httpx.Response`` from HEAD or fallback GET (status verified).
    """
    try:
        return http_request_with_retry(
            "HEAD",
            url,
            headers=headers,
            timeout=timeout,
            follow_redirects=follow_redirects,
            max_retries=max_retries,
            backoff_base=backoff_base,
            client=client,
            use_shared_client=use_shared_client,
        )
    except CloudflareChallengeError:
        raise
    except httpx.HTTPStatusError as exc:
        if fallback_to_get and exc.response.status_code in (403, 405):
            logger.debug(f"HEAD failed with {exc.response.status_code} for {url}, trying GET...")
            fallback_headers = dict(headers) if headers else {}
            fallback_headers["Range"] = "bytes=0-1"
            return http_get_with_retry(
                url,
                headers=fallback_headers,
                timeout=timeout,
                follow_redirects=follow_redirects,
                max_retries=max_retries,
                backoff_base=backoff_base,
                client=client,
                use_shared_client=use_shared_client,
            )
        raise


def append_player_source(container: list, source: str) -> bool:
    """Append a candidate playback URL, skipping duplicates."""
    if source in container:
        return False
    container.append(source)
    return True


def store_player_source(container: list, event, source: str) -> bool:
    """Append a candidate playback URL.

    ``event`` is kept for plugin API compatibility; extraction no longer
    stops after the first URL so playback can try every candidate in order.
    """
    _ = event
    return append_player_source(container, source)


def extract_anivideo_hls(html: str) -> str | None:
    """Extract the direct HLS URL from an anivideo videohls.php `d=` parameter."""
    from urllib.parse import unquote

    match = re.search(r"https://api\.anivideo\.net/videohls\.php\?d=([^\"'<>&\s]+)", html)
    if not match:
        return None
    base = unquote(match.group(1).split("&")[0])
    if base.endswith(".m3u8"):
        return base
    if base.endswith(".mp4"):
        return f"{base}/index.m3u8"
    return base


def load_plugin(plugin_cls, register) -> None:
    """Register an anime plugin with the caller-supplied registration callback."""
    register(plugin_cls())
