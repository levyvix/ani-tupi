"""Reference collector: HTTP first, bronze before parse, resumable.

Adapted from Gabriel Greco's "Web scraping com agentes". The default target is a
public test sandbox, so the file runs as-is:

    python reference_collector.py

What it demonstrates, in order of importance:
  1. Browser TLS fingerprint (curl_cffi impersonate) instead of plain requests.
  2. Classification by the expected payload, not by HTTP status alone.
  3. Raw response saved to bronze before any parsing.
  4. Incremental .jsonl output.
  5. Checkpoint written after the data, so a crash resumes correctly.
  6. Coverage report at the end (rows vs unique).

To point it at another target, change exactly four things: START_URL,
MUST_CONTAIN, the page loop (the query parameter and the "has next" field), and
the record key in the payload. Pagination and payload shape are target-specific,
so a generic CLI flag would only move the same four edits somewhere less visible.
"""

import hashlib
import json
import random
import time
from datetime import datetime, timezone
from pathlib import Path

from curl_cffi import requests

OUT = Path("dados")
BRONZE = OUT / "bronze"
RECORDS = OUT / "registros.jsonl"
CHECKPOINT = OUT / "checkpoint.json"

CHALLENGE_SIGNALS = (
    "just a moment",
    "checking your browser",
    "captcha",
    "access denied",
)

START_URL = "https://quotes.toscrape.com/api/quotes"
MUST_CONTAIN = '"quotes"'  # marker that only exists in a good response


class Blocked(Exception):
    """A response not worth repeating: stop, save state, tell the human."""


def classify(resp, must_contain: str) -> str:
    """Status alone decides nothing. The expected payload being there decides."""
    if resp.status_code == 200 and must_contain in resp.text:
        return "ok"
    if resp.status_code == 429:
        return "rate_limit"
    if resp.status_code >= 500 and resp.status_code != 503:
        return "server_error"
    head = resp.text[:5000].lower()
    if any(signal in head for signal in CHALLENGE_SIGNALS):
        return "anti_bot_challenge"
    if resp.status_code in (401, 403, 503):
        return "block"
    if resp.status_code == 200:
        return "200_without_data"
    return f"http_{resp.status_code}"


def wait_for(resp, attempt: int) -> float:
    try:
        base = float(resp.headers.get("Retry-After", ""))
    except ValueError:
        base = 5 * 3**attempt  # 5s, 15s, 45s
    return base + random.uniform(0, 2)  # jitter


def save_bronze(url: str, resp) -> None:
    """The response as it came, before any parse."""
    BRONZE.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(resp.content).hexdigest()
    (BRONZE / f"{sha[:16]}.body").write_bytes(resp.content)
    meta = {
        "url": url,
        "status": resp.status_code,
        "sha256": sha,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(BRONZE / "_index.jsonl", "a") as f:
        f.write(json.dumps(meta) + "\n")


def fetch(session, url: str, must_contain: str, attempts: int = 4, **kwargs):
    for n in range(attempts):
        try:
            resp = session.get(url, timeout=30, **kwargs)
        except requests.RequestsError as error:  # timeout, connection dropped
            print(f"  network: {error}; retrying")
            time.sleep(5 * 3**n)
            continue
        verdict = classify(resp, must_contain)
        print(f"GET {resp.url} -> {resp.status_code} {verdict} ({len(resp.content)} bytes)")
        if verdict == "ok":
            save_bronze(url, resp)
            return resp
        if verdict in ("rate_limit", "server_error"):
            time.sleep(wait_for(resp, n))
            continue
        raise Blocked(f"{verdict} at {url}")
    raise Blocked(f"gave up after {attempts} attempts at {url}")


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    session = requests.Session(impersonate="chrome")
    page = json.loads(CHECKPOINT.read_text())["next"] if CHECKPOINT.exists() else 1

    while page:
        resp = fetch(session, START_URL, MUST_CONTAIN, params={"page": page})
        data = resp.json()
        with open(RECORDS, "a") as f:
            for item in data["quotes"]:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        page = page + 1 if data["has_next"] else None
        # Checkpoint AFTER the write: a crash resumes from the last written page.
        CHECKPOINT.write_text(json.dumps({"next": page}))
        time.sleep(random.uniform(0.5, 1.5))

    lines = [json.loads(line) for line in RECORDS.read_text().splitlines()]
    unique = {(line["author"]["name"], line["text"]) for line in lines}
    print(f"coverage: {len(lines)} records, {len(unique)} unique")


if __name__ == "__main__":
    main()
