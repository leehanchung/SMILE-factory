"""Integration regression tests for public HTTP restart durability and owner isolation.

Exercises the real `ask_han.server` CLI (`serve` over loopback Streamable HTTP and
`owner` over stdio) with the standalone FastMCP Python `Client` and a synthetic
temporary SQLite database.
"""

from __future__ import annotations

import asyncio
import os
import signal
import socket
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StdioTransport, StreamableHttpTransport
from fastmcp.exceptions import ToolError

PUBLIC_TOOLS = {"start_run", "ask_han", "check_answer", "wait_for_answer", "feedback", "get_more_tools"}
OWNER_TOOLS = {"list_questions", "answer_question"}
_PING_BODY = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
_MCP_HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _clean_env() -> dict[str, str]:
    """Return an isolated subprocess environment free of ambient ASK_HAN_* overrides."""
    return {k: v for k, v in os.environ.items() if not k.startswith("ASK_HAN_")}


def _data(res):
    assert not res.is_error, res
    sc = res.structured_content
    return sc["result"] if set(sc) == {"result"} else sc


def _public_client(url: str) -> Client:
    return Client(StreamableHttpTransport(url))


def _owner_client(db_path: Path, env: dict[str, str]) -> Client:
    return Client(
        StdioTransport(
            command=sys.executable,
            args=["-m", "ask_han.server", "--db", str(db_path), "owner"],
            env=env,
        )
    )


async def _wait_until_ready(
    proc: asyncio.subprocess.Process, url: str, log_path: Path, timeout: float = 15.0
) -> None:
    deadline = time.monotonic() + timeout
    async with httpx.AsyncClient(timeout=0.5) as http:
        while time.monotonic() < deadline:
            if proc.returncode is not None:
                stderr = log_path.read_text(errors="replace") if log_path.exists() else ""
                raise RuntimeError(f"public server exited early ({proc.returncode}): {stderr}")
            try:
                resp = await http.post(url, json=_PING_BODY, headers=_MCP_HEADERS)
                if resp.status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.05)
    stderr = log_path.read_text(errors="replace") if log_path.exists() else ""
    raise TimeoutError(f"public server did not become ready at {url} within {timeout}s: {stderr}")


async def _stop_process(proc: asyncio.subprocess.Process) -> int:
    if proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=10.0)
        except TimeoutError:
            proc.kill()
            await proc.wait()
    assert proc.returncode is not None
    return proc.returncode


@asynccontextmanager
async def _public_server(db_path: Path, env: dict[str, str], log_path: Path):
    port = _free_port()
    url = f"http://127.0.0.1:{port}/mcp"
    with log_path.open("wb") as log_file:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "ask_han.server",
            "--db",
            str(db_path),
            "serve",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=log_file,
        )
    try:
        await _wait_until_ready(proc, url, log_path)
        yield url, proc
    finally:
        await _stop_process(proc)


async def _assert_endpoint_down(url: str) -> None:
    async with httpx.AsyncClient(timeout=1.0) as http:
        with pytest.raises(httpx.ConnectError):
            await http.post(url, json=_PING_BODY, headers=_MCP_HEADERS)


async def _assert_public_cannot_use_owner_tools(client: Client, target_id: str) -> None:
    listed = {tool.name for tool in await client.list_tools()}
    assert listed == PUBLIC_TOOLS
    assert listed.isdisjoint(OWNER_TOOLS)

    with pytest.raises(ToolError):
        await client.call_tool("list_questions", {"status": "pending"})

    with pytest.raises(ToolError):
        await client.call_tool(
            "answer_question", {"id": target_id, "answer": "unauthorized synthetic answer"}
        )

    list_res = await client.call_tool("list_questions", {"status": "all"}, raise_on_error=False)
    assert list_res.is_error

    answer_res = await client.call_tool(
        "answer_question",
        {"id": target_id, "answer": "unauthorized synthetic answer"},
        raise_on_error=False,
    )
    assert answer_res.is_error


async def test_pending_question_survives_restart_then_owner_answers_and_public_retrieves(tmp_path):
    """Submit a pending question, stop & restart the public HTTP server, answer via private
    owner stdio tools, and retrieve the answer using the original receipt."""
    db_path = tmp_path / "restart_flow.sqlite3"
    env = _clean_env()
    question = "Synthetic regression question: should the widget default to mode alpha or beta?"
    expected_answer = "Synthetic operator answer: default to mode beta."

    # 1. Start public server #1, submit synthetic question, verify pending status & public isolation.
    async with _public_server(db_path, env, tmp_path / "server1.log") as (url1, proc1):
        async with _public_client(url1) as pub:
            asked = _data(await pub.call_tool("ask_han", {"question": question}))
            assert asked["status"] == "pending"
            assert set(asked) == {"status", "receipt", "note"}
            receipt = asked["receipt"]
            assert isinstance(receipt, str) and len(receipt) >= 20

            pending_before = _data(await pub.call_tool("check_answer", {"receipt": receipt}))
            assert pending_before["status"] == "pending"
            assert "answer" not in pending_before

            await _assert_public_cannot_use_owner_tools(pub, "0" * 32)

        rc1 = await _stop_process(proc1)
        assert rc1 in (0, -signal.SIGTERM)

    # Confirm server #1 is genuinely stopped before restarting.
    await _assert_endpoint_down(url1)

    # 2. Restart public server #2 against the same synthetic SQLite DB.
    async with _public_server(db_path, env, tmp_path / "server2.log") as (url2, proc2):
        async with _public_client(url2) as pub:
            pending_after_restart = _data(await pub.call_tool("check_answer", {"receipt": receipt}))
            assert pending_after_restart["status"] == "pending"
            assert "answer" not in pending_after_restart

        # 3. Operator inspects and answers via the private stdio owner server.
        async with _owner_client(db_path, env) as owner:
            owner_tools = {tool.name for tool in await owner.list_tools()}
            assert owner_tools == OWNER_TOOLS

            rows = _data(await owner.call_tool("list_questions", {"status": "pending"}))
            assert len(rows) == 1
            row = rows[0]
            assert row["question"] == question
            assert row["answer"] is None
            assert row["untrusted_question"] is True
            assert "receipt" not in row and receipt not in str(row)
            qid = row["id"]

            # Public client still cannot invoke owner tools even if it somehow guessed the real id.
            async with _public_client(url2) as pub:
                await _assert_public_cannot_use_owner_tools(pub, qid)
                still_pending = _data(await pub.call_tool("check_answer", {"receipt": receipt}))
                assert still_pending["status"] == "pending"

            answered = _data(await owner.call_tool("answer_question", {"id": qid, "answer": expected_answer}))
            assert answered == {"ok": True}

            duplicate = _data(
                await owner.call_tool("answer_question", {"id": qid, "answer": "second synthetic answer"})
            )
            assert duplicate["ok"] is False

            assert _data(await owner.call_tool("list_questions", {"status": "pending"})) == []
            answered_rows = _data(await owner.call_tool("list_questions", {"status": "answered"}))
            assert len(answered_rows) == 1 and answered_rows[0]["answer"] == expected_answer

        # 4. Public client retrieves the durable answer over loopback HTTP via receipt.
        async with _public_client(url2) as pub:
            got = _data(await pub.call_tool("check_answer", {"receipt": receipt}))
            assert got == {"status": "answered", "answer": expected_answer}

            waited = _data(await pub.call_tool("wait_for_answer", {"receipt": receipt, "timeout_seconds": 1}))
            assert waited == {"status": "answered", "answer": expected_answer}

        rc2 = await _stop_process(proc2)
        assert rc2 in (0, -signal.SIGTERM)


async def test_owner_answer_during_downtime_and_answered_receipt_survive_restart(tmp_path):
    """Answer a pending question via private owner tools while the public server is stopped,
    then verify the restarted public server delivers the answer and keeps it across another restart."""
    db_path = tmp_path / "downtime_answer.sqlite3"
    env = _clean_env()
    question = "Synthetic downtime question: keep cache TTL at 60s?"
    expected_answer = "Synthetic operator answer: yes, keep 60s."

    async with _public_server(db_path, env, tmp_path / "s1.log") as (url1, proc1):
        async with _public_client(url1) as pub:
            asked = _data(await pub.call_tool("ask_han", {"question": question}))
            receipt = asked["receipt"]
            assert asked["status"] == "pending"
        assert await _stop_process(proc1) in (0, -signal.SIGTERM)

    await _assert_endpoint_down(url1)

    # Operator answers while the public HTTP server is completely down.
    async with _owner_client(db_path, env) as owner:
        rows = _data(await owner.call_tool("list_questions", {"status": "pending"}))
        assert [r["question"] for r in rows] == [question]
        qid = rows[0]["id"]
        assert _data(await owner.call_tool("answer_question", {"id": qid, "answer": expected_answer})) == {
            "ok": True
        }

    # Restart public server #2 and verify receipt retrieval and unknown receipt handling.
    async with _public_server(db_path, env, tmp_path / "s2.log") as (url2, proc2):
        async with _public_client(url2) as pub:
            got = _data(await pub.call_tool("check_answer", {"receipt": receipt}))
            assert got == {"status": "answered", "answer": expected_answer}

            unknown = _data(await pub.call_tool("check_answer", {"receipt": "synthetic-unknown-receipt-000"}))
            assert unknown["status"] == "unknown"
        assert await _stop_process(proc2) in (0, -signal.SIGTERM)

    # Restart public server #3 to confirm the answered record stays durable across restarts.
    async with _public_server(db_path, env, tmp_path / "s3.log") as (url3, proc3):
        async with _public_client(url3) as pub:
            got_again = _data(await pub.call_tool("check_answer", {"receipt": receipt}))
            assert got_again == {"status": "answered", "answer": expected_answer}
        assert await _stop_process(proc3) in (0, -signal.SIGTERM)
