# Collection report — <source name>

Run: `<run_id>` · Date: `<UTC timestamp>` · Target: `<entry URL>`

## 1. Coverage

| Metric | Value |
|---|---|
| Expected (source total) | `<N>` — `<where the total came from>` |
| Collected (rows) | `<N>` |
| Unique (by `<key>`) | `<N>` |
| Failures | `<N>` — `<pages/requests>` |
| Coverage | `<collected/expected %>` |

> If expected is unknown, write `unknown` and say what that prevents you from claiming.

## 2. Gaps

| Missing | Cause | Impact |
|---|---|---|
| `<field or slice>` | `<block / pagination cap / lazy load / not published>` | `<N records / 1 field>` |

## 3. Not validated

- `<what was reported as working without an end-to-end test>`

## 4. Assumptions

- `<what you took as given — e.g. "total of 12,340 read from the listing header at 14:02 UTC">`

## 5. Validity

| What breaks | When | How to renew |
|---|---|---|
| `<cf_clearance / build ID / session token / selector>` | `<expiry or trigger>` | `<command or step>` |

## 6. Deliverables

| Artifact | Path | Layer |
|---|---|---|
| Raw responses | `<bronze path>` | bronze |
| Normalized records | `<silver path>` | silver |
| Parser + tests | `<script path>` | — |
| Run log | `<log path>` | — |

## 7. Next steps

- `<the single cheapest next action, if anything is incomplete>`
