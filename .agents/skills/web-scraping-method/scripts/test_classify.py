"""Offline tests for the response classifier.

Run from this directory:

    python -m unittest test_classify -v

No network: fake responses only. This is the part of a scraper that decides
whether to save, retry or abort, so it is the part worth pinning down first.
"""

import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent))

from reference_collector import classify  # noqa: E402


class FakeResponse:
    def __init__(self, status_code: int, text: str, headers: dict | None = None):
        self.status_code = status_code
        self.text = text
        self.content = text.encode()
        self.headers = headers or {}


class ClassifyTests(unittest.TestCase):
    def test_good_payload(self):
        resp = FakeResponse(200, '{"quotes": [{"text": "hi"}]}')
        self.assertEqual(classify(resp, '"quotes"'), "ok")

    def test_200_without_marker_is_not_success(self):
        resp = FakeResponse(200, "<html><body>Nothing here</body></html>")
        self.assertEqual(classify(resp, '"quotes"'), "200_without_data")

    def test_rate_limit(self):
        resp = FakeResponse(429, "slow down", {"Retry-After": "30"})
        self.assertEqual(classify(resp, '"quotes"'), "rate_limit")

    def test_rate_limit_wins_over_challenge_marker(self):
        # 429 means slow down, even if the body also mentions a captcha.
        resp = FakeResponse(429, "captcha required")
        self.assertEqual(classify(resp, '"quotes"'), "rate_limit")

    def test_cloudflare_challenge(self):
        resp = FakeResponse(200, "<title>Just a moment...</title>")
        self.assertEqual(classify(resp, '"quotes"'), "anti_bot_challenge")

    def test_challenge_on_403(self):
        resp = FakeResponse(403, "Checking your browser before accessing")
        self.assertEqual(classify(resp, '"quotes"'), "anti_bot_challenge")

    def test_plain_403_is_block(self):
        resp = FakeResponse(403, "Forbidden")
        self.assertEqual(classify(resp, '"quotes"'), "block")

    def test_server_error(self):
        resp = FakeResponse(502, "bad gateway")
        self.assertEqual(classify(resp, '"quotes"'), "server_error")

    def test_503_is_block_not_server_error(self):
        # 503 can be the anti-bot layer, so it is not retried like a 5xx.
        resp = FakeResponse(503, "Service Unavailable")
        self.assertEqual(classify(resp, '"quotes"'), "block")


if __name__ == "__main__":
    unittest.main()
