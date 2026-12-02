"""Pommerman referee & multi-agent rendezvous server (`pommerman-referee`).

Exposes a `PommermanMatch` over one-line JSON RPC across three transports:
  * In-container root daemon: `unix:/run/pommerman/referee.sock` (mode 0666)
    with root-only state dir `/var/lib/pommerman/state` (0700) and root-only
    admin socket `unix:/var/lib/pommerman/admin.sock` (0600).
  * Host-side multi-agent rendezvous server: `tcp:0.0.0.0:PORT`, where 1 to 4
    external BenchFlow agent containers connect concurrently with per-seat tokens.
  * In-process transport: `mem:<name>` for sandbox-safe tests and embedded runs
    using the exact same JSON wire serialization.

Wire format:
  Request:  {"op": "...", "token": "...", "args": {...}, "client": "..."}\n
  Response: {"ok": true|false, ...}\n
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import sys
import threading
import time
from typing import Any

from .match import PommermanMatch

_MEM_LOCK = threading.RLock()
_MEM_REGISTRY: dict[str, tuple[PommermanMatch, bool]] = {}


def register_memory_match(name: str, match: PommermanMatch, *, admin: bool = False) -> str:
    """Register a PommermanMatch on the in-process `mem:` transport."""
    with _MEM_LOCK:
        _MEM_REGISTRY[name] = (match, admin)
    return f"mem:{name}"


def unregister_memory_match(name: str) -> None:
    with _MEM_LOCK:
        _MEM_REGISTRY.pop(name, None)


def _parse_addr(addr: str) -> tuple[str, Any]:
    if addr.startswith("unix:"):
        return "unix", addr[len("unix:") :]
    if addr.startswith("tcp:"):
        host, port = addr[len("tcp:") :].rsplit(":", 1)
        return "tcp", (host, int(port))
    if addr.startswith("mem:"):
        return "mem", addr[len("mem:") :]
    raise ValueError(f"address must be unix:/path, tcp:host:port, or mem:name; got {addr!r}")


def _dispatch_request(match: PommermanMatch, req: dict[str, Any], *, admin: bool) -> dict[str, Any]:
    try:
        if admin:
            op = req.get("op")
            if op == "head":
                with match.lock:
                    return {"ok": True, **match.head()}
            if op == "game_log":
                with match.lock:
                    return {"ok": True, "game_log": match.game_log()}
            if op == "agent_traces":
                with match.lock:
                    return {
                        "ok": True,
                        "agent_traces": {str(k): v for k, v in match.agent_traces.items()},
                    }
            if op == "status":
                with match.lock:
                    return {"ok": True, "head": match.head(), "match_id": match.match_id}
            return {"ok": False, "error": f"unknown admin op {op!r}"}
        return match.rpc(
            req.get("token"),
            str(req.get("op", "")),
            req.get("args") or {},
            client=str(req.get("client", ""))[:64],
        )
    except Exception as exc:
        return {"ok": False, "error": f"bad request: {type(exc).__name__}: {exc}"}


def rpc_call(addr: str, payload: dict[str, Any], timeout: float = 60.0) -> dict[str, Any]:
    """Send one JSON-line RPC request and return the parsed JSON response."""
    kind, target = _parse_addr(addr)
    if kind == "mem":
        with _MEM_LOCK:
            entry = _MEM_REGISTRY.get(str(target))
        if entry is None:
            raise ConnectionRefusedError(f"No in-memory referee registered at {addr!r}")
        match, is_admin = entry
        # Round-trip through JSON to mirror wire serialization strictly
        req = json.loads(json.dumps(payload, ensure_ascii=False))
        res = _dispatch_request(match, req, admin=is_admin)
        return json.loads(json.dumps(res, ensure_ascii=False))

    fam = socket.AF_UNIX if kind == "unix" else socket.AF_INET
    with socket.socket(fam, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(target)
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    if not buf:
        raise ConnectionError(f"Empty response from referee at {addr}")
    return json.loads(buf.decode("utf-8"))


def _make_handler(match: PommermanMatch, *, admin: bool):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            try:
                line = self.rfile.readline(2_000_000)
                req = json.loads(line.decode("utf-8"))
                res = _dispatch_request(match, req, admin=admin)
            except Exception as exc:
                res = {"ok": False, "error": f"bad request: {type(exc).__name__}: {exc}"}
            self.wfile.write((json.dumps(res, ensure_ascii=False) + "\n").encode("utf-8"))

    return Handler


class _UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


class _TCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class RefereeServerHandle:
    """Handle for a running referee server (Unix, TCP, or in-memory) + optional timeout ticker."""

    def __init__(
        self,
        *,
        bound_addr: str,
        match: PommermanMatch,
        server: socketserver.BaseServer | None = None,
        mem_name: str | None = None,
        unix_path: str | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.bound_addr = bound_addr
        self.match = match
        self._server = server
        self._mem_name = mem_name
        self._unix_path = unix_path
        self._stop_event = stop_event
        self.bound_port: int | None = None
        if server is not None and isinstance(server.server_address, tuple):
            self.bound_port = int(server.server_address[1])

    def close(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                pass
            self._server = None
        if self._mem_name is not None:
            unregister_memory_match(self._mem_name)
            self._mem_name = None
        if self._unix_path and os.path.exists(self._unix_path):
            try:
                os.unlink(self._unix_path)
            except OSError:
                pass


def start_server(
    addr: str,
    match: PommermanMatch,
    *,
    admin: bool = False,
    mode: int = 0o666,
    tick_interval_s: float | None = 0.2,
) -> RefereeServerHandle:
    """Start serving `match` on `addr` (`unix:`, `tcp:`, or `mem:`) in background daemon threads."""
    kind, target = _parse_addr(addr)
    stop_event = threading.Event()

    def _start_ticker() -> None:
        if admin or tick_interval_s is None or tick_interval_s <= 0:
            return

        def _loop() -> None:
            while not stop_event.is_set() and not match.done:
                try:
                    match.tick()
                except Exception:
                    pass
                stop_event.wait(timeout=tick_interval_s)

        t = threading.Thread(target=_loop, daemon=True)
        t.start()

    if kind == "mem":
        bound = register_memory_match(str(target), match, admin=admin)
        _start_ticker()
        return RefereeServerHandle(
            bound_addr=bound,
            match=match,
            mem_name=str(target),
            stop_event=stop_event,
        )

    handler = _make_handler(match, admin=admin)
    unix_path: str | None = None
    if kind == "unix":
        unix_path = str(target)
        Path(unix_path).parent.mkdir(parents=True, exist_ok=True)
        if os.path.exists(unix_path):
            os.unlink(unix_path)
        srv: socketserver.BaseServer = _UnixServer(unix_path, handler)
        os.chmod(unix_path, mode)
        bound = addr
    else:
        host, port = target
        srv = _TCPServer((host, port), handler)
        actual_port = int(srv.server_address[1])
        bound = f"tcp:{host}:{actual_port}"

    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    _start_ticker()
    return RefereeServerHandle(
        bound_addr=bound,
        match=match,
        server=srv,
        unix_path=unix_path,
        stop_event=stop_event,
    )


def serve(
    spec_path: str,
    state_dir: str,
    listen: str,
    admin_listen: str | None = None,
    token_file: str | None = None,
    *,
    exit_on_done: bool = False,
    done_grace_s: float = 15.0,
) -> None:
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    sd = Path(state_dir)
    sd.mkdir(parents=True, exist_ok=True)
    os.chmod(sd, 0o700)
    (sd / "task.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    os.chmod(sd / "task.json", 0o600)

    match = PommermanMatch(spec, sd, resume=True)
    if token_file and len(match.external) == 1:
        tok = match.tokens.get(str(match.external[0]))
        if tok:
            Path(token_file).parent.mkdir(parents=True, exist_ok=True)
            Path(token_file).write_text(tok + "\n", encoding="utf-8")
            os.chmod(token_file, 0o644)

    srv = start_server(listen, match, admin=False, tick_interval_s=0.25)
    admin_srv = (
        start_server(admin_listen, match, admin=True, mode=0o600, tick_interval_s=None)
        if admin_listen
        else None
    )
    (sd / "referee.pid").write_text(str(os.getpid()), encoding="utf-8")
    (sd / "referee.addr").write_text(srv.bound_addr + "\n", encoding="utf-8")

    done_since: float | None = None
    try:
        while True:
            time.sleep(0.5)
            match.tick()
            if exit_on_done and match.done:
                if done_since is None:
                    done_since = time.time()
                elif time.time() - done_since >= done_grace_s:
                    break
    except KeyboardInterrupt:
        pass
    finally:
        srv.close()
        if admin_srv is not None:
            admin_srv.close()
        match.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pommerman-referee",
        description="Pommerman authoritative referee & multi-agent rendezvous server.",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="Run the referee in the foreground.")
    s.add_argument("--task", required=True)
    s.add_argument("--state-dir", required=True)
    s.add_argument("--listen", default="unix:/run/pommerman/referee.sock")
    s.add_argument("--admin", default=None)
    s.add_argument("--token-file", default=None)
    s.add_argument("--exit-on-done", action="store_true")
    s.add_argument("--done-grace-s", type=float, default=15.0)

    d = sub.add_parser("spawn", help="Daemonize `serve` and wait until the socket responds.")
    d.add_argument("--task", required=True)
    d.add_argument("--state-dir", required=True)
    d.add_argument("--listen", default="unix:/run/pommerman/referee.sock")
    d.add_argument("--admin", default=None)
    d.add_argument("--token-file", default=None)
    d.add_argument("--wait", type=float, default=60.0)

    h = sub.add_parser("head", help="Query the admin socket for the live chain head.")
    h.add_argument("--admin", required=True)

    st = sub.add_parser("status", help="Query the referee or admin socket for match status.")
    st.add_argument("--addr", required=True)
    st.add_argument("--token", default=None)

    fl = sub.add_parser("final-log", help="Fetch the authoritative final game log once finished.")
    fl.add_argument("--addr", required=True)
    fl.add_argument("--wait-s", type=float, default=0.0)
    fl.add_argument("--out", default=None)

    args = ap.parse_args(argv)

    if args.cmd == "serve":
        serve(
            args.task,
            args.state_dir,
            args.listen,
            args.admin,
            args.token_file,
            exit_on_done=args.exit_on_done,
            done_grace_s=args.done_grace_s,
        )
        return 0

    if args.cmd == "spawn":
        cmd = [
            sys.executable,
            "-m",
            "pommerman_bench.environment.referee",
            "serve",
            "--task",
            args.task,
            "--state-dir",
            args.state_dir,
            "--listen",
            args.listen,
        ]
        if args.admin:
            cmd += ["--admin", args.admin]
        if args.token_file:
            cmd += ["--token-file", args.token_file]
        parent = Path(args.state_dir).parent
        log_f = open(parent / "referee.log", "ab") if parent.exists() else subprocess.DEVNULL
        subprocess.Popen(
            cmd,
            stdout=log_f,
            stderr=log_f,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        deadline = time.time() + args.wait
        while time.time() < deadline:
            try:
                if args.admin:
                    r = rpc_call(args.admin, {"op": "head"}, timeout=5.0)
                    if r.get("ok"):
                        print(json.dumps({"ok": True, "head": r}))
                        return 0
                else:
                    rpc_call(args.listen, {"op": "final_log"}, timeout=5.0)
                    print(json.dumps({"ok": True}))
                    return 0
            except OSError:
                time.sleep(0.25)
        print(json.dumps({"ok": False, "error": "referee did not come up"}))
        return 1

    if args.cmd == "head":
        print(json.dumps(rpc_call(args.admin, {"op": "head"})))
        return 0

    if args.cmd == "status":
        print(json.dumps(rpc_call(args.addr, {"op": "status", "token": args.token})))
        return 0

    if args.cmd == "final-log":
        res = rpc_call(args.addr, {"op": "final_log", "args": {"wait_s": args.wait_s}})
        if args.out and res.get("ok"):
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(res["game_log"], indent=2), encoding="utf-8")
        print(json.dumps(res))
        return 0 if res.get("ok") else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
