# Run checklists

Four checklists, in the order they are used. Tick them explicitly; do not skip the last one.

## A. Before writing any code

- [ ] Fields listed by name
- [ ] Scope defined (catalog / category / date range / region)
- [ ] Expected record count (or "unknown" recorded as a limitation)
- [ ] Login required? yes / no / not sure
- [ ] One-shot or recurring
- [ ] Output format and destination
- [ ] Limits: budget, personal data, licensing
- [ ] A cURL was provided? Use it.

## B. Recon — five minutes, in order

- [ ] `robots.txt` read; `Disallow` paths noted
- [ ] `sitemap.xml` fetched; is it the full inventory?
- [ ] API paths tried with `Accept: application/json`
- [ ] Raw HTML (no JS) scanned for `__NEXT_DATA__`, `self.__next_f.push`, `__INITIAL_STATE__`, `__NUXT__`, `ld+json`
- [ ] Nested JSON string checked (parsed twice if needed)
- [ ] Third-party search keys looked for (`algolia`, `appId`, `apiKey`, `meilisearch`, `typesense`, `constructor.io`)
- [ ] `data-*` attributes and inline scripts scanned
- [ ] Static exports looked for (`.csv`, `.xlsx`, `.json`, `/export`, `/download`)
- [ ] Request-vs-browser test done on listing, detail and search pages
- [ ] If no browser: cURL requested with an anchor value from the page

## C. Before the first real request

- [ ] Session reused, not one connection per request
- [ ] Timeout set
- [ ] Random pause between requests
- [ ] Headers coherent (UA, client hints, TLS family)
- [ ] `Referer` / `Origin` when the API needs them
- [ ] Expected-content marker defined
- [ ] `classify()` handles: ok, rate_limit, server error, challenge, block, 200-without-data
- [ ] Bronze write before parse
- [ ] Checkpoint path chosen
- [ ] Total/expected count discoverable
- [ ] Dedupe key chosen
- [ ] Attempt budget fixed (per request and per run)

## D. Anti-bot triage, when a block appears

- [ ] Status, headers, cookies and first 5 KB of body inspected
- [ ] Body classified before backoff (429 or 202 on the first request is often a verdict, not a limit)
- [ ] Vendor identified from cookies
- [ ] Two-minute TLS-vs-IP test run
- [ ] Raw `requests` tested against `curl_cffi` (the ladder can invert)
- [ ] Another door tried (subdomain, `/v1`, mobile API, export, third-party search, sitemap)
- [ ] Another identity tried (profile, headers from a real browser, warm-up from the home page)
- [ ] Another rhythm tried
- [ ] Another entry point tried (detail, search, category, other pagination parameter)
- [ ] Another source considered
- [ ] Escalation sent only for what depends on the user, with cost and proposal
- [ ] Each attempt recorded; no identical retry counted as an attempt

## E. Before saying "done"

- [ ] Expected / collected / unique / failures compared
- [ ] Gaps listed with cause
- [ ] What was not validated end-to-end stated
- [ ] Assumptions stated
- [ ] Validity stated (what expires or breaks)
- [ ] No secrets, tokens or personal data in the report or logs
- [ ] Bronze preserved and addressable
- [ ] Parser tested against a fixture
