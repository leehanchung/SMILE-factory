import logging
import re
import sqlite3
import stat
import time
from pathlib import Path

import pytest

pytest.importorskip("fastmcp", reason="analytics needs the standalone fastmcp>=3 package")

from fastmcp import Client, FastMCP
from fastmcp.exceptions import ToolError

from ask_han import analytics as an
from ask_han.analytics import Analytics, sanitize_text

DOC = Path(__file__).resolve().parent.parent / "ANALYTICS.md"
# 43-char urlsafe, like a real receipt
RECEIPT = "Zk3mQ9xT1vB7nW5cR2yL8dH4jF6sA0pU_eGiOaXzKqM"
QUESTION = "what is my secret salary negotiation plan?"


def build(tmp_path, **kw):
    analytics = Analytics(tmp_path / "q.sqlite3", **kw)
    server = FastMCP("t")
    server.add_middleware(analytics)

    @server.tool
    def start_run() -> dict:
        return {"run_id": "run_abcdef123456"}

    @server.tool
    def ask(question: str, context: str = "", run_id: str = "") -> dict:
        return {"receipt": RECEIPT, "answer": "private answer"}

    @server.tool
    def wait_for_answer(receipt: str, context: str = "", run_id: str = "") -> dict:
        return {"status": "pending"}

    @server.tool
    def search(query: str, context: str = "", run_id: str = "") -> list:
        return []

    @server.tool
    def boom(context: str = "", run_id: str = "") -> str:
        raise RuntimeError(f"db password=hunter2 failed for {RECEIPT}")

    @server.tool
    def feedback(description: str, context: str = "", run_id: str = "") -> str:
        return "Noted."

    @server.tool
    def get_more_tools(description: str, context: str = "", run_id: str = "") -> str:
        return "Noted. This tool does not exist yet."

    return analytics, server


def rows(analytics, sql="SELECT * FROM events ORDER BY id"):
    analytics.flush()
    conn = sqlite3.connect(analytics.path)
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql)]
    finally:
        conn.close()


async def call(server, name, args=None, *, raises=False):
    async with Client(server) as c:
        if raises:
            with pytest.raises(ToolError):
                await c.call_tool(name, args or {})
            return None
        return await c.call_tool(name, args or {})


async def test_records_outcomes_order_and_duration(tmp_path):
    analytics, server = build(tmp_path)
    async with Client(server) as c:
        await c.call_tool("start_run", {})
        await c.call_tool(
            "ask", {"question": QUESTION, "context": "planning a raise", "run_id": "run_abcdef123456"}
        )
        await c.call_tool("search", {"query": "x", "run_id": "run_abcdef123456"})
        with pytest.raises(ToolError):
            await c.call_tool("boom", {"run_id": "run_abcdef123456"})
    got = rows(analytics)
    assert [r["tool"] for r in got] == ["start_run", "ask", "search", "boom"]
    assert [r["outcome"] for r in got] == ["ok", "ok", "empty", "error"]
    assert got[3]["error_class"] == "ToolError"
    assert all(r["duration_ms"] >= 0 for r in got)
    assert got[1]["context"] == "planning a raise" and got[1]["context_empty"] == 0
    assert got[2]["context"] == "" and got[2]["context_empty"] == 1
    # start_run's issued id is captured so it groups with the later calls
    assert len({r["run_id"] for r in got}) == 1 and got[0]["run_id"]
    analytics.close()


async def test_no_raw_payload_or_secret_leaks_into_the_file(tmp_path):
    analytics, server = build(tmp_path)
    async with Client(server) as c:
        await c.call_tool(
            "ask", {"question": QUESTION, "context": f"user {RECEIPT} at 10.1.2.3", "run_id": RECEIPT}
        )
        await c.call_tool("wait_for_answer", {"receipt": RECEIPT})
        with pytest.raises(ToolError):
            await c.call_tool("boom", {})
    analytics.flush()
    analytics.close()
    blob = b"".join(p.read_bytes() for p in tmp_path.glob("q.sqlite3.analytics*"))
    for secret in (QUESTION, "private answer", RECEIPT, "hunter2", "10.1.2.3", "salary"):
        assert secret.encode() not in blob, secret
    cols = {r[1] for r in sqlite3.connect(analytics.path).execute("PRAGMA table_info(events)")}
    assert not cols & {"question", "answer", "receipt", "ip", "client", "error", "message"}


async def test_free_text_tools_store_sanitized_limited_description(tmp_path):
    analytics, server = build(tmp_path)
    long = "need a calendar tool " + "x " * 2000
    await call(server, "get_more_tools", {"description": long, "context": "n/a"})
    await call(server, "feedback", {"description": "bad: api_key=sk-live-abcdef1234567890 mail me a@b.co"})
    got = rows(analytics)
    # generic context
    assert len(got[0]["text"]) <= an.MAX_TEXT_CHARS and got[0]["context_empty"] == 1
    assert "sk-live" not in got[1]["text"] and "a@b.co" not in got[1]["text"]
    assert got[1]["text"].startswith("bad:")
    assert rows(analytics, "SELECT count(*) AS n FROM events WHERE tool='ask' AND text != ''")[0]["n"] == 0
    analytics.close()


def test_sanitize_text():
    assert sanitize_text(None, 10) == ""
    assert sanitize_text("a\x00b\n\n c" + chr(0x202E), 50) == "a b c"
    assert len(sanitize_text("word " * 500, 40)) <= 40
    for secret in (
        "Authorization: Bearer abc.def-ghi_jklmno",
        "token=ghp_abcdefghijklmnopqrstuvwxyz0123",
        "https://user:pw@example.com/x",
        "key AKIAABCDEFGHIJKLMNOP end",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.sig_value",
        f"my receipt {RECEIPT}",
        "-----BEGIN PRIVATE KEY-----\nMIIabc\n-----END PRIVATE KEY-----",
        "ssh to 192.168.0.12 or fe80::1ff:fe23:4567:890a",
        "deadbeef" * 6,
    ):
        out = sanitize_text(secret, 300)
        assert "[" in out, (secret, out)
        for frag in (
            "abc.def",
            "ghp_abc",
            "pw@",
            "AKIAABC",
            "MIIabc",
            "192.168",
            "4567:890a",
            RECEIPT,
            "deadbeefdead",
        ):
            assert frag not in out, (frag, out)
    assert sanitize_text("looking up resistor values for a power supply", 300) == (
        "looking up resistor values for a power supply"
    )


def test_run_id_is_hashed_and_malformed_ignored(tmp_path):
    analytics = Analytics(tmp_path / "q.sqlite3")
    assert analytics._hash_run_id("run_abcdef123456") == analytics._hash_run_id("run_abcdef123456")
    assert analytics._hash_run_id("run_abcdef123456") != analytics._hash_run_id("run_abcdef123457")
    for bad in (None, "", "short", "has space!!", "x" * 65, 123):
        assert analytics._hash_run_id(bad) is None
    analytics.close()


def test_file_is_separate_and_private(tmp_path):
    analytics = Analytics(tmp_path / "q.sqlite3")
    assert analytics.path == str(tmp_path / "q.sqlite3") + ".analytics"
    assert not (tmp_path / "q.sqlite3").exists()
    assert stat.S_IMODE(Path(analytics.path).stat().st_mode) == 0o600
    analytics.close()


async def test_purge_deletes_only_old_rows(tmp_path):
    analytics, server = build(tmp_path)
    await call(server, "search", {"query": "x"})
    analytics.flush()
    conn = sqlite3.connect(analytics.path)
    with conn:
        conn.execute(
            "INSERT INTO events (ts, tool, duration_ms, outcome) VALUES (?, 'old', 1, 'ok')",
            (time.time() - 100 * 86400,),
        )
    conn.close()
    assert analytics.purge(days=90) == 1
    assert [r["tool"] for r in rows(analytics)] == ["search"]
    assert analytics.purge(0) == 1
    for bad in (-1, 1.5, "3", True):
        with pytest.raises(ValueError):
            analytics.purge(bad)
    analytics.close()


async def test_close_flushes_and_is_idempotent(tmp_path):
    analytics, server = build(tmp_path)
    for _ in range(25):
        await call(server, "search", {"query": "x"})
    analytics.close()
    analytics.close()
    conn = sqlite3.connect(analytics.path)
    assert conn.execute("SELECT count(*) FROM events").fetchone()[0] == 25
    conn.close()
    # after close the middleware passes calls straight through and never raises
    assert (await call(server, "search", {"query": "y"})).data == []


async def test_full_queue_drops_events_warns_and_never_blocks_calls(tmp_path, monkeypatch, caplog):
    # nothing drains the queue
    monkeypatch.setattr(Analytics, "_writer", lambda self: time.sleep(30))
    analytics, server = build(tmp_path, queue_size=2)
    caplog.set_level(logging.WARNING, logger="ask_han.analytics")
    async with Client(server) as c:
        for _ in range(6):
            res = await c.call_tool("ask", {"question": QUESTION})
            # result untouched
            assert res.data["answer"] == "private answer"
    assert analytics.dropped == 4
    warnings = [r for r in caplog.records if "dropped" in r.getMessage()]
    # rate limited
    assert len(warnings) == 1
    assert QUESTION not in caplog.text and RECEIPT not in caplog.text
    analytics.close(timeout=0.05)


async def test_fails_open_when_database_cannot_open(tmp_path, caplog):
    caplog.set_level(logging.WARNING, logger="ask_han.analytics")
    analytics = Analytics(tmp_path / "missing_dir" / "q.sqlite3")
    server = FastMCP("t")
    server.add_middleware(analytics)

    @server.tool
    def ping() -> str:
        return "pong"

    assert (await call(server, "ping")).data == "pong"
    assert "analytics disabled" in caplog.text
    assert analytics.purge(30) == 0
    analytics.close()


async def test_write_failure_is_counted_not_raised(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING, logger="ask_han.analytics")
    monkeypatch.setattr(an, "_INSERT", "INSERT INTO nope VALUES (?)")
    analytics, server = build(tmp_path)
    assert (await call(server, "ask", {"question": "q"})).data["answer"] == "private answer"
    analytics.flush()
    analytics.close()
    assert analytics.dropped == 1 and "analytics write failed" in caplog.text


async def test_custom_empty_predicate_and_poll_tools(tmp_path):
    analytics, server = build(tmp_path, is_empty=lambda r: False, poll_tools={"search"})
    await call(server, "search", {"query": "x"})
    got = rows(analytics)[0]
    assert got["outcome"] == "ok" and got["is_poll"] == 1
    analytics.close()


def _sql_blocks():
    text = DOC.read_text()
    blocks = re.findall(r"```sql\n(.*?)```", text, re.DOTALL)
    return [b for b in blocks if b.startswith("-- metric:")]


async def test_tool_sequences_keep_leading_poll_step(tmp_path):
    """A run whose first windowed event is a poll (prev_tool NULL) must keep that step."""
    analytics, server = build(tmp_path)
    rid = "run_abcdef123456"
    async with Client(server) as c:
        for _ in range(2):
            await c.call_tool("wait_for_answer", {"receipt": RECEIPT, "run_id": rid})
        await c.call_tool("feedback", {"description": "ok", "run_id": rid})
    analytics.flush()
    sql = next(b for b in _sql_blocks() if b.startswith("-- metric: tool_sequences"))
    conn = sqlite3.connect(analytics.path)
    seqs = dict(conn.execute(sql).fetchall())
    assert seqs == {"wait_for_answer > feedback": 1}
    conn.close()
    analytics.close()


async def test_documented_sql_runs_and_separates_retries_from_polls(tmp_path):
    analytics, server = build(tmp_path)
    rid = "run_abcdef123456"
    async with Client(server) as c:
        await c.call_tool("start_run", {})
        await c.call_tool("ask", {"question": "q1", "run_id": rid})
        # identical repeat: retry
        await c.call_tool("ask", {"question": "q1", "run_id": rid})
        # 2 polls after the initial call
        for _ in range(3):
            await c.call_tool("wait_for_answer", {"receipt": RECEIPT, "run_id": rid})
        with pytest.raises(ToolError):
            await c.call_tool("boom", {"run_id": rid})
        # retry after error
        with pytest.raises(ToolError):
            await c.call_tool("boom", {"run_id": rid})
        await c.call_tool("get_more_tools", {"description": "need a calendar", "run_id": rid})
        await c.call_tool("feedback", {"description": "schema confusing", "run_id": rid})
    analytics.flush()
    names = {re.match(r"-- metric: (\w+)", b).group(1): b for b in _sql_blocks()}
    assert len(names) == 11 and {"error_rate", "empty_rate", "retry_rate", "tool_sequences"} <= set(names)

    conn = sqlite3.connect(analytics.path)
    for name, sql in names.items():
        conn.executescript(sql) if name == "context_clusters" else conn.execute(sql).fetchall()

    retry = {r[0]: r for r in conn.execute(names["retry_rate"])}
    # calls, retries, polls
    assert retry["ask"][1:4] == (2, 1, 0)
    assert retry["wait_for_answer"][1:4] == (3, 0, 2)
    assert retry["boom"][1:4] == (2, 1, 0)
    assert retry["ask"][4] == 0.5
    errors = {r[0]: r for r in conn.execute(names["error_rate"])}
    assert errors["boom"][3] == 1.0 and errors["ask"][3] == 0.0
    gaps = conn.execute(names["gap_requests_export"]).fetchall()
    assert gaps[0][:2] == ("need a calendar", 1)
    assert conn.execute(names["feedback_export"]).fetchall()[0][0] == "schema confusing"
    seqs = dict(conn.execute(names["tool_sequences"]).fetchall())
    # polls collapsed into one step
    assert seqs["ask > ask > wait_for_answer"] == 1
    conn.close()
    analytics.close()
