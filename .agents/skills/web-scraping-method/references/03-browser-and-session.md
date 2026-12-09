# Part 3 — Browser and session

## 3.1 When to open a browser

Only these three cases:

1. The cookie or token is born in JavaScript.
2. The API URL is unpredictable (assembled at runtime from a build hash, nonce or client state).
3. The data only appears after an interaction you cannot reproduce over HTTP.

If none applies, a browser is wasted machine, wasted time and extra risk.

## 3.2 Listen to the network **[run]**

Do not read the DOM. Capture the JSON that comes over the wire.

```python
from playwright.sync_api import sync_playwright

capturadas = []

def ao_responder(resp):
    if "/api/quotes" in resp.url and resp.ok:
        capturadas.append({"url": resp.url, "dados": resp.json()})

with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.on("response", ao_responder)
    page.goto("https://quotes.toscrape.com/scroll", wait_until="networkidle")
    for _ in range(3):
        page.mouse.wheel(0, 20_000)
        page.wait_for_timeout(1_500)
    browser.close()

for c in capturadas:
    print(c["url"], len(c["dados"]["quotes"]), "citações")
```

Notes that save a run:

- Filter on `resp.ok` **and** on the URL fragment you care about; otherwise you collect analytics beacons.
- `resp.json()` throws on non-JSON; wrap it and fall back to `resp.text()`.
- Some responses are already consumed/streamed — if `.json()` fails or returns empty, capture `resp.text()` instead, or use `page.route` to intercept instead of observe.
- `wait_until="networkidle"` is a heuristic; do not rely on it for infinite scroll. Scroll and wait, then check whether new requests appeared.
- Record the **request** too (`page.on("request")`): the request headers are what you need to replay over HTTP.

With URL, headers and body in hand, go back to HTTP and repeat without the browser. On anti-bot sites headless is often blocked exactly where `curl_cffi` passes; in that case use a headed browser as in 3.3.

## 3.3 Browser hands over the session, HTTP does the collection **[skeleton]**

```python
import tempfile
from playwright.sync_api import sync_playwright
from curl_cffi import requests

CHALLENGE = "just a moment|um momento|verif|access denied|acesso negado"

def get_session(entry_url: str, marker: str | None = None) -> dict:
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            tempfile.mkdtemp(),                 # clean profile each attempt
            channel="chrome", headless=False,   # installed Chrome, with a window
            ignore_default_args=["--enable-automation"],
            args=["--disable-blink-features=AutomationControlled"],
        )
        page = context.new_page()
        page.goto(entry_url, wait_until="domcontentloaded", timeout=60_000)
        assert page.evaluate("navigator.webdriver") is not True, "browser still declares itself automated"
        if marker:
            page.wait_for_selector(marker, timeout=90_000)
        else:
            page.wait_for_function(f"!/{CHALLENGE}/i.test(document.title)", timeout=90_000)
        state = {
            "cookies": {c["name"]: c["value"] for c in context.cookies()},
            "user_agent": page.evaluate("navigator.userAgent"),
            "expires_at": min((c["expires"] for c in context.cookies() if c["expires"] > 0), default=None),
        }
        context.close()
    return state

state = get_session("https://target.example/search", "div.resultado")
session = requests.Session(impersonate="chrome")
session.cookies.update(state["cookies"])
session.headers["User-Agent"] = state["user_agent"]
```

On a machine without Chrome, drop `channel="chrome"` and use the bundled Chromium — it works, but it is more fingerprintable, so prefer installed Chrome on a hostile target. `scripts/session_handoff.py` tries Chrome and falls back automatically.

The two lines that matter most are `ignore_default_args` and `args`. A Chrome opened by Playwright declares itself automated (`navigator.webdriver` is `true`), and that is what the Cloudflare challenge detects: with the signal on, the page stays stuck on "Just a moment..." or shows a "Verify you are human" box; with it off, the challenge usually passes on its own within seconds.

**The interactive box is a symptom of detected automation.** Before asking a user to click:

1. Check `navigator.webdriver`.
2. Take a screenshot — the box lives in an iframe and does not appear in the page's text.
3. Retry with a clean profile.

Only ask for a human click if the challenge persists with the signal off, and while waiting keep working the other paths in `04-anti-bot.md`.

If the wait times out, the session is not usable: treat it as a block and go to the unblock playbook instead of collecting with it.

What kills this pattern:

| Killer | Why | Fix |
|---|---|---|
| Different TLS fingerprint | The cookie was issued to a Chrome | `curl_cffi` with a profile from the same family as the browser that got the cookie |
| Different IP | Most sites bind the session to the IP | Browser and HTTP must leave through the same IP (sticky proxy) |
| Expiry | `cf_clearance`, `_abck`, etc. have a lifetime | Read `expires`, renew before it dies |

## 3.4 Login and expiry

Login and two-factor belong to the user: open a headed browser, let them sign in, capture the state.

- Store the **session artifact** (cookies, storage state), never the password.
- Secrets only in environment variables; never print them, never commit them, never paste them into the final report.
- If the site has a "remember me" or long-lived refresh token, prefer it — it reduces how often the user has to sign in.
- Re-use: `context.storage_state(path=...)` on save, `browser.new_context(storage_state=...)` on load.

Detect expiry **during** the collection:

| Signal | Meaning |
|---|---|
| 401 | Token/cookie expired or invalid |
| 403 with login content | Session dropped, page is the login shell |
| Final URL contains `login`, `signin`, `auth` | Redirected to authentication |
| HTML where JSON was expected | The API answered with the login page |

On detection: renew **once** and retry the request. If it fails again, expiry is not the problem — go back to diagnosis (4.1). A renewal loop is a block loop in disguise.
