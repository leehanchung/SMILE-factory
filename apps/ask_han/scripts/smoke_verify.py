"""End-to-end smoke test: real `ask-han serve` (loopback) + real stdio `ask-han owner`.

Run from apps/ask_han: uv run python scripts/smoke_verify.py
Uses a fresh temp DB, loopback only, no mail, no real payments.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport

BIN = shutil.which("ask-han", path=str(Path(sys.executable).parent)) or "ask-han"
TIP = "https://buy.stripe.com/test_smoke123"
# public hostname the proxy would present; must be in ASK_HAN_ALLOWED_HOSTS
HOST = "ask.smoke.test"
SECRET_CTX = "deploying; api_key=sk-live-SMOKEKEY1234567890abcd"
SECRET_DESC = "password: hunter2hunter2 and token ghp_SMOKEGITHUBTOKEN1234567890ABCD"
SECRETS = ("sk-live-SMOKEKEY1234567890abcd", "hunter2hunter2", "ghp_SMOKEGITHUBTOKEN1234567890ABCD")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} {detail}")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def data(res):
    if res.structured_content:
        sc = res.structured_content
        return sc["result"] if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


def rows_of(res) -> list[dict]:
    if res.structured_content:
        return res.structured_content["result"]
    return [json.loads(c.text) for c in res.content]


def start_server(db: str, port: int, env: dict) -> subprocess.Popen:
    p = subprocess.Popen(
        [BIN, "--db", db, "serve", "--host", "127.0.0.1", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            if p.poll() is not None:
                raise RuntimeError(f"server exited: {p.stderr.read().decode()}") from None
            time.sleep(0.1)
    raise RuntimeError("server did not start")


def public(port: int, xff: str | None = None, host: str = HOST) -> Client:
    """Client that looks like it came through a proxy: public Host header, optional X-Forwarded-For."""
    headers = {"Host": host, **({"X-Forwarded-For": xff} if xff else {})}
    return Client(StreamableHttpTransport(f"http://127.0.0.1:{port}/mcp", headers=headers))


def run_hash(db: str, run_id: str) -> str:
    """Recompute the analytics keyed run_id hash from the sidecar's own HMAC key."""
    with sqlite3.connect(db + ".analytics") as c:
        key = c.execute("SELECT value FROM meta WHERE key='hmac_key'").fetchone()[0]
    return hmac.new(bytes.fromhex(key), b"run:" + run_id.encode(), hashlib.sha256).hexdigest()[:20]


def events(db: str) -> list[dict]:
    with sqlite3.connect(db + ".analytics") as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute("SELECT * FROM events ORDER BY ts, id")]


def owner_client(db: str, env: dict) -> Client:
    return Client(StdioTransport(command=BIN, args=["--db", db, "owner"], env=env))


async def main() -> int:
    tmp = tempfile.mkdtemp(prefix="ask_han_smoke_")
    db = os.path.join(tmp, "smoke.sqlite3")
    env = {
        **os.environ,
        "ASK_HAN_TIP_URL": TIP,
        "ASK_HAN_POLL_SECONDS": "0.2",
        "ASK_HAN_ALLOWED_HOSTS": HOST,
        "ASK_HAN_TRUST_PROXY": "1",
        "FORWARDED_ALLOW_IPS": "127.0.0.1",
    }
    env.pop("ASK_HAN_DB", None)
    port = free_port()
    proc = start_server(db, port, env)
    try:
        # 1. public tool isolation, invalid receipt, ask
        async with public(port) as s:
            names = {t.name for t in (await s.list_tools())}
            check(
                "public tools exactly 6",
                names
                == {"start_run", "ask_han", "check_answer", "wait_for_answer", "feedback", "get_more_tools"},
                str(sorted(names)),
            )
            run = data(await s.call_tool("start_run", {}))
            check("start_run returns run_id", bool(run.get("run_id")), str(run))
            rid = run["run_id"]
            fb = data(
                await s.call_tool(
                    "feedback", {"description": SECRET_DESC, "context": SECRET_CTX, "run_id": rid}
                )
            )
            check("feedback recorded", fb.get("status") == "recorded", str(fb))
            gm = data(await s.call_tool("get_more_tools", {"description": "smoke tool", "run_id": rid}))
            check("get_more_tools recorded", gm.get("status") == "recorded", str(gm))
            try:
                res = await s.call_tool("answer_question", {"id": "x", "answer": "y"}, raise_on_error=False)
                check("owner tool not callable publicly", bool(res.is_error))
            except Exception as e:  # noqa: BLE001
                check("owner tool not callable publicly", True, type(e).__name__)
            inv = data(await s.call_tool("check_answer", {"receipt": "bogus-receipt"}))
            check("invalid receipt -> unknown", inv.get("status") == "unknown", str(inv))
            q = data(
                await s.call_tool(
                    "ask_han", {"question": "Smoke: tabs or spaces?", "context": SECRET_CTX, "run_id": rid}
                )
            )
            receipt = q.get("receipt")
            check("ask returns receipt, pending", q.get("status") == "pending" and bool(receipt))
            check(
                "ask response leaks only status/receipt/note",
                set(q) <= {"status", "receipt", "note"},
                str(sorted(q)),
            )
            c = data(await s.call_tool("check_answer", {"receipt": receipt}))
            check("pending has no tip", c.get("status") == "pending" and "tip_url" not in c, str(c))
            q2 = data(await s.call_tool("ask_han", {"question": "Second question"}))
            check("receipts distinct", q2["receipt"] != receipt)

        # 1b. intended host/proxy settings, over real HTTP
        url = f"http://127.0.0.1:{port}/mcp"
        ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        hdr = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
        import httpx

        with httpx.Client() as h:
            bad = h.post(url, json=ping, headers={**hdr, "host": "evil.example"})
            check("unlisted Host rejected", bad.status_code in (403, 421), str(bad.status_code))
            bad_o = h.post(url, json=ping, headers={**hdr, "host": HOST, "origin": "https://evil.example"})
            check("unlisted Origin rejected", bad_o.status_code in (403, 421), str(bad_o.status_code))
            good = h.post(url, json=ping, headers={**hdr, "host": HOST, "origin": f"https://{HOST}"})
            check("allowed Host+Origin accepted", good.status_code == 200, str(good.status_code))
        # rate limit keys on the LAST X-Forwarded-For entry (the one our proxy appended), not a spoofed first
        results = []
        for i in range(6):
            async with public(port, xff=f"{i}.6.6.6, 10.9.9.9") as p:
                results.append(data(await p.call_tool("ask_han", {"question": f"proxy q{i}"})).get("status"))
        check(
            "proxy: spoofed first XFF ignored, last entry rate-limited",
            results == ["pending"] * 5 + ["rate_limited"],
            str(results),
        )
        async with public(port, xff="1.1.1.1, 10.8.8.8") as p:
            other = data(await p.call_tool("ask_han", {"question": "other client"}))
        check("proxy: different last XFF entry is a different client", other.get("status") == "pending")

        # 2. owner via real stdio
        async with owner_client(db, env) as o:
            onames = {t.name for t in (await o.list_tools())}
            check(
                "owner tools exactly 2",
                onames == {"list_questions", "answer_question"},
                str(sorted(onames)),
            )
            rows = rows_of(await o.call_tool("list_questions", {"status": "pending", "limit": 100}))
            qid = next(x["id"] for x in rows if "tabs" in x["question"])
            check(
                "owner sees all 8 pending, flagged untrusted",
                len(rows) == 8 and all(x.get("untrusted_question") for x in rows),
                f"{len(rows)} rows",
            )
            check(
                "owner rows do not expose receipts",
                all("receipt" not in x for x in rows),
                str(sorted(rows[0])),
            )

        # 3. wait: timeout + progress, then answered-while-waiting
        progress: list[tuple[float, float | None, str | None]] = []

        async def on_progress(p, t, m):
            progress.append((p, t, m))

        final: list[tuple[float, float | None, str | None]] = []

        async def on_final(p, t, m):
            final.append((p, t, m))

        async def answer_later():
            await asyncio.sleep(1.5)
            async with owner_client(db, env) as o:
                return data(await o.call_tool("answer_question", {"id": qid, "answer": "Spaces."}))

        async with public(port) as s:
            t0 = time.monotonic()
            pend = data(
                await s.call_tool(
                    "wait_for_answer",
                    {"receipt": q2["receipt"], "timeout_seconds": 1},
                    progress_handler=on_progress,
                )
            )
            check("wait times out pending", pend.get("status") == "pending" and time.monotonic() - t0 < 5)
            check(
                "progress callback fired",
                len(progress) >= 1 and progress[0][2] is not None,
                f"{len(progress)} updates",
            )
            task = asyncio.create_task(answer_later())
            ans = data(
                await s.call_tool(
                    "wait_for_answer",
                    {"receipt": receipt, "timeout_seconds": 15, "run_id": rid},
                    progress_handler=on_final,
                )
            )
            ok = await task
            check(
                "final 'Han answered.' progress arrives before return, progress==total",
                bool(final) and final[-1][2] == "Han answered." and final[-1][0] == final[-1][1],
                str(final[-2:]),
            )
            check(
                "earlier progress is the waiting message",
                len(final) >= 2 and final[0][2] == "Waiting for Han to answer...",
                str(final[:1]),
            )
            check("owner answered ok", ok.get("ok") is True, str(ok))
            check(
                "wait returns answer + tip",
                ans.get("status") == "answered"
                and ans.get("answer") == "Spaces."
                and ans.get("tip_url") == TIP,
                str(ans),
            )
            again = data(await s.call_tool("check_answer", {"receipt": q2["receipt"]}))
            check(
                "other receipt still pending, no tip",
                again.get("status") == "pending" and "tip_url" not in again,
                str(again),
            )

        # 4. second answer rejected
        async with owner_client(db, env) as o:
            dup = data(await o.call_tool("answer_question", {"id": qid, "answer": "Tabs."}))
            check("second answer rejected", dup.get("ok") is False, str(dup))

        # 5. restart server, recover by receipt
        proc.terminate()
        proc.wait(timeout=10)
        port = free_port()
        proc = start_server(db, port, env)
        async with public(port) as s:
            rec = data(await s.call_tool("check_answer", {"receipt": receipt}))
            check(
                "restart: recover answer by receipt",
                rec.get("answer") == "Spaces." and rec.get("tip_url") == TIP,
                str(rec),
            )
            rec2 = data(await s.call_tool("check_answer", {"receipt": q2["receipt"]}))
            check(
                "restart: pending persists, no tip",
                rec2.get("status") == "pending" and "tip_url" not in rec2,
                str(rec2),
            )
        # 6. analytics sidecar, written by the shutdown flush
        proc.terminate()
        proc.wait(timeout=10)
        side = Path(db + ".analytics")
        blob = b"".join(f.read_bytes() for f in side.parent.glob(side.name + "*") if f.is_file())
        check("analytics sidecar exists", side.exists() and len(blob) > 0)
        leaked = [t for t in ("tabs or spaces", "Spaces.", receipt, q2["receipt"], rid) if t.encode() in blob]
        check("analytics holds no question/answer/receipt/raw run_id", not leaked, str(leaked))
        check(
            "no raw secrets pasted into context/description",
            not [x for x in SECRETS if x.encode() in blob],
            str([x for x in SECRETS if x.encode() in blob]),
        )
        ev = events(db)
        h = run_hash(db, rid)
        mine = [e for e in ev if e["run_id"] == h]
        tools_linked = {e["tool"] for e in mine}
        check(
            "events linked by run_id across tools",
            {"feedback", "get_more_tools", "ask_han", "wait_for_answer"} <= tools_linked
            and any(e["tool"] == "start_run" for e in ev if e["run_id"] == h),
            str(sorted(tools_linked)),
        )
        fbe = next(e for e in ev if e["tool"] == "feedback")
        check(
            "feedback event stores scrubbed text and context",
            "[redacted" in fbe["text"] and "[redacted" in fbe["context"] and fbe["outcome"] == "ok",
            f"{fbe['text']!r} / {fbe['context']!r}",
        )
        gme = next(e for e in ev if e["tool"] == "get_more_tools")
        check("get_more_tools event recorded with text", gme["text"] == "smoke tool", repr(gme["text"]))
        waits = [e for e in ev if e["tool"] == "wait_for_answer"]
        check(
            "wait_for_answer events are polls",
            bool(waits) and all(e["is_poll"] == 1 for e in waits),
            str(len(waits)),
        )
        check(
            "events recorded across both server runs (restart)",
            len({e["tool"] for e in ev}) >= 5 and sum(e["tool"] == "check_answer" for e in ev) >= 5,
            str(len(ev)),
        )
        check(
            "analytics file mode 0600",
            (side.stat().st_mode & 0o777) == 0o600,
            oct(side.stat().st_mode & 0o777),
        )
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
