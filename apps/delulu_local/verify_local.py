"""Exercise the real local MCP tools over stdio using only temporary synthetic data."""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def serve_fixture():
    # Isolate the child before importing modules that capture paths as defaults.
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder).resolve()
        os.environ["HOME"] = str(home)
        from delulu import store

        if store.CHIEF != home / "projects/SMILE-factory/data/delulu":
            raise ValueError("Expected the delulu project inside the temporary home.")
        store.VAULT = home / "vault"
        store.DATA = home / "index"
        store.DB = store.DATA / "traces.sqlite3"

        from delulu import checkpoints, traces
        from tools_server import app

        state = store.CHIEF / "state"
        state.mkdir(parents=True)
        (store.CHIEF / "rules.md").write_text("Use fixtures only.")
        (state / "memory.md").write_text("Optional fixture.")
        finding = {"title": "Sample finding", "source": "example.md", "key": "example"}
        (state / "items.jsonl").write_text(json.dumps(finding) + "\n")
        store.VAULT.mkdir()
        (store.VAULT / "example.md").write_text("A synthetic notebook entry.")

        log = home / ".claude/projects/sample/example.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text(
            "".join(
                json.dumps({"type": role, "message": {"content": text}}) + "\n"
                for role, text in (("user", "Check the sample."), ("assistant", "Sample verified."))
            )
        )
        store.prepare(store.DATA)
        traces.scan(store.DB, home)
        session = traces.search(store.DB)[0]
        checkpoints.create(session["id"], "Example", "Sample handoff.")
        app.run(transport="stdio")


async def verify(session):
    await session.initialize()
    tools = (await session.list_tools()).tools
    expected = {
        "smile_handoff",
        "search_sessions",
        "handoff",
        "search_notes",
        "read_note",
        "briefing",
        "standing_goals",
        "list_checkpoints",
        "read_checkpoint",
    }
    if {t.name for t in tools} != {"delulu_" + name for name in expected} or not all(
        t.annotations
        and t.annotations.readOnlyHint
        and not t.annotations.destructiveHint
        and not t.annotations.openWorldHint
        for t in tools
    ):
        raise ValueError("Unexpected read-only tool surface")

    async def get(tool, **params):
        result = await session.call_tool("delulu_" + tool, params)
        if result.isError or not result.structuredContent:
            raise ValueError(f"Tool failed: {tool}")
        return result.structuredContent

    scope = "Fix the retry counter in the Discord app."
    order = await session.call_tool("delulu_smile_handoff", {"scope": scope})
    if order.isError or len(order.content) != 1 or order.content[0].type != "text":
        raise ValueError("Expected one plain-text work order")
    text = order.content[0].text
    if scope not in text or "SMILE-factory" not in text or "Codex Worktree" not in text:
        raise ValueError("Incomplete work order")
    markers = ("sample", "example.md", "synthetic notebook", "fixture")
    if any(marker in text.lower() for marker in markers):
        raise ValueError("Private fixture data in work order")

    sessions = (await get("search_sessions", query="sample"))["sessions"]
    if len(sessions) != 1:
        raise ValueError("Expected one synthetic session")
    history = await get("handoff", session=sessions[0]["id"])
    if history["original_request"] != "Check the sample." or history["recent_messages"] != [
        {"role": "assistant", "text": "Sample verified."}
    ]:
        raise ValueError("Unexpected handoff")
    notes = (await get("search_notes", query="notebook"))["notes"]
    if len(notes) != 1 or notes[0]["path"] != "example.md":
        raise ValueError("Unexpected note search results")
    if (await get("read_note", path=notes[0]["path"]))["text"] != "A synthetic notebook entry.":
        raise ValueError("Unexpected note contents")
    findings = (await get("briefing"))["recent_findings"]
    if len(findings) != 1 or findings[0]["title"] != "Sample finding":
        raise ValueError("Unexpected briefing")
    if await get("standing_goals") != {"rules.md": "Use fixtures only."}:
        raise ValueError("Unexpected default goals")
    points = (await get("list_checkpoints"))["checkpoints"]
    if len(points) != 1 or set(points[0]) != {"id", "label", "created"}:
        raise ValueError("Unexpected checkpoint metadata")
    snapshot = await get("read_checkpoint", checkpoint=points[0]["id"])
    if "Sample handoff." not in snapshot["text"]:
        raise ValueError("Missing checkpoint content")

    for tool, args in [
        ("smile_handoff", {"scope": "  "}),
        ("smile_handoff", {"scope": "x" * 321}),
        ("read_note", {"path": "../outside.md"}),
        ("handoff", {"session": "bad"}),
        ("read_checkpoint", {"checkpoint": "../bad"}),
        ("list_checkpoints", {"limit": 26}),
    ]:
        if not (await session.call_tool("delulu_" + tool, args)).isError:
            raise ValueError(f"Invalid input accepted by {tool}")


async def main(errlog):
    config = StdioServerParameters(
        command=sys.executable, args=[str(Path(__file__).resolve()), "--fixture-server"]
    )
    async with (
        stdio_client(config, errlog=errlog) as (read, write),
        ClientSession(read, write) as session,
    ):
        await verify(session)
    print("Passed nine read-only MCP tools and six invalid-input checks on synthetic data.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture-server"]:
        serve_fixture()
    else:
        with open(os.devnull, "w") as errlog:
            asyncio.run(main(errlog))
