# Part 4 — Blocks and anti-bot

## 4.1 Diagnose before acting

The same status has different causes, and the fix for one worsens another. Look at **status, headers, cookies and the first 5 KB of the body** before changing anything.

| Symptom | Cause | Fix |
|---|---|---|
| 429 with `Retry-After` | Rate limit | Slow down. Do not change IP. |
| 403 with challenge HTML | Anti-bot, almost always starting at the TLS layer | `curl_cffi`, then 4.2 |
| 403 that disappears on another network | IP or ASN reputation block | Proxy (4.6) |
| 403 with "login" or a redirect to login | Expired session | 3.4 |
| 200 with a CAPTCHA | High risk score for your fingerprint + IP + rhythm combination | Variant experiment (4.5) |
| 200 with empty or wrong data | Silent block | 2.2 |
| 200 at first, blocked after N requests | Per-IP or per-session limit, or an expired anti-bot cookie | Measure N; renew session; reduce rhythm |

**The two-minute test that separates TLS from IP:**

1. `requests` gets 403 and `curl_cffi` passes → it was TLS fingerprint. Solved.
2. Both get 403 from your network, and `curl_cffi` passes from another network → it is IP.
3. `curl_cffi` gets 403 on any network and a browser passes → the site requires a JavaScript-generated cookie.
4. Even the automated browser is blocked and the user's normal browser passes → automation or behaviour detection.
5. `curl_cffi` does **worse** than plain `requests` → some sensors score a browser fingerprint without the client hints a real Chrome sends as *more* suspicious than an honest Python GET. Test raw `requests` too. **The ladder does not always go one way.**

**A 429 or a 202 on the first request** is usually the sensor's own verdict, not rate limiting. Classify by the body (challenge marker) before applying backoff — waiting and repeating a block disguised as 429 is wasted time.

**The coherence rule.** Everything you present must tell the same story:

- User-Agent, client hints (`sec-ch-ua`, `sec-ch-ua-platform`, `sec-ch-ua-mobile`) and TLS fingerprint from the same family and version.
- Language and timezone compatible with the IP's country.
- The same identity from the beginning to the end of the session.

The exception is case 5 above: when "too coherent" scores worse, the simple GET is what passes.

## 4.2 Identify the vendor

Discover who is in front of the site from the cookies the first response sets. These are typical signals — confirm on the target. **A vendor cookie in the response does not mean a block**: if the data arrived, keep going and only come back here when the response stops bringing the marker.

| Vendor | Cookies | Other signals |
|---|---|---|
| Cloudflare | `__cf_bm`, `cf_clearance` | `cf-ray`, `cf-mitigated: challenge`, "Just a moment..." |
| Akamai Bot Manager | `_abck`, `bm_sz`, `ak_bmsc` | "Access Denied" with "Reference #18." |
| DataDome | `datadome` | `x-datadome`, `captcha-delivery.com` |
| HUMAN (PerimeterX) | `_px3`, `_pxvid` | "Press & Hold" challenge |
| Kasada | (token in header) | `x-kpsdk-ct`, 429 on the first request |
| Imperva | `incap_ses_*`, `reese84` | "Incapsula incident ID" |
| AWS WAF | `aws-waf-token` | `x-amzn-waf-action` |

**The universal order for all of them:**

1. Look for a source of the same data that does **not** pass through the protection (official API, feed, sitemap, another subdomain, third-party search index).
2. HTTP with browser fingerprint and coherent headers.
3. Session obtained in a real browser, reused over HTTP.
4. Real browser doing the collection.
5. Managed unblocker, with the user's approval.

In every case, step 1 is the cheapest and succeeds most often. The protection rarely covers every door equally.

## 4.3 Cloudflare

| Error | Meaning | Action |
|---|---|---|
| 1020 | The site's firewall rule — by country, ASN or path | Change IP or country. Fingerprint tricks do nothing. |
| 1015 | Rate limited | Slow down. |
| 1010 | Your client's signature was refused | It is fingerprint. `curl_cffi` with a recent Chrome profile. |

Path: `curl_cffi` with a recent Chrome profile solves most sites that only score by fingerprint. If a challenge appears, check whether the API lives on another host or route with lighter configuration. If not, pass the challenge once in a real browser (the Chrome installed on the machine, as in the 3.3 skeleton) and reuse `cf_clearance` over HTTP. If the cookie never appears, the challenge is detecting automation — go to the 4.7 list.

**`cf_clearance` is bound to the IP and the User-Agent that passed the challenge.** Changing either one invalidates it. That means: sticky proxy, same UA string, same TLS family.

## 4.4 Akamai and the other sensors

"Access Denied" on the very first request almost always comes from the **network layer** (TLS, HTTP/2, header order, or IP). The sensor is rarely the cause at that point. Fix that before thinking about sensor logic.

- `curl_cffi` with a recent profile, HTTP/2 and headers in browser order.
- **Warm the session**: visit the home page and the listing before the API, in the same session, so it hands you `bm_sz`, `ak_bmsc` and `_abck`. Many routes pass with just those cookies.
- If the route demands a validated `_abck`: obtain it in a real browser (the page loads, the sensor runs, the cookie changes) and reuse it over HTTP.
- What kills the session: reusing the cookie with a TLS fingerprint different from the browser that generated it; changing IP mid-session; high volume in a single session.
- **Do not try to generate `sensor_data` by hand.** It is more maintenance than running the browser.

### Field notes — real targets, datacenter IP, no proxy

These are starting points, not fixed rules: the same vendor is calibrated site by site and changes over time.

**DataDome** (`datadome`, `x-datadome`, `captcha-delivery.com` interstitials). Scores strongly by TLS fingerprint. On a protected retailer, `impersonate="firefox"` passed from the same IP where `chrome` and `safari` got 403 — **which profile wins is empirical, so test the three.** And the page's own search, a third-party index with a public key in the HTML, answered outside DataDome with the whole catalog. No browser, no proxy.

**HUMAN / PerimeterX** (`_px3`, `_pxvid`, "Press & Hold"). Here the ladder inverted: plain `requests` got 200 with the listing while `curl_cffi` got 429 (the block itself, not rate limiting) across all three profiles. That is case 5 of 4.1 in practice. The "Press & Hold" box is a symptom of a high score — fix the identity and the rhythm before considering it, and **never automate the press-and-drag**.

**Imperva / Incapsula** (`incap_ses_*`, `visid_incap_*`, headers `x-cdn: Imperva`, `x-iinfo`). Confirming the vendor does not mean it is blocking: on the tested target the cookies appeared but all public content came back 200 to plain `requests`. Monitoring mode — exactly the caveat in 4.2.

**AWS WAF** (`aws-waf-token`, `x-amzn-waf-action`). Do not confuse it with CloudFront (`x-amz-cf-id`, `via: CloudFront`), which is a CDN and does not challenge; the WAF signal only appears where the challenge is on. Where it was on, it returned 202 with `action: challenge` to `requests` and all three `curl_cffi` profiles — a silent JavaScript challenge that only a real browser solves and that no IP change fixes. The data came through the alternate door: an API on another host, outside the WAF.

**In none of the four was a residential proxy necessary.** The blocks were fingerprint or JavaScript, not IP reputation. A proxy fixes IP (4.6); spending residential bandwidth on a fingerprint block is paying the wrong bill. And in all of them the cheapest exit was the same: the alternate door in 4.7 — third-party search, an API on another host, the sitemap — almost always exists and almost never sits behind the sensor.

## 4.5 CAPTCHA

CAPTCHA appears when your risk score is high, and that score depends on the combination you present (TLS fingerprint, headers, IP, session, rhythm). Changing the combination usually takes "every request" down to "almost never". So the order is **measure, vary, and only then pay to solve.**

| Dimension | Variants to test |
|---|---|
| Fingerprint profile | `chrome`, `safari`, `firefox`, different versions, mobile (`safari_ios`, `chrome_android`) |
| IP type | No proxy, datacenter, residential, ISP, mobile |
| Header set | Only the `impersonate` set; the exact set copied from the browser; with and without `Referer`; `Accept-Language` matching the IP's country |
| Session warm-up | Straight to the target URL; passing through home and listing first |
| Rhythm | 1 request every 5s, 2s, 1s, 0.5s |

**Baseline.** The cheapest combination (HTTP, Chrome profile, no proxy), measured over at least 40 requests, classifying every response by content.

**One dimension at a time.** Change one, measure with the same sample, and adopt only differences outside the noise: with 40 requests, 5 CAPTCHAs versus 8 is still noise.

Accumulate the winners, then confirm the final combination at the real collection rhythm.

Tell the user **before** the experiment how many requests it will spend. If the rate dropped to a few percent, discard the session that received the CAPTCHA and open a new one. If it stays high, the exit is a paid solving service (2Captcha, CapSolver, Anti-Captcha): bring the user the CAPTCHA type, the measured rate, the expected volume and the math. **A CAPTCHA protecting an account action (login, signup, purchase) you do not automate.**

## 4.6 Proxies

A proxy is the fix for an IP problem: blocked range, per-IP limit, geo-block. **It does not fix fingerprint, session or rhythm.**

| Type | What it is | Detection risk | Cost | Use when |
|---|---|---|---|---|
| Datacenter | Server IP | High — the ranges are known | Low, per GB or per IP | Site without protection, bulk download |
| ISP (static residential) | Fixed residential IP | Low | Medium, per IP | Long session needing a stable IP |
| Rotating residential | Home connection IP | Low | High, per GB | Protected site, geo-segmentation |
| Mobile | Carrier IP | Very low | Highest | Last resort for IP |

**Rotating or sticky.** Rotating changes IP on every request: good for independent, cookie-less requests. Sticky keeps the same IP for minutes: **mandatory** when there is a session cookie, CSRF token or an anti-bot cookie bound to the IP.

Providers: Zyte, Bright Data, Oxylabs, Smartproxy, IPRoyal and Webshare sell proxies; the first three also have managed unblocking APIs, which is the exit for a hostile target. Ask the user which one they already have and take the URL from an environment variable.

The decision metric is **cost per valid record**: a cheap proxy with 40% blocking costs more than a managed service at 99% success. Present the math and **never buy anything alone**.

## 4.7 Rate limit, and what to do when it jams

429 is rate limiting. Reduce the rhythm instead of changing IP. Honor `Retry-After`; without it, exponential backoff with jitter and a fixed attempt budget.

A block is a diagnosis, and the task continues. You only finish with the data in hand or after testing the five paths below. Keep the checkpoint, change one variable at a time, record the result of each attempt, and move to the next:

1. **Another door to the same data.** Mobile app API, subdomain (`api.`, `m.`, `www2.`), feed, sitemap, third-party search embedded in the page, export endpoint, older version of the route (`/v1` when `/v2` is protected). Protection rarely covers all of them equally.
2. **Another identity.** Another impersonate profile, headers copied from a real browser request, a new session starting at the home page, installed Chrome instead of the bundled Chromium, without the automation signals (3.3 skeleton).
3. **Another rhythm.** Fewer requests per minute, irregular intervals, another time of day.
4. **Another entry point.** If the listing blocks, try the detail page, the search, the category, pagination through a different parameter.
5. **Another source.** The same data usually exists in an aggregator, marketplace, open-data portal or partner site.
Then **escalate only when the missing piece depends on the user** — money for proxy or unblocker, a credential, a human click — and arrive with the proposal ready: what was tested, what is missing, what it costs. While they do not answer, continue on the paths that do not depend on them.

**Repeating the same request and expecting a different response does not count as an attempt.**
