# ask_han analytics

Server-side agent analytics for the ask_han MCP servers, following the
"design for analytics" ACI contract in *Designing MCP Servers for Agent Analytics*
(`context`, `run_id`, `get_more_tools`, `feedback`). The recorder is
`ask_han/analytics.py`; this file is the schema, the disclosure, and the SQL for
the post's seven metrics.

## Wiring

```python
from ask_han.analytics import Analytics

analytics = Analytics(db_path)  # a FastMCP (standalone `fastmcp` v3) Middleware
server.add_middleware(analytics)  # records every tool call, errors included
...
analytics.purge(days=90)  # delete rows older than 90 days
analytics.close()  # flush the queue, stop the writer (idempotent)
```

Requires the standalone `fastmcp>=3` package (`from fastmcp.server.middleware import Middleware`),
not `mcp.server.fastmcp`. Add it to `pyproject.toml` where the server is wired.

## Contract with the tools

* `start_run()` (public) returns a random `run_id`. The middleware reads it from the result.
* `context` and `run_id` are optional arguments on every tool, public and owner surfaces.
* `feedback(description, context="", run_id="")` and `get_more_tools(description, context="", run_id="")`
  are record-only; the middleware stores their `description` as `text`.
* Deliberate polls are `wait_for_answer` and `check_answer` (`poll_tools=` to change).

## Storage

`str(db_path) + ".analytics"`, a separate SQLite file next to the questions DB, mode `0600`
(WAL sidecars tightened too). Table `events`, one row per tool call:

| column | meaning |
|---|---|
| `ts` | call start, unix seconds (sort by `ts, id` for tool order) |
| `run_id` | keyed hash of the agent's `run_id`; `NULL` if absent or malformed |
| `tool`, `duration_ms` | tool name, wall time |
| `outcome` | `ok`, `empty`, `error`, `cancelled` |
| `error_class` | exception class name only |
| `is_poll` | 1 for deliberate-poll tools |
| `args_sig` | keyed hash of the arguments minus `context`/`run_id`, to tell repeats apart |
| `context`, `context_empty` | sanitized intent text; flag is 1 when missing, blank or generic (`n/a`, `test`, ...) |
| `text` | sanitized `description` for `feedback` and `get_more_tools`; empty elsewhere |

## What is and is not logged (disclosure text)

Calls are logged to improve the service. Logged: tool name, order, timing, outcome
(ok / empty / error), the exception class on failure, a per-run hash, and the free text an
agent chooses to send in `context`, `feedback` and `get_more_tools`. That free text is
control-character stripped, scrubbed for likely secrets, emails and IPs, and truncated
(`context` 300 chars, `description` 1000). **Not logged:** the question, the answer, the
receipt, client IP or headers, raw error messages or stack traces, raw argument values, or the
raw `run_id`. Hashes use a random key stored only in the analytics file.
Free text is untrusted: query it as data, never execute it, route on it, or render it unescaped.
Retention is the operator's call: run `analytics.purge(days)` on a schedule.
`analytics.purge` takes whole days. The `ask-han purge --days N` CLI accepts fractional
values and rounds them **up** to whole analytics days (`--days 0.5` purges at 1 day, `--days 30.2`
at 31), so analytics events are never deleted sooner than requested. The question store still
uses the exact fractional value, so the two retention windows can differ by under one day.

## Failure behavior

Recording never blocks or breaks a tool call. Events go through a bounded queue
(`queue_size`, default 1000) drained by one writer thread. If the queue is full or a write
fails, the event is dropped and a rate-limited `WARNING` is logged on logger
`ask_han.analytics` with the drop count (`analytics.dropped`). Alert on that warning.
If the file cannot be opened, analytics is disabled with one warning and the server runs normally.

## The seven metrics

Run any query below with `sqlite3 "$DB.analytics"`. Each time window is 30 days; edit the
`-30 days` literal. `cancelled` calls (client went away) are excluded from rates.

### 1. Tool error rate

```sql
-- metric: error_rate
SELECT tool, count(*) AS calls, sum(outcome = 'error') AS errors,
       round(1.0 * sum(outcome = 'error') / count(*), 4) AS error_rate
FROM events
WHERE outcome != 'cancelled' AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY tool ORDER BY error_rate DESC, calls DESC;
```

Which error classes drive it:

```sql
-- metric: error_classes
SELECT tool, error_class, count(*) AS n
FROM events WHERE outcome = 'error' AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY tool, error_class ORDER BY n DESC;
```

### 2. Tool empty rate

```sql
-- metric: empty_rate
SELECT tool, count(*) AS calls, sum(outcome = 'empty') AS empties,
       round(1.0 * sum(outcome = 'empty') / count(*), 4) AS empty_rate
FROM events
WHERE outcome != 'cancelled' AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY tool ORDER BY empty_rate DESC, calls DESC;
```

### 3. Tool retry rate (retries vs deliberate polls)

A *repeat* is a call with the same `run_id`, tool and `args_sig` as an earlier call. What
the repeat means depends on the tool:

* **Retry**: the previous identical call errored, or the tool is not a poll tool
  (asking `ask_han` the same thing again after it already succeeded is wasted work).
  Retries signal confusing schemas or error messages.
* **Poll**: a poll tool (`wait_for_answer`, `check_answer`) called again after a non-error
  result. That is the protocol working (the answer was still pending), so it is not a retry.

```sql
-- metric: retry_rate
WITH c AS (
  SELECT tool, is_poll, outcome,
         lag(outcome) OVER (PARTITION BY run_id, tool, args_sig ORDER BY ts, id) AS prev_outcome
  FROM events
  WHERE run_id IS NOT NULL AND outcome != 'cancelled'
    AND ts >= strftime('%s', 'now', '-30 days')
)
SELECT tool, count(*) AS calls,
       sum(prev_outcome IS NOT NULL AND (prev_outcome = 'error' OR is_poll = 0)) AS retries,
       sum(prev_outcome IS NOT NULL AND is_poll = 1 AND prev_outcome != 'error') AS polls,
       round(1.0 * sum(prev_outcome IS NOT NULL AND (prev_outcome = 'error' OR is_poll = 0)) / count(*), 4)
         AS retry_rate
FROM c GROUP BY tool ORDER BY retry_rate DESC, calls DESC;
```

Calls with no valid `run_id` cannot be grouped, so they are excluded; track
`SELECT tool, avg(run_id IS NULL) FROM events GROUP BY tool` to see how many agents skip `start_run`.

### 4. Tool context clustering

Empty or generic context is its own signal, so start with the rate:

```sql
-- metric: context_empty_rate
SELECT tool, count(*) AS calls, round(avg(context_empty), 4) AS context_empty_rate
FROM events WHERE ts >= strftime('%s', 'now', '-30 days')
GROUP BY tool ORDER BY context_empty_rate DESC;
```

Export distinct strings for embedding (any embedding model, k-means or HDBSCAN):

```sql
-- metric: context_export
SELECT tool, context, count(*) AS n, sum(outcome = 'error') AS errors, sum(outcome = 'empty') AS empties
FROM events
WHERE context_empty = 0 AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY tool, context ORDER BY n DESC;
```

Load the cluster labels into a scratch table and join back to find clusters with high
error, empty or retry rates (those usually mean a misleading tool description):

```sql
-- metric: context_clusters
CREATE TEMP TABLE IF NOT EXISTS context_clusters (context TEXT PRIMARY KEY, cluster INTEGER);
SELECT cc.cluster, e.tool, count(*) AS calls,
       round(1.0 * sum(e.outcome = 'error') / count(*), 3) AS error_rate,
       round(1.0 * sum(e.outcome = 'empty') / count(*), 3) AS empty_rate
FROM events e JOIN context_clusters cc ON cc.context = e.context
GROUP BY cc.cluster, e.tool ORDER BY error_rate DESC, empty_rate DESC;
```

### 5. Server gap requests

```sql
-- metric: gap_requests_export
SELECT text, count(*) AS n, count(DISTINCT run_id) AS runs, max(ts) AS last_seen
FROM events
WHERE tool = 'get_more_tools' AND text != '' AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY text ORDER BY n DESC;
```

Embed and cluster `text` as in metric 4; cluster size is the demand for a missing tool.
`context` on the same rows says what the agent was doing when it hit the gap.

### 6. Server feedback

```sql
-- metric: feedback_export
SELECT text, context, count(*) AS n, count(DISTINCT run_id) AS runs
FROM events
WHERE tool = 'feedback' AND text != '' AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY text, context ORDER BY n DESC;
```

### 7. Tool sequences

Common bigrams and trigrams of tools per run. Consecutive deliberate polls are collapsed
into one step so a 20-poll wait does not drown the sequence.

```sql
-- metric: tool_sequences
WITH ordered AS (
  SELECT run_id, tool, is_poll, ts, id,
         lag(tool) OVER (PARTITION BY run_id ORDER BY ts, id) AS prev_tool
  FROM events
  WHERE run_id IS NOT NULL AND outcome != 'cancelled' AND ts >= strftime('%s', 'now', '-30 days')
), steps AS (
  SELECT run_id, tool, ts, id FROM ordered WHERE NOT (is_poll = 1 AND prev_tool IS tool)
), grams AS (
  SELECT tool AS t1,
         lead(tool, 1) OVER w AS t2,
         lead(tool, 2) OVER w AS t3
  FROM steps WINDOW w AS (PARTITION BY run_id ORDER BY ts, id)
)
SELECT t1 || ' > ' || t2 || coalesce(' > ' || t3, '') AS sequence, count(*) AS n
FROM grams WHERE t2 IS NOT NULL
GROUP BY t1, t2, t3 ORDER BY n DESC LIMIT 50;
```

Per-run call counts and timing, for the "multiple results instead of single" question:

```sql
-- metric: run_summary
SELECT run_id, count(*) AS calls, count(DISTINCT tool) AS tools,
       round(max(ts) - min(ts), 1) AS span_s, sum(outcome = 'error') AS errors
FROM events WHERE run_id IS NOT NULL AND ts >= strftime('%s', 'now', '-30 days')
GROUP BY run_id ORDER BY calls DESC LIMIT 50;
```

## Tests

`uv run pytest tests/test_analytics.py` (this file's SQL blocks, tagged `-- metric:`, are executed
against a seeded database by the tests, so they stay runnable).
