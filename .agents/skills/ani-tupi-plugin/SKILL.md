---
name: ani-tupi-plugin
description: Add, fix or review a scraper plugin in the ani-tupi repository. Use when creating a source under scrapers/plugins/ or manga_scrapers/plugins/, fixing a broken selector or an empty search, adding episode or player extraction, or debugging a source that returns no results. Enforces this repo's plugin contracts and shared helpers (http_get_with_retry, fetch_html, store_player_source, search deadlines, SeleniumWebDriver), points to the web-scraping-method skill for the general method, and requires offline tests plus a real mpv playback check before delivery.
---

# ani-tupi plugin work

This is the repo-specific layer. The general method lives in the sibling skill
`.agents/skills/web-scraping-method/SKILL.md` — read it before writing
extraction code, then come back here for this project's contracts.

Read in this order:

1. `.agents/skills/web-scraping-method/SKILL.md` — cheapest path first, content
   validation, anti-bot, coverage, delivery.
2. `CLAUDE.md` → **Add a New Scraper** — the contract skeleton and loader rules.
3. `scrapers/plugins/utils.py` and one existing plugin close to your target
   (`anitube.py` is the smallest; `animesdigital.py` the most complex).
4. `manga_scrapers/loader.py` → `MangaScraperProtocol` for manga sources.

## The one rule

Use the cheapest path that returns the right data, and prove each rung by
running it. **HTTP before browser.** A 200 is not success: define a marker that
only exists on a good page and check it on every response.

## Contracts

**Anime** (`scrapers/plugins/<name>.py`):

```python
class NewSource:
    name = "newsource"  # must match the module stem

    def search_anime(self, query: str) -> list[AnimeMetadata]: ...
    def search_episodes(self, anime: str, url: str, params: dict | None) -> list[ScrapedEpisodes]: ...
    def search_player_src(self, url: str, container: list, event: Event) -> None: ...

def load(register) -> None:
    load_plugin(NewSource, register)
```

- `AnimeMetadata(title, url, source, params=None)` — `url` must be absolute http(s).
- `ScrapedEpisodes(titles=[...], urls=[...], source=..., season=1)` — `titles`
  and `urls` must be aligned 1:1. Raw labels are normalized by the repository.
- `search_player_src` appends candidates with `store_player_source(container,
  event, url)` and returns `None`. Best candidate first; the player tries them in
  order. Never raise for a normal miss — the caller catches and falls back.
- No network at import time or inside `load()`.

**Manga** (`manga_scrapers/plugins/<name>.py`): `search_manga(query) -> list[dict]`,
`get_chapters(manga_id, manga_url) -> list[dict]`,
`get_chapter_pages(chapter_id, chapter_url) -> list[str]`, and
`load() -> instance | None` (returns the instance, not a register callback).

## Helper map

| Need | Use | Where |
|---|---|---|
| One HTTP GET with retry/backoff and `Retry-After` | `http_get_with_retry(url, headers=..., timeout=..., client=...)` | `scrapers/plugins/utils.py` |
| Any method, JSON body, expected statuses | `http_request_with_retry(...)` | same |
| Pooled client (keep-alive) | `get_shared_http_client()` | same |
| Coherent default headers (Firefox 126, pt-BR) | `DEFAULT_HEADERS` | same |
| Cloudflare challenge detection | `CloudflareChallengeError` (403 + `cf-mitigated: challenge`) | same |
| Validate a page by content, browser only as fallback | `fetch_html(url, marker=..., headers=...)` | same |
| Add a playback candidate (dedupes, keeps order) | `store_player_source(container, event, url)` | same |
| Extract anivideo HLS | `extract_anivideo_hls(html)` | same |
| Resolve a Blogger token | `resolve_blogger_token(token)` | `scrapers/core/blogger_resolver.py` |
| Browser fallback with stealth options | `SeleniumWebDriver(user_agent=...)` as context manager | `scrapers/core/selenium_driver.py` |
| Wait for a media URL instead of sleeping | `wait_for_media_url(driver, pattern, timeout=..., event=...)` | `scrapers/core/media_wait.py` |
| Search budget | `use_search_deadline`, `bounded_timeout`, `remaining_search_time`, `sleep_with_search_deadline` | `scrapers/core/search_deadline.py` |

Prefer `fetch_html` over a hand-rolled HTTP → browser fallback, and
`wait_for_media_url` over fixed sleeps: both already implement the marker check
and the event-driven wait described above.

## Deadline and threading

`search_repository` gives each source a cooperative deadline. Respect it:

- Wrap every external call in `bounded_timeout(...)` or the retry helpers (they
  already bound themselves).
- Sleep with `sleep_with_search_deadline(...)`, never bare `time.sleep` in a
  search path.
- `ThreadPoolExecutor` workers must run with `copy_context().run(...)`,
  otherwise the deadline `ContextVar` is lost in the worker thread.
- Never catch `SearchDeadlineExceeded` inside a plugin. Let it propagate.

## Before writing extraction code

- Recon (5 min): `robots.txt`, `sitemap.xml`, `/wp-json/wp/v2/` (many Brazilian
  sources are WordPress), `__NEXT_DATA__` / `__NUXT__` / `ld+json`, and any
  third-party search key in the HTML.
- Test the target with plain HTTP first. Only open a browser for a
  JS-generated cookie, an unpredictable API URL, or an interaction you cannot
  replay. Selenium costs seconds of launch and hundreds of MB.
- If the page is static, Selenium is a bug, not a safety net.
- Prefer a stable marker over a generated class: `css-1x2y3z` changes on deploy.
  A marker that also matches a loading skeleton (e.g. `class="item_ep b_flex
  loading"`) is too loose — require the exact closed attribute or a card-only
  anchor.

## Tests

Put them in `tests/unit/test_<source>_scraper.py`, following the patterns of the
existing `tests/unit/test_*_scraper.py` files (manga sources are covered by the
existing manga tests under `tests/unit/`). Keep them offline: mock
`http_get_with_retry` / `fetch_html` / `SeleniumWebDriver`, never the network.

Cover, at minimum:

- `search_anime` with results, with zero results, and with a malformed payload.
- `search_episodes` ordering and the 1:1 title/URL alignment.
- `search_player_src` candidate order, dedupe, and the miss path.
- Discovery and loading:
  `assert "newsource" in discover_plugin_names()` then
  `load_plugins(instances.append, plugins=["newsource"])`.
- One test per selector/marker you rely on, so a site change fails a test before
  it empties production results.

Save a real response snippet as a fixture and parse it in the test. When the site
changes, the fixture shows what changed.

## E2E before delivery

Unit tests do not prove playback. Run the real flow:

1. Search → episode list → `search_player_src` for a real title.
2. Play the resolved URL for a few seconds, no video/audio output:

```bash
timeout 40 mpv --no-config --vo=null --ao=null --length=8 \
  --user-agent="Mozilla/5.0 (X11; Linux x86_64; rv:126.0) Gecko/20100101 Firefox/126.0" \
  --referrer="<episode page>" --msg-level=all=info "<source>" 2>&1 | tail -40
```

3. PASS means mpv exit 0 and the decoder/output started. `Failed to open`, 403,
   or a stream that never advances is FAIL — do not report "works" from a 200.
4. Media URLs are often bound to the User-Agent and Referer that resolved them.
   Use the same UA as `utils/playback_hints.py::DEFAULT_STREAM_USER_AGENT`.
5. If playback cannot be tested (environment, Cloudflare), say exactly what was
   not validated instead of claiming success.

## Failure modes seen in this repo

| Symptom | Likely cause | Fix |
|---|---|---|
| Source returns `[]` but the site works in a browser | 200 challenge page, login redirect, or marker missing | Validate by content; check final URL; `CloudflareChallengeError` |
| Empty results only for titles with `( ) / ! &` | API validation regex rejects the raw text | Sanitize the query before sending (`otakulogia`) |
| Works once, then times out silently | Deadline crossed; exception swallowed | Propagate `SearchDeadlineExceeded`; log the reason |
| Thread ignores the deadline | `copy_context` missing in `ThreadPoolExecutor` | Run workers with `copy_context().run` |
| Browser launched for a static page | Selenium used as default | Try HTTP with a marker first |
| Player "not found" after a fixed sleep | Waiting by clock instead of by event | `wait_for_media_url` / wait for the actual resource |
| Video plays for the resolver but 403 for mpv | UA/Referer mismatch or expired signed URL | Bind UA/referrer; refresh the URL, never cache the signed one |

## Delivery

Report: coverage (what was searched, how many results), gaps (which field or
slice is missing and why), what was not validated, assumptions, and validity
(what expires: build ID, session, selector). A "done" without the real playback
check and without those items is not done.
