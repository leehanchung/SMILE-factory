"""Durable SQLite store shared by the public HTTP server, owner stdio server and mailer.

Receipts are private random bearer tokens; only their SHA-256 is stored, so a DB
leak (or the owner tools) never reveals a receipt. Question ids are separate,
random (128-bit), and only ever shown to the owner / mailer.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path

MAX_QUESTION_CHARS = 2000
MAX_ANSWER_CHARS = 10000
# global limits across all clients
MAX_PENDING = int(os.environ.get("ASK_HAN_MAX_PENDING", "200"))
MAX_PER_HOUR = int(os.environ.get("ASK_HAN_MAX_PER_HOUR", "100"))
MAX_PER_CLIENT_HOUR = int(os.environ.get("ASK_HAN_MAX_PER_CLIENT_HOUR", "5"))
MAX_PER_CLIENT_PENDING = int(os.environ.get("ASK_HAN_MAX_PER_CLIENT_PENDING", "10"))

_RECEIPT_RE = re.compile(r"^[A-Za-z0-9_-]{20,128}$")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS questions (
  id TEXT PRIMARY KEY,
  receipt_hash TEXT NOT NULL UNIQUE,
  client_hash TEXT NOT NULL,
  question TEXT NOT NULL,
  answer TEXT,
  created_at REAL NOT NULL,
  answered_at REAL,
  mailed_at REAL
);
CREATE INDEX IF NOT EXISTS q_created ON questions(created_at);
CREATE INDEX IF NOT EXISTS q_client ON questions(client_hash, created_at);
"""


class StoreError(ValueError):
    """User-facing validation failure."""


class RateLimited(StoreError):
    """Too many questions; try later."""


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def default_db_path() -> str:
    return os.environ.get("ASK_HAN_DB", "ask_han.sqlite3")


class Store:
    def __init__(self, path: str | os.PathLike[str] | None = None):
        self.path = str(path or default_db_path())
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # Create the DB private from the start (no 0644 window) and make the -wal/-shm
        # files SQLite creates next to it private too.
        old_umask = os.umask(0o077)
        try:
            if not os.path.exists(self.path):
                os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))
            with closing(self._conn()) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.executescript(_SCHEMA)
        finally:
            os.umask(old_umask)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        return c

    # ---- public side -------------------------------------------------
    def create(self, question: str, client: str = "unknown") -> str:
        """Store a question; return the private receipt. Raises StoreError."""
        question = (question or "").strip()
        if not question:
            raise StoreError("question must not be empty")
        if len(question) > MAX_QUESTION_CHARS:
            raise StoreError(f"question too long (max {MAX_QUESTION_CHARS} characters)")
        if "\x00" in question:
            raise StoreError("question contains invalid characters")
        receipt = secrets.token_urlsafe(32)
        client_hash = _hash("client:" + client)
        now = time.time()
        with closing(self._conn()) as c:
            # serialise limit check + insert
            c.execute("BEGIN IMMEDIATE")
            try:
                pending = c.execute("SELECT COUNT(*) FROM questions WHERE answer IS NULL").fetchone()[0]
                hour = c.execute(
                    "SELECT COUNT(*) FROM questions WHERE created_at > ?", (now - 3600,)
                ).fetchone()[0]
                cpend, chour = c.execute(
                    "SELECT COALESCE(SUM(answer IS NULL),0), "
                    "COALESCE(SUM(created_at > ?),0) FROM questions WHERE client_hash=?",
                    (now - 3600, client_hash),
                ).fetchone()
                if pending >= MAX_PENDING or hour >= MAX_PER_HOUR:
                    raise RateLimited("inbox is full right now; try again later")
                if cpend >= MAX_PER_CLIENT_PENDING or chour >= MAX_PER_CLIENT_HOUR:
                    raise RateLimited("too many questions from you; try again later")
                c.execute(
                    "INSERT INTO questions(id,receipt_hash,client_hash,question,created_at) "
                    "VALUES(?,?,?,?,?)",
                    (secrets.token_hex(16), _hash(receipt), client_hash, question, now),
                )
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
        return receipt

    def get_by_receipt(self, receipt: str) -> dict | None:
        """Return {status, answer} or None for an unknown/malformed receipt."""
        if not isinstance(receipt, str) or not _RECEIPT_RE.match(receipt):
            return None
        with closing(self._conn()) as c:
            row = c.execute("SELECT answer FROM questions WHERE receipt_hash=?", (_hash(receipt),)).fetchone()
        if row is None:
            return None
        if row["answer"] is None:
            return {"status": "pending"}
        return {"status": "answered", "answer": row["answer"]}

    # ---- owner side --------------------------------------------------
    def list_questions(self, status: str = "pending", limit: int = 50) -> list[dict]:
        where = {"pending": "WHERE answer IS NULL", "answered": "WHERE answer IS NOT NULL", "all": ""}
        if status not in where:
            raise StoreError("status must be pending, answered or all")
        limit = max(1, min(int(limit), 200))
        with closing(self._conn()) as c:
            rows = c.execute(
                f"SELECT id, question, answer, created_at, answered_at FROM questions "
                f"{where[status]} ORDER BY created_at LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def answer(self, id: str, answer: str) -> bool:
        """Atomically record the answer; True only for the first answer."""
        answer = (answer or "").strip()
        if not answer:
            raise StoreError("answer must not be empty")
        if len(answer) > MAX_ANSWER_CHARS:
            raise StoreError(f"answer too long (max {MAX_ANSWER_CHARS} characters)")
        with closing(self._conn()) as c:
            cur = c.execute(
                "UPDATE questions SET answer=?, answered_at=? WHERE id=? AND answer IS NULL",
                (answer, time.time(), id),
            )
            return cur.rowcount == 1

    def purge(self, older_than_days: float, *, include_pending: bool = False) -> int:
        """Delete questions created more than `older_than_days` ago; return the count.

        Answered ones only by default, so unanswered questions are never silently
        dropped. Run `ask-han purge --days N` from cron as a retention policy.
        """
        if older_than_days < 0:
            raise StoreError("days must be >= 0")
        cutoff = time.time() - older_than_days * 86400
        sql = "DELETE FROM questions WHERE created_at < ?"
        if not include_pending:
            sql += " AND answer IS NOT NULL"
        with closing(self._conn()) as c:
            n = c.execute(sql, (cutoff,)).rowcount
            if n:
                c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return n

    # ---- mail side (MailStore protocol) -------------------------------
    def pending_mail(self) -> list[tuple[str, str]]:
        """Unanswered questions not yet mailed, oldest first: (id, question)."""
        with closing(self._conn()) as c:
            rows = c.execute(
                "SELECT id, question FROM questions "
                "WHERE mailed_at IS NULL AND answer IS NULL ORDER BY created_at"
            ).fetchall()
        return [(r["id"], r["question"]) for r in rows]

    def mark_sent(self, id: str) -> None:
        with closing(self._conn()) as c:
            c.execute(
                "UPDATE questions SET mailed_at=? WHERE id=? AND mailed_at IS NULL",
                (time.time(), id),
            )
