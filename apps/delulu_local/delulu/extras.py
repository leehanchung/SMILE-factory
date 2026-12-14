"""Retain local editor dialogue and Codex threads with missing rollout files."""

import hashlib
import json
import os
import re
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_ERRORS = (OSError, ValueError, sqlite3.Error, RecursionError)


def _safe(root, path):
    current = root
    if root.is_symlink():
        return False
    for part in path.relative_to(root).parts:
        current = current / part
        if current.is_symlink():
            return False
    return path.is_file() and path.stat().st_uid == os.getuid()


def _db(path):
    if any(Path(str(path) + suffix).is_symlink() for suffix in ("-wal", "-shm", "-journal")):
        raise PermissionError("Unexpected SQLite sidecar link")
    conn = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("BEGIN")
    return conn


def _object(value):
    if not isinstance(value, (str, bytes)):
        return {}
    try:
        obj = json.loads(value)
    except ValueError, RecursionError:
        return {}
    return obj if isinstance(obj, dict) else {}


def _array(obj, key):
    value = obj.get(key)
    return value if isinstance(value, list) else []


def _line(session, role, text, when, **source):
    if not isinstance(text, str) or not text.strip():
        return b""
    if role == "user" and text.lstrip().startswith(
        (
            "# AGENTS.md instructions",
            "<environment_context>",
            "<system-reminder>",
            "<guardian_",
            "<subagent_notification>",
        )
    ):
        return b""
    try:
        timestamp = datetime.fromtimestamp(when / 1000, UTC).isoformat()
    except TypeError, ValueError, OverflowError, OSError:
        return b""
    record = {
        "sessionId": session,
        "type": role,
        "timestamp": timestamp,
        "message": {"role": role, "content": text},
        "source": {k: v for k, v in source.items() if isinstance(v, (str, int))},
    }
    return (json.dumps(record) + "\n").encode()


def _cursor(path):
    with closing(_db(path)) as conn:
        for key, value in conn.execute(
            "SELECT key,value FROM cursorDiskKV WHERE key GLOB 'composerData:*'"
        ):
            doc = _object(value)
            session = key.removeprefix("composerData:")
            if not doc or not session or doc.get("composerId", session) != session:
                continue
            lines = []
            for header in _array(doc, "fullConversationHeadersOnly"):
                if not isinstance(header, dict) or not isinstance(header.get("bubbleId"), str):
                    continue
                bubble = header["bubbleId"]
                row = conn.execute(
                    "SELECT value FROM cursorDiskKV WHERE key=?", (f"bubbleId:{session}:{bubble}",)
                ).fetchone()
                item = _object(row[0]) if row else {}
                if item.get("isThought") or item.get("bubbleId", bubble) != bubble:
                    continue
                role = item.get("type")
                if role not in (1, 2):
                    continue
                # Cursor clientStartTime is relative to the client process.
                when = item.get("createdAt") or doc.get("createdAt") or doc.get("lastUpdatedAt")
                lines.append(
                    _line(
                        session,
                        "user" if role == 1 else "assistant",
                        item.get("text"),
                        when,
                        bubbleId=bubble,
                    )
                )
            yield "cursor", "composer", session, b"".join(lines)


def _workspace(path, provider):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as source:
        doc = _object(source.read())
    session = doc.get("sessionId") or path.stem
    if not isinstance(session, str):
        return
    lines = []
    for request in _array(doc, "requests"):
        if not isinstance(request, dict):
            continue
        when = request.get("timestamp") or doc.get("creationDate")
        message = request.get("message")
        prompt = message.get("text") if isinstance(message, dict) else message
        lines.append(_line(session, "user", prompt, when, requestId=request.get("requestId")))
        parts = []
        for part in _array(request, "response"):
            if not isinstance(part, dict) or part.get("kind") not in (
                None,
                "markdownContent",
                "markdown",
            ):
                continue
            value = part.get("value", part.get("content"))
            if isinstance(value, dict):
                value = value.get("value")
            if isinstance(value, str):
                parts.append(value)
        lines.append(
            _line(session, "assistant", "".join(parts), when, responseId=request.get("responseId"))
        )
    yield provider, "workspace", session, b"".join(lines)


def _codex(path):
    present = set()
    for name in ("sessions", "archived_sessions"):
        root = path.parent / name
        if root.is_symlink():
            continue
        for rollout in root.rglob("*.jsonl*"):
            if rollout.name.endswith((".jsonl", ".jsonl.zst")) and not rollout.is_symlink():
                present.update(_UUID.findall(rollout.name.lower()))
    with closing(_db(path)) as conn:
        for (session,) in conn.execute("SELECT DISTINCT thread_id FROM thread_items"):
            if (
                not isinstance(session, str)
                or not _UUID.fullmatch(session)
                or session.lower() in present
            ):
                continue
            lines = []
            rows = conn.execute(
                """SELECT item_type,created_at_ms,item_json FROM thread_items
                 WHERE thread_id=? AND item_type IN ('userMessage','agentMessage') ORDER BY rollout_ordinal""",
                (session,),
            )
            for kind, when, raw in rows:
                item = _object(raw)
                if item.get("type", kind) != kind or item.get("phase") in ("analysis", "reasoning"):
                    continue
                if kind == "userMessage":
                    for block in _array(item, "content"):
                        if isinstance(block, dict) and block.get("type") == "text":
                            lines.append(
                                _line(
                                    session, "user", block.get("text"), when, itemId=item.get("id")
                                )
                            )
                else:
                    lines.append(
                        _line(session, "assistant", item.get("text"), when, itemId=item.get("id"))
                    )
            yield "codex", "projection", session, b"".join(lines)


def _inputs(home):
    apps = home / "Library/Application Support"
    cursor = apps / "Cursor/User/globalStorage/state.vscdb"
    codex = home / ".codex/thread_history_1.sqlite"
    for path, loader in ((cursor, _cursor), (codex, _codex)):
        if _safe(home, path):
            yield loader(path)
    for app, provider in (("Code", "vscode"), ("Cursor", "cursor")):
        root = apps / app / "User/workspaceStorage"
        for path in root.glob("*/chatSessions/*.json"):
            if _safe(home, path):
                yield _workspace(path, provider)


def sync(data: Path, home: Path) -> dict[str, int]:
    """Count nonempty sessions retained, including unchanged copies. Leave old exports intact."""
    from .store import atomic, prepare

    counts = {"extra_files": 0, "extra_errors": 0}
    prepare(data)
    for stream in _inputs(home):
        try:
            for provider, kind, session, body in stream:
                if not body:
                    continue
                prepare(data / "extras")
                folder = data / "extras" / provider
                prepare(folder)
                key = hashlib.sha256(f"{kind}:{session}".encode()).hexdigest()
                dest = folder / (key + ".jsonl")
                if dest.is_symlink():
                    raise PermissionError("Unexpected export symlink")
                if dest.exists():
                    info = dest.lstat()
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.getuid()
                        or info.st_nlink != 1
                    ):
                        raise PermissionError("Unsafe export")
                    if not info.st_mode & 0o077 and info.st_size == len(body):
                        with os.fdopen(os.open(dest, os.O_RDONLY | os.O_NOFOLLOW), "rb") as old:
                            if old.read() == body:
                                counts["extra_files"] += 1
                                continue
                atomic(dest, body)
                counts["extra_files"] += 1
        except _ERRORS:
            counts["extra_errors"] += 1
    return counts
