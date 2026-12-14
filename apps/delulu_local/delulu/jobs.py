"""Durable activity for one chat per bridge process. Only the owner runs the turn."""

import fcntl
import json
import math
import os
import time
import uuid
from pathlib import Path

from . import chat, checkpoints, personal, runners
from .store import DATA, atomic, prepare


def _root() -> Path:
    prepare(DATA)
    root = DATA / "tasks"
    prepare(root)
    return root


def _task_id(value) -> bool:
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _save(folder, state):
    state["updated"] = time.time()
    atomic(folder / "state.json", json.dumps(state, ensure_ascii=False).encode())


def _guard(folder, *, create=False):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    if create:
        flags |= os.O_CREAT | os.O_EXCL
    return os.fdopen(os.open(folder / "lock", flags, 0o600), "rb")


def _start(req):
    key = req["task"] if "task" in req else str(uuid.uuid4())
    if not _task_id(key):
        raise ValueError("Invalid task ID.")
    if req.get("team", "0") not in ("0", "1"):
        raise ValueError("Invalid team selection.")
    if req.get("provider") not in ("claude", "codex"):
        raise ValueError("Choose Claude or Codex.")
    if not isinstance(req.get("prompt"), str) or not req["prompt"].strip():
        raise ValueError("Write a message first.")
    folder = _root() / key
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise ValueError("This task ID is already in use.") from None
    state = {
        "id": key,
        "title": " ".join(personal.clean(req["prompt"]).split())[:100],
        "provider": req["provider"],
        "team": req.get("team") == "1",
        "stage": "Running",
        "workers": {},
        "result": None,
        "error": None,
    }

    def report(role, message):
        state["workers"][role] = message
        _save(folder, state)

    with _guard(folder, create=True) as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _save(folder, state)
        try:
            result = chat.ask(req, folder=folder, report=report)
            state["result"] = result["id"]
            if "checkpoint" in req:
                checkpoints.link(req["checkpoint"], req["provider"], result["id"])
        except Exception as exc:
            if isinstance(exc, runners.RunnerCancelled) or chat.cancel.is_set():
                state["stage"] = "Stopped"
                message = "Stopped."
            else:
                state["stage"] = "Failed"
                if state["result"]:
                    message = "Chat saved, but the checkpoint link failed."
                elif isinstance(exc, (ValueError, runners.RunnerError)):
                    message = runners.redact(str(exc))[:300] or "Chat failed."
                else:
                    message = "Chat failed while processing local data."
                state["error"] = message
            _save(folder, state)
            raise ValueError(message) from exc
        state["stage"] = "Complete"
        _save(folder, state)
        return result


def start(req) -> dict:
    """Run a single turn and return its indexed result to the originating app window."""
    try:
        return _start(req)
    except OSError as exc:
        raise ValueError("Could not save local activity.") from exc


def _read(folder):
    path = folder / "state.json"
    if path.is_symlink() or not path.is_file():
        return None
    state = json.loads(path.read_bytes())
    if state["id"] != folder.name:
        return None
    if state["stage"] != "Running":
        return state
    # Re-read under the lock. The owner may have saved a final state since the first read.
    with _guard(folder) as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return state
        state = json.loads(path.read_bytes())
        if state["stage"] == "Running":
            state["stage"] = "Interrupted"
            state["error"] = "The chat process exited before saving a result."
            _save(folder, state)
        return state


def listing() -> list[dict]:
    history = []
    for folder in _root().iterdir():
        if not _task_id(folder.name):
            continue
        try:
            prepare(folder)
            state = _read(folder)
            if (
                state
                and isinstance(state["title"], str)
                and state["provider"] in ("claude", "codex")
                and state["stage"] in ("Running", "Complete", "Stopped", "Failed", "Interrupted")
                and isinstance(state["team"], bool)
                and isinstance(state["workers"], dict)
                and all(isinstance(s, str) for s in state["workers"].values())
                and isinstance(state["result"], str | None)
                and isinstance(state["error"], str | None)
                and math.isfinite(state["updated"])
            ):
                history.append(state)
        except OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError:
            # A damaged record should not hide every other chat.
            continue
    return sorted(history, key=lambda item: item["updated"], reverse=True)[:20]
