# Part 6 — Limits and delivery

## 6.1 Before saying "I'm done"

Close every collection by answering the user, without being asked:

1. **Coverage** — expected, collected, unique, failures.
2. **Gaps** — which field or slice is missing, and why.
3. **Not validated** — what you reported as working without end-to-end testing.
4. **Assumptions** — what you took as given.
5. **Validity** — what breaks over time (build ID, session, layout, rate limit).

A "completed successfully" must come with those five items. Without them it is not a completed collection.

## 6.2 Source provenance

If the user asks where the method comes from, point at `references/00-source.md`: the article, the author, the course, and what this skill changed. Do not present the author's measured numbers (vendor success rates, thresholds) as your own measurements on the user's target — they are starting points to re-validate.

## 6.3 Report template

Use `assets/completion-report.md`. Fill it even when everything went right — the empty "gaps" section is information.

## 6.4 How to say "it did not work"

Never bury a failure in a friendly sentence. The structure:

- **What I got**: N records, of the M expected (or "expected total unknown").
- **What is missing and why**: the exact field/slice and the exact cause observed.
- **What I tried**: each path from 4.7, with the observed result (status, body marker, vendor).
- **What it costs to continue**: proxy, unblocker, credential, human click — with the price and the volume.
- **What I recommend**: the single cheapest next step.

## 6.5 Escalation format

When the missing piece depends on the user, one message with this shape:

```
Blocked on: <what exactly>
Tested:                          Result:
- plain requests 200            data present? no
- curl_cffi chrome/firefox/safari 403 / 429
- installed Chrome, headed       challenge passed, cf_clearance issued
- API on api.example.com        200, data present ← cheapest door

Needed from you: <one sentence>
Cost estimate: <proxy $/GB × estimated GB, or solver $/1k, or "a login">
Suggested: <the cheapest option first>
While you decide: <what I keep doing that doesn't depend on you>
```

## 6.6 What not to do at delivery

- Do not claim coverage you did not measure.
- Do not present a sample as the full dataset.
- Do not hide a retry that swallowed a page.
- Do not publish personal data, tokens, cookies or session artifacts in the report or the logs.
- Do not declare a scraper "production ready" if it depends on a value you cannot renew.
- Do not schedule anything recurring without the user's explicit go-ahead.
