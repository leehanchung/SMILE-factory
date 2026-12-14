import json
import tempfile
import unittest
from compression import zstd
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import bridge
from delulu import timeline, traces


def encoded(*records):
    return b"".join((json.dumps(record) + "\n").encode() for record in records)


def claude(role, content):
    return {"type": role, "message": {"role": role, "content": content}}


class TimelineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.db = self.home / "data/traces.sqlite3"
        self.claude = self.home / ".claude/projects/example/main.jsonl"

    def index(self, path, *records):
        body = encoded(*records)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(zstd.compress(body) if path.suffix in (".zst", ".zstd") else body)
        traces.scan(self.db, self.home)
        return traces.search(self.db)[0]["id"]

    def events(self, key):
        with patch.object(bridge, "DB", self.db):
            result = bridge.main({"action": "timeline", "id": key})
        self.assertEqual(set(result), {"eventsList"})
        self.assertNotIn("HIDDEN", json.dumps(result))
        for item in result["eventsList"]:
            self.assertEqual(set(item), {"kind", "text", "when", "detail"})
            self.assertTrue(all(isinstance(v, str) for v in item.values()))
        return result["eventsList"]

    def test_deepseek_v4_role_filter_and_tool_pairing(self):
        def prompt(source, text):
            return {
                "type": "user/message",
                "time": 1735689600000,
                "data": {
                    "role": "user",
                    "source": {"kind": source},
                    "content": [{"type": "text", "text": text}],
                },
            }

        def answer(*blocks):
            return {
                "type": "assistant/message",
                "time": 1735689601000,
                "data": {
                    "message": {
                        "role": "assistant",
                        "source": {"kind": "model"},
                        "content": list(blocks),
                    }
                },
            }

        key = self.index(
            self.home / ".dsh/sessions/w/session-example/session.v4.jsonl.zstd",
            {"type": "session", "id": "first", "cwd": "/HIDDEN"},
            prompt("agent-instructions", "HIDDEN"),
            prompt("runtime-context", "HIDDEN"),
            prompt("user", "question"),
            answer(
                {"type": "reasoning", "text": "HIDDEN"},
                {"type": "tool-call", "id": "1", "name": "bash", "arguments": "HIDDEN"},
            ),
            {"type": "tool/call", "data": {"callId": "1", "name": "bash", "arguments": "HIDDEN"}},
            {
                "type": "tool/result",
                "data": {"message": {"content": [{"type": "text", "text": "HIDDEN"}]}},
            },
            answer({"type": "tool-call", "id": "2", "name": "bash", "arguments": "HIDDEN"}),
            {"type": "tool/call", "data": {"callId": "2", "name": "bash"}},
            answer({"type": "text", "text": "done"}),
        )
        rows = self.events(key)
        self.assertEqual([r["kind"] for r in rows], ["user", "tools", "assistant"])
        self.assertEqual([r["text"] for r in rows], ["question", "2 tool calls", "done"])
        self.assertEqual(rows[1]["detail"], "bash ×2")
        self.assertEqual(datetime.fromisoformat(rows[0]["when"]).timestamp(), 1735689600)

    def test_claude_redaction_tool_summaries_and_archived_source(self):
        key = self.index(
            self.claude,
            claude("user", "hello api_key=HIDDEN"),
            claude(
                "assistant",
                [
                    {"type": "thinking", "thinking": "HIDDEN"},
                    {"type": "tool_use", "name": "Read", "input": {"file_path": "HIDDEN"}},
                ],
            ),
            claude("user", [{"type": "tool_result", "content": "HIDDEN"}]),
            claude(
                "assistant",
                [
                    {"type": "tool_use", "name": "Edit", "input": "HIDDEN"},
                    {"type": "tool_use", "name": "Agent", "input": {"prompt": "HIDDEN"}},
                ],
            ),
            claude("assistant", "finished"),
        )
        rows = self.events(key)
        self.assertEqual([r["kind"] for r in rows], ["user", "tools", "subagent", "assistant"])
        self.assertEqual(rows[1]["detail"], "Read, Edit")
        self.assertIn("[redacted]", rows[0]["text"])
        copy = self.db.parent / "archive" / f"{key}.jsonl.zst"
        copy.parent.mkdir()
        copy.write_bytes(zstd.compress(self.claude.read_bytes()))
        self.claude.unlink()
        self.assertEqual(self.events(key), rows)

    def test_codex_explicit_events_not_raw_details(self):
        def item(kind, **kwargs):
            return {
                "type": "response_item",
                "payload": {"type": kind, **kwargs},
                "timestamp": "2025-01-01T00:00:00Z",
            }

        key = self.index(
            self.home / ".codex/archived_sessions/one.jsonl.zst",
            item("message", role="user", content="<environment_context>HIDDEN"),
            item("message", role="user", content="hello"),
            item("message", role="assistant", channel="analysis", content="HIDDEN"),
            item("function_call", name="exec_command", arguments="HIDDEN"),
            item("function_call_output", output="HIDDEN"),
            item("custom_tool_call", name="bad HIDDEN", input="HIDDEN"),
            item("agent_message", content="HIDDEN"),
            {"type": "event_msg", "payload": {"type": "turn_aborted", "message": "HIDDEN"}},
            item("message", role="assistant", content="done"),
        )
        rows = self.events(key)
        self.assertEqual(
            [r["kind"] for r in rows], ["user", "tools", "subagent", "event", "assistant"]
        )
        self.assertEqual(rows[1]["detail"], "exec_command, tool")

    def test_agy_model_tools_only(self):
        key = self.index(
            self.home
            / ".gemini/antigravity-cli/brain/one/.system_generated/logs/transcript_full.jsonl",
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "content": "<USER_REQUEST>hello</USER_REQUEST><ADDITIONAL_METADATA>HIDDEN",
            },
            {
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "thinking": "HIDDEN",
                "tool_calls": [{"name": "read_file", "args": {"path": "HIDDEN"}}],
            },
            {"type": "GENERIC", "source": "MODEL", "content": "HIDDEN"},
            {
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "content": "done",
                "created_at": "2025-01-01T00:00:00Z",
            },
        )
        rows = self.events(key)
        self.assertEqual([r["text"] for r in rows], ["hello", "1 tool call", "done"])
        self.assertEqual(rows[1]["detail"], "read_file")
        self.assertTrue(rows[-1]["when"])

    def test_unknown_keys_and_source_symlinks(self):
        for invalid in ("../secret", "f" * 32, None):
            with self.assertRaises(ValueError):
                timeline.events(self.db, invalid)
        key = self.index(
            self.claude,
            claude("user", "question"),
            claude("assistant", [{"type": "tool_use", "name": "Read"}]),
        )
        original = self.claude.parent
        moved = original.with_name("moved")
        original.rename(moved)
        original.symlink_to(moved, target_is_directory=True)
        self.assertEqual([e["text"] for e in self.events(key)], ["question"])
        copy = self.db.parent / "archive" / f"{key}.jsonl.zst"
        copy.parent.mkdir()
        bad = self.home / "bad.zst"
        bad.write_bytes(zstd.compress(encoded(claude("user", "HIDDEN"))))
        copy.symlink_to(bad)
        self.assertEqual([e["text"] for e in self.events(key)], ["question"])

    def test_max_messages_and_oversized_decompression_fallback(self):
        key = self.index(
            self.home / ".codex/sessions/example.jsonl.zst",
            *(
                {
                    "type": "response_item",
                    "payload": {"type": "message", "role": "user", "content": str(i)},
                }
                for i in range(105)
            ),
            {
                "type": "response_item",
                "payload": {"type": "function_call", "name": "Read", "arguments": "x" * 60000},
            },
        )
        rows = self.events(key)
        self.assertEqual(len(rows), 101)
        self.assertEqual(rows[0]["text"], "5")
        with patch.object(timeline, "_MAX_BYTES", 1024):
            cached = self.events(key)
        self.assertEqual(len(cached), 100)
        self.assertEqual(cached[-1]["text"], "104")

    def test_note_search_snippet_reaches_beyond_preview(self):
        root = self.home.resolve()
        note = root / "long.md"
        query = "late-match-63921"
        note.write_text("paragraph\n" * 5000 + query)

        def search(query, limit):
            return bridge.vault.search(root, query, limit)

        with patch.object(bridge.personal, "search_notes", side_effect=search):
            result = bridge.main({"action": "list", "section": "Notes", "query": query})
        (entry,) = result["items"]
        self.assertEqual(entry["detail"], note.name)
        self.assertNotIn(query, bridge.vault.read(root, entry["id"]))
        self.assertIn(query, entry["snippet"])
