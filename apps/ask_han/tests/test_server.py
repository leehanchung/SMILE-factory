import asyncio
import socket
import sys
import time
from contextlib import asynccontextmanager
from typing import ClassVar

import anyio
import httpx
import pytest
import uvicorn
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from fastmcp.server.middleware import Middleware

from ask_han import server as srv
from ask_han import store as store_mod
from ask_han.store import RateLimited, Store, StoreError

PUBLIC_TOOLS = {"start_run", "ask_han", "check_answer", "wait_for_answer", "feedback", "get_more_tools"}


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "q.sqlite3")


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Recorder(Middleware):
    """Stands in for the analytics middleware: sees every tool call's raw arguments."""

    def __init__(self):
        self.calls = []

    async def on_call_tool(self, context, call_next):
        self.calls.append((context.message.name, dict(context.message.arguments or {})))
        return await call_next(context)


@asynccontextmanager
async def serving(store, wait=3.0, middleware=None):
    port = _port()
    mcp = srv.build_public_server(store, wait_seconds=wait)
    if middleware is not None:
        mcp.add_middleware(middleware)
    server = uvicorn.Server(
        uvicorn.Config(srv.build_public_app(mcp), host="127.0.0.1", port=port, log_level="error")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    try:
        yield port
    finally:
        server.should_exit = True
        await task


@asynccontextmanager
async def running(store, wait=3.0, middleware=None):
    async with (
        serving(store, wait, middleware) as port,
        Client(StreamableHttpTransport(f"http://127.0.0.1:{port}/mcp")) as c,
    ):
        yield c


def data(res):
    assert not res.is_error, res
    sc = res.structured_content
    return sc["result"] if set(sc) == {"result"} else sc


async def test_tools_listed_and_flow(store):
    async with running(store) as s:
        assert {t.name for t in await s.list_tools()} == PUBLIC_TOOLS
        asked = data(await s.call_tool("ask_han", {"question": "tabs or spaces?"}))
        receipt = asked["receipt"]
        assert asked["status"] == "pending"
        assert data(await s.call_tool("check_answer", {"receipt": receipt}))["status"] == "pending"
        qid, text = store.pending_mail()[0]
        assert text == "tabs or spaces?"
        assert store.answer(qid, "spaces") is True
        got = data(await s.call_tool("check_answer", {"receipt": receipt}))
        assert got["status"] == "answered" and got["answer"] == "spaces"


async def test_context_and_run_id_optional_on_every_public_tool(store):
    async with running(store) as s:
        for t in await s.list_tools():
            assert {"context", "run_id"} <= set(t.inputSchema["properties"]), t.name
            assert not {"context", "run_id"} & set(t.inputSchema.get("required", [])), t.name


async def test_start_run_feedback_and_get_more_tools(store):
    rec = Recorder()
    async with running(store, middleware=rec) as s:
        a = data(await s.call_tool("start_run", {}))["run_id"]
        b = data(await s.call_tool("start_run", {}))["run_id"]
        assert a != b and len(a) >= 16
        fb = data(await s.call_tool("feedback", {"description": "confusing", "context": "c", "run_id": a}))
        assert fb["status"] == "recorded"
        gm = data(await s.call_tool("get_more_tools", {"description": "need X"}))
        assert gm["status"] == "recorded" and "does not exist" in gm["note"]
        receipt = data(await s.call_tool("ask_han", {"question": "q", "context": "why", "run_id": a}))[
            "receipt"
        ]
        assert data(await s.call_tool("check_answer", {"receipt": receipt, "run_id": a}))["status"]
    by_name = dict(rec.calls)
    assert by_name["feedback"] == {"description": "confusing", "context": "c", "run_id": a}
    assert by_name["ask_han"]["run_id"] == a and by_name["ask_han"]["context"] == "why"
    # feedback / get_more_tools are record-only: only the one real question exists
    assert [q for _, q in store.pending_mail()] == ["q"]


async def test_wait_sends_progress_and_returns_answer(store):
    async with running(store, wait=10) as s:
        receipt = data(await s.call_tool("ask_han", {"question": "hello?"}))["receipt"]
        qid = store.pending_mail()[0][0]
        progress = []

        async def cb(p, total, msg):
            progress.append((p, total, msg))

        async def answer_later():
            await anyio.sleep(1.6)
            store.answer(qid, "hi")

        async with anyio.create_task_group() as tg:
            tg.start_soon(answer_later)
            res = await s.call_tool("wait_for_answer", {"receipt": receipt}, progress_handler=cb)
        assert data(res)["answer"] == "hi"
        assert len(progress) >= 2, "expected real progress notifications"
        assert progress[0][2] == "Waiting for Han to answer..."
        assert progress[-1][2] == "Han answered." and progress[-1][0] == progress[-1][1]


async def test_wait_is_bounded_and_pending(store, monkeypatch):
    monkeypatch.setattr(srv, "POLL_SECONDS", 0.1)
    async with running(store, wait=0.5) as s:
        receipt = data(await s.call_tool("ask_han", {"question": "q"}))["receipt"]
        res = data(await s.call_tool("wait_for_answer", {"receipt": receipt}))
        assert res["status"] == "pending"


async def test_receipt_polling_survives_offline_gap_and_restart(store):
    """Answer lands after the wait gave up and the server restarted: polling still gets it."""
    async with running(store, wait=0.2) as s:
        receipt = data(await s.call_tool("ask_han", {"question": "q"}))["receipt"]
        assert data(await s.call_tool("wait_for_answer", {"receipt": receipt}))["status"] == "pending"
    store.answer(store.pending_mail()[0][0], "later")
    async with running(Store(store.path)) as s:
        got = data(await s.call_tool("check_answer", {"receipt": receipt}))
        assert got["status"] == "answered" and got["answer"] == "later"


async def test_unknown_and_malformed_receipt(store):
    async with running(store) as s:
        for r in ["nope", "A" * 43, ""]:
            assert data(await s.call_tool("check_answer", {"receipt": r}))["status"] == "unknown"


async def test_tip_url_only_when_answered(store, monkeypatch):
    monkeypatch.setattr(srv, "_tip_url", lambda: "https://tip.example/x")
    async with running(store) as s:
        receipt = data(await s.call_tool("ask_han", {"question": "q"}))["receipt"]
        assert "tip_url" not in data(await s.call_tool("check_answer", {"receipt": receipt}))
        store.answer(store.pending_mail()[0][0], "a")
        assert (
            data(await s.call_tool("check_answer", {"receipt": receipt}))["tip_url"]
            == "https://tip.example/x"
        )


async def test_host_and_origin_protection(store):
    async with serving(store) as port:
        url = f"http://127.0.0.1:{port}/mcp"
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        hdr = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
        async with httpx.AsyncClient() as h:
            bad_host = await h.post(url, json=body, headers={**hdr, "host": "evil.example"})
            assert bad_host.status_code in (403, 421)
            bad_origin = await h.post(url, json=body, headers={**hdr, "origin": "https://evil.example"})
            assert bad_origin.status_code in (403, 421)
            ok = await h.post(url, json=body, headers=hdr)
            assert ok.status_code == 200


async def test_allowed_hosts_strips_whitespace_and_empty_entries(store, monkeypatch):
    monkeypatch.setenv("ASK_HAN_ALLOWED_HOSTS", " ask.example.com , ,  , ask2.example.com , ")
    async with serving(store) as port:
        url = f"http://127.0.0.1:{port}/mcp"
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        hdr = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
        async with httpx.AsyncClient() as h:
            ok1 = await h.post(
                url,
                json=body,
                headers={**hdr, "host": "ask.example.com", "origin": "https://ask.example.com"},
            )
            assert ok1.status_code == 200
            ok2 = await h.post(url, json=body, headers={**hdr, "host": "ask2.example.com"})
            assert ok2.status_code == 200
            bad_host = await h.post(url, json=body, headers={**hdr, "host": "evil.example"})
            assert bad_host.status_code in (403, 421)
            bad_origin = await h.post(
                url,
                json=body,
                headers={**hdr, "host": "ask.example.com", "origin": "https://evil.example"},
            )
            assert bad_origin.status_code in (403, 421)


def test_store_limits_and_validation(store, monkeypatch):
    with pytest.raises(StoreError):
        store.create("   ")
    with pytest.raises(StoreError):
        store.create("x" * (store_mod.MAX_QUESTION_CHARS + 1))
    monkeypatch.setattr(store_mod, "MAX_PER_CLIENT_HOUR", 2)
    store.create("a", "c1")
    store.create("b", "c1")
    with pytest.raises(RateLimited):
        store.create("c", "c1")
    # other client unaffected
    store.create("c", "c2")
    monkeypatch.setattr(store_mod, "MAX_PENDING", 3)
    with pytest.raises(RateLimited):
        store.create("d", "c3")


def test_receipts_hashed_and_answer_first_wins(store):
    receipt = store.create("q")
    import sqlite3

    raw = sqlite3.connect(store.path).execute("SELECT * FROM questions").fetchall()
    assert receipt not in str(raw)
    qid = store.pending_mail()[0][0]
    assert store.answer(qid, "one") is True
    assert store.answer(qid, "two") is False
    assert store.get_by_receipt(receipt)["answer"] == "one"
    assert store.answer("missing", "x") is False


def test_mail_marking_and_durability(tmp_path):
    p = tmp_path / "d.sqlite3"
    Store(p).create("q1")
    # reopened: durable
    s2 = Store(p)
    ((qid, q),) = s2.pending_mail()
    assert q == "q1"
    s2.mark_sent(qid)
    assert s2.pending_mail() == []
    # idempotent
    s2.mark_sent(qid)


async def test_owner_stdio_shares_db(store):
    receipt = store.create("owner sees me")
    transport = StdioTransport(
        command=sys.executable, args=["-m", "ask_han.server", "--db", store.path, "owner"]
    )
    async with Client(transport) as s:
        tools = {t.name: t for t in await s.list_tools()}
        assert set(tools) == {"list_questions", "answer_question"}
        for t in tools.values():
            assert {"context", "run_id"} <= set(t.inputSchema["properties"])
            assert not {"context", "run_id"} & set(t.inputSchema.get("required", []))
        rows = (await s.call_tool("list_questions", {"context": "triage"})).structured_content["result"]
        assert rows[0]["question"] == "owner sees me"
        assert "receipt" not in str(rows)
        ok = (await s.call_tool("answer_question", {"id": rows[0]["id"], "answer": "yes"})).structured_content
        assert ok["ok"] is True
        again = (
            await s.call_tool("answer_question", {"id": rows[0]["id"], "answer": "no"})
        ).structured_content
        assert again["ok"] is False
    assert store.get_by_receipt(receipt)["answer"] == "yes"


def test_ids_are_128_bit_and_db_private(tmp_path):
    import os
    import stat

    st = Store(tmp_path / "sub" / "p.sqlite3")
    st.create("q")
    assert len(st.pending_mail()[0][0]) == 32
    for suffix in ("", "-wal", "-shm"):
        f = st.path + suffix
        if os.path.exists(f):
            assert stat.S_IMODE(os.stat(f).st_mode) == 0o600, f


def test_purge_only_old_answered(store):
    import sqlite3

    store.create("old answered", "a")
    store.create("old pending", "b")
    store.create("new answered", "c")
    ids = {q: i for i, q in store.pending_mail()}
    store.answer(ids["old answered"], "x")
    store.answer(ids["new answered"], "y")
    with sqlite3.connect(store.path) as c:
        c.execute("UPDATE questions SET created_at=created_at-10*86400 WHERE question LIKE 'old%'")
    assert store.purge(5) == 1
    assert {r["question"] for r in store.list_questions("all")} == {"old pending", "new answered"}
    assert store.purge(5, include_pending=True) == 1


def test_wait_slots_bounded(monkeypatch):
    monkeypatch.setattr(srv, "MAX_WAITERS", 2)
    monkeypatch.setattr(srv, "MAX_WAITERS_PER_CLIENT", 1)
    w = srv._WaitSlots()
    assert w.acquire("a") and not w.acquire("a") and w.acquire("b") and not w.acquire("c")
    w.release("a")
    assert w.acquire("c")


async def test_wait_over_cap_returns_pending_immediately(store, monkeypatch):
    monkeypatch.setattr(srv, "MAX_WAITERS", 0)
    async with running(store, wait=30) as s:
        receipt = data(await s.call_tool("ask_han", {"question": "q"}))["receipt"]
        t = time.monotonic()
        res = data(await s.call_tool("wait_for_answer", {"receipt": receipt}))
        assert res["status"] == "pending" and time.monotonic() - t < 5


class FakeAnalytics(Middleware):
    instances: ClassVar[list] = []

    def __init__(self, path):
        self.path = str(path)
        self.closed = False
        self.purged = None
        FakeAnalytics.instances.append(self)

    def close(self):
        self.closed = True

    def purge(self, days):
        self.purged = days
        return 3


def test_serve_wires_analytics_and_does_not_trust_forwarded_headers_by_default(monkeypatch, tmp_path):
    seen = {}
    FakeAnalytics.instances = []
    monkeypatch.setattr(srv, "Analytics", FakeAnalytics)
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw))
    monkeypatch.delenv("ASK_HAN_TRUST_PROXY", raising=False)
    db = str(tmp_path / "s.sqlite3")
    srv.main(["--db", db, "serve"])
    assert seen["proxy_headers"] is False
    assert FakeAnalytics.instances[0].path == db and FakeAnalytics.instances[0].closed
    monkeypatch.setenv("ASK_HAN_TRUST_PROXY", "1")
    srv.main(["--db", db, "serve"])
    assert seen["proxy_headers"] is True


def test_purge_cli_purges_analytics_too(monkeypatch, tmp_path, capsys):
    FakeAnalytics.instances = []
    monkeypatch.setattr(srv, "Analytics", FakeAnalytics)
    srv.main(["--db", str(tmp_path / "s.sqlite3"), "purge", "--days", "30"])
    a = FakeAnalytics.instances[0]
    assert a.purged == 30 and a.closed
    assert "3 analytics event" in capsys.readouterr().out


def test_purge_cli_fractional_days_never_truncates_to_zero(monkeypatch, tmp_path):
    FakeAnalytics.instances = []
    monkeypatch.setattr(srv, "Analytics", FakeAnalytics)
    srv.main(["--db", str(tmp_path / "s.sqlite3"), "purge", "--days", "0.5"])
    # rounded up, never int(0.5) == 0
    assert FakeAnalytics.instances[0].purged == 1


def test_purge_cli_fractional_days_real_analytics_keeps_recent_events(tmp_path, capsys):
    import sqlite3
    import time

    from ask_han.analytics import Analytics

    db = str(tmp_path / "s.sqlite3")
    a = Analytics(db)
    a.close()
    with sqlite3.connect(db + ".analytics") as c:
        # days old
        for age in (0.1, 3):
            c.execute(
                "INSERT INTO events (ts, tool, duration_ms, outcome) VALUES (?, 't', 1, 'ok')",
                (time.time() - age * 86400,),
            )
    srv.main(["--db", db, "purge", "--days", "0.5"])
    with sqlite3.connect(db + ".analytics") as c:
        # the 0.1-day-old event survives
        assert c.execute("SELECT count(*) FROM events").fetchone()[0] == 1


async def test_owner_tools_mark_untrusted(store):
    tools = {t.name: t for t in await srv.build_owner_server(store).list_tools()}
    assert "UNTRUSTED" in tools["list_questions"].description
    assert "HUMAN CONFIRMATION" in tools["answer_question"].description
