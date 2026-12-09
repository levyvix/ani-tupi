"""Browser obtains the session, HTTP does the collection [skeleton].

Use when the cookie/token only exists after real JavaScript, or after a human
passes a challenge or logs in.

    python session_handoff.py https://target.example/search "div.resultado"
    python session_handoff.py https://target.example/account --login

The browser is headed (installed Chrome), the automation signal is disabled, and
cookies + User-Agent are handed to a curl_cffi session. If the wait times out the
session is unusable: treat it as a block, do not collect with it.
"""

import json
import sys
import tempfile
from pathlib import Path

from curl_cffi import requests
from playwright.sync_api import sync_playwright

CHALLENGE = "just a moment|um momento|verif|access denied|acesso negado"
STATE_FILE = Path("session_state.json")


def get_session(entry_url: str, marker: str | None = None, wait_for_login: bool = False) -> dict:
    """marker: CSS selector for something that only exists on the real page.

    Without a marker, the test is the title leaving the challenge.
    """
    with sync_playwright() as p:
        profile = tempfile.mkdtemp()  # clean profile on every attempt
        options = {
            "headless": False,  # a window: challenges score headed better
            "ignore_default_args": ["--enable-automation"],
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        try:
            # Installed Chrome first: less fingerprintable than bundled Chromium.
            context = p.chromium.launch_persistent_context(
                profile, channel="chrome", **options
            )
        except Exception as error:
            print(f"installed Chrome unavailable ({error}); falling back to bundled Chromium")
            context = p.chromium.launch_persistent_context(profile, **options)
        page = context.new_page()
        page.goto(entry_url, wait_until="domcontentloaded", timeout=60_000)

        if page.evaluate("navigator.webdriver") is True:
            context.close()
            raise RuntimeError("browser still declares itself automated")

        if wait_for_login:
            print("Sign in in the opened window. Waiting for the URL to leave login...")
            page.wait_for_function(
                "!/login|signin|auth/i.test(location.pathname)", timeout=300_000
            )

        if marker:
            page.wait_for_selector(marker, timeout=90_000)
        else:
            page.wait_for_function(
                f"!/{CHALLENGE}/i.test(document.title)", timeout=90_000
            )

        state = {
            "cookies": {c["name"]: c["value"] for c in context.cookies()},
            "user_agent": page.evaluate("navigator.userAgent"),
            "expires_at": min(
                (c["expires"] for c in context.cookies() if c["expires"] > 0),
                default=None,
            ),
            "storage_state": context.storage_state(),
        }
        context.close()

    STATE_FILE.write_text(json.dumps(state, indent=2))
    STATE_FILE.chmod(0o600)
    print(f"session saved to {STATE_FILE} (expires_at={state['expires_at']})")
    return state


def http_session(state: dict) -> requests.Session:
    session = requests.Session(impersonate="chrome")  # same family as the browser
    session.cookies.update(state["cookies"])
    session.headers["User-Agent"] = state["user_agent"]
    return session


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        raise SystemExit(2)
    url = sys.argv[1]
    css = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else None
    login = "--login" in sys.argv

    state = get_session(url, css, login)
    session = http_session(state)
    probe = session.get(url, timeout=30)
    print(f"probe: {probe.status_code} {len(probe.content)} bytes {probe.url}")
