# Part 2 — HTTP extraction

## 2.1 The request

The baseline, from the first request, not after something breaks:

- **One reused session.** A new TCP/TLS handshake per request is both slower and more suspicious.
- **Timeout always.** 30s is a fine default; never leave a request without one.
- **Random pause between requests** from the start (`random.uniform(0.5, 1.5)`), so the rhythm is irregular by construction.
- **Coherent headers.** A Chrome User-Agent with a Python TLS handshake is the easiest contradiction to detect.
- **`Referer` and `Origin` when the API demands them.** Many internal APIs return 200 with an empty list without them — a silent wrong answer, see 2.2.
- **Check the final URL.** A redirect to `/login` or to the homepage is a failure disguised as success.

When the same request works in the browser and returns 403 from Python with identical headers, the block happened **before HTTP**, in the TLS handshake. The fix is one line:

```python
from curl_cffi import requests

sessao = requests.Session(impersonate="chrome")
resp = sessao.get("https://target.example/api/produtos", timeout=30)
```

`curl_cffi` sends the same TLS and HTTP/2 fingerprint as a real Chrome, with the `requests` interface. Useful profiles: `chrome`, `chrome124`, `chrome131`, `safari`, `safari_ios`, `firefox`, `chrome_android`. Which one wins is empirical — test more than one on a hostile target.

## 2.2 A 200 can be wrong

This is the most expensive error in scraping, because nothing flags it. Login pages, challenge pages and maintenance pages all return 200. An API can return 200 with an empty list.

| What you see | Probable cause | What to do |
|---|---|---|
| HTML where JSON was expected | Session expired, redirect to login | Renew the session (3.4) |
| Valid JSON with an empty list | Missing `Referer`, `Origin` or a cookie from a previous page; or a different default filter | Compare with the browser request and find what is missing |
| "Just a moment", "Checking your browser" | Anti-bot challenge | Part 4 |
| Identical body for three consecutive different URLs | Cached response or silent block | Stop and diagnose |
| Correct data, but price or language from another country | Geo-targeted content | Proxy in the right country (4.6) |

**Validation by content.** Define a marker that only exists in a good response — a field name, a known ID, a total, a string that must appear — and check it on every response. The status alone decides nothing:

```python
def classify(resp, must_contain: str) -> str:
    """Status alone decides nothing. The expected payload being there decides."""
    if resp.status_code == 200 and must_contain in resp.text:
        return "ok"
    ...
```

A `200_sem_dado` in three consecutive responses is a block, not a coincidence.

## 2.3 Reference collector **[run]**

`scripts/reference_collector.py` applies the essentials in one file: browser impersonation, classification by content, backoff, raw saved before parsing, incremental `.jsonl`, checkpoint and coverage at the end. It was run against a public test sandbox (`quotes.toscrape.com/api/quotes`).

What each piece is for:

| Piece | Why it exists |
|---|---|
| `classify(resp, must_contain)` | Status is not success; the expected marker is. |
| `Blocked` exception | A response not worth repeating: stop, save state, tell the human. |
| `save_bronze()` | The body as it came, plus URL, status, sha256 and timestamp, before any parse. |
| `wait_for()` | Honors `Retry-After`; otherwise exponential 5s/15s/45s with jitter. |
| `fetch()` | Fixed attempt budget; classifies each response; raises instead of looping forever. |
| `CHECKPOINT` after the write | A crash resumes from the last written page, not the last attempted one. |
| Final coverage print | Line count versus unique count, by a stable key. |

Adapt, do not paste blind: the target, the marker, the pagination field and the unique key change per site.

## 2.4 Parsing

Preference order, always: **API JSON → embedded JSON in the page → structured data (`ld+json`) → CSS selectors on HTML.**

When only HTML remains:

- **One selector for the repeated container**, then fields relative to it. Never a global selector per field — that misaligns fields across records.
- **Stable selectors.** A generated class (`css-1x2y3z`, `sc-bdVaJa`) changes on every deploy. Prefer `data-*`, `id`, `itemprop`, `name`, or position relative to a text label ("Price" cell → next sibling).
- **A missing field is `None`**, and you register how many records came without each field. Silent defaults (`0`, `""`, `"N/A"`) hide broken parsers.
- **Keep one sample as a fixture** and test the parser against it. When the site changes, the fixture tells you what changed.
- **Normalize in silver, not in the parser.** The parser's job is to extract what is there.

## 2.5 Pagination and coverage

Measure coverage on every collection. 980 records is only a good result if you know the total was 1,000.

**Discover the total first**: `total`, `count`, `totalCount`, `numFound` in the response, or the "1,234 results" on the page. If the source shows different totals in different places, record all of them and say which one you used.

**Do not trust "give me everything"** (`limit=999999`). The server caps at its own maximum, silently. Ask for the documented page size and page through.

**Dedupe by a stable ID**, and sort by ID when the API allows it. A list that changes during pagination both repeats and skips items.

**The invisible ceiling.** Many searches stop returning results after 10,000 even while reporting millions, and without an error. Three exits:

1. Bulk export or download, if the source has one.
2. Slice the search by a low-cardinality filter (year, category, region, first letter) and sum the slices. Verify each slice stays under the ceiling.
3. Accept the sample and tell the user exactly what the limit is and what it excludes.

**At the end**, compare expected, collected, unique and failures. If they do not match, the collection did not finish — and you tell the user that, with the number.

Causes worth checking when the numbers do not match:

| Symptom | Likely cause |
|---|---|
| Collected > expected | Duplicates across pages (list changed mid-run), or multiple records per item |
| Collected < expected | Silent page cap, filter excluding items, failed pages swallowed by a retry |
| Unique << collected | Pagination drift; dedupe key too coarse; multiple IDs for the same entity |
| Total changes between runs | Live data — record the timestamp of the total you used |
