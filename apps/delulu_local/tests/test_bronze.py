import json
import tempfile
import unittest
from compression import zstd
from pathlib import Path
from unittest.mock import patch

from delulu import bronze, store, traces

SESSION = "12345678-1111-2222-3333-555555555555"


def prompt(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def rollout(text):
    return {
        "type": "response_item",
        "payload": {"type": "message", "role": "user", "content": text},
    }


class BronzeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.root = self.home / bronze.ROOT
        self.data = self.home / "private"
        self.db = self.data / "traces.sqlite3"

    def write(self, path, *records):
        path.parent.mkdir(parents=True, exist_ok=True)
        body = b"".join(json.dumps(x).encode() + b"\n" for x in records)
        path.write_bytes(zstd.compress(body) if path.suffix in (".zst", ".zstd") else body)

    def collect(self):
        return store.collect(self.data, self.home)

    def test_archive_only_search_uses_no_second_copy(self):
        path = self.root / "claude-code/projects/past" / f"{SESSION}.jsonl"
        self.write(path, prompt("earlier"))
        before = path.stat()
        counts = self.collect()
        self.assertEqual(counts["bronze_traces"], 1)
        self.assertEqual(counts["stored"], 0)
        self.assertFalse(list((self.data / "archive").iterdir()))
        (match,) = traces.search(self.db, "earlier")
        self.assertEqual(match["path"], str(path))
        self.assertEqual(match["provider"], "claude")
        with patch.object(bronze, "open_reference", side_effect=AssertionError("unchanged")):
            self.assertEqual(self.collect()["skipped"], 1)
        self.assertEqual(path.stat().st_mtime_ns, before.st_mtime_ns)
        self.write(path, prompt("newer"))
        self.collect()
        self.assertFalse(traces.search(self.db, "earlier"))
        self.assertEqual(traces.search(self.db, "newer")[0]["id"], match["id"])

    def test_returning_live_file_reclaims_id_and_retained_local_copy_wins(self):
        path = self.root / "codex/sessions/2026" / f"rollout-{SESSION}.jsonl"
        self.write(path, rollout("older"))
        self.assertEqual(self.collect()["bronze_traces"], 1)
        old_id = traces.search(self.db)[0]["id"]
        current = self.home / ".codex/archived_sessions" / (path.name + ".zst")
        self.write(current, rollout("newer"))
        result = self.collect()
        self.assertEqual(result["stored"], 1)
        self.assertEqual(result["bronze_files"], 0)
        self.assertFalse(traces.search(self.db, "older"))
        self.assertEqual(traces.search(self.db, "newer")[0]["id"], old_id)
        current.unlink()
        self.collect()
        self.assertEqual(traces.search(self.db, "newer")[0]["id"], old_id)
        self.assertFalse(traces.search(self.db, "older"))

    def test_moved_projects_and_duplicate_exports(self):
        for project in ("old", "even-older"):
            self.write(
                self.root / "claude-code/projects" / project / (SESSION + ".jsonl"), prompt("stale")
            )
        self.write(self.home / ".claude/projects/new" / (SESSION + ".jsonl"), prompt("current"))
        self.write(self.root / "cowork-vault/export" / (SESSION + ".jsonl"), prompt("stale"))
        self.write(
            self.root / "claude-code/projects/old" / SESSION / "subagents/agent-extra.jsonl",
            {**prompt("child"), "sessionId": SESSION},
        )
        counts = self.collect()
        self.assertEqual(counts["bronze_traces"], 1)
        self.assertEqual(counts["traces"], 2)
        self.assertFalse(traces.search(self.db, "stale"))
        self.assertTrue(traces.search(self.db, "child"))

    def test_cowork_excludes_tool_payloads_metadata_and_unrelated_files(self):
        path = self.root / "cowork-app/account/workspace/local_abc/audit.jsonl"
        self.write(
            path,
            {"type": "system", "content": "hidden"},
            {**prompt("hidden"), "isReplay": True},
            {**prompt("hidden"), "parent_tool_use_id": "parent"},
            {**prompt("hidden"), "tool_use_result": {"data": "hidden"}},
            prompt([{"type": "tool_result", "content": "hidden"}]),
            prompt("question"),
            {
                "type": "assistant",
                "_audit_timestamp": "2025-01-01T00:00:00Z",
                "message": {
                    "content": [
                        {"type": "thinking", "thinking": "hidden"},
                        {"type": "tool_use", "input": "hidden"},
                        {"type": "text", "text": "answer"},
                    ]
                },
            },
        )
        for rel in (
            "cowork-app/root/tool-results/audit.jsonl",
            "codex/history.jsonl",
            "claude-code/projects/project/session/tool-results/result.jsonl",
            "cursor/rows.jsonl",
            "../versions/cowork-vault/old/archive.jsonl",
        ):
            self.write(self.root / rel, prompt("hidden"))
        self.write(self.root / "cowork-vault/session/another.jsonl", prompt("vault"))
        self.assertEqual(self.collect()["bronze_traces"], 2)
        self.assertFalse(traces.search(self.db, "hidden"))
        (row,) = traces.search(self.db, "answer")
        self.assertEqual(row["updated"], 1735689600)
        self.assertEqual(
            [m["text"] for m in traces.get(self.db, row["id"])["messages"]], ["question", "answer"]
        )

    def test_no_symlink_or_hardlink_import(self):
        secret = self.home / "target"
        self.write(secret, prompt("hidden"))
        folder = self.root / "cowork-vault/export"
        folder.mkdir(parents=True)
        (folder / "link.jsonl").symlink_to(secret)
        (folder / "hard.jsonl").hardlink_to(secret)
        self.write(self.home / "external/session.jsonl", prompt("hidden"))
        (folder.parent / "other").symlink_to(self.home / "external", target_is_directory=True)
        result = self.collect()
        self.assertEqual(result["traces"], 0)
        self.assertEqual(result["stored"], 0)

    def test_per_scan_budget_defers_then_indexes(self):
        for name in ("one", "two"):
            self.write(self.root / "cowork-vault/export" / (name + ".jsonl"), prompt("x" * 100))
        with patch.object(bronze, "MAX_SCAN", 200):
            counts = self.collect()
            self.assertEqual(counts["bronze_deferred"], 1)
            self.assertEqual(counts["bronze_traces"], 1)
            self.assertEqual(self.collect()["bronze_traces"], 2)

    def test_bounded_compressed_input(self):
        self.write(self.root / "codex/sessions/rollout-one.jsonl.zst", rollout("x" * 5000))
        with patch.object(bronze, "MAX_FILE", 500):
            result = self.collect()
        self.assertEqual(result["errors"], 1)
        self.assertEqual(result["stored"], 0)
        self.assertEqual(self.collect()["bronze_traces"], 1)
