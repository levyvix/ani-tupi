# Part 1 — Contract, ladder and recon

## 1.1 The collection contract

Ask before writing any line of code. If the user already pasted a cURL, that answers most of it — use it.

| # | Question | Why it decides something |
|---|---|---|
| 1 | Which fields, by name? | The parser, schema and acceptance test. |
| 2 | What is the scope? | Entire catalog, one category, one date range, one region. |
| 3 | How many records do you expect? | Without a number there is no coverage, no way to know the job is done. |
| 4 | Does it need a login? | Changes the whole session strategy. |
| 5 | One-shot or recurring? | Script versus pipeline. |
| 6 | Output format and destination? | CSV, JSONL, database, sheet. First delivery is the bronze layer. |
| 7 | What are the limits? | Budget, personal data, licensing, anything the user cannot accept. |

Rules of thumb:

- If the user cannot give an expected count, say so explicitly in the final report: "coverage unknown — no total provided".
- If the answer to #5 is "recurring", ask **where it will run** before creating any infrastructure. Never provision servers, cron entries or cloud resources unasked.
- If personal data is in scope, ask what the legal basis is before collecting, not after.

## 1.2 The extraction ladder

Climb one step at a time. Each step is only abandoned after it was actually run.

| Step | When to use | Tool | Cost | Block risk |
|---|---|---|---|---|
| 1. Official API or download | The source already offers the data | `requests`, direct download | Near zero | None |
| 2. Hidden API or embedded JSON | The page fetches or embeds a JSON payload | `requests`, `httpx` | Low | Low |
| 3. Browser TLS fingerprint | 403 in Python, works in the browser | `curl_cffi` | Low | Low to medium |
| 4. Browser hands over the session | A cookie or token only exists after a real browser | Playwright once, then HTTP | Medium | Medium |
| 5. Headless listening to the network | The API URL is assembled by JavaScript | Playwright `page.on("response")` | High | Medium to high |
| 6. Full automation | Data only loads after clicks | Playwright | Very high | High |
| 7. Proxies and unblockers | The site blocks actively | Proxy, managed unblocker | Paid per use | Managed |

"Asking the user" is not a ladder step. It runs in parallel and only for what genuinely depends on them.

## 1.4 Target recon — five minutes, this order

### Step 1 — `robots.txt` and `sitemap.xml`

```
GET https://target.example/robots.txt
GET https://target.example/sitemap.xml
```

- The sitemap is sometimes the complete inventory: every product, every article, every detail page. If it is, you may skip listing pagination entirely.
- `Disallow:` lines commonly reveal API paths (`/api/`, `/search/`, `/internal/`) that they are trying to hide from crawlers — which is exactly where the data lives.
- Sitemap indexes (`<sitemapindex>`) split by category/date: useful for slicing a large collection and for slicing around the invisible 10k ceiling.

### Step 2 — API conventions

Try these with `Accept: application/json`:

```
/api
/api/v1
/api/v2
/openapi.json
/swagger.json
/graphql
/wp-json/wp/v2/
/products.json
/collections/all/products.json
```

WordPress and Shopify sites expose full catalogs through these paths. A GraphQL endpoint answers introspection without auth more often than people expect.

### Step 3 — The HTML the server actually sent

Get the page with HTTP only, JavaScript off, and search the source for:

| Marker | Framework | What it means |
|---|---|---|
| `__NEXT_DATA__` | Next.js (pages router) | Full props for the page as JSON |
| `self.__next_f.push` | Next.js App Router / RSC | Flight payload split across script tags; concatenate then parse |
| `__INITIAL_STATE__` | Various SPAs | Redux/Vuex initial state |
| `__NUXT__` | Nuxt | SSR payload |
| `application/ld+json` | Schema.org | Structured product/article/local-business data |
| `window.__APOLLO_STATE__` | Apollo | Normalized GraphQL cache |

It is common for the entire page to already be inside a JSON — **sometimes as a JSON string inside another JSON**, which needs two `json.loads` calls in a row. Always check whether the parsed value is still a string.

Also search the raw HTML for third-party search keys: `algolia`, `appId`, `apiKey`, `searchKey`, `meilisearch`, `typesense`, `elastic`, `constructor.io`, `bloomreach`. These often appear in `data-*` attributes or inline scripts. Search usually runs on another host, **outside the site's protection**, and answers in JSON with the whole catalog.

### Step 4 — Static files and exports

Look for `.csv`, `.xlsx`, `.json`, `/exports/csv`, `/export`, `/download`, `?format=csv`. Many "interactive" dashboards just download one file and draw it client-side — the file is the cheapest possible collection.

### Step 5 — Ask for a cURL, anchored

Only after 1–4 fail and you have no browser. Anchor on a value you saw on the page.

```
On the page I see [exact value]. Please:

1. Open DevTools (F12), Network tab, tick "Preserve log".
2. Reload the page.
3. Use the Network tab's search box and paste [exact value].
4. On the request that contains the value: right click → Copy as cURL → paste here.
```

Never ask "open DevTools and send me a request". Without a value to search for, the user cannot know which request to copy.

With the cURL in hand:

1. Reproduce it **literally** in Python first (same headers, same body, same order if possible).
2. Remove headers **one at a time** until only the required ones remain. Note which ones were required.
3. Find where each dynamic value comes from: token, cookie, build ID, CSRF nonce. Trace it to a page, a script, or an earlier response.
4. If you cannot renew a value, the collection stops working when it expires. Say so in the delivery report and design the renewal or the manual refresh step.

## 1.5 Request or browser — the test that decides

Request the page over HTTP and search the response text for the expected value.

| Result | Conclusion | Next |
|---|---|---|
| The value is in the HTML | Data comes in the HTML | Parse it |
| Not in HTML, but a JSON in a `<script>` | Embedded payload | Parse the JSON |
| Nowhere in the response | JS fetches it later | Find the call in the Network tab |

The browser enters only after all three fail — and even then, only to discover the call or to obtain the session. **The collection continues over HTTP.**

A page can have the value in the HTML *and* be paginated by JS; do not assume one answer covers the whole site. Test a listing page, a detail page and a search page separately.
