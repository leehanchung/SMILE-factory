import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from delulu import traces


def line(record):
    return json.dumps(record, ensure_ascii=False).encode() + b"\n"


def codex(role, text):
    block = {"type": "input_text" if role == "user" else "output_text", "text": text}
    return {
        "type": "response_item",
        "payload": {"type": "message", "role": role, "content": [block]},
    }


def claude(role, content):
    return {
        "type": role,
        "sessionId": "shared",
        "cwd": "/work",
        "message": {"role": role, "content": content},
    }


class TraceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.db = self.home / "private/traces.db"
        self.codex = self.home / ".codex/sessions/2026/12/01/rollout-test.jsonl"
        self.claude = self.home / ".claude/projects/example/shared.jsonl"
        self.agy = (
            self.home
            / ".gemini/antigravity-cli/brain/example/.system_generated/logs/transcript_full.jsonl"
        )

    def write(self, path, *records):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"".join(map(line, records)))

    def scan(self):
        return traces.scan(self.db, self.home)

    def test_codex_only_indexes_dialogue_and_keeps_id_on_archive(self):
        self.write(
            self.codex,
            {
                "type": "session_meta",
                "payload": {"id": "test", "cwd": "/tmp/work", "base_instructions": "secret"},
            },
            codex("developer", "secret"),
            codex("system", "secret"),
            codex("user", "# AGENTS.md instructions for secret"),
            codex("user", "<environment_context>secret</environment_context>"),
            codex("user", "Find the walrus"),
            {
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "Find the walrus"},
            },
            {"type": "response_item", "payload": {"type": "reasoning", "text": "secret"}},
            {
                "type": "response_item",
                "payload": {"type": "function_call_output", "output": "secret"},
            },
            codex("assistant", "On the ice."),
        )
        self.write(
            self.codex.with_name("guardian.jsonl"),
            {"type": "session_meta", "payload": {"source": {"subagent": {"other": "guardian"}}}},
            codex("user", "secret"),
        )
        self.assertEqual(self.scan()["messages"], 2)
        self.assertFalse(traces.search(self.db, "secret"))
        (item,) = traces.search(self.db, "WALR")
        self.assertEqual(item["title"], "Find the walrus")
        self.assertEqual(item["cwd"], "/tmp/work")
        self.assertEqual(item["session_id"], "test")
        self.assertEqual(item["provider"], "codex")
        self.assertEqual(
            traces.get(self.db, item["id"])["messages"],
            [
                {"role": "user", "text": "Find the walrus"},
                {"role": "assistant", "text": "On the ice."},
            ],
        )
        target = self.home / ".codex/archived_sessions" / self.codex.name
        target.parent.mkdir()
        self.codex.rename(target)
        self.scan()
        self.assertEqual(traces.get(self.db, item["id"])["path"], str(target))
        self.assertEqual(traces.search(self.db, "the ice")[0]["id"], item["id"])

    def test_claude_subagents_and_tool_filter(self):
        child = self.claude.parent / "shared/subagents/agent-one.jsonl"
        self.write(
            self.claude,
            claude("user", "main prompt"),
            claude(
                "assistant",
                [
                    {"type": "thinking", "thinking": "secret"},
                    {"type": "tool_use", "text": "secret"},
                    {"type": "text", "text": "done"},
                ],
            ),
            claude("user", [{"type": "tool_result", "content": "secret"}]),
            {**claude("user", "secret"), "isMeta": True},
        )
        self.write(
            child,
            claude(
                "user",
                [
                    {"type": "text", "text": "<system-reminder>secret</system-reminder>"},
                    {"type": "text", "text": "child prompt"},
                ],
            ),
        )
        self.assertEqual(self.scan()["messages"], 3)
        self.assertEqual(len({t["id"] for t in traces.search(self.db, "shared")}), 2)
        self.assertEqual(traces.search(self.db, "child")[0]["path"], str(child))
        self.assertFalse(traces.search(self.db, "secret"))

    def test_local_modal_imports_are_distinct(self):
        modal = self.db.parent / "modal/projects/example/shared.jsonl"
        self.write(self.claude, claude("user", "local copy"))
        self.write(modal, claude("user", "imported copy"))
        self.write(
            modal.parent / "shared/subagents/agent-child.jsonl", claude("user", "child copy")
        )
        self.assertEqual(self.scan()["traces"], 3)
        self.assertEqual(len({t["id"] for t in traces.search(self.db)}), 3)
        (imported,) = traces.search(self.db, "imported")
        self.assertEqual(imported["provider"], "claude")
        self.assertEqual(imported["path"], str(modal))
        self.assertIn("/subagents/", traces.search(self.db, "child")[0]["path"])

    def test_agy_uses_one_copy_without_thinking_or_metadata(self):
        self.write(
            self.agy,
            {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "content": "<USER_REQUEST>hello</USER_REQUEST>\n<ADDITIONAL_METADATA>secret</ADDITIONAL_METADATA>",
            },
            {
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "thinking": "secret",
                "content": "hi",
                "created_at": "2025-01-01T00:00:00Z",
            },
            {"type": "GENERIC", "source": "MODEL", "content": "secret"},
            {"type": "SYSTEM_MESSAGE", "source": "SYSTEM", "content": "secret"},
        )
        self.write(
            self.agy.with_name("transcript.jsonl"),
            {"type": "PLANNER_RESPONSE", "source": "MODEL", "content": "secret"},
        )
        self.assertEqual(self.scan()["messages"], 2)
        self.assertFalse(traces.search(self.db, "secret"))
        (item,) = traces.search(self.db)
        self.assertEqual(item["provider"], "agy")
        self.assertEqual(item["session_id"], "example")
        self.assertEqual(item["title"], "hello")
        self.assertEqual(item["updated"], 1735689600)

    def test_append_partial_unicode_invalid_and_replacement(self):
        self.write(self.claude, claude("user", "oldmessage"))
        response = line(claude("assistant", "答案"))
        split = response.index("答".encode()) + 1
        with self.claude.open("ab") as f:
            f.write(b"not-json\n[]\n" + response[:split])
        self.assertEqual(self.scan()["messages"], 1)
        with patch.object(traces, "_records", side_effect=AssertionError("read unchanged file")):
            self.assertEqual(self.scan()["skipped"], 1)
        with self.claude.open("ab") as f:
            f.write(response[split:])
        with patch.object(traces, "_dialogue", wraps=traces._dialogue) as parse:
            self.assertEqual(self.scan()["messages"], 2)
            self.assertEqual(parse.call_count, 1)
        trace_id = traces.search(self.db, "答案")[0]["id"]
        self.write(self.claude, claude("user", "longer" * 100))
        self.assertEqual(self.scan()["messages"], 1)
        self.assertFalse(traces.search(self.db, "oldmessage"))
        self.assertFalse(traces.search(self.db, "答案"))
        self.write(self.claude, claude("user", "new"))
        self.scan()
        self.assertEqual(traces.get(self.db, trace_id)["title"], "new")
        self.claude.unlink()
        self.assertEqual(self.scan()["removed"], 1)
        self.assertIsNone(traces.get(self.db, trace_id))
        self.assertFalse(traces.search(self.db, "new"))

    def test_timestamps_sorting_and_event_only_codex(self):
        first = {"type": "event_msg", "payload": {"type": "user_message", "message": "question"}}
        second = {"type": "event_msg", "payload": {"type": "agent_message", "message": "answer"}}
        self.write(self.codex, first)
        self.write(self.claude, claude("user", "other"))
        os.utime(self.codex, (100, 100))
        os.utime(self.claude, (200, 200))
        self.scan()
        self.assertEqual(traces.search(self.db, limit=1)[0]["provider"], "claude")
        with self.codex.open("ab") as f:
            f.write(line(second))
        os.utime(self.codex, (300, 300))
        self.scan()
        (item,) = traces.search(self.db, limit=1)
        self.assertEqual(item["provider"], "codex")
        self.assertEqual(item["updated"], 300)
        self.assertEqual(traces.get(self.db, item["id"])["messages"][-1]["text"], "answer")

    def test_malformed_records_and_links_do_not_interrupt_scan(self):
        self.write(
            self.claude,
            claude("assistant", [{"type": "text", "text": None}, 42]),
            {"type": "assistant", "message": []},
            claude("user", "kept"),
        )
        self.claude.with_name("link.jsonl").symlink_to(self.claude)
        self.assertEqual(self.scan()["messages"], 1)
        self.assertEqual(traces.search(self.db)[0]["title"], "kept")

    def test_empty_index_query_safety_and_bounds(self):
        self.assertIsNone(traces.get(self.db, "missing"))
        self.assertFalse(traces.search(self.db))
        self.write(
            self.claude,
            *(claude("user", str(n)) for n in range(103)),
            claude("assistant", "x" * 50000),
        )
        self.scan()
        self.assertFalse(traces.search(self.db, '" OR * : ('))
        self.assertFalse(traces.search(self.db, limit=-1))
        (item,) = traces.search(self.db)
        messages = traces.get(self.db, item["id"])["messages"]
        self.assertEqual(len(messages), 100)
        self.assertEqual(messages[0]["text"], "4")
        self.assertEqual(messages[-2]["text"], "102")
        self.assertLess(len(messages[-1]["text"]), 50000)

    @unittest.skipUnless(traces.zstd, "requires stdlib compression.zstd")
    def test_rebuilt_index_includes_retained_archives(self):
        self.write(
            self.codex,
            {"type": "session_meta", "payload": {"id": "rollout", "cwd": "/tmp/work"}},
            codex("user", "Find the narwhal"),
        )
        self.write(self.claude, claude("user", "retained copy"), claude("assistant", "kept"))
        self.scan()
        ids = {}
        folder = self.db.parent / "archive"
        folder.mkdir()
        for source, query in ((self.codex, "narwhal"), (self.claude, "retained")):
            (item,) = traces.search(self.db, query)
            ids[item["provider"]] = item["id"]
            copy = folder / f"{item['id']}.jsonl.zst"
            copy.write_bytes(traces.zstd.compress(source.read_bytes()))
            # An earlier revision must not become a separate conversation.
            copy.with_name(f"{item['id']}.jsonl.1.zst").write_bytes(copy.read_bytes())
            source.unlink()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{self.db}{suffix}").unlink(missing_ok=True)

        counts = self.scan()
        self.assertEqual((counts["indexed"], counts["traces"], counts["messages"]), (2, 2, 3))
        (item,) = traces.search(self.db, "narwhal")
        self.assertEqual(
            (item["id"], item["provider"], item["session_id"], item["cwd"]),
            (ids["codex"], "codex", "rollout", "/tmp/work"),
        )
        self.assertEqual(item["path"], str(folder / f"{ids['codex']}.jsonl.zst"))
        entry = traces.get(self.db, ids["claude"])
        self.assertEqual((entry["provider"], entry["session_id"]), ("claude", "shared"))
        self.assertEqual([m["text"] for m in entry["messages"]], ["retained copy", "kept"])

        with patch.object(traces, "_index", side_effect=AssertionError("re-read a retained copy")):
            counts = self.scan()
        self.assertEqual((counts["removed"], counts["traces"]), (0, 2))

    @unittest.skipUnless(traces.zstd, "requires stdlib compression.zstd")
    def test_compressed_codex(self):
        self.write(self.codex, codex("user", "compressible"))
        self.scan()
        (item,) = traces.search(self.db)
        archive = self.codex.with_suffix(".jsonl.zst")
        archive.write_bytes(traces.zstd.compress(self.codex.read_bytes()))
        self.codex.unlink()
        self.assertEqual(self.scan()["messages"], 1)
        self.assertEqual(traces.get(self.db, item["id"])["path"], str(archive))
        self.assertEqual(self.scan()["skipped"], 1)
