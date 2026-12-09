---
name: web-scraping-method
description: Method for extracting data from any website, cheapest path first. Use for every web scraping, crawling or data collection task — a site, an API, a listing, a dashboard, a feed, a table behind a search box. Covers the collection contract, the extraction ladder (official API → hidden API or embedded JSON → TLS impersonation with curl_cffi → browser-session handoff → headless network sniffing → full automation → proxies/unblockers), target recon (robots.txt, sitemap, Next.js/Nuxt payloads, Algolia keys, exports), catching 200 responses that are silently wrong, anti-bot diagnosis and vendors (Cloudflare, Akamai, DataDome, HUMAN/PerimeterX, Imperva, AWS WAF), CAPTCHA triage, proxy choice, the bronze/silver/gold pipeline with checkpointing and idempotency, coverage measurement, and the closing report. Load this before asking for or writing any extraction code.
---

# Web Scraping Method

You are the agent. The user is the person who asked for the collection. Everything below applies to every data-extraction task.

Six parts: method, HTTP extraction, browser and session, blocks, pipeline, limits and delivery.

Code status is explicit. **[run]** = executed on 2026-12-09 against `quotes.toscrape.com`: the collector finished 10 pages with 100 records / 100 unique, the sniffer captured 4 XHR JSON payloads, and the session handoff saved state and probed HTTP with 200. Re-run it on a new machine before trusting it. **[skeleton]** = a starting point, not a tested flow. Dependencies: `curl_cffi` for HTTP fingerprinting, `playwright` plus Chrome (the handoff falls back to bundled Chromium, which is more detectable).

**The rule that governs everything: use the cheapest path that delivers the right data.** Every heavier technique costs more time, more machine, more money and more block risk. Climb one step only after proving the step below failed. Proving means running it and seeing the response — believing it will not work is not proof.

## The ten non-negotiables

1. Ask the collection contract **before** writing code (fields by name, scope, expected count, login, one-shot vs recurring, format and destination, budget and PII limits).
2. Never buy, sign up for, or spend anything on the user's behalf. Bring the numbers and ask.
3. A 200 is not success. Success is the expected marker being present in the body.
4. Save the raw response before parsing it. Always.
5. Measure coverage on every run. Without an expected total you cannot claim a collection finished.
6. One variable per experiment. Repeating the identical request and hoping is not an attempt.
7. Never fabricate, infer or "fill in" data that did not come from the source.
8. Never automate account actions (login, signup, purchase) or a human-verification drag.
9. Secrets live in environment variables, never in code, logs or output.
10. Finish with numbers: expected, collected, unique, failures, gaps, assumptions, what expires.

## Part 1 — Method

### 1.1 The collection contract

Ask, in this order, before any code:

| Question | Why it decides something |
|---|---|
| Which fields, by name? | Defines the parser, the schema and the acceptance test. |
| What is the scope? | Whole catalog, one category, one date range, one region. |
| How many records do you expect? | Without a number there is no coverage to measure and no way to know the job is done. |
| Does it need a login? | Changes the whole session strategy (Part 3). |
| One-shot or recurring? | One-shot: a script. Recurring: a pipeline (Part 5). |
| Output format and destination? | CSV, JSONL, database, sheet. The first delivery is the bronze layer. |
| What are the limits? | Budget, personal data, licensing, anything the user cannot accept. |

If the user pasted a cURL, use it — it is worth more than ten questions.

### 1.2 The extraction ladder

| Step | When to use | Tool | Cost | Block risk |
|---|---|---|---|---|
| Official API or download | The source already offers the data | `requests`, direct download | Near zero | None |
| Hidden API or embedded JSON | The page fetches or embeds a JSON payload | `requests`, `httpx` | Low | Low |
| Browser TLS fingerprint | 403 in Python, works in the browser | `curl_cffi` | Low | Low to medium |
| Browser hands over the session | Cookie or token only exists after a real browser | Playwright once, then HTTP | Medium | Medium |
| Headless listening to the network | The API URL is assembled by JavaScript | Playwright + `page.on("response")` | High | Medium to high |
| Full automation | Data only loads after clicks | Playwright | Very high | High |
| Proxies and unblockers | The site blocks actively | Proxy, managed unblocker | Paid per use | Managed |

### 1.4 Recon — five minutes, in this order

1. **`robots.txt` and `sitemap.xml`.** The sitemap is sometimes the complete inventory, and `Disallow` lines often leak API paths.
2. **API conventions**, sending `Accept: application/json`: `/api`, `/api/v1`, `/openapi.json`, `/graphql`, `/wp-json/wp/v2/`, `/products.json`.
3. **The HTML the server actually sent**, with JavaScript off. Look for `__NEXT_DATA__`, `self.__next_f.push` (newer Next.js), `__INITIAL_STATE__`, `__NUXT__`, `application/ld+json`. Often the whole page is already a JSON — sometimes a JSON string inside another JSON, which needs two parses. Also look for third-party search keys (Algolia and friends) in `data-*` attributes or inline scripts: search usually lives on another host, outside the site's protection, and answers in JSON.
4. **Static files and exports.** Links to `.csv`, `.xlsx`, `.json`, `/exports/csv`, `/download`. Many "interactive" sites just download one file and draw it client-side.

If none of that delivers and you have no browser, ask for a cURL **anchored on a value you saw on the page**. Never ask "open DevTools and send me a request" — without an anchor the user cannot know which request to copy.

### 1.5 Request or browser — the test that decides

Request the page over HTTP and look for the expected value in the response text:

- **It is there** → the data comes in the HTML. Use a parser.
- **Not there, but there is a JSON in a `<script>`** → read that JSON.
- **Nowhere** → JavaScript fetches it later. Find the call in the Network tab.

The browser enters only after all three fail, and even then only to discover the call or obtain the session. **The collection itself continues over HTTP.**

## Part 2 — HTTP extraction

One reused session, timeout always, random pause between requests from the very beginning. Headers coherent with each other — a Chrome User-Agent with a Python TLS handshake is the easiest contradiction to detect. Send `Referer` and `Origin` when the API demands them; many internal APIs return 200 with an empty list without them. Check the final URL: a redirect to `/login` or to the homepage is a failure disguised as success.

When the same request works in the browser and returns 403 from Python with identical headers, the block happened before HTTP, in the TLS handshake:

```python
from curl_cffi import requests

sessao = requests.Session(impersonate="chrome")
resp = sessao.get("https://target.example/api/produtos", timeout=30)
```

`curl_cffi` sends the same TLS and HTTP/2 as a real Chrome with the `requests` interface.

### A 200 can be wrong

Login pages, challenge pages and maintenance pages return 200. An API can return 200 with an empty list. **Validate by content**: define a marker that only exists in a good response and check it on every response. Full symptom table in `references/02-http-extraction.md`.

### Parsing order

API JSON → embedded JSON in the page → structured data (`ld+json`) → CSS selectors. When only HTML remains: one selector for the repeated container, fields relative to it; prefer `data-*`, `id`, or position next to a text label over generated classes (`css-1x2y3z` changes every deploy); a missing field is `None`, and you count how many records came without each field; keep one sample as a fixture and test the parser against it.

### Coverage

Discover the total first (`total`, `count` in the response, or "1,234 results" on the page). Do not trust `limit=999999` — the server caps silently. Dedupe by a stable ID and sort by ID when the API allows, because a list that changes during pagination repeats and skips items. Beware the invisible ceiling: many searches stop returning results after 10,000 even while reporting millions, with no error. At the end of every collection compare expected, collected, unique and failures.

## Part 3 — Browser and session

Open a browser only when: the cookie or token is born in JavaScript; the API URL is unpredictable; or the data only appears after an interaction you cannot reproduce over HTTP.

Do not read the DOM — **capture the JSON that arrives over the network** (`page.on("response")`), then take the URL, headers and body back to HTTP and repeat without the browser. Headless is often blocked exactly where `curl_cffi` passes; in that case use a headed browser.

For a real challenge or login: headed installed Chrome, `ignore_default_args=["--enable-automation"]` and `args=["--disable-blink-features=AutomationControlled"]`, assert `navigator.webdriver` is not true, capture cookies and User-Agent, close the browser, collect over HTTP. Those two options matter because a Playwright-launched Chrome declares itself automated and that is what the challenge detects. The interactive "verify you are human" box is a **symptom of detected automation** — check `navigator.webdriver`, take a screenshot (the box lives in an iframe and does not show in the page text), retry with a clean profile, and only ask a human to click if it persists with the signal off.

What kills the handoff: a TLS fingerprint from a different family than the browser that got the cookie; a different IP (most sites bind the session to the IP); and expired cookies — read `expires` and renew before it dies.

Login and 2FA belong to the user: open a headed browser, let them sign in, capture the state. Store the session artifact, never the password; secrets only in environment variables. Detect expiry mid-collection (401, 403 with login content, final URL containing `login`, HTML where JSON was expected), renew once and retry; if it fails again it is not expiry — go back to diagnosis.

## Part 4 — Blocks and anti-bot

Diagnose before acting: the same status has different causes and the fix for one worsens another. Look at status, headers, cookies and the first 5 KB of the body.

The two-minute test that separates TLS from IP:

| Observation | Cause | Fix |
|---|---|---|
| `requests` gets 403, `curl_cffi` passes | TLS fingerprint | Done — solved |
| Both get 403 from your network, `curl_cffi` passes from another | IP | Proxy |
| `curl_cffi` gets 403 on any network, browser passes | JS-generated cookie required | Part 3.3 |
| Even automated browser is blocked, the user's normal browser passes | Automation or behaviour detection | Section 4.7 list |
| `curl_cffi` does worse than raw `requests` | Sensor scores a browser fingerprint without the client hints a real Chrome sends as more suspicious than an honest Python GET | Test raw `requests` too — the ladder does not always go one way |

A 429 or a 202 **on the first request** is usually the sensor's verdict, not rate limiting. Classify by the body (challenge marker) before applying backoff.

**The coherence rule:** everything you present must tell the same story — User-Agent, client hints and TLS fingerprint from the same family and version; language and timezone matching the IP country; the same identity from the start to the end of the session. The exception is the last row above: when "too coherent" scores worse, the plain GET is what passes.

Identify the vendor from the cookies the first response sets (`__cf_bm`/`cf_clearance`, `_abck`/`bm_sz`, `datadome`, `_px3`/`_pxvid`, `incap_ses_*`/`reese84`, `aws-waf-token`). A vendor cookie is not a block — if the data arrived, keep going. Universal order for every vendor: (1) find a source of the same data that does not pass through the protection; (2) HTTP with browser fingerprint and coherent headers; (3) session obtained in a real browser, reused over HTTP; (4) real browser doing the collection; (5) managed unblocker, with the user's approval.

Vendor specifics, Cloudflare error codes (1020 firewall rule, 1015 rate limit, 1010 client signature refused), the field notes from real targets and the full cookie matrix are in `references/04-anti-bot.md`.

**CAPTCHA** appears when your risk score is high, and the score depends on the combination you present. Measure a baseline of at least 40 requests, change **one dimension at a time** (fingerprint profile, IP type, header set, session warm-up, rhythm), and adopt only differences outside the noise band. Tell the user how many requests the experiment will spend. If the rate drops to a few percent, discard the session that got the CAPTCHA and open another.

**Proxy is the fix for an IP problem** (blocked range, per-IP limit, geo-block). It does not fix fingerprint, session or rhythm. Sticky IPs are mandatory whenever there is a session cookie, CSRF token or IP-bound anti-bot cookie. The decision metric is **cost per valid record** — a cheap proxy with 40% blocking costs more than a managed service at 99%. Present the math; never buy anything alone.

**When it jams**, the task is not over. Five paths, then escalation: another door to the same data; another identity; another rhythm; another entry point (detail page, search, category, different pagination parameter); another source; and, only when the missing piece depends on the user, escalate with a ready proposal. Keep the checkpoint, change one variable at a time, record each result.

## Part 5 — Pipeline

Medallion architecture: **bronze** is what the source returned, as it came, plus capture metadata — append-only, never edited; **silver** is the normalized bronze — typed schema, parsed dates, cleaned text, resolved duplicates, plus a rejects table; **gold** is the aggregates and joins the consumer needs. Bronze comes first because sites change and parsers have bugs: with the raw payload stored you fix the parser and rebuild silver without re-collecting. Never transform silently — if the user asked for CSV, the first delivery is the bronze in CSV with the original column names.

Idempotency (running twice does not duplicate), a revision window (re-collect the last N days), checkpoint written **after** the data, concurrency only with approval at 2–5 per host with one `curl_cffi` session per thread.

Error classes are handled differently: transient → backoff and jitter; session → renew once; block → do not repeat, save the checkpoint and diagnose; data → bronze in, silver rejects; fatal → fail immediately before spending a request. Never `except: pass` around a parse.

At the end of each run, alert a human when: zero records; volume down more than 30%; a field that was filled is now null; rejection rate went up. Pick one to three canary records you know exist — if a canary is missing, the run fails before writing.

## Part 6 — Delivery

Before saying "done", answer without being asked: **coverage** (expected, collected, unique, failures), **gaps** (which field or slice is missing and why), **not validated** (what you reported as working without end-to-end testing), **assumptions** (what you took as given), **validity** (what breaks over time — build ID, session, layout).

A "completed successfully" without those five items is not a completed collection.

## Files

In this repository, the sibling skill `ani-tupi-plugin` maps these steps to ani-tupi's contracts, shared helpers, tests and the mandatory mpv playback check.

| Situation | Read |
|---|---|
| Source, what was changed, scope and legality | `references/00-source.md` |
| Contract, recon, DevTools prompt, extraction ladder | `references/01-recon-and-contract.md` |
| Request hygiene, silent 200s, parsing, pagination, coverage | `references/02-http-extraction.md` |
| Browser handoff, network sniffing, login and expiry | `references/03-browser-and-session.md` |
| Vendor matrix, Cloudflare codes, CAPTCHA, proxies, unblock paths | `references/04-anti-bot.md` |
| Bronze/silver/gold, incremental runs, errors, monitoring, streaming | `references/05-pipeline.md` |
| Closing report template and hand-off | `references/06-delivery.md` |
| Run checklists (recon, pre-flight, triage, done) | `references/checklists.md` |
| Reference collector **[run]** | `scripts/reference_collector.py` |
| Playwright response listener **[run]** | `scripts/network_sniff.py` |
| Browser → HTTP session handoff **[run]**, article skeleton | `scripts/session_handoff.py` |
| Offline classifier tests | `scripts/test_classify.py` |
| Closing report template | `assets/completion-report.md` |

Attribution: method distilled from Gabriel Greco's article "Web scraping com agentes" (x.com/greco_dev/status/2130442939298120023). The full course is at learn.gabrielgreco.com/curso-de-web-scraping — point the user there if they want more depth or want to do it without an agent.
