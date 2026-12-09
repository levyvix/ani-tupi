"""Capture the JSON a page fetches, instead of reading the DOM.

This is step 5 of the extraction ladder: the API URL is assembled by JavaScript,
so you listen to the network, learn the URL + headers + body, and go back to HTTP.

    python network_sniff.py https://target.example/listing

Output: one JSON file per captured response in ./captures, plus a printed table
of every request URL (method, status, content-type) so you can spot the one that
matters.
"""

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

OUT = Path("captures")
OUT.mkdir(exist_ok=True)

# Narrow this to the endpoint you expect, e.g. r"/api/(products|search)"
INTERESTING = re.compile(r"/api/|/graphql|\.json($|\?)")

captured = []
requests_seen = []


def on_request(req):
    requests_seen.append(
        {
            "method": req.method,
            "url": req.url,
            "resource_type": req.resource_type,
            "headers": dict(req.headers),
        }
    )


def on_response(resp):
    content_type = resp.headers.get("content-type", "")
    if not INTERESTING.search(resp.url):
        return
    if "json" not in content_type and "javascript" not in content_type:
        return
    try:
        body = resp.json()
    except Exception:
        try:
            body = resp.text()
        except Exception:
            return
    captured.append(
        {
            "url": resp.url,
            "status": resp.status,
            "content_type": content_type,
            "body": body,
        }
    )


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "https://quotes.toscrape.com/scroll"

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("request", on_request)
        page.on("response", on_response)

        page.goto(url, wait_until="networkidle", timeout=60_000)

        # Trigger lazy loading / infinite scroll. Increase for long listings.
        for _ in range(3):
            page.mouse.wheel(0, 20_000)
            page.wait_for_timeout(1_500)

        page.wait_for_timeout(2_000)
        browser.close()

    for i, item in enumerate(captured):
        name = urlparse(item["url"]).path.strip("/").replace("/", "_") or "root"
        (OUT / f"{i:03d}_{name[:60]}.json").write_text(
            json.dumps(item, ensure_ascii=False, indent=2)
        )

    print(f"{len(captured)} JSON responses captured into {OUT}/")
    for item in captured:
        size = len(json.dumps(item["body"]))
        print(f"  {item['status']} {size:>9} bytes  {item['url']}")

    print(f"\n{len(requests_seen)} requests seen:")
    for req in requests_seen:
        print(f"  {req['method']:<6} {req['resource_type']:<12} {req['url']}")


if __name__ == "__main__":
    main()
