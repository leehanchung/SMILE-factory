"""On-demand, read-only timeline. Never return raw records, tool payloads or paths."""

import io
import os
import re
import stat
import sys
from collections import Counter, deque
from compression import zstd
from datetime import UTC, datetime
from pathlib import Path

from . import personal, traces

_MAX_BYTES = 32 * 1024**2
_TOOL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_.:-]{0,79}")
_AGENT_TOOLS = {"agent", "task", "spawn_agent", "invoke_subagent", "subagent"}
_DIALOGUE = ("user", "assistant")


def _read(path, signature=None):
    """Open each component without following links, including archive parents."""
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid trace path")
    # macOS reports /var and /tmp aliases for its private temporary directories.
    if sys.platform == "darwin" and path.parts[1:2] in (("var",), ("tmp",)):
        path = Path("/private").joinpath(*path.parts[1:])
    flags = os.O_RDONLY | os.O_NOFOLLOW
    folder = os.open("/", flags | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
        fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > _MAX_BYTES
        ):
            raise OSError("Unavailable trace")
        if signature and (info.st_ino, info.st_size, info.st_mtime_ns) != signature:
            raise OSError("Trace changed since indexing")
        if path.suffix in (".zst", ".zstd"):
            with zstd.open(stream, "rb") as decoded:
                body = decoded.read(_MAX_BYTES + 1)
        else:
            body = stream.read(_MAX_BYTES + 1)
        if len(body) > _MAX_BYTES:
            raise OSError("Large trace")
        return body


def _when(record):
    value = record.get("timestamp") or record.get("created_at") or record.get("time")
    try:
        if isinstance(value, str):
            dt = datetime.fromisoformat(value)
        elif isinstance(value, (float, int)):
            dt = datetime.fromtimestamp(value / 1000, UTC)
        else:
            return ""
        return dt.astimezone().isoformat(timespec="seconds")
    except ValueError, OSError, OverflowError:
        return ""


def _event(kind, text, when="", detail=""):
    return {"kind": kind, "text": personal.clean(text), "when": when, "detail": detail}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _blocks(value):
    return (part for part in value if isinstance(part, dict)) if isinstance(value, list) else ()


def _activity(provider, record, embedded):
    """Allowlist invocation names and fixed lifecycle labels, never free-form metadata."""
    kind = record.get("type")
    if provider == "deepseek":
        data = _dict(record.get("data"))
        if kind == "assistant/message":
            msg = _dict(data.get("message"))
            if msg.get("role") == "assistant" and _dict(msg.get("source")).get("kind") == "model":
                for block in _blocks(msg.get("content")):
                    if block.get("type") == "tool-call":
                        if isinstance(block.get("id"), str):
                            embedded.add(block["id"])
                        yield "tools", block.get("name")
        elif kind == "tool/call":
            # v4 records each embedded invocation again when execution starts.
            cid = data.get("callId")
            if isinstance(cid, str) and cid in embedded:
                embedded.discard(cid)
            else:
                yield "tools", data.get("name")
        elif kind in ("agent/spawned", "subagent/start"):
            yield "subagent", "Subagent started"
    elif provider == "claude" and kind == "assistant" and not record.get("isMeta"):
        msg = _dict(record.get("message"))
        if msg.get("role", "assistant") == "assistant":
            for block in _blocks(msg.get("content")):
                if block.get("type") in ("tool_use", "server_tool_use"):
                    yield "tools", block.get("name")
    elif provider == "codex":
        payload = _dict(record.get("payload"))
        subtype = payload.get("type")
        if kind == "response_item":
            if subtype in ("function_call", "custom_tool_call"):
                yield "tools", payload.get("name")
            elif subtype == "web_search_call":
                yield "tools", "web_search"
            elif subtype == "agent_message":
                yield "subagent", "Subagent message"
        elif kind == "event_msg" and subtype in ("turn_aborted", "context_compacted"):
            yield "event", "Turn interrupted" if subtype == "turn_aborted" else "Context compacted"
    elif provider == "agy" and kind == "PLANNER_RESPONSE" and record.get("source") == "MODEL":
        for call in _blocks(record.get("tool_calls")):
            yield "tools", call.get("name")


def _parse(provider, body):
    state = {"mode": "", "session_id": "", "cwd": "", "offset": 0}
    events = deque(maxlen=300)
    embedded = set()
    tools = Counter()
    first = ""

    def flush():
        if not tools:
            return
        total = tools.total()
        detail = ", ".join(
            name if count == 1 else f"{name} ×{count}" for name, count in tools.items()
        )
        events.append(
            _event("tools", f"{total} tool call" + ("s" if total != 1 else ""), first, detail)
        )
        tools.clear()

    for record in traces._records(io.BytesIO(body), state):
        message = traces._dialogue(provider, record, state)
        if state["mode"] == "ignore":
            return []
        when = _when(record)
        if message:
            flush()
            events.append(_event(*message, when))
        for kind, value in _activity(provider, record, embedded):
            if kind == "tools":
                if (
                    not isinstance(value, str)
                    or not _TOOL_NAME.fullmatch(value)
                    or personal.clean(value) != value
                ):
                    value = "tool"
                if value.casefold() in _AGENT_TOOLS:
                    flush()
                    events.append(_event("subagent", "Subagent started", when))
                    continue
                if not tools:
                    first = when
                tools[value if len(tools) < 12 or value in tools else "other"] += 1
            else:
                flush()
                events.append(_event(kind, value, when))
    flush()
    # Keep adjacent activity between the latest hundred visible messages.
    positions = [i for i, event in enumerate(events) if event["kind"] in _DIALOGUE]
    if not positions:
        return []
    return list(events)[positions[-100] if len(positions) > 100 else 0 :]


def events(db: Path, key: str) -> list[dict]:
    """Look up paths by trace ID only. Keep the index as a bounded fallback."""
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key):
        raise ValueError("Invalid trace ID")
    entry = traces.get(db, key)
    if not entry:
        raise ValueError("Conversation unavailable. Refresh the session list.")
    provider = entry["provider"]
    source = Path(entry["path"])
    if (
        provider in ("deepseek", "codex", "claude", "agy", "delulu")
        and "extras" not in source.parts
    ):
        with traces._reader(db) as conn:
            row = conn.execute("SELECT inode,size,mtime FROM traces WHERE id=?", (key,)).fetchone()
        if row:
            candidates = [(source, tuple(row))]
            if archive := traces.archive_folder(db):
                candidates.append((archive / (key + ".jsonl.zst"), None))
            for path, signature in candidates:
                try:
                    items = _parse(provider, _read(path, signature))
                except OSError, ValueError, EOFError, zstd.ZstdError, RecursionError:
                    continue
                if items:
                    return items
    return [_event(m["role"], m["text"]) for m in entry["messages"] if m["role"] in _DIALOGUE]
