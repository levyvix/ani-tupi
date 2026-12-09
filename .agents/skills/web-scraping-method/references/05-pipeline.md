# Part 5 — Pipeline

When a collection starts running every day, it needs pipeline structure so the data keeps arriving correct.

## 5.1 Medallion architecture

| Layer | Content | Schema | Mutability |
|---|---|---|---|
| Bronze | What the source returned, as it came: JSON, HTML, CSV row, PDF. Plus capture metadata. | One row per source record, whole payload in one column | Append only. Never edited. |
| Silver | Normalized bronze: dates converted, types, cleaned text, duplicates resolved, plus a rejects table | Typed schema, one row per logical record | Rebuilt from bronze |
| Gold | Aggregations, cross-source joins, metrics, series | What the consumer needs | Rebuilt from silver |

**Bronze first** because sites change and parsers have bugs: with the raw payload stored, you fix the parser and rebuild silver without re-collecting. That is the whole point — re-collecting is the expensive, fragile part.

Bronze stores at minimum:

| Field | Purpose |
|---|---|
| `source` | Which site/endpoint |
| `source_record_id` | The source's own ID, if any |
| `content_hash` | Detect unchanged vs changed records |
| `fetched_at` | UTC timestamp |
| `run_id` | Group all rows of one execution |
| `source_url` | Exact URL, including query and page |
| `payload` | The record as returned, unmodified |

The same record without changes is skipped; a changed record becomes a new row. That gives you history without duplication.

**Never transform silently.** If the user asked for CSV, the first delivery is the bronze in CSV, with the original names. Do not rename columns, do not "fix" values, do not drop rows — not in the first delivery.

**Silver validates.** Whatever fails goes to a reject table with the error and the payload. That way the rejected record is out of silver without being lost.

## 5.2 Incremental and resumable

- **Idempotency.** Running twice in a row does not duplicate anything. Load the known IDs at the start and skip as early as possible — before fetching the detail page, if the listing already gives the ID and a hash.
- **Revision window.** Records change after publication. Always re-collect the last N days rather than only "new" records.
- **Checkpoint.** Write the data **before** the checkpoint. On a block, save and change approach (4.7) before resuming; on 429, wait and continue.
- **Concurrency only with the user's approval**: 2 to 5 simultaneous requests per host, and **one `curl_cffi` session per thread** — sessions are not thread-safe.
- **Deterministic order.** Paginate by a stable sort when the API allows (`order=id`, `sort=created_at`), so a resume does not skip or repeat.

## 5.3 Error handling

| Class | Examples | Handling |
|---|---|---|
| Transient | Timeout, connection dropped, 500, 502, 504, 429 | Retry with backoff and jitter, fixed attempt budget |
| Session | 401, redirect to login, HTML instead of JSON | Renew the session once and retry |
| Block | 403, challenge, CAPTCHA, 200 without data in sequence | Do not retry. Save checkpoint, stop, diagnose, tell the human |
| Data | Missing field, unexpected type, invalid JSON | Bronze in, silver rejects. Collection continues. |
| Fatal | Missing credential, disk full, wrong configuration | Fail immediately, before spending a request |

Retry has a budget **per request and per run**. N consecutive block responses stop the run with that configuration, because insisting the same way only burns IP and session. Resume from the checkpoint with another approach.

Never put `except: pass` around a parse. A parser that fails silently produces a complete-looking, empty dataset.

## 5.4 Observability and orchestration

At the end of each run, compare with the previous one and alert a human when:

- zero records came in;
- volume dropped more than 30%;
- a field that used to be filled is now null;
- the rejection rate went up.

Pick **one to three canary records** you know exist. If the canary does not come, the run fails **before writing** — that catches a broken selector before it overwrites good data with empties.

For scheduling, the pipeline needs: a single command, idempotency, an honest exit code, and a lock against overlapping runs.

| Setup | Tool |
|---|---|
| One collection on one machine | cron |
| Many, with dependencies, retry and alerts | An orchestrator (Prefect, Airflow), each layer as a task |

Ask the user where it will run before creating any infrastructure. Do not install orchestrators on their machine unasked.

## 5.5 Streaming data

Quotes, scores and live panels arrive via WebSocket or Server-Sent Events, visible in the Network tab.

Before building a consumer, confirm the user needs the stream: **if a five-minute delay is acceptable, polling with `If-None-Match` or `?updated_after=` is simpler and more robust.**

If the stream is genuinely needed:

- Save the raw message **before** any parse.
- Treat reconnection as the normal case, not an error.
- Resume from where you stopped (`Last-Event-ID` or a sequence number).
- Deduplicate in silver, not in the reader.
