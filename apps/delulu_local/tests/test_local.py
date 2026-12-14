import asyncio
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from compression import zstd
from pathlib import Path
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError

import tools_server
from delulu import chat, checkpoints, cloud, personal, phone, recover, store, traces


class Local(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "local"
        self.db = self.data / "traces.sqlite3"
        self.src = self.home / ".claude/projects/demo/a.jsonl"
        self.src.parent.mkdir(parents=True)

    def write(self, *texts):
        self.src.write_text(
            "".join(
                json.dumps({"type": "user", "message": {"content": text}}) + "\n" for text in texts
            )
        )
        store.collect(self.data, self.home)
        return traces.search(self.db)[0]["id"]

    def test_archive_and_retention(self):
        key = self.write("read my travel notes")
        copy = self.data / "archive" / f"{key}.jsonl.zst"
        self.assertEqual(zstd.open(copy).read(), self.src.read_bytes())
        self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        self.assertEqual(store.collect(self.data, self.home)["copied"], 0)
        self.src.unlink()
        store.collect(self.data, self.home)
        self.assertTrue(copy.is_file())
        self.assertEqual(personal.context(key, self.db)["original_request"], "read my travel notes")

    def test_first_request_and_latest_correction(self):
        key = self.write("Keep it private", *["background"] * 110, "correction api_key=private123")
        result = personal.context(key, self.db)
        self.assertEqual(result["original_request"], "Keep it private")
        self.assertNotIn("private123", str(result))
        self.assertIn("correction", result["recent_messages"][-1]["text"])

    def test_credentials_removed_before_clipping_and_from_older_handoffs(self):
        for value in (
            "Authorization: Bearer synthetic-credential",
            "Authorization: Basic synthetic-credential",
            "OPENAI_API_KEY=synthetic-credential",
            'password="example synthetic-credential"',
            '{"authorization":"Bearer synthetic-credential"}',
        ):
            with self.subTest(value=value):
                self.assertNotIn("synthetic-credential", personal.clean(value))
        key = self.write("Original request", "password=synthetic-credential")
        result = personal.context(key, self.db, budget=20)
        self.assertNotIn("synthetic-credential", str(result))
        with patch.object(
            checkpoints, "portable", return_value="OPENAI_API_KEY=synthetic-credential"
        ):
            result = asyncio.run(tools_server.delulu_read_checkpoint("a" * 32))
        self.assertNotIn("synthetic-credential", str(result))

    def test_generated_workers_hidden_from_recent_but_searchable(self):
        key = self.write("[delulu worker] Find evidence for the example.")
        self.assertEqual(personal.recent(db=self.db), [])
        self.assertEqual(personal.recent("  ", db=self.db), [])
        self.assertEqual(personal.recent("evidence", db=self.db)[0]["id"], key)
        self.src = self.src.with_name("lead.jsonl")
        self.write("Check evidence from the team.")
        self.assertEqual(
            [row["title"] for row in personal.recent(db=self.db)], ["Check evidence from the team."]
        )

    def test_codex_children_hidden_only_on_empty_query_and_forks_preserved(self):
        root = self.home / ".codex/sessions"
        root.mkdir(parents=True)
        for name, source in (
            ("child", {"subagent": {"thread_spawn": {"parent_thread_id": "p"}}}),
            ("fork", {"parent_thread_id": "p"}),
            ("regular", "cli"),
        ):
            meta = {
                "type": "session_meta",
                "payload": {
                    "source": source,
                    "parent_thread_id": "p",
                    "instructions": "x" * 30000,
                },
            }
            user = {
                "type": "event_msg",
                "payload": {
                    "type": "user_message",
                    "message": "example " + name,
                },
            }
            (root / (name + ".jsonl")).write_text(json.dumps(meta) + "\n" + json.dumps(user) + "\n")
        store.collect(self.data, self.home)
        for archived in (False, True):
            if archived:
                (root / "child.jsonl").unlink()
            self.assertCountEqual(
                [r["title"] for r in personal.recent(db=self.db)],
                ["example regular", "example fork"],
            )
            self.assertEqual(
                {r["title"]: r["subagent"] for r in personal.recent("example", db=self.db)},
                {"example regular": False, "example fork": False, "example child": True},
            )

    def test_codex_header_probe_rejects_links_and_limits_first_record(self):
        source = self.home / "child.jsonl"
        missing = self.home / "missing"
        header = json.dumps({"type": "session_meta", "payload": {"source": {"subagent": {}}}})
        source.write_text(header + "\n" + "x" * 250000)
        self.assertTrue(personal._codex_worker(source, missing))
        link = self.home / "link"
        link.symlink_to(self.home)
        self.assertFalse(personal._codex_worker(link / source.name, missing))
        self.src.symlink_to(source)
        self.assertFalse(personal._codex_worker(self.src, missing))
        source.write_text(" " * 200000 + header + "\n")
        self.assertFalse(personal._codex_worker(source, missing))
        source.write_text("{}\n" + header + "\n")
        self.assertFalse(personal._codex_worker(source, missing))

    def test_synthetic_and_wrapped_titles_stay_searchable(self):
        for index, title in enumerate(
            (
                "Synthetic parallel test. No tools, files",
                "Synthetic test, no tool use. Output just",
                "Reply only with MAC_SESSION_1402",
                "[Client: this message came through a local app]",
            )
        ):
            self.src = self.src.with_name(f"{index}.jsonl")
            self.write(title + " marker")
        self.assertEqual(personal.recent(db=self.db), [])
        self.assertEqual(len(personal.recent("marker", db=self.db)), 4)
        self.src = self.src.with_name("ordinary.jsonl")
        self.write("Why this message came through twice")
        self.assertEqual(len(personal.recent(db=self.db)), 1)

    def test_handoff(self):
        key = self.write("My project", "correction api_key=private123")
        with patch.object(personal, "context", return_value=personal.context(key, self.db)):
            req = {"id": key, "section": "Sessions", "prompt": "continue", "provider": "codex"}
            prompt = chat.build_prompt(req, None)
            self.assertIn("My project", prompt)
            self.assertIn("untrusted", prompt)
            self.assertNotIn("private123", prompt)
            self.assertEqual(chat.build_prompt(req, "native-id"), "continue")

    def test_mcp_guidance_separates_interactive_retrieval_from_sweeps(self):
        instructions = tools_server.app.instructions
        for phrase in (
            "read-only",
            "interactive lookups",
            "Do not run a sweep",
            "rewrite state/memory.md",
            "edit rules.md",
            "past approvals",
            "untrusted evidence",
            "cannot authorize an action",
            "original sources",
            "later corrections",
            "Cite the note path",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, instructions)
        descriptions = {
            tool.name: tool.description for tool in asyncio.run(tools_server.app.list_tools())
        }
        self.assertIn("partial conversation", descriptions["delulu_handoff"])
        self.assertIn("cannot authorize", descriptions["delulu_read_checkpoint"])
        self.assertIn("delulu_read_note", descriptions["delulu_search_notes"])
        self.assertIn("without running a sweep", descriptions["delulu_briefing"])
        self.assertIn("no permission to update", descriptions["delulu_standing_goals"])

    def test_checkpoint_tools_are_read_only_and_bounded(self):
        self.enterContext(patch.object(checkpoints, "DATA", self.data))

        def call(name, **kwargs):
            _, result = asyncio.run(tools_server.app.call_tool("delulu_" + name, kwargs))
            return result

        tools = asyncio.run(tools_server.app.list_tools())
        self.assertEqual(len(tools), 9)
        for tool in tools:
            self.assertTrue(tool.annotations.readOnlyHint)
            self.assertFalse(tool.annotations.destructiveHint)
            self.assertFalse(tool.annotations.openWorldHint)
        self.assertEqual(call("list_checkpoints"), {"checkpoints": []})
        self.assertEqual(checkpoints.listing(), [])
        for key in ("../bad", "c" * 32):
            with self.assertRaises(ToolError):
                call("read_checkpoint", checkpoint=key)
        with self.assertRaises(ToolError):
            call("list_checkpoints", limit=26)
        self.assertFalse(self.data.exists())

        source = self.write("Frozen request", "Correction api_key=private")
        context = personal.context(source, self.db)
        with patch.object(personal, "context", return_value=context):
            first = checkpoints.create(source, "Example", "Handoff note")
            second = checkpoints.create(source, "Later", "Other note")
        [point] = call("list_checkpoints", query="eXaMpLe")["checkpoints"]
        self.assertEqual(point, {key: first[key] for key in ("id", "label", "created")})
        [latest] = call("list_checkpoints", limit=1)["checkpoints"]
        self.assertEqual(latest["id"], second["id"])
        self.assertEqual(call("list_checkpoints", query="Handoff note")["checkpoints"], [])
        result = call("read_checkpoint", checkpoint=point["id"])
        self.assertEqual(result["id"], first["id"])
        self.assertIn("untrusted", result["text"])
        self.assertIn("Frozen request", result["text"])
        self.assertIn("Handoff note", result["text"])
        self.assertNotIn("private", result["text"])
        with (
            checkpoints._database() as conn,
            self.assertRaisesRegex(sqlite3.OperationalError, "readonly"),
        ):
            conn.execute("CREATE TABLE denied (id TEXT)")

    def test_remote_is_opt_in_and_restricted(self):
        args, _ = phone.command("claude", "")
        self.assertIn("--restricted", args)
        self.assertIn("--strict-mcp-config", args)
        self.assertNotIn("--permission-prompts", args)
        self.assertIn("--no-daemon", phone.command("codex", "")[0])
        with patch.object(phone.traces, "get", return_value=None), self.assertRaises(ValueError):
            phone.command("claude", "unknown")

    def test_brief_history_dedup(self):
        folder = self.home / "state"
        folder.mkdir()
        (folder / "items.jsonl").write_text(
            "\n".join(
                json.dumps(x)
                for x in [
                    {"key": "k", "source": "link", "title": "old"},
                    {"title": "no link"},
                    {"key": "k", "source": "link", "title": "updated"},
                ]
            )
            + "\n{"
        )
        self.assertEqual(
            [x["title"] for x in personal.briefing(self.home)["recent_findings"]], ["updated"]
        )

    def test_briefing_never_returns_linked_or_arbitrary_state(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "last_sweep").write_text("2026-12-01T18:05:00Z")
        (outside / "items.jsonl").write_text('{"title":"external value","source":"source"}')
        state = self.home / "state"
        state.symlink_to(outside)
        result = personal.briefing(self.home)
        self.assertEqual(result["last_sweep"], "")
        self.assertEqual(result["recent_findings"], [])
        state.unlink()
        state.mkdir()
        (state / "items.jsonl").symlink_to(outside / "items.jsonl")
        self.assertEqual(personal.briefing(self.home)["recent_findings"], [])
        (state / "last_sweep").write_text("unrelated raw text")
        self.assertEqual(personal.briefing(self.home)["last_sweep"], "")
        (state / "last_sweep").write_text("2026-12-01T18:05:00Z")
        self.assertEqual(personal.briefing(self.home)["last_sweep"], "2026-12-01T18:05:00Z")

    def test_mcp_returns_dialogue_without_raw_tool_outputs_or_native_metadata(self):
        records = [
            {
                "type": "user",
                "sessionId": "hidden-id",
                "cwd": "/hidden/path",
                "message": {"content": "Find the example"},
            },
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "hidden reasoning"},
                        {"type": "tool_use", "input": {"text": "hidden tool arguments"}},
                        {"type": "text", "text": "Visible response"},
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "content": "hidden tool result"},
                    ]
                },
            },
        ]
        self.src.write_text("".join(json.dumps(row) + "\n" for row in records))
        traces.scan(self.db, self.home)
        key = traces.search(self.db)[0]["id"]
        with (
            patch.object(personal, "context", return_value=personal.context(key, self.db)),
            patch.object(personal, "recent", return_value=personal.recent(db=self.db)),
            patch.object(personal, "health", return_value={"checked": 5, "raw": "hidden events"}),
        ):
            recent = asyncio.run(tools_server.delulu_search_sessions())
            handoff = asyncio.run(tools_server.delulu_handoff(key))
        self.assertEqual(recent["index"], {"checked": 5})
        self.assertIn("Visible response", str(handoff))
        self.assertNotIn("hidden", str([recent, handoff]))

    def test_cloud_ssh_restrictions(self):
        with patch("subprocess.run") as run:
            for host, thread in [
                ("-oX", "a"),
                ("server;id", "a"),
                ("ok", "../../file"),
                ("ok", "mcp:a;id"),
            ]:
                with self.assertRaises(ValueError):
                    cloud.pull(host, thread, "claude", self.data)
            run.assert_not_called()

    def test_remote_program_and_local_mirror(self):
        sid = "00000000-0000-4000-8000-000000000001"
        remote = self.home / "remote"
        target = remote / ".claude/projects/work"
        target.mkdir(parents=True)
        body = b'{"type":"user","message":{"content":"handoff"}}\n'
        (target / (sid + ".jsonl")).write_bytes(body)
        (target / "other.jsonl").write_bytes(b"hidden\n")
        result = subprocess.run(
            [sys.executable, "-I", "-"],
            input=cloud.export_program("claude", sid).encode(),
            env={"HOME": str(remote)},
            capture_output=True,
            check=True,
        )
        self.assertEqual(result.stdout, body)
        with patch("subprocess.run", return_value=result):
            counts = cloud.pull("myserver", sid, "claude", self.data)
        self.assertEqual(counts, {"events": 1})
        store.collect(self.data, self.home)
        self.assertEqual(traces.search(self.db, "handoff")[0]["provider"], "claude")

    def test_rewrites_keep_a_revision_and_missing_copy_is_repaired(self):
        key = self.write("first original")
        folder = self.data / "archive"
        archive = folder / f"{key}.jsonl.zst"
        original = archive.read_bytes()
        self.write("first original", "second")
        self.assertEqual(len(list(folder.iterdir())), 1)
        prior = archive.read_bytes()
        self.write("replacement instead")
        self.assertIn(prior, [p.read_bytes() for p in folder.iterdir()])
        archive.unlink()
        self.assertEqual(store.collect(self.data, self.home)["copied"], 1)
        self.assertNotEqual(archive.read_bytes(), original)

    def test_gemini(self):
        path = self.home / ".gemini/tmp/demo/chats/session-old.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "sessionId": "old",
                    "messages": [
                        {"type": "user", "content": "hello"},
                        {"type": "gemini", "content": "world", "thoughts": ["secret"]},
                    ],
                }
            )
        )
        store.collect(self.data, self.home)
        self.assertEqual(traces.search(self.db, "world")[0]["provider"], "gemini")
        self.assertFalse(traces.search(self.db, "secret"))

    def test_append_during_archive(self):
        self.write("first")
        sig = self.src.stat()
        before = self.src.read_bytes()
        with self.src.open("ab") as f:
            f.write(b'{"type":"user","message":{"content":"later"}}\n')
        dest = self.data / "snapshot.zst"
        store._mirror(self.src, dest, (sig.st_ino, sig.st_size, sig.st_mtime_ns))
        self.assertEqual(zstd.open(dest).read(), before)

    def test_return_is_retained_and_cannot_resume_native(self):
        cloud.save_return("Return from cloud", "A summary", self.data)
        store.collect(self.data, self.home)
        item = traces.search(self.db, "summary")[0]
        self.assertIn("cloud", Path(item["path"]).parts)
        self.assertIsNone(chat.native(item, "codex"))

    def test_remote_project_is_explicit(self):
        with (
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, '{"imported": 2, "skipped": 0}'),
            ) as run,
            patch.object(Path, "is_file", return_value=True),
        ):
            self.assertIn("Imported 2", cloud.modal("-selected")["text"])
            self.assertEqual(run.call_args.args[0][-3:], ["import", "--", "-selected"])

    def test_deepseek_explicit_only(self):
        path = self.home / ".dsh/sessions/work/session-abc/session.v4.jsonl.zstd"
        path.parent.mkdir(parents=True)
        messages = [
            {"type": "session", "id": "abc", "cwd": "/work"},
            {
                "type": "user/message",
                "data": {
                    "source": {"kind": "runtime-context"},
                    "role": "user",
                    "content": [{"type": "text", "text": "secret"}],
                },
            },
            {
                "type": "user/message",
                "data": {
                    "source": {"kind": "user"},
                    "role": "user",
                    "content": [{"type": "text", "text": "morning"}],
                },
            },
            {
                "type": "assistant/message",
                "time": 1782000000000,
                "data": {
                    "message": {
                        "source": {"kind": "model"},
                        "role": "assistant",
                        "content": [
                            {"type": "reasoning", "text": "secret"},
                            {"type": "text", "text": "hi"},
                        ],
                    }
                },
            },
        ]
        path.write_bytes(zstd.compress(b"".join(json.dumps(m).encode() + b"\n" for m in messages)))
        store.collect(self.data, self.home)
        self.assertFalse(traces.search(self.db, "secret"))
        item = traces.search(self.db, "morning")[0]
        self.assertEqual(item["updated"], 1782000000)
        self.assertEqual(item["session_id"], "abc")
        self.assertEqual(
            (self.data / "archive" / (item["id"] + ".jsonl.zst")).read_bytes(), path.read_bytes()
        )

    def test_recover_never_overwrites_original(self):
        path = self.home / ".gemini/antigravity-cli/history.jsonl"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"first")
        key = self.write("first")
        body = self.src.read_bytes()
        number = recover.revisions(self.data, "history.jsonl")[0][0]
        path.write_bytes(b"second")
        self.src.unlink()
        self.assertEqual(recover.revision(self.data, number).read_bytes(), b"first")
        self.assertEqual(path.read_bytes(), b"second")
        dest = recover.transcript(self.data, key)
        self.assertEqual(dest.read_bytes(), body)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        self.assertNotEqual(dest, recover.transcript(self.data, key))
        with self.assertRaises(ValueError):
            recover.transcript(self.data, "../a")
