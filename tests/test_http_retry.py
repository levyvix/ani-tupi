"""Tests for the http_*_with_retry helpers in scrapers.plugins.utils."""

from types import SimpleNamespace

import httpx
import pytest

from scrapers.plugins import utils
from scrapers.core import search_deadline
from scrapers.plugins.utils import (
    CloudflareChallengeError,
    http_get_with_retry,
    http_request_with_retry,
    http_head_with_fallback,
    log_scraper_http_failure,
)
from scrapers.core.search_deadline import SearchDeadlineExceeded, use_search_deadline


class _Resp:
    """Minimal fake httpx.Response for retry tests."""

    def __init__(self, status_code=200, headers=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = "ok"

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.test")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}", request=request, response=response
            )


@pytest.fixture
def no_sleep(monkeypatch):
    """Patch time.sleep so tests are fast, recording the delays requested."""
    slept: list[float] = []
    monkeypatch.setattr(search_deadline, "sleep", lambda d: slept.append(d))
    return slept


def _patch_request(monkeypatch, responses):
    """Patch the shared pooled client to yield the response/exception sequence."""
    calls = {"count": 0, "args": []}
    it = iter(responses)

    def fake_request(method, url, **kwargs):
        calls["count"] += 1
        calls["args"].append(
            {
                "method": method,
                "url": url,
                "headers": kwargs.get("headers"),
                "timeout": kwargs.get("timeout"),
                "follow_redirects": kwargs.get("follow_redirects"),
            }
        )
        item = next(it)
        if isinstance(item, Exception):
            raise item
        return item

    fake_client = SimpleNamespace(request=fake_request)
    monkeypatch.setattr(utils, "get_shared_http_client", lambda: fake_client)
    monkeypatch.setattr(
        utils.httpx,
        "request",
        lambda *_args, **_kwargs: pytest.fail("default requests must use the shared client"),
    )
    return calls


def test_success_first_try_no_retry(monkeypatch, no_sleep):
    calls = _patch_request(monkeypatch, [_Resp(200)])

    resp = http_get_with_retry("https://example.test", headers={"X": "1"}, timeout=15)

    assert resp.status_code == 200
    assert calls["count"] == 1
    assert no_sleep == []
    assert calls["args"][0]["headers"] == {"X": "1"}
    assert calls["args"][0]["timeout"] == 15
    assert calls["args"][0]["follow_redirects"] is True


def test_request_timeout_is_bounded_by_remaining_search_time(monkeypatch, no_sleep):
    calls = _patch_request(monkeypatch, [_Resp(200)])
    monkeypatch.setattr(search_deadline, "monotonic", lambda: 10.0)

    with use_search_deadline(12.5):
        response = http_get_with_retry("https://example.test", timeout=20)

    assert response.status_code == 200
    assert calls["args"][0]["timeout"] == 2.5


def test_retry_backoff_is_cut_short_when_deadline_would_expire(monkeypatch):
    now = [10.0]
    slept = []
    monkeypatch.setattr(search_deadline, "monotonic", lambda: now[0])

    def record_sleep(delay):
        slept.append(delay)
        now[0] += delay

    monkeypatch.setattr(search_deadline, "sleep", record_sleep)
    calls = _patch_request(monkeypatch, [_Resp(503), _Resp(200)])

    with use_search_deadline(10.25), pytest.raises(SearchDeadlineExceeded):
        http_get_with_retry("https://example.test", backoff_base=0.5)

    assert calls["count"] == 1
    assert slept == [0.25]


def test_429_with_retry_after_then_success(monkeypatch, no_sleep):
    calls = _patch_request(
        monkeypatch,
        [_Resp(429, headers={"Retry-After": "2"}), _Resp(200)],
    )

    resp = http_get_with_retry("https://example.test")

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert no_sleep == [2.0]


def test_429_without_retry_after_uses_backoff(monkeypatch, no_sleep):
    calls = _patch_request(monkeypatch, [_Resp(429), _Resp(200)])

    resp = http_get_with_retry("https://example.test", backoff_base=0.5)

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert no_sleep == [0.5]


def test_repeated_429_raises_after_max_retries(monkeypatch, no_sleep):
    calls = _patch_request(monkeypatch, [_Resp(429)] * 4)

    with pytest.raises(httpx.HTTPStatusError):
        http_get_with_retry("https://example.test", max_retries=3)

    assert calls["count"] == 4
    assert len(no_sleep) == 3


def test_repeated_timeout_raises_after_max_retries(monkeypatch, no_sleep):
    calls = _patch_request(
        monkeypatch,
        [httpx.TimeoutException("timeout")] * 4,
    )

    with pytest.raises(httpx.TimeoutException):
        http_get_with_retry("https://example.test", max_retries=3)

    assert calls["count"] == 4
    assert len(no_sleep) == 3


def test_timeout_then_success(monkeypatch, no_sleep):
    calls = _patch_request(
        monkeypatch,
        [httpx.ConnectError("boom"), _Resp(200)],
    )

    resp = http_get_with_retry("https://example.test", backoff_base=0.5)

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert no_sleep == [0.5]


def test_5xx_then_success(monkeypatch, no_sleep):
    calls = _patch_request(monkeypatch, [_Resp(503), _Resp(200)])

    resp = http_get_with_retry("https://example.test", backoff_base=0.5)

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert no_sleep == [0.5]


def test_404_raises_immediately_no_retry(monkeypatch, no_sleep):
    calls = _patch_request(monkeypatch, [_Resp(404)])

    with pytest.raises(httpx.HTTPStatusError):
        http_get_with_retry("https://example.test")

    assert calls["count"] == 1
    assert no_sleep == []


def test_expected_redirect_status_is_returned_for_location_inspection(monkeypatch):
    calls = _patch_request(
        monkeypatch, [_Resp(302, headers={"Location": "https://cdn.test/v.mp4"})]
    )

    response = http_request_with_retry(
        "GET",
        "https://redirector.test/video",
        follow_redirects=False,
        expected_status_codes={302},
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "https://cdn.test/v.mp4"
    assert calls["count"] == 1


def test_cloudflare_challenge_raises_clear_error_without_retry(monkeypatch, no_sleep):
    request = httpx.Request("GET", "https://protected.example")
    response = httpx.Response(
        403,
        request=request,
        headers={"cf-mitigated": "challenge", "server": "cloudflare"},
    )
    calls = _patch_request(monkeypatch, [response])

    with pytest.raises(CloudflareChallengeError, match="requires a browser challenge"):
        http_get_with_retry("https://protected.example")

    assert calls["count"] == 1
    assert no_sleep == []


def test_cloudflare_403_is_logged_as_visible_source_block():
    request = httpx.Request("GET", "https://source.example")
    response = httpx.Response(
        403,
        request=request,
        headers={"server": "cloudflare", "cf-ray": "test-ray"},
    )
    error = httpx.HTTPStatusError("403 Forbidden", request=request, response=response)

    class CapturingLogger:
        warnings = []
        debug_messages = []

        def warning(self, message):
            self.warnings.append(message)

        def debug(self, message):
            self.debug_messages.append(message)

    logger = CapturingLogger()
    log_scraper_http_failure(logger, "Example", "search", error)

    assert logger.warnings == [
        "Example search was denied by Cloudflare (HTTP 403); "
        "the source is unavailable from this network"
    ]
    assert logger.debug_messages == []


def test_non_cloudflare_http_error_stays_debug_only():
    request = httpx.Request("GET", "https://source.example")
    response = httpx.Response(403, request=request)
    error = httpx.HTTPStatusError("403 Forbidden", request=request, response=response)

    class CapturingLogger:
        warnings = []
        debug_messages = []

        def warning(self, message):
            self.warnings.append(message)

        def debug(self, message):
            self.debug_messages.append(message)

    logger = CapturingLogger()
    log_scraper_http_failure(logger, "Example", "search", error)

    assert logger.warnings == []
    assert logger.debug_messages == ["Example search failed: 403 Forbidden"]


def test_default_uses_shared_http_client(monkeypatch):
    """Calls without a client reuse the process-wide pooled client."""
    response = _Resp(200)
    calls = []

    class FakeClient:
        def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return response

    shared_client = FakeClient()
    monkeypatch.setattr(utils, "get_shared_http_client", lambda: shared_client)
    monkeypatch.setattr(
        utils.httpx,
        "request",
        lambda *_args, **_kwargs: pytest.fail("must not open an isolated connection"),
    )

    result = http_get_with_retry("https://example.test", timeout=15)

    assert result is response
    assert len(calls) == 1
    assert calls[0][0] == "GET"
    assert calls[0][1] == "https://example.test"


def test_use_shared_client_false_uses_isolated_request(monkeypatch):
    """Explicit opt-out bypasses the pool and calls httpx.request directly."""
    response = _Resp(200)
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return response

    monkeypatch.setattr(
        utils,
        "get_shared_http_client",
        lambda: pytest.fail("opt-out must not acquire the shared client"),
    )
    monkeypatch.setattr(utils.httpx, "request", fake_request)

    result = http_get_with_retry("https://example.test", use_shared_client=False)

    assert result is response
    assert len(calls) == 1
    assert calls[0][0] == "GET"
    assert calls[0][1] == "https://example.test"


def test_explicit_client_takes_precedence_over_shared_pool(monkeypatch):
    """Injected client wins over the shared pool."""
    response = _Resp(200)
    calls = []

    class InjectedClient:
        def request(self, method, url, **kwargs):
            calls.append((method, url, kwargs))
            return response

    monkeypatch.setattr(
        utils,
        "get_shared_http_client",
        lambda: pytest.fail("injected client must not acquire the shared client"),
    )

    result = http_request_with_retry(
        "POST",
        "https://example.test/api",
        client=InjectedClient(),
    )

    assert result is response
    assert calls[0][0] == "POST"


def test_shared_client_limits_come_from_settings_performance(monkeypatch):
    """Pooled client connection limits still follow settings.performance."""
    captured = {}

    class FakeHttpxClient:
        def __init__(self, *, limits):
            captured["limits"] = limits

        def close(self):
            pass

    monkeypatch.setattr(utils, "_shared_http_client", None)
    monkeypatch.setattr(utils.httpx, "Client", FakeHttpxClient)
    monkeypatch.setattr(utils.atexit, "register", lambda _callback: None)
    monkeypatch.setattr(
        "models.config.settings",
        SimpleNamespace(
            performance=SimpleNamespace(http_pool_maxsize=30, http_pool_connections=12)
        ),
    )

    client = utils.get_shared_http_client()

    assert isinstance(client, FakeHttpxClient)
    assert captured["limits"].max_connections == 30
    assert captured["limits"].max_keepalive_connections == 12


# Tests for http_request_with_retry (POST support)


def test_post_request_success(monkeypatch):
    """Test POST request via http_request_with_retry."""
    calls = _patch_request(monkeypatch, [_Resp(200)])

    resp = http_request_with_retry(
        "POST",
        "https://example.test/api",
        json={"query": "test"},
        timeout=15,
    )

    assert resp.status_code == 200
    assert calls["count"] == 1
    assert calls["args"][0]["method"] == "POST"
    assert calls["args"][0]["timeout"] == 15


def test_post_request_429_retry(monkeypatch, no_sleep):
    """Test POST request retries on 429."""
    calls = _patch_request(
        monkeypatch,
        [_Resp(429), _Resp(200)],
    )

    resp = http_request_with_retry(
        "POST",
        "https://example.test/api",
        json={"query": "test"},
        backoff_base=0.5,
    )

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert len(no_sleep) == 1


def test_get_is_wrapper_around_request(monkeypatch):
    """Verify http_get_with_retry uses http_request_with_retry internally."""
    calls = _patch_request(monkeypatch, [_Resp(200)])

    resp = http_get_with_retry("https://example.test", headers={"X": "1"})

    assert resp.status_code == 200
    assert calls["count"] == 1
    assert calls["args"][0]["method"] == "GET"
    assert calls["args"][0]["headers"] == {"X": "1"}


# Tests for http_head_with_fallback


def _patch_request_for_head(monkeypatch, head_response, fallback_response=None):
    """Patch the shared pooled client to handle HEAD attempts and fallback GET."""
    calls = {"count": 0, "methods": []}
    it = iter([head_response] + ([fallback_response] if fallback_response else []))

    def fake_request(method, *args, **kwargs):
        _ = (args, kwargs)
        calls["count"] += 1
        calls["methods"].append(method)
        item = next(it)
        if isinstance(item, Exception):
            raise item
        return item

    fake_client = SimpleNamespace(request=fake_request)
    monkeypatch.setattr(utils, "get_shared_http_client", lambda: fake_client)
    return calls


def test_head_success_no_fallback(monkeypatch):
    """Test HEAD succeeds without needing fallback."""
    calls = _patch_request_for_head(monkeypatch, _Resp(200))

    resp = http_head_with_fallback("https://example.test")

    assert resp.status_code == 200
    assert calls["count"] == 1
    assert calls["methods"] == ["HEAD"]


def test_head_403_falls_back_to_get(monkeypatch):
    """Test HEAD 403 falls back to GET with Range header."""
    calls = _patch_request_for_head(monkeypatch, _Resp(403), _Resp(200))

    resp = http_head_with_fallback("https://example.test")

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert calls["methods"] == ["HEAD", "GET"]


def test_head_cloudflare_challenge_does_not_try_plain_get(monkeypatch):
    request = httpx.Request("HEAD", "https://protected.example")
    response = httpx.Response(
        403,
        request=request,
        headers={"cf-mitigated": "challenge", "server": "cloudflare"},
    )
    calls = _patch_request_for_head(monkeypatch, response)

    with pytest.raises(CloudflareChallengeError):
        http_head_with_fallback("https://protected.example")

    assert calls["methods"] == ["HEAD"]


def test_head_405_falls_back_to_get(monkeypatch):
    """Test HEAD 405 (Method Not Allowed) falls back to GET."""
    calls = _patch_request_for_head(monkeypatch, _Resp(405), _Resp(200))

    resp = http_head_with_fallback("https://example.test")

    assert resp.status_code == 200
    assert calls["count"] == 2
    assert calls["methods"] == ["HEAD", "GET"]


def test_head_404_raises_no_fallback(monkeypatch):
    """Test HEAD 404 raises immediately without fallback."""
    calls = _patch_request_for_head(monkeypatch, _Resp(404))

    with pytest.raises(httpx.HTTPStatusError):
        http_head_with_fallback("https://example.test")

    assert calls["count"] == 1
    assert calls["methods"] == ["HEAD"]


def test_head_500_retries_then_raises(monkeypatch):
    """Test HEAD 500 retries and eventually raises."""
    calls = _patch_request_for_head(monkeypatch, _Resp(500), _Resp(500))

    with pytest.raises(httpx.HTTPStatusError):
        http_head_with_fallback("https://example.test", max_retries=1)

    assert all(m == "HEAD" for m in calls["methods"])
