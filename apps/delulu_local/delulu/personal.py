"""Source-backed context for the Mac app and its project-scoped tools."""

import json
import os
import re
import stat
import sys
from compression import zstd
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path

from . import traces, vault
from .store import CHIEF, DATA, DB, VAULT

# Apply to material leaving local search, not to the private archive.
_SECRET = re.compile(
    r"(?i)\b(?:bearer\s+\S+|(?:\w+[_-])?"
    r"(?:api[_-]?key|access[_-]?token|token|password|secret|authorization)"
    r"""["']?\s*[:=]\s*(?:"[^"\r\n]*"?|'[^'\r\n]*'?|(?:bearer|basic)\s+\S+|[^\s"',}]+)"""
    r"|(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w.-]{12,})"
    r"|-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?(?:-----END [^-]*PRIVATE KEY-----|\Z)"
)


def clean(text: str) -> str:
    return _SECRET.sub("[redacted]", text)


def stamp(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="minutes")


def _codex_worker(path, archive):
    """Inspect only the rollout header. Ordinary forks can also have parent_thread_id."""
    for candidate in (path, archive):
        if candidate is None or not candidate.is_absolute() or ".." in candidate.parts:
            continue
        if sys.platform == "darwin" and candidate.parts[1:2] in (("var",), ("tmp",)):
            candidate = Path("/private").joinpath(*candidate.parts[1:])
        try:
            with ExitStack() as stack:
                flags = os.O_RDONLY | os.O_NONBLOCK
                if hasattr(os, "O_NOFOLLOW_ANY"):
                    fd = os.open(candidate, flags | os.O_NOFOLLOW_ANY)
                else:
                    flags |= os.O_NOFOLLOW
                    folder = None
                    for part in candidate.parts[:-1]:
                        folder = os.open(part, flags | os.O_DIRECTORY, dir_fd=folder)
                        stack.callback(os.close, folder)
                    fd = os.open(candidate.name, flags, dir_fd=folder)
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.getuid()
                    or info.st_nlink != 1
                ):
                    continue
                stream = stack.enter_context(os.fdopen(fd, "rb", closefd=False))
                if candidate.suffix == ".zst":
                    stream = stack.enter_context(zstd.open(stream, "rb"))
                header = json.loads(stream.readline(128 * 1024))
        except OSError, ValueError, EOFError, zstd.ZstdError, RecursionError:
            continue
        if not isinstance(header, dict) or header.get("type") != "session_meta":
            return False
        payload = header.get("payload")
        source = payload.get("source") if isinstance(payload, dict) else None
        return isinstance(source, dict) and "subagent" in source
    return False


def recent(query="", limit=12, db=DB):
    query = query.strip()
    items = []
    archive = traces.archive_folder(db)
    candidates = traces.search(db, query, min(500, limit * 8))

    for row in candidates:
        if not query and row["provider"] not in {
            "claude",
            "codex",
            "agy",
            "gemini",
            "deepseek",
            "cursor",
            "vscode",
            "delulu",
            "cloud",
        }:
            continue
        title = row["title"]
        if not query and (
            title.startswith(
                (
                    "Run a delulu sweep.",
                    "[external_agent_tool_call:",
                    "[delulu worker]",
                    "Synthetic parallel test. No tools, files",
                    "Synthetic test, no tool use. Output just",
                    "Reply only with MAC_SESSION_1402",
                )
            )
            or (title.startswith("[") and "this message came through" in title[:60].casefold())
        ):
            continue
        path = Path(row["path"])
        sub = "subagents" in path.parts or (
            row["provider"] == "codex"
            and _codex_worker(path, archive / f"{row['id']}.jsonl.zst" if archive else None)
        )
        if not query and sub:
            continue
        items.append(
            {
                "id": row["id"],
                "title": clean(title),
                "provider": row["provider"],
                "project": clean(Path(row["cwd"]).name)[:200],
                "when": stamp(row["updated"]),
                "subagent": sub,
                "modal": "modal" in path.parts,
                "cloud": "cloud" in path.parts,
            }
        )
        if len(items) == limit:
            break
    return items


def context(key, db=DB, budget=12000):
    entry = traces.get(db, key)
    if not entry:
        raise ValueError("Conversation unavailable. Search again for its current id.")
    messages = entry["messages"]
    # Preserve the initial objective even when the active transcript exceeds 100 turns.
    with traces._reader(db) as conn:
        first = conn.execute(
            "SELECT text FROM messages WHERE trace_id=? AND role='user' ORDER BY id LIMIT 1", (key,)
        ).fetchone()
    goal = first[0] if first else ""
    if messages and messages[0] == {"role": "user", "text": goal}:
        messages = messages[1:]
    tail = []
    for msg in reversed(messages):
        if budget <= 0:
            break
        # Redact before clipping so the budget cannot strip the label off a credential.
        text = clean(msg["text"])
        size = min(budget, 4000)
        if len(text) > size:
            text = "…" + text[len(text) - size + 1 :]
        tail.append({"role": msg["role"], "text": text})
        budget -= len(text)
    return {
        "id": key,
        "provider": entry["provider"],
        "project": entry["cwd"],
        "session": entry["session_id"],
        "when": stamp(entry["updated"]),
        "original_request": clean(goal)[:3000],
        "recent_messages": tail[::-1],
        "history_is_partial": True,
    }


def search_notes(query, limit=10, root=VAULT):
    return [{**v, "snippet": clean(v["snippet"])} for v in vault.search(root, query, limit)]


def briefing(root=CHIEF, limit=8):
    state = root / "state"

    def read(name):
        # Reject links at both directory levels as well as the discovered state file.
        flags = os.O_RDONLY | os.O_NOFOLLOW
        try:
            with ExitStack() as stack:
                base = os.open(root, flags | os.O_DIRECTORY)
                stack.callback(os.close, base)
                folder = os.open("state", flags | os.O_DIRECTORY, dir_fd=base)
                stack.callback(os.close, folder)
                fd = os.open(name, flags | os.O_NONBLOCK, dir_fd=folder)
                stack.callback(os.close, fd)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return ""
                with os.fdopen(fd, "rb", closefd=False) as f:
                    return f.read(128 if name == "last_sweep" else -1).decode(errors="replace")
        except OSError:
            return ""

    last = read("last_sweep").strip()
    if not re.fullmatch(r"\d{4}-\d\d-\d\d(?:[T ][0-9:.+-]+Z?)?|\d{10}(?:\.\d+)?", last):
        last = ""
    rows = []
    seen = set()
    for line in reversed(read("items.jsonl").splitlines()):
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict) or not item.get("source") or not item.get("title"):
            continue
        key = str(item.get("key", item["title"]))
        if key in seen:
            continue
        seen.add(key)
        rows.append(
            {
                k: clean(str(item.get(k, "")))[:1400]
                for k in ("ts", "title", "urgency", "why", "source")
            }
        )
        if len(rows) == limit:
            break
    return {
        "last_sweep": last,
        "recent_findings": rows,
        "source": str(state / "items.jsonl"),
        "note": "History only. Verify whether these have since been handled.",
    }


def health(data=DATA):
    path = data / "index.json"
    return json.loads(path.read_text()) if path.exists() else {"scanning": True}
