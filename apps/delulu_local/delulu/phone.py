"""Run the official provider interface in a local pseudo-terminal on explicit request."""

import errno
import fcntl
import json
import os
import pty
import select
import signal
import struct
import termios
import time
import uuid
from contextlib import suppress

import pyte

from . import chat, runners, traces
from .store import DB

KEYS = {b"up": b"\x1b[A", b"down": b"\x1b[B", b"enter": b"\r", b"escape": b"\x1b"}


def command(provider, key):
    if provider == "codex":
        return ["codex", "remote-control", "--no-daemon"], None
    if provider != "claude":
        raise ValueError("Unknown phone provider")
    sid = chat.native(traces.get(DB, key), "claude") if key else None
    if key and not sid:
        raise ValueError("Open a local delulu Claude session first.")
    args = runners.claude_args(sid, None)
    args = args[args.index("--restricted") :]
    i = args.index("--permission-prompts")
    del args[i : i + 2]
    return ["claude", "--remote-control", "delulu", *args], sid


def _stop_group(pid, fd):
    # pty.fork() creates a new session. A helper can outlive the provider
    # and keep the slave open, even if the provider has already exited.
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError, PermissionError:
        # The child may not have established its group yet. On macOS an
        # already exited group can also return EPERM until reaped.
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)
    os.close(fd)
    reaped = False
    for _ in range(25):
        if not reaped:
            reaped = bool(os.waitpid(pid, os.WNOHANG)[0])
        if reaped:
            try:
                os.killpg(pid, 0)
            except ProcessLookupError, PermissionError:
                return
        time.sleep(0.1)
    with suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)
    if not reaped:
        with suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
        os.waitpid(pid, 0)


def connect(provider, key=""):
    chat.configure()
    args, sid = command(provider, key)
    if provider == "claude" and not sid:
        sid = str(uuid.uuid4())
        args.extend(["--session-id", sid])
        chat.atomic(chat.RUNS / f"claude-{sid}", b"phone")
    guard = None
    if sid:
        guard = (chat.RUNS / f"{sid}.lock").open("a")
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
    parent = os.getppid()
    pid, fd = pty.fork()
    if pid == 0:
        try:
            os.chdir(chat.WORK)
            os.environ["TERM"] = "xterm-256color"
            os.execvp(args[0], args)
        except OSError:
            os.write(2, b"Could not launch provider. Check your CLI installation.\n")
            os._exit(127)
    stopped = False

    def stop(*_):
        nonlocal stopped
        stopped = True

    signal.signal(signal.SIGTERM, stop)
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 28, 88, 0, 0))
        screen = pyte.Screen(88, 28)
        stream = pyte.ByteStream(screen)
        pending = b""
        last = ""
        while not stopped and parent == os.getppid():
            ready, _, _ = select.select([0, fd], [], [], 0.25)
            if 0 in ready:
                data = os.read(0, 512)
                if not data:
                    break
                pending += data
                while b"\n" in pending:
                    key, _, pending = pending.partition(b"\n")
                    if key in KEYS:
                        os.write(fd, KEYS[key])
            if fd in ready:
                try:
                    chunk = os.read(fd, 65536)
                except OSError as exc:
                    # Linux reports a PTY hangup as EIO.
                    if exc.errno == errno.EIO:
                        break
                    raise
                if not chunk:
                    break
                stream.feed(chunk)
                visible = "\n".join(line.rstrip() for line in screen.display).strip()
                if last != visible:
                    last = visible
                    print(json.dumps(visible), flush=True)
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                break
    finally:
        _stop_group(pid, fd)
        if guard:
            guard.close()
