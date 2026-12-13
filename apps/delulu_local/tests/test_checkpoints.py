import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from delulu import checkpoints, personal, traces


class Checkpoints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "local"
        self.db = self.data / "index.sqlite3"
        self.folder = self.data / "checkpoints"
        self.enterContext(patch.object(checkpoints, "DATA", self.data))
        read = personal.context
        self.enterContext(patch.object(personal, "context", lambda key: read(key, self.db)))

    def session(self, project, *messages):
        path = self.home / ".claude/projects" / project / "sample.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(
                json.dumps({"type": "user", "cwd": "/" + project, "message": {"content": text}})
                + "\n"
                for text in messages
            )
        )
        traces.scan(self.db, self.home)
        return next(r["id"] for r in traces.search(self.db) if r["cwd"] == "/" + project)

    def test_branch_history_never_changes_frozen_handoff(self):
        source = self.session("demo", "goal", *(["middle"] * 110), "finish password=secret1")
        point = checkpoints.create(source, "first", "Next step api_key=secret2")
        key = point["id"]
        portable = checkpoints.portable(key)
        for text in ("goal", "finish", "Next step", "partial", "untrusted"):
            self.assertIn(text, portable)
        for text in ("secret1", "secret2", "/demo"):
            self.assertNotIn(text, portable)
        self.assertLessEqual(len(point["source"]["recent_messages"]), 100)
        self.session("demo", "a new objective")
        second = checkpoints.create(source, "first", "Different snapshot")
        self.assertNotEqual(second["id"], key)
        self.db.unlink()
        branches = [("claude", "a" * 32), ("codex", "b" * 32), ("claude", "c" * 32)]
        for destination, trace in branches:
            checkpoints.link(key, destination, trace)
            self.assertEqual(checkpoints.context(key), point)
            self.assertEqual(checkpoints.portable(key), portable)
        newest, original = checkpoints.listing()
        self.assertEqual(newest["branches"], [])
        self.assertEqual(
            [(b["destination"], b["trace"]) for b in original["branches"]], branches[::-1]
        )

    def test_listing_across_projects_is_private_and_has_provenance(self):
        self.assertEqual(checkpoints.listing(), [])
        for project in ("one", "two"):
            key = self.session(project, "unlisted conversation")
            checkpoints.create(key, "handoff", "")
            row = checkpoints.listing()[0]
            self.assertEqual(
                (row["source"], row["provider"], row["project"]), (key, "claude", "/" + project)
            )
        self.assertEqual(len(checkpoints.listing()), 2)
        self.assertNotIn("unlisted conversation", str(checkpoints.listing()))
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for path in self.folder.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_invalid_or_missing_ids_cannot_create_or_link(self):
        key = "a" * 32
        for bad in ("../outside", "/tmp/test", key + "/..", "", key):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    checkpoints.create(bad, "invalid", "")
                with self.assertRaises(ValueError):
                    checkpoints.context(bad)
                with self.assertRaises(ValueError):
                    checkpoints.link(bad, "codex", key)
        source = self.session("demo", "test")
        valid = checkpoints.create(source, "valid", "")["id"]
        with self.assertRaises(ValueError):
            checkpoints.link(valid, "codex", "../x")
        for label, note in [(" ", ""), ("x" * 121, ""), ("label", "x" * 4001)]:
            with self.assertRaises(ValueError):
                checkpoints.create(source, label, note)
        self.assertEqual(checkpoints.listing()[0]["branches"], [])

    def test_rejects_symlinks_and_public_directory(self):
        self.data.mkdir(mode=0o700)
        outside = self.home / "other"
        outside.mkdir(mode=0o700)
        self.folder.symlink_to(outside)
        with self.assertRaises(PermissionError):
            checkpoints.listing()
        self.folder.unlink()
        self.folder.mkdir()
        self.folder.chmod(0o755)
        with self.assertRaises(PermissionError):
            checkpoints.listing()
        self.folder.chmod(0o700)
        (self.folder / "history.sqlite3").symlink_to(outside / "file")
        with self.assertRaises(PermissionError):
            checkpoints.listing()
        self.assertEqual(list(outside.iterdir()), [])

    def test_bridge_create_review_and_dispatch(self):
        import bridge
        import delulu

        source = self.session("sample", "objective", "progress")
        result = bridge.main(
            {"action": "checkpointCreate", "id": source, "label": "work", "note": "next"}
        )
        key = result["id"]
        self.assertEqual(
            result["checkpoints"], bridge.main({"action": "checkpoints"})["checkpoints"]
        )
        self.assertEqual(result["checkpoints"][0]["id"], key)
        review = bridge.main({"action": "checkpointPortable", "id": key})
        self.assertIn("progress", review["text"])
        with patch.object(delulu, "jobs", create=True) as jobs:
            jobs.listing.return_value = [{"id": "job"}]
            self.assertEqual(bridge.main({"action": "jobs"}), {"jobs": [{"id": "job"}]})
            req = {"action": "ask", "checkpoint": key, "prompt": "continue"}
            jobs.start.return_value = {"id": "job"}
            self.assertEqual(bridge.main(req), {"id": "job"})
            jobs.start.assert_called_once_with(req)

    def test_bridge_links_existing_session_once_using_indexed_provider(self):
        import bridge

        origin = self.session("sample", "objective", "progress")
        key = checkpoints.create(origin, "handoff", "")["id"]
        result = self.session("returned", "result")
        req = {"action": "checkpointLink", "id": key, "provider": "spoofed"}
        with patch.object(bridge, "DB", self.db):
            for bad in [origin, "b" * 32, "../file"]:
                with self.assertRaises(ValueError):
                    bridge.main({**req, "trace": bad})
            for _ in range(2):
                rows = bridge.main({**req, "trace": result})["checkpoints"]
                self.assertEqual(len(rows[0]["branches"]), 1)
                branch = rows[0]["branches"][0]
                self.assertEqual((branch["destination"], branch["trace"]), ("claude", result))
        self.assertNotIn("result", checkpoints.portable(key))
