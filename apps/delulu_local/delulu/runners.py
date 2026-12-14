"""Local agent runners for the delulu phone-handoff app (stdlib only, Python 3.11+).

One entry point, :func:`run`, drives one of three local backends:

* ``claude`` – Claude Code CLI in print mode with stream-json output.
* ``codex``  – Codex CLI ``exec --json`` in a read-only sandbox.
* ``ollama`` – a local Ollama server reached over loopback HTTP on a fixed port.

Design rules:

* Child processes get an argv list (never a shell). The prompt goes through stdin,
  so it never shows up in ``ps`` output and can't be read as a flag.
* No permission-bypass flags. Tools and MCP are switched off or restricted where
  the CLI allows it (see ``claude_args`` / ``codex_args``).
* ``emit(kind, text)`` only gets:
    - ``"assistant"``: answer text chunks,
    - ``"status"``: short, fixed, non-sensitive progress strings (no tool inputs/outputs),
    - ``"session"``: the native session id (when it is first seen or when it changes).
  Raw tool output, reasoning text, commands and file contents are never emitted.
* ``raw(line)`` (optional) gets every raw stdout line / NDJSON line, for local
  capture only.
* Error messages are redacted and truncated before they are raised.
"""

from __future__ import annotations

import json
import os
import pathlib
import queue
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from collections.abc import Callable
from contextlib import suppress
from typing import Any

__all__ = [
    "PROVIDERS",
    "RunnerCancelled",
    "RunnerError",
    "RunnerTimeout",
    "claude_args",
    "codex_args",
    "redact",
    "run",
]

Emit = Callable[[str, str], None]
Raw = Callable[[str], None]

PROVIDERS = ("claude", "codex", "ollama")

TOTAL_TIMEOUT_S: float = 30 * 60
IDLE_TIMEOUT_S: float = 10 * 60
KILL_GRACE_S: float = 3.0
POLL_INTERVAL_S: float = 0.1

OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
MAX_OLLAMA_SESSIONS = 32

MAX_LINE_BYTES = 8 * 1024 * 1024
STDERR_TAIL_BYTES = 8 * 1024
ERROR_TEXT_LIMIT = 300
REDACTED = "[redacted]"

_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:\-]{0,127}")
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\-]{0,127}")
_TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_.\-]")


class RunnerError(Exception):
    """A run failed. ``str(exc)`` is redacted and safe to show the user."""

    def __init__(self, message: str, *, session_id: str | None = None) -> None:
        super().__init__(message)
        self.session_id = session_id


class RunnerCancelled(RunnerError):
    """The run was cancelled through the ``cancel`` event."""


class RunnerTimeout(RunnerError):
    """The run went over the total or idle timeout."""


_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]{8,}")
_KV_RE = re.compile(
    r"(?i)\b([\w.\-]*(?:api[_-]?key|access[_-]?key|token|secret|passw(?:or)?d|"
    r"authorization|cookie|credential)[\w.\-]*)(\"?\s*[:=]\s*\"?)([^\s\"',;&]+)"
)
_TOKEN_RES = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]*"),
    # Long opaque strings (API keys, hashes). 40+ chars, so UUIDs and session ids survive.
    re.compile(r"\b[A-Za-z0-9_\-]{40,}\b"),
)
_SECRET_ENV_NAME_RE = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|AUTH)")


def _env_secret_values() -> list[str]:
    values = {v for k, v in os.environ.items() if _SECRET_ENV_NAME_RE.search(k) and len(v) >= 8}
    return sorted(values, key=len, reverse=True)


def redact(text: str) -> str:
    """Redact secret-looking values: secret env var values, key=value pairs, known token shapes."""
    for value in _env_secret_values():
        text = text.replace(value, REDACTED)
    text = _BEARER_RE.sub(REDACTED, text)
    text = _KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}", text)
    for pattern in _TOKEN_RES:
        text = pattern.sub(REDACTED, text)
    return text


def _sanitize(text: Any, limit: int = ERROR_TEXT_LIMIT) -> str:
    text = " ".join(redact(str(text)).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text


def _stderr_summary(data: bytes) -> str:
    lines = [ln.strip() for ln in data.decode("utf-8", "replace").splitlines() if ln.strip()]
    return _sanitize(" | ".join(lines[-3:])) if lines else ""


def _valid_id(value: Any) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _check_session_id(session_id: str | None) -> None:
    if session_id is not None and not _valid_id(session_id):
        raise RunnerError("Invalid session id")


def _check_model(model: str | None) -> None:
    if model is not None and _MODEL_RE.fullmatch(model) is None:
        raise RunnerError("Invalid model name")


def tool_config():
    root = pathlib.Path(__file__).resolve().parent.parent
    return {"command": str(root / ".venv/bin/python"), "args": [str(root / "tools_server.py")]}


def claude_args(session_id: str | None, model: str | None) -> list[str]:
    """Arguments after the ``claude`` executable. The prompt is read from stdin."""
    args = [
        "-p",
        "--verbose",
        "--output-format",
        "stream-json",
        "--restricted",
        "--strict-mcp-config",
        "--tools",
        "",
        "--mcp-config",
        json.dumps({"mcpServers": {"delulu": tool_config()}}),
        "--allowedTools",
        "mcp__delulu",
        "--permission-prompts",
        "none",
    ]
    if model:
        args += ["--model", model]
    if session_id:
        args += ["--resume", session_id]
    return args


def codex_args(session_id: str | None, model: str | None) -> list[str]:
    """Arguments after the ``codex`` executable. ``-`` makes codex read the prompt from stdin."""
    tool = tool_config()
    args = [
        "exec",
        "--json",
        "-s",
        "read-only",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "-c",
        'approval_policy="never"',
        "-c",
        "features.shell_tool=false",
        "-c",
        "features.apps=false",
        "-c",
        "features.plugins=false",
        "-c",
        'web_search="disabled"',
        "-c",
        "mcp_servers.delulu.command=" + json.dumps(tool["command"]),
        "-c",
        "mcp_servers.delulu.args=" + json.dumps(tool["args"]),
    ]
    if model:
        args += ["-m", model]
    if session_id:
        args += ["resume", session_id, "-"]
    else:
        args += ["-"]
    return args


def _resolve_command(name: str) -> list[str]:
    """Return the argv prefix for a CLI. Tests patch this to point at a fake script."""
    path = shutil.which(name)
    if path is None:
        raise RunnerError(f"{name} CLI not found on PATH")
    return [path]


def _tool_status(name: Any) -> str:
    if isinstance(name, str) and name:
        return f"Using tool: {_TOOL_NAME_RE.sub('', name)[:64]}"
    return "Using a tool"


class _Parser:
    def __init__(self) -> None:
        self.session_id: str | None = None
        self.error: str | None = None
        # Only an explicit failure from the stream sets this flag.
        self.fatal = False
        self._text_emitted = False

    def _session(self, sid: Any, out: list[tuple[str, str]]) -> None:
        if _valid_id(sid) and sid != self.session_id:
            self.session_id = sid
            out.append(("session", sid))

    def _text(self, text: Any, out: list[tuple[str, str]]) -> None:
        if isinstance(text, str) and text:
            sep = "\n\n" if self._text_emitted else ""
            self._text_emitted = True
            out.append(("assistant", sep + text))

    def feed(self, event: dict[str, Any]) -> list[tuple[str, str]]:  # pragma: no cover
        raise NotImplementedError


class ClaudeParser(_Parser):
    """Parses ``claude -p --output-format stream-json --verbose`` events."""

    _API_ERROR_CODES = (
        "authentication_failed",
        "authentication_error",
        "rate_limit",
        "rate_limit_error",
        "billing_error",
        "permission_error",
        "overloaded_error",
    )

    def feed(self, event: dict[str, Any]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        self._session(event.get("session_id"), out)
        if self.fatal:
            return out
        etype = event.get("type")
        error = event.get("error")
        if etype == "error" or (
            etype in ("assistant", "result")
            and (
                event.get("isApiErrorMessage")
                or error
                or (etype == "assistant" and event.get("is_error"))
            )
        ):
            # API errors can echo prompts or credentials. Keep only recognized codes.
            code = error.get("type") if isinstance(error, dict) else error
            self.error = code if code in self._API_ERROR_CODES else "API error"
            self.fatal = True
            return out
        if etype == "system":
            if event.get("subtype") == "init":
                out.append(("status", "Session started"))
        elif etype == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, list):
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    btype = block.get("type")
                    if btype == "text":
                        self._text(block.get("text"), out)
                    elif btype in ("tool_use", "server_tool_use"):
                        out.append(("status", _tool_status(block.get("name"))))
                    elif btype in ("thinking", "redacted_thinking"):
                        out.append(("status", "Thinking"))
        elif etype == "result":
            subtype = event.get("subtype")
            result = event.get("result")
            if event.get("is_error") or (subtype not in (None, "success")):
                detail = (
                    result if isinstance(result, str) and result else f"claude reported {subtype}"
                )
                self.error = _sanitize(detail)
                self.fatal = True
            elif not self._text_emitted:
                self._text(result, out)
        # "user" events carry tool results; they are deliberately ignored.
        return out


_CODEX_ITEM_STATUS = {
    "command_execution": "Running a command",
    "file_change": "Changing files",
    "mcp_tool_call": "Calling a tool",
    "web_search": "Searching the web",
    "reasoning": "Thinking",
    "todo_list": "Planning",
}

_CODEX_LEGACY_STATUS = {
    "task_started": "Working",
    "agent_reasoning": "Thinking",
    "exec_command_begin": "Running a command",
    "patch_apply_begin": "Changing files",
    "mcp_tool_call_begin": "Calling a tool",
    "web_search_begin": "Searching the web",
}


class CodexParser(_Parser):
    """Parses ``codex exec --json`` events (thread/turn/item format, plus the legacy ``msg`` format)."""

    def feed(self, event: dict[str, Any]) -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        etype = event.get("type")
        if etype == "thread.started":
            self._session(event.get("thread_id"), out)
        elif etype == "turn.started":
            out.append(("status", "Working"))
        elif etype in ("item.started", "item.updated", "item.completed"):
            item = event.get("item")
            if isinstance(item, dict):
                itype = item.get("type") or item.get("item_type")
                if itype in ("agent_message", "assistant_message"):
                    if etype == "item.completed":
                        self._text(item.get("text"), out)
                elif itype == "error":
                    if etype == "item.completed":
                        out.append(("status", "Codex reported a warning"))
                elif etype == "item.started" and itype in _CODEX_ITEM_STATUS:
                    out.append(("status", _CODEX_ITEM_STATUS[itype]))
        elif etype == "turn.failed":
            err = event.get("error")
            msg = err.get("message") if isinstance(err, dict) else None
            self.error = _sanitize(msg or "turn failed")
            self.fatal = True
        elif etype == "error":
            self.error = _sanitize(event.get("message") or "error")
        elif isinstance(event.get("msg"), dict):
            msg = event["msg"]
            mtype = msg.get("type")
            if mtype == "session_configured":
                self._session(msg.get("session_id"), out)
            elif mtype == "agent_message":
                self._text(msg.get("message"), out)
            elif mtype == "error":
                self.error = _sanitize(msg.get("message") or "error")
                self.fatal = True
            elif mtype in _CODEX_LEGACY_STATUS:
                out.append(("status", _CODEX_LEGACY_STATUS[mtype]))
        return out


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["NO_COLOR"] = "1"
    return env


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    """SIGTERM the process group, wait a grace period, then SIGKILL it."""
    if os.name == "posix":
        # The CLI may have exited while descendants still hold its pipes. The
        # session leader's pid remains the process group id until the group dies.
        with suppress(OSError):
            os.killpg(proc.pid, signal.SIGTERM)
            deadline = time.monotonic() + KILL_GRACE_S
            while time.monotonic() < deadline:
                # Reap the leader so a zombie doesn't keep the group alive.
                proc.poll()
                os.killpg(proc.pid, 0)
                time.sleep(POLL_INTERVAL_S)
            os.killpg(proc.pid, signal.SIGKILL)
    else:
        with suppress(OSError):
            proc.terminate()
            try:
                proc.wait(timeout=KILL_GRACE_S)
            except subprocess.TimeoutExpired:
                proc.kill()
    with suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=5)


def _run_cli(
    provider: str,
    argv: list[str],
    prompt: str,
    cwd: pathlib.Path,
    emit: Emit,
    cancel: threading.Event,
    raw: Raw | None,
    parser: _Parser,
) -> str | None:
    if cancel.is_set():
        raise RunnerCancelled("Cancelled")
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(cwd),
            env=_child_env(),
            close_fds=True,
            start_new_session=(os.name == "posix"),
        )
    except OSError as exc:
        raise RunnerError(
            f"Failed to start {provider}: {exc.strerror or type(exc).__name__}"
        ) from None

    assert proc.stdin and proc.stdout and proc.stderr
    done = threading.Event()
    activity = [time.monotonic()]
    state: dict[str, str] = {}
    stderr_tail = bytearray()

    def write_stdin() -> None:
        try:
            proc.stdin.write(prompt.encode("utf-8"))  # type: ignore[union-attr]
        except BrokenPipeError, OSError, ValueError:
            pass
        finally:
            try:
                proc.stdin.close()  # type: ignore[union-attr]
            except BrokenPipeError, OSError, ValueError:
                pass

    def read_stderr() -> None:
        try:
            while chunk := proc.stderr.read1(4096):  # type: ignore[union-attr]
                stderr_tail.extend(chunk)
                if len(stderr_tail) > STDERR_TAIL_BYTES:
                    del stderr_tail[: len(stderr_tail) - STDERR_TAIL_BYTES]
        except OSError, ValueError:
            pass

    def watchdog() -> None:
        deadline = time.monotonic() + TOTAL_TIMEOUT_S
        while not done.is_set():
            now = time.monotonic()
            reason = None
            if cancel.is_set():
                reason = "cancelled"
            elif now >= deadline:
                reason = "timeout"
            elif now - activity[0] >= IDLE_TIMEOUT_S:
                reason = "idle"
            if reason is not None:
                state["reason"] = reason
                _terminate(proc)
                return
            done.wait(POLL_INTERVAL_S)

    io_threads = [
        threading.Thread(target=write_stdin, name=f"{provider}-stdin", daemon=True),
        threading.Thread(target=read_stderr, name=f"{provider}-stderr", daemon=True),
    ]
    monitor = threading.Thread(target=watchdog, name=f"{provider}-watchdog", daemon=True)
    for t in [*io_threads, monitor]:
        t.start()

    returncode = None
    try:
        skipping = False
        while True:
            line = proc.stdout.readline(MAX_LINE_BYTES)
            if not line:
                break
            activity[0] = time.monotonic()
            complete = line.endswith(b"\n")
            # Discard the rest of an oversized record before parsing another.
            if skipping:
                skipping = not complete
                continue
            if not complete and len(line) >= MAX_LINE_BYTES:
                skipping = True
                continue
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            if raw is not None:
                raw(text)
            if not text.strip():
                continue
            try:
                event = json.loads(text)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            for kind, chunk in parser.feed(event):
                emit(kind, chunk)
        returncode = proc.wait()
        # Keep the watchdog active until inherited stderr and stdin close too.
        for t in io_threads:
            t.join()
    finally:
        done.set()
        monitor.join()
        if returncode is None:
            if "reason" not in state:
                _terminate(proc)
            for t in io_threads:
                t.join(timeout=KILL_GRACE_S + 1)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except OSError, ValueError:
                pass

    sid = parser.session_id
    reason = state.get("reason")
    if reason == "cancelled":
        raise RunnerCancelled("Cancelled", session_id=sid)
    if reason == "timeout":
        raise RunnerTimeout(f"{provider} timed out", session_id=sid)
    if reason == "idle":
        raise RunnerTimeout(f"{provider} stopped responding", session_id=sid)
    if parser.fatal:
        raise RunnerError(f"{provider} failed: {parser.error}", session_id=sid)
    if returncode != 0:
        detail = parser.error or _stderr_summary(bytes(stderr_tail)) or "no details"
        raise RunnerError(f"{provider} exited with status {returncode}: {detail}", session_id=sid)
    return sid


_OLLAMA_SESSIONS: OrderedDict[str, list[dict[str, str]]] = OrderedDict()
_OLLAMA_LOCK = threading.Lock()


def _ollama_error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read(4096).decode("utf-8", "replace")
        data = json.loads(body)
        if isinstance(data, dict) and data.get("error"):
            return _sanitize(data["error"])
        return _sanitize(body) if body.strip() else ""
    except OSError, ValueError:
        return ""


def _shutdown_response(resp: Any) -> None:
    """Best-effort: unblock a reader thread by shutting down the socket under an HTTPResponse."""
    sock = getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)
    if isinstance(sock, socket.socket):
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


def _run_ollama(
    prompt: str,
    session_id: str | None,
    emit: Emit,
    cancel: threading.Event,
    model: str | None,
    raw: Raw | None,
) -> str:
    if not model:
        raise RunnerError("Ollama requires a model name")
    with _OLLAMA_LOCK:
        if session_id is not None:
            history = _OLLAMA_SESSIONS.get(session_id)
            if history is None:
                raise RunnerError("Unknown Ollama session (sessions are kept in memory only)")
            history = list(history)
        else:
            history = []
    messages = history + [{"role": "user", "content": prompt}]
    body = json.dumps({"model": model, "messages": messages, "stream": True}).encode("utf-8")
    request = urllib.request.Request(
        OLLAMA_URL,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/x-ndjson"},
        method="POST",
    )
    # An empty ProxyHandler means HTTP(S)_PROXY in the environment can't send the prompt off-host.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    if cancel.is_set():
        raise RunnerCancelled("Cancelled", session_id=session_id)
    emit("status", "Contacting local Ollama")

    q: queue.Queue[tuple[str, Any]] = queue.Queue()
    stop = threading.Event()
    holder: dict[str, Any] = {}

    def worker() -> None:
        try:
            resp = opener.open(request, timeout=IDLE_TIMEOUT_S)
        except urllib.error.HTTPError as exc:
            detail = _ollama_error_detail(exc)
            exc.close()
            q.put(("error", f"Ollama returned HTTP {exc.code}" + (f": {detail}" if detail else "")))
            return
        except urllib.error.URLError, OSError:
            q.put(("error", "Could not reach Ollama on 127.0.0.1:11434"))
            return
        holder["resp"] = resp
        try:
            if stop.is_set():
                return
            while not stop.is_set():
                line = resp.readline(MAX_LINE_BYTES)
                if not line:
                    break
                q.put(("line", line))
            q.put(("eof", None))
        except OSError, ValueError:
            q.put(("error", "Connection to Ollama was interrupted"))
        finally:
            with suppress(OSError):
                resp.close()

    thread = threading.Thread(target=worker, name="ollama-http", daemon=True)
    thread.start()

    deadline = time.monotonic() + TOTAL_TIMEOUT_S
    last_activity = time.monotonic()
    parts: list[str] = []
    thinking_reported = False
    finished = False
    try:
        while not finished:
            if cancel.is_set():
                raise RunnerCancelled("Cancelled", session_id=session_id)
            now = time.monotonic()
            if now >= deadline:
                raise RunnerTimeout("ollama timed out", session_id=session_id)
            if now - last_activity >= IDLE_TIMEOUT_S:
                raise RunnerTimeout("ollama stopped responding", session_id=session_id)
            try:
                kind, payload = q.get(timeout=POLL_INTERVAL_S)
            except queue.Empty:
                continue
            last_activity = time.monotonic()
            if kind == "error":
                raise RunnerError(payload, session_id=session_id)
            if kind == "eof":
                break
            text = payload.decode("utf-8", "replace").rstrip("\r\n")
            if raw is not None:
                raw(text)
            if not text.strip():
                continue
            try:
                event = json.loads(text)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("error"):
                raise RunnerError(
                    f"ollama failed: {_sanitize(event['error'])}", session_id=session_id
                )
            message = event.get("message")
            if isinstance(message, dict):
                if message.get("thinking") and not thinking_reported:
                    thinking_reported = True
                    emit("status", "Thinking")
                content = message.get("content")
                if isinstance(content, str) and content:
                    parts.append(content)
                    emit("assistant", content)
            if event.get("done"):
                finished = True
    finally:
        stop.set()
        resp = holder.get("resp")
        if resp is not None and thread.is_alive():
            _shutdown_response(resp)
        thread.join(timeout=1.0)

    if not finished:
        raise RunnerError("Ollama stream ended unexpectedly", session_id=session_id)

    new_id = session_id or f"ollama-{uuid.uuid4().hex}"
    with _OLLAMA_LOCK:
        _OLLAMA_SESSIONS[new_id] = messages + [{"role": "assistant", "content": "".join(parts)}]
        _OLLAMA_SESSIONS.move_to_end(new_id)
        while len(_OLLAMA_SESSIONS) > MAX_OLLAMA_SESSIONS:
            _OLLAMA_SESSIONS.popitem(last=False)
    if new_id != session_id:
        emit("session", new_id)
    return new_id


def run(
    provider: str,
    prompt: str,
    cwd: pathlib.Path,
    session_id: str | None,
    emit: Emit,
    cancel: threading.Event,
    *,
    model: str | None = None,
    raw: Raw | None = None,
) -> str | None:
    """Run one turn and return the native session id (``None`` if none was reported).

    Raises :class:`RunnerCancelled`, :class:`RunnerTimeout` or :class:`RunnerError`;
    each one carries ``.session_id`` when it is known. Exceptions raised by ``emit``
    or ``raw`` propagate after the child process has been cleaned up.
    """
    if provider not in PROVIDERS:
        raise RunnerError(f"Unknown provider (expected one of: {', '.join(PROVIDERS)})")
    if not isinstance(prompt, str) or not prompt.strip():
        raise RunnerError("Prompt is empty")
    _check_session_id(session_id)
    _check_model(model)

    if provider == "ollama":
        return _run_ollama(prompt, session_id, emit, cancel, model, raw)

    workdir = pathlib.Path(cwd).expanduser()
    if not workdir.is_dir():
        raise RunnerError("Working directory does not exist")
    workdir = workdir.resolve()

    if provider == "claude":
        argv = _resolve_command("claude") + claude_args(session_id, model)
        parser: _Parser = ClaudeParser()
        label = "Claude"
    else:
        argv = _resolve_command("codex") + codex_args(session_id, model)
        parser = CodexParser()
        label = "Codex"
    if session_id:
        # Avoid emitting the same session ID again on resume.
        parser.session_id = session_id
    emit("status", f"Resuming {label} session" if session_id else f"Starting {label}")
    return _run_cli(provider, argv, prompt, workdir, emit, cancel, raw, parser)
