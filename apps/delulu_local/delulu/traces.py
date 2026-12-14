"""Local dialogue index. Only allowlisted text is stored, never complete JSON records."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat as stat_mode
from contextlib import ExitStack, closing, contextmanager, suppress
from datetime import datetime
from pathlib import Path

from . import bronze
from .locations import trace_root

try:
    from compression import zstd
except ImportError:
    zstd = None

_INVALID_RECORD = (ValueError, RecursionError)
_SOURCE_ERRORS = (OSError, EOFError, UnicodeError) + ((zstd.ZstdError,) if zstd else ())
_FIELDS = "id, provider, title, updated, cwd, session_id, path"
_MAX_RECORD = 8 * 1024 * 1024
_MAX_TEXT = 16_384
_ARCHIVED = re.compile(r"[a-f0-9]{32}\.jsonl\.zst")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS traces (
    id TEXT PRIMARY KEY, provider TEXT, title TEXT, updated REAL,
    cwd TEXT, session_id TEXT, path TEXT, mode TEXT,
    inode INTEGER, size INTEGER, mtime INTEGER, offset INTEGER, checkpoint BLOB
);
CREATE INDEX IF NOT EXISTS recent ON traces(updated DESC);
CREATE TABLE IF NOT EXISTS bronze_refs (
    id TEXT PRIMARY KEY REFERENCES traces(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY, trace_id TEXT REFERENCES traces(id) ON DELETE CASCADE,
    role TEXT, text TEXT
);
CREATE INDEX IF NOT EXISTS dialogue ON messages(trace_id, id);
CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(text, content='messages', content_rowid='id');
CREATE TRIGGER IF NOT EXISTS add_words AFTER INSERT ON messages BEGIN
    INSERT INTO words(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS drop_words AFTER DELETE ON messages BEGIN
    INSERT INTO words(words, rowid, text) VALUES ('delete', old.id, old.text);
END;
"""

# These are user-role wrappers sent by the clients, not dialogue. Filter each
# content block separately so a real prompt in the same message survives.
_INJECTED = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<permissions instructions>",
    "<turn_aborted>",
    "<subagent_notification>",
    "<guardian_",
    "<image>",
    "<system-reminder>",
    "<local-command-",
    "<command-",
    "<task-notification>",
    "<ide_opened_file>",
    "<ide_selection>",
    "<user_instructions>",
    "<INSTRUCTIONS>",
    "<system_instruction>",
    "<system_instructions>",
    "<developer_instructions>",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<ADDITIONAL_METADATA>",
    "This session is being continued from a previous conversation",
)


def _sources(home, data_dir):
    for path in (home / ".dsh/sessions").glob("*/session-*/session.v*.jsonl.zstd"):
        yield "deepseek", path, path.parent.name + "/" + path.name
    for path in (home / ".gemini/tmp").glob("*/chats/session-*.json"):
        yield "gemini", path, path.parents[1].name + "/" + path.stem
    for path in (data_dir / "extras").glob("*/*.jsonl"):
        yield path.parent.name, path, "extras/" + path.stem
    for path in (data_dir / "chats").glob("*.jsonl"):
        yield "delulu", path, path.stem
    for provider in ("claude", "codex", "agy", "delulu"):
        for path in (data_dir / "cloud" / provider).glob("*.jsonl"):
            yield provider, path, "cloud/" + path.stem
    for folder in ("sessions", "archived_sessions"):
        for path in (home / ".codex" / folder).rglob("*.jsonl*"):
            if path.name.endswith((".jsonl", ".jsonl.zst")):
                # Archiving and compressing a rollout must preserve its URL.
                yield "codex", path, path.name.removesuffix(".zst").removesuffix(".jsonl")
    # Read only existing local copies. Sidechains share the parent sessionId,
    # and imported sessions may have the same relative path as a local copy.
    for root, prefix in ((home / ".claude/projects", ""), (data_dir / "modal/projects", "modal/")):
        for path in root.rglob("*.jsonl"):
            yield "claude", path, prefix + str(path.relative_to(root))
    for client in ("antigravity-cli", "antigravity"):
        for logs in (home / ".gemini" / client / "brain").glob("*/.system_generated/logs"):
            path = logs / "transcript_full.jsonl"
            if not path.is_file():
                path = logs / "transcript.jsonl"
            if path.is_file():
                yield "agy", path, client + "/" + logs.parents[1].name


def _text(content, role):
    if isinstance(content, str):
        parts = [content]
    elif isinstance(content, list):
        allowed = ("text", "input_text" if role == "user" else "output_text")
        parts = [b.get("text") for b in content if isinstance(b, dict) and b.get("type") in allowed]
    else:
        return ""
    visible = []
    for part in parts:
        if not isinstance(part, str):
            continue
        part = part.strip()
        if role == "user" and part.startswith(_INJECTED):
            continue
        if part:
            visible.append(part)
    # json.loads accepts lone UTF-16 surrogates, which SQLite refuses.
    return "\n".join(visible)[:_MAX_TEXT].encode("utf-8", "replace").decode()


def _dialogue(provider, record, state):
    kind = record.get("type")
    if provider == "deepseek":
        if kind == "session":
            state["session_id"] = record.get("id") or state["session_id"]
            state["cwd"] = record.get("cwd") or ""
            return
        if kind not in ("assistant/message", "user/message"):
            return
        data = record.get("data")
        if not isinstance(data, dict):
            return
        msg = data.get("message") if kind == "assistant/message" else data
        if not isinstance(msg, dict) or not isinstance(msg.get("source"), dict):
            return
        role = msg.get("role")
        if (kind, role, msg["source"].get("kind")) not in (
            ("assistant/message", "assistant", "model"),
            ("user/message", "user", "user"),
        ):
            return
        content = msg.get("content")
    elif provider == "codex":
        payload = record.get("payload")
        if not isinstance(payload, dict):
            return
        if kind == "session_meta":
            source = payload.get("source")
            subagent = source.get("subagent") if isinstance(source, dict) else None
            if isinstance(subagent, dict) and subagent.get("other") == "guardian":
                state["mode"] = "ignore"
            state["session_id"] = (
                payload.get("id") or payload.get("session_id") or state["session_id"]
            )
            state["cwd"] = payload.get("cwd") or state["cwd"]
            return
        if (
            payload.get("phase") in ("analysis", "reasoning")
            or payload.get("channel") == "analysis"
        ):
            return
        subtype = payload.get("type")
        if kind == "response_item" and subtype == "message":
            role, content = payload.get("role"), payload.get("content")
        elif kind == "event_msg" and subtype in ("user_message", "agent_message"):
            role = "user" if subtype == "user_message" else "assistant"
            content = payload.get("message")
        else:
            return
        # Older clients also write a second copy of messages as events.
        if state["mode"] and state["mode"] != kind:
            return
    elif provider == "gemini":
        if kind not in ("user", "gemini"):
            return
        role = "user" if kind == "user" else "assistant"
        content = record.get("content")
    elif provider in ("claude", "delulu"):
        message = record.get("message")
        if kind not in ("user", "assistant") or not isinstance(message, dict):
            return
        if (
            record.get("isMeta")
            or record.get("isCompactSummary")
            or "toolUseResult" in record
            or "tool_use_result" in record
            or record.get("parent_tool_use_id")
            or record.get("isReplay")
        ):
            return
        if message.get("role", kind) != kind:
            return
        state["session_id"] = record.get("sessionId") or state["session_id"]
        state["cwd"] = record.get("cwd") or state["cwd"]
        role, content = kind, message.get("content")
    else:
        content = record.get("content")
        if kind == "USER_INPUT" and record.get("source") == "USER_EXPLICIT":
            role = "user"
            if isinstance(content, str) and content.lstrip().startswith("<USER_REQUEST>"):
                content, end, _ = content.split("<USER_REQUEST>", 1)[1].partition("</USER_REQUEST>")
                if not end:
                    return
        elif kind == "PLANNER_RESPONSE" and record.get("source") == "MODEL":
            role = "assistant"
        else:
            return
    if role in ("user", "assistant"):
        text = _text(content, role)
        if text:
            if provider == "codex":
                state["mode"] = kind
            return role, text


def _records(stream, state):
    """Checkpoint complete records only. Bound memory even for huge tool outputs."""

    def read_line():
        line = stream.readline(_MAX_RECORD)
        if budget := state.get("decode_budget"):
            budget["remaining"] -= len(line)
            if budget["remaining"] < 0 or stream.tell() > bronze.MAX_FILE:
                raise OSError("Bronze transcript exceeds decoded size limit")
        return line

    while line := read_line():
        if len(line) == _MAX_RECORD and not line.endswith(b"\n"):
            while line and not line.endswith(b"\n"):
                line = read_line()
            if not line:
                return
            state["offset"] = stream.tell()
            continue
        try:
            record = json.loads(line)
        except _INVALID_RECORD:
            # The writer may still be appending to the final record.
            if not line.endswith(b"\n"):
                return
        else:
            if isinstance(record, dict):
                yield record
        state["offset"] = stream.tell()


def _checkpoint(stream, offset):
    # Detect truncate-and-regrow on the same inode without re-reading the file.
    stream.seek(0)
    digest = hashlib.blake2s(stream.read(min(offset, 4096)))
    if offset > 4096:
        start = max(4096, offset - 4096)
        stream.seek(start)
        digest.update(stream.read(offset - start))
    return digest.digest()


def _gemini(stream, state):
    raw = stream.read(64 * 1024**2 + 1)
    if len(raw) > 64 * 1024**2:
        raise OSError("Gemini chat over 64 MiB")
    try:
        doc = json.loads(raw)
        state["session_id"] = doc["sessionId"]
        for item in doc["messages"]:
            if isinstance(item, dict):
                yield item
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise OSError("Incomplete Gemini chat") from exc


def archive_catalog(data):
    """Source snapshots belong to the private collection, outside the search index."""
    db = data / "archive.sqlite3"
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            info = db.with_name(db.name + suffix).lstat()
        except FileNotFoundError:
            continue
        if (
            not stat_mode.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise PermissionError("Expected a private archive catalog")
    return db


@contextmanager
def archive_reader(db):
    """An interrupted first capture may have created the file but no table."""
    if not db.exists():
        yield None
        return
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        ready = conn.execute("SELECT 1 FROM sqlite_master WHERE name='copies'").fetchone()
        yield conn if ready else None


def archive_files(folder):
    """Primary copies only, never preceding revisions or invalid frames."""
    if folder.is_symlink() or not folder.is_dir():
        return
    with os.scandir(folder) as entries:
        for entry in entries:
            if _ARCHIVED.fullmatch(entry.name) and entry.is_file(follow_symlinks=False):
                yield entry.name[:32], folder / entry.name


def _candidates(home, data, conn, seen, remaining):
    def originals(sources):
        for provider, path, key in sources:
            trace_id = hashlib.sha256(
                f"{provider}/{key}".encode(errors="surrogateescape")
            ).hexdigest()[:32]
            yield provider, path, trace_id, None

    yield from originals(_sources(home, data))
    # Restore retained copies before bronze discovers duplicate native sessions.
    # Preserve existing index rows without re-reading their compressed bytes.
    with archive_reader(archive_catalog(data)) as catalog:
        for trace_id, path in archive_files(data / "archive"):
            if trace_id in seen:
                continue
            if (
                trace_id in remaining
                and not conn.execute("SELECT 1 FROM bronze_refs WHERE id=?", (trace_id,)).fetchone()
            ):
                remaining.pop(trace_id)
                seen.add(trace_id)
                continue
            row = (
                catalog
                and catalog.execute(
                    "SELECT provider,path,inode,size,mtime FROM copies WHERE id=?", (trace_id,)
                ).fetchone()
            )
            # An empty snapshot denotes a legacy copy with no catalog entry.
            yield (row[0] if row else None), path, trace_id, (row[1:] if row else ())
    yield from originals(bronze.sources(home, conn, seen))


def _archived_provider(path):
    """Infer the parser for legacy copies with no source metadata."""
    with path.open("rb") as raw, zstd.open(raw, "rb") as stream:
        for record in _records(stream, {"offset": 0}):
            kind = record.get("type")
            if isinstance(record.get("payload"), dict):
                return "codex"
            if kind in ("session", "user/message", "assistant/message"):
                return "deepseek"
            if kind in ("USER_INPUT", "PLANNER_RESPONSE"):
                return "agy"
            if kind in ("user", "assistant") and isinstance(record.get("message"), dict):
                return "claude"
            if isinstance(record.get("messages"), list) and "sessionId" in record:
                return "gemini"
        # Gemini chats are a single, possibly indented, JSON document.
        stream.seek(0)
        with suppress(OSError):
            next(_gemini(stream, {}), None)
            return "gemini"
    return None


def _index(conn, provider, path, trace_id, old, *, reference=None, snapshot=None):
    stat = path.stat(follow_symlinks=False)
    if not stat_mode.S_ISREG(stat.st_mode):
        return "skipped"
    signature = (str(path), stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if old and signature == (old["path"], old["inode"], old["size"], old["mtime"]):
        return "skipped"
    compressed = path.suffix in (".zst", ".zstd")
    if compressed and zstd is None:
        if old and old["path"] != str(path):
            conn.execute("DELETE FROM traces WHERE id=?", (trace_id,))
        return "unsupported"
    if not provider:
        provider = _archived_provider(path)
        if not provider:
            return "unsupported"
    # Read only the archive, but keep the source identity for parser selection,
    # session defaults, timestamps, and downstream filtering of subagents.
    if snapshot:
        signature = snapshot
    source = Path(signature[0])
    modified = signature[3] / 1e9 if snapshot else stat.st_mtime
    with ExitStack() as stack:
        if reference:
            home, budget = reference
            if stat.st_size > min(bronze.MAX_FILE, budget["remaining"]):
                return "bronze_deferred"
            if not compressed:
                budget["remaining"] -= stat.st_size
            stream = stack.enter_context(bronze.open_reference(home, path, signature[1:]))
        else:
            stream = stack.enter_context(path.open("rb"))
        if compressed:
            stream = stack.enter_context(zstd.open(stream, "rb"))
        append = (
            old
            and provider != "gemini"
            and not compressed
            and old["inode"] == stat.st_ino
            and old["path"] == str(path)
            and stat.st_size > old["size"]
            and _checkpoint(stream, old["offset"]) == old["checkpoint"]
        )
        if append:
            state = dict(old)
        else:
            stream.seek(0)
            conn.execute("DELETE FROM traces WHERE id=?", (trace_id,))
            conn.execute("INSERT INTO traces(id, provider) VALUES (?,?)", (trace_id, provider))
            session = (
                source.parents[2].name
                if provider == "agy" and source.parent.name == "logs"
                else source.name.split(".jsonl")[0]
            )
            state = {
                "title": "",
                "cwd": "",
                "session_id": session,
                "mode": "",
                "offset": 0,
                "updated": 0,
            }
        if reference:
            if compressed:
                state["decode_budget"] = budget
            if source.name == "audit.jsonl":
                state["session_id"] = source.parent.name
        for record in (_gemini if provider == "gemini" else _records)(stream, state):
            message = _dialogue(
                "delulu" if source.parents[1].name == "extras" else provider, record, state
            )
            if state["mode"] == "ignore":
                break
            if not message:
                continue
            role, text = message
            if not state["title"]:
                state["title"] = " ".join(text[:300].split())[:120]
            state["updated"] = modified
            timestamp = (
                record.get("timestamp")
                or record.get("created_at")
                or record.get("_audit_timestamp")
            )
            if provider == "deepseek" and isinstance(record.get("time"), int):
                with suppress(OverflowError, ValueError, OSError):
                    state["updated"] = datetime.fromtimestamp(record["time"] / 1000).timestamp()
            if isinstance(timestamp, str):
                with suppress(ValueError, OSError, OverflowError):
                    state["updated"] = datetime.fromisoformat(timestamp).timestamp()
            conn.execute(
                "INSERT INTO messages(trace_id, role, text) VALUES (?,?,?)", (trace_id, role, text)
            )
        checkpoint = None if compressed else _checkpoint(stream, state["offset"])
    conn.execute(
        """UPDATE traces SET title=?, updated=?, cwd=?, session_id=?, mode=?,
           path=?, inode=?, size=?, mtime=?, offset=?, checkpoint=? WHERE id=?""",
        (
            state["title"],
            state["updated"],
            str(state["cwd"]),
            str(state["session_id"]),
            state["mode"],
            *signature,
            state["offset"],
            checkpoint,
            trace_id,
        ),
    )
    return "indexed"


def scan(db: Path, home: Path) -> dict[str, int]:
    """Index changed transcripts and retain locally archived entries."""
    db.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not db.exists():
        db.touch(mode=0o600, exist_ok=True)
    counts = {"files": 0, "indexed": 0, "skipped": 0, "removed": 0, "errors": 0, "unsupported": 0}
    with closing(sqlite3.connect(db, timeout=30)) as conn, conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(_SCHEMA)
        conn.execute("BEGIN IMMEDIATE")
        remaining = {row["id"]: row for row in conn.execute("SELECT * FROM traces")}
        seen = set()
        home = home.absolute()
        app = db.parent.absolute()
        data = trace_root(app)
        roots = {root: root.resolve() for root in (home, data)}
        budget = {"remaining": bronze.MAX_SCAN}
        counts.update(bronze_files=0, bronze_deferred=0)
        for provider, path, trace_id, snapshot in _candidates(home, data, conn, seen, remaining):
            reference = path.is_relative_to(home / bronze.ROOT)
            root = data if path.is_relative_to(data) else home
            if (
                trace_id in seen
                or path.is_symlink()
                or path.resolve() != roots[root] / path.relative_to(root)
            ):
                continue
            old = remaining.get(trace_id)
            if snapshot is None:
                seen.add(trace_id)
                remaining.pop(trace_id, None)
            counts["files"] += 1
            conn.execute("SAVEPOINT source")
            try:
                result = _index(
                    conn,
                    provider,
                    path,
                    trace_id,
                    old,
                    reference=(home, budget) if reference else None,
                    snapshot=snapshot,
                )
                counts[result] += 1
                if snapshot is not None and result == "indexed":
                    seen.add(trace_id)
                    remaining.pop(trace_id, None)
                if reference and result in ("indexed", "skipped"):
                    counts["bronze_files"] += 1
                    if result == "indexed":
                        conn.execute(
                            "INSERT OR IGNORE INTO bronze_refs(id) VALUES (?)", (trace_id,)
                        )
            except _SOURCE_ERRORS:
                conn.execute("ROLLBACK TO source")
                counts["errors"] += 1
            finally:
                conn.execute("RELEASE source")
        conn.executemany("DELETE FROM traces WHERE id=?", ((key,) for key in remaining))
        counts["removed"] = len(remaining)
        counts["traces"] = conn.execute("SELECT count(*) FROM traces WHERE title!=''").fetchone()[0]
        counts["messages"] = conn.execute("SELECT count(*) FROM messages").fetchone()[0]
        counts["bronze_traces"] = conn.execute(
            "SELECT count(*) FROM traces JOIN bronze_refs USING(id) WHERE title!=''"
        ).fetchone()[0]
    return counts


def archive_folder(db: Path) -> Path | None:
    """Keep index lookups available if the private collection is missing or unsafe."""
    try:
        return trace_root(db.parent) / "archive"
    except OSError:
        return None


@contextmanager
def _reader(db):
    # The first background scan can still be creating the schema.
    if not db.exists():
        yield None
        return
    with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        ready = conn.execute("SELECT 1 FROM sqlite_master WHERE name='traces'").fetchone()
        yield conn if ready else None


def search(db: Path, query: str = "", limit: int = 50) -> list[dict]:
    """Newest first. Treat user input as literal prefix terms, never FTS syntax."""
    sql = f"SELECT {_FIELDS} FROM traces WHERE title!=''"
    params = []
    terms = re.findall(r"\w+", query[:512])[:16]
    if terms:
        sql += """ AND (id IN (SELECT messages.trace_id FROM words
                   JOIN messages ON messages.id=words.rowid WHERE words MATCH ?)
                   OR instr(lower(provider || ' ' || cwd || ' ' || session_id), lower(?)))"""
        params.extend((" AND ".join(f'"{term}"*' for term in terms), query.strip()))
    elif query.strip():
        return []
    sql += " ORDER BY updated DESC, id LIMIT ?"
    params.append(max(0, min(limit, 500)))
    with _reader(db) as conn:
        return [dict(row) for row in conn.execute(sql, params)] if conn else []


def get(db: Path, trace_id: str) -> dict | None:
    """Return up to 100 recent messages in original file order."""
    with _reader(db) as conn:
        if not conn:
            return None
        row = conn.execute(
            f"SELECT {_FIELDS} FROM traces WHERE id=? AND title!=''", (trace_id,)
        ).fetchone()
        if not row:
            return None
        rows = conn.execute(
            "SELECT role, text FROM messages WHERE trace_id=? ORDER BY id DESC LIMIT 100",
            (trace_id,),
        )
        return {**row, "messages": [dict(message) for message in rows][::-1]}
