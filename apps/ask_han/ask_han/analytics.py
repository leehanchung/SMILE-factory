"""Agent-analytics middleware for FastMCP (standalone ``fastmcp`` package, v3).

Records one privacy-minimal row per tool call into a SQLite file kept *next to*
(never inside) the questions database: ``str(db_path) + ".analytics"``, mode 0600.

    analytics = Analytics(db_path)
    server.add_middleware(analytics)      # a fastmcp.server.middleware.Middleware
    ...
    analytics.purge(days=90)              # delete rows older than N days
    analytics.close()                     # flush the queue and stop the writer

Design rules (see ANALYTICS.md for the schema and the seven metrics):

* **Fails open.** Recording never changes a tool's result or raises into the call.
  Events go through a bounded in-memory queue (``put_nowait``); when it is full
  the event is dropped and a rate-limited WARNING is logged with the drop count.
  A database that cannot be opened disables recording and logs one warning.
* **No raw payloads.** Question, answer, receipt and client IP are never read.
  ``run_id`` is stored only as a keyed hash, tool arguments only as a keyed
  signature (for retry detection), and exceptions only as their class name.
* **Free text is disclosed and limited.** ``context`` (every tool) and
  ``description`` (``feedback`` / ``get_more_tools``) are stored as plain text,
  stripped of control characters, secret-scrubbed (:func:`sanitize_text`) and
  truncated. Treat them as untrusted strings: never execute or render them.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import queue
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from fastmcp.server.middleware import Middleware, MiddlewareContext

log = logging.getLogger("ask_han.analytics")

SUFFIX = ".analytics"
SCHEMA_VERSION = 1

MAX_CONTEXT_CHARS = 300
MAX_TEXT_CHARS = 1000
DEFAULT_QUEUE_SIZE = 1000
DEFAULT_POLL_TOOLS = frozenset({"wait_for_answer", "check_answer"})
# `description` is recorded for these
FREE_TEXT_TOOLS = frozenset({"feedback", "get_more_tools"})
# bookkeeping args, not part of a call's identity
_NOT_SIGNED = frozenset({"context", "run_id"})
_GENERIC_CONTEXT = frozenset(
    {"n/a", "na", "none", "null", "unknown", "-", ".", "test", "tool call", "context"}
)
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_EMPTY_TEXTS = frozenset({"", "[]", "{}", "null", "none", '""'})
_DROP_WARN_INTERVAL = 60.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            REAL    NOT NULL,           -- call start, unix seconds
    run_id        TEXT,                       -- keyed hash of the agent-supplied run_id; NULL if absent/invalid
    tool          TEXT    NOT NULL,
    duration_ms   INTEGER NOT NULL,
    outcome       TEXT    NOT NULL CHECK (outcome IN ('ok','empty','error','cancelled')),
    error_class   TEXT,                       -- exception class name only, never the message
    is_poll       INTEGER NOT NULL DEFAULT 0, -- tool is a deliberate-poll tool (wait/check)
    args_sig      TEXT,                       -- keyed hash of the arguments minus context/run_id
    context       TEXT    NOT NULL DEFAULT '',-- sanitized, truncated free text
    context_empty INTEGER NOT NULL DEFAULT 1, -- 1 if context was missing, blank or generic
    text          TEXT    NOT NULL DEFAULT '' -- sanitized description (feedback / get_more_tools only)
);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);
CREATE INDEX IF NOT EXISTS events_run ON events (run_id, ts, id);
CREATE INDEX IF NOT EXISTS events_tool ON events (tool, ts);
"""

# --------------------------------------------------------------------------- sanitizing

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069]")
_SPACE_RE = re.compile(r"\s+")
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p, re.IGNORECASE if ci else 0), r)
    for p, r, ci in (
        (
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
            "[redacted-key]",
            False,
        ),
        (r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]*", "[redacted-jwt]", False),
        (r"\b(?:bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}", "[redacted-auth]", True),
        (r"://[^\s/:@]+:[^\s/@]+@", "://[redacted-cred]@", False),
        (
            (
                r"\b(?:api[_-]?key|access[_-]?key|secret|token|passw(?:or)?d|pwd|authorization|auth|cookie|"
                r"session(?:[_-]?id)?|receipt|signature|credential)s?\b\s*[:=]\s*[\"']?[^\s\"',;&]+"
            ),
            "[redacted-secret]",
            True,
        ),
        (
            (
                r"\b(?:sk|pk|rk)[-_](?:live|test|proj|ant|or)?[-_]?[A-Za-z0-9_-]{12,}|\bgh[pousr]_[A-Za-z0-9]{20,}|"
                r"\bgithub_pat_[A-Za-z0-9_]{20,}|\bxox[abprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b|"
                r"\bAIza[0-9A-Za-z_-]{30,}|\bhf_[A-Za-z0-9]{20,}"
            ),
            "[redacted-key]",
            False,
        ),
        (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[email]", False),
        (r"\b(?:\d{1,3}\.){3}\d{1,3}\b", "[ip]", False),
        (r"(?<![\w:])(?:[0-9a-f]{0,4}:){2,7}[0-9a-f]{0,4}(?![\w:])", "[ip]", True),
        (r"\b[0-9a-f]{32,}\b", "[redacted-token]", True),
        # long opaque strings mixing letters and digits (urlsafe receipts, bearer-ish blobs)
        (r"(?<![\w-])(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{20,}(?![\w-])", "[redacted-token]", False),
        (r"[A-Za-z0-9+/]{40,}={0,2}", "[redacted-token]", False),
    )
)


def sanitize_text(value: Any, limit: int) -> str:
    """Plain, single-line, secret-scrubbed text of at most ``limit`` characters.

    Best effort, not a guarantee: callers must still treat the result as
    untrusted agent input.
    """
    if not isinstance(value, str):
        return ""
    # bound regex work and memory first
    text = _CONTROL_RE.sub(" ", value[: limit * 4])
    text = _SPACE_RE.sub(" ", text).strip()
    for pattern, replacement in _REDACTIONS:
        text = pattern.sub(replacement, text)
    return text[:limit].strip()


# --------------------------------------------------------------------------- result inspection


def _value_is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return value.strip().lower() in _EMPTY_TEXTS
    if isinstance(value, (list, tuple, set)):
        return all(_value_is_empty(v) for v in value)
    if isinstance(value, dict):
        return all(_value_is_empty(v) for v in value.values())
    # numbers and booleans are real values
    return False


def default_is_empty(result: Any) -> bool:
    """True when a successful tool result carries no information."""
    if result is None:
        return True
    structured = getattr(result, "structured_content", None)
    if structured:
        if isinstance(structured, dict) and set(structured) == {"result"}:
            structured = structured["result"]
        return _value_is_empty(structured)
    content = getattr(result, "content", None) or []
    for block in content:
        text = getattr(block, "text", None)
        if text is None or not _value_is_empty(text):
            # image/audio/resource blocks, or non-blank text
            return False
    return True


def _extract_run_id(result: Any) -> str | None:
    """Pull the id a ``start_run`` call just issued out of its result."""
    structured = getattr(result, "structured_content", None)
    if isinstance(structured, dict):
        for candidate in (structured.get("run_id"), structured.get("result")):
            if isinstance(candidate, str) and _RUN_ID_RE.match(candidate):
                return candidate
            if isinstance(candidate, dict) and isinstance(candidate.get("run_id"), str):
                return candidate["run_id"]
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if not isinstance(text, str):
            continue
        text = text.strip()
        if _RUN_ID_RE.match(text):
            return text
        match = re.search(r"run_id[\"'\s:=]+([A-Za-z0-9_-]{8,64})", text)
        if match:
            return match.group(1)
    return None


# --------------------------------------------------------------------------- the middleware


@dataclass(frozen=True)
class _Event:
    ts: float
    run_id: str | None
    tool: str
    duration_ms: int
    outcome: str
    error_class: str | None
    is_poll: int
    args_sig: str | None
    context: str
    context_empty: int
    text: str

    def row(self) -> tuple[Any, ...]:
        return (
            self.ts, self.run_id, self.tool, self.duration_ms, self.outcome, self.error_class,
            self.is_poll, self.args_sig, self.context, self.context_empty, self.text,
        )  # fmt: skip


_INSERT = (
    "INSERT INTO events (ts, run_id, tool, duration_ms, outcome, error_class, is_poll, args_sig,"
    " context, context_empty, text) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
)
_STOP = object()


def analytics_path(db_path: str | os.PathLike[str]) -> str:
    return str(db_path) + SUFFIX


class Analytics(Middleware):
    """FastMCP middleware that records tool-call analytics. Never raises into a call."""

    def __init__(
        self,
        db_path: str | os.PathLike[str],
        *,
        queue_size: int = DEFAULT_QUEUE_SIZE,
        poll_tools: Iterable[str] = DEFAULT_POLL_TOOLS,
        is_empty: Callable[[Any], bool] = default_is_empty,
    ) -> None:
        self.path = analytics_path(db_path)
        self.poll_tools = frozenset(poll_tools)
        self._is_empty = is_empty
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=max(1, queue_size))
        # guards counters below
        self._lock = threading.Lock()
        self._dropped = 0
        self._unreported_drops = 0
        self._last_warn = 0.0
        self._closed = False
        self._enabled = False
        self._key = b""
        self._thread: threading.Thread | None = None
        try:
            self._key = self._init_db()
            self._thread = threading.Thread(target=self._writer, name="ask-han-analytics", daemon=True)
            self._thread.start()
            self._enabled = True
        except Exception as exc:  # noqa: BLE001 - analytics must never stop the server starting
            log.warning("analytics disabled: cannot open %s (%s)", self.path, type(exc).__name__)

    # ---- public API

    @property
    def dropped(self) -> int:
        """Events lost to back pressure or write failures since startup."""
        return self._dropped

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until queued events are written. True if the queue drained in time."""
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks and self._thread and self._thread.is_alive():
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True

    def close(self, timeout: float = 5.0) -> None:
        """Flush pending events and stop the writer. Idempotent."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        thread = self._thread
        if thread is None:
            return
        try:
            self._queue.put(_STOP, timeout=timeout)
        except queue.Full:
            self._count_drop(1)
        thread.join(timeout)
        if thread.is_alive():
            log.warning("analytics writer did not stop within %.1fs", timeout)

    def purge(self, days: int) -> int:
        """Delete events older than ``days`` days; returns the number removed."""
        if isinstance(days, bool) or not isinstance(days, int) or days < 0:
            raise ValueError("days must be a non-negative integer")
        if not self._enabled:
            return 0
        cutoff = time.time() - days * 86400
        conn = self._connect()
        try:
            with conn:
                return conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
        finally:
            conn.close()

    # ---- middleware hook

    async def on_call_tool(self, context: MiddlewareContext[Any], call_next: Callable[..., Any]) -> Any:
        if not self._enabled or self._closed:
            return await call_next(context)
        started_wall, started = time.time(), time.perf_counter()
        outcome, error_class, result = "ok", None, None
        try:
            result = await call_next(context)
            if getattr(result, "is_error", False):
                outcome = "error"
            elif self._safe_empty(result):
                outcome = "empty"
            return result
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as exc:
            outcome, error_class = "error", re.sub(r"[^A-Za-z0-9_.]", "", type(exc).__name__)[:64]
            raise
        finally:
            try:
                self._record(context, started_wall, started, outcome, error_class, result)
            except Exception:  # noqa: BLE001 - fail open
                self._count_drop(1)

    # ---- internals

    def _safe_empty(self, result: Any) -> bool:
        try:
            return bool(self._is_empty(result))
        except Exception:  # noqa: BLE001
            return False

    def _record(
        self, context: MiddlewareContext[Any], ts: float, started: float, outcome: str,
        error_class: str | None, result: Any,
    ) -> None:  # fmt: skip
        message = context.message
        tool = str(getattr(message, "name", "") or "unknown")[:100]
        args = getattr(message, "arguments", None)
        args = args if isinstance(args, dict) else {}
        run_id = args.get("run_id")
        if tool == "start_run" and outcome in ("ok", "empty") and not run_id:
            run_id = _extract_run_id(result)
        ctx_text = sanitize_text(args.get("context"), MAX_CONTEXT_CHARS)
        text = sanitize_text(args.get("description"), MAX_TEXT_CHARS) if tool in FREE_TEXT_TOOLS else ""
        event = _Event(
            ts=ts,
            run_id=self._hash_run_id(run_id),
            tool=tool,
            duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
            outcome=outcome,
            error_class=error_class,
            is_poll=int(tool in self.poll_tools),
            args_sig=self._signature(args),
            context=ctx_text,
            context_empty=int(len(ctx_text) < 3 or ctx_text.lower() in _GENERIC_CONTEXT),
            text=text,
        )
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            self._count_drop(1)

    def _hash_run_id(self, run_id: Any) -> str | None:
        if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id):
            return None
        return hmac.new(self._key, b"run:" + run_id.encode(), hashlib.sha256).hexdigest()[:20]

    def _signature(self, args: dict[str, Any]) -> str | None:
        try:
            body = {k: v for k, v in args.items() if k not in _NOT_SIGNED}
            blob = json.dumps(body, sort_keys=True, default=str, separators=(",", ":"))
        except Exception:  # noqa: BLE001
            return None
        return hmac.new(self._key, b"args:" + blob.encode(), hashlib.sha256).hexdigest()[:16]

    def _count_drop(self, n: int) -> None:
        with self._lock:
            self._dropped += n
            self._unreported_drops += n
            now = time.monotonic()
            if now - self._last_warn < _DROP_WARN_INTERVAL and self._last_warn:
                return
            self._last_warn, count, self._unreported_drops = now, self._unreported_drops, 0
            total = self._dropped
        log.warning("analytics dropped %d event(s) (%d total); tool calls are unaffected", count, total)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    def _init_db(self) -> bytes:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        os.chmod(self.path, 0o600)
        conn = self._connect()
        try:
            with conn:
                conn.executescript(_SCHEMA)
                conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES ('hmac_key', ?)", (secrets.token_hex(32),)
                )
                conn.execute(
                    "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            key = conn.execute("SELECT value FROM meta WHERE key='hmac_key'").fetchone()[0]
        finally:
            conn.close()
        self._tighten_sidecars()
        return bytes.fromhex(key)

    def _tighten_sidecars(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            try:
                os.chmod(self.path + suffix, 0o600)
            except OSError:
                pass

    def _writer(self) -> None:
        try:
            conn = self._connect()
        except Exception as exc:  # noqa: BLE001
            log.warning("analytics writer cannot open database (%s); recording stopped", type(exc).__name__)
            self._enabled = False
            self._drain_discarding()
            return
        try:
            stop = False
            while not stop:
                batch = [self._queue.get()]
                while len(batch) < 200:
                    try:
                        batch.append(self._queue.get_nowait())
                    except queue.Empty:
                        break
                if any(item is _STOP for item in batch):
                    stop = True
                rows = [item.row() for item in batch if item is not _STOP]
                try:
                    if rows:
                        with conn:
                            conn.executemany(_INSERT, rows)
                        self._tighten_sidecars()
                except Exception as exc:  # noqa: BLE001 - fail open, count what was lost
                    log.warning("analytics write failed (%s)", type(exc).__name__)
                    self._count_drop(len(rows))
                finally:
                    for _ in batch:
                        self._queue.task_done()
        finally:
            conn.close()

    def _drain_discarding(self) -> None:
        while True:
            item = self._queue.get()
            self._queue.task_done()
            if item is _STOP:
                return
            self._count_drop(1)
