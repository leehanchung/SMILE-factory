import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import collector
from delulu import locations, store, traces
from ops.mcp_snapshot import MODULES


class LocationsTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = self.home / "Library/Application Support/delulu-local"
        self.traces = self.home / "projects/traces"
        self.collected = self.traces / "collected"
        self.enterContext(patch.multiple(locations, APP_SUPPORT=self.app, TRACES=self.traces))

    def provision(self):
        self.traces.mkdir(mode=0o700, parents=True)
        self.collected.mkdir(mode=0o700)

    def test_offline_packages_include_locations(self):
        self.assertIn("locations.py", collector.SOURCES)
        self.assertIn("locations", MODULES)
        self.assertEqual(locations.BRONZE, Path("projects/traces/bronze/current"))

    def test_custom_store_is_self_contained(self):
        data = self.home / "fixture"
        self.assertEqual(locations.trace_root(data), data)
        store.collect(data, self.home)
        self.assertTrue((data / "archive").is_dir())
        self.assertTrue((data / "agy-archive.sqlite3").is_file())
        self.assertFalse(self.app.exists())
        self.assertFalse(self.traces.exists())

    def test_missing_or_moved_collection_never_recreated(self):
        with self.assertRaises(FileNotFoundError):
            store.collect(self.app, self.home)
        self.assertFalse(self.traces.exists())
        self.provision()
        store.collect(self.app, self.home)
        index = (self.app / "index.json").read_bytes()
        self.collected.rename(self.traces / "moved")
        with self.assertRaises(FileNotFoundError):
            store.collect(self.app, self.home)
        with self.assertRaises(FileNotFoundError):
            store.verify_archive(self.app, repair=True)
        with self.assertRaises(FileNotFoundError):
            store.prepare(self.collected / "archive")
        self.assertFalse(self.collected.exists())
        self.assertFalse((self.app / "archive").exists())
        self.assertEqual((self.app / "index.json").read_bytes(), index)

    def test_linked_or_shared_root_rejected(self):
        self.provision()
        for path in (self.traces, self.collected):
            with self.subTest(path=path):
                path.chmod(0o750)
                with self.assertRaises(PermissionError):
                    locations.trace_root(self.app)
                path.chmod(0o700)
        with patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(PermissionError):
            locations.trace_root(self.app)
        for path in (self.traces.parent, self.traces, self.collected):
            with self.subTest(link=path):
                moved = path.rename(path.with_suffix(".moved"))
                path.symlink_to(moved, target_is_directory=True)
                with self.assertRaises(PermissionError):
                    store.collect(self.app, self.home)
                path.unlink()
                moved.rename(path)
        self.assertEqual(list(self.collected.iterdir()), [])

    def test_collection_and_audit_keep_app_state_separate(self):
        self.provision()
        session = "12345678-1111-2222-3333-555555555555.jsonl"
        live = self.home / ".claude/projects/new" / session
        live.parent.mkdir(parents=True)
        live.write_text('{"type":"user","message":{"content":"current"}}\n')
        editor = self.home / "Library/Application Support/Code/User/workspaceStorage/x/chatSessions"
        editor.mkdir(parents=True)
        (editor / "one.json").write_text('{"requests":[{"message":"editor","timestamp":1000}]}')
        result = store.collect(self.app, self.home)
        self.assertEqual(result["extra_files"], 1)
        self.assertEqual(result["copied"], 2)
        self.assertEqual(store.verify_archive(self.app)["verified"], 2)
        for name in ("index.json", "scan.lock", "traces.sqlite3"):
            self.assertTrue((self.app / name).is_file())
            self.assertFalse((self.collected / name).exists())
        for name in ("archive", "agy-archive.sqlite3", "extras"):
            self.assertTrue((self.collected / name).exists())
            self.assertFalse((self.app / name).exists())

        # The retained copy must win even when Bronze has the same UUID in a different project.
        live.unlink()
        backup = self.home / locations.BRONZE / "claude-code/projects/old" / session
        backup.parent.mkdir(parents=True)
        backup.write_text('{"type":"user","message":{"content":"stale"}}\n')
        self.assertEqual(store.collect(self.app, self.home)["bronze_files"], 0)
        self.assertEqual(store.verify_archive(self.app)["archive_only"], 1)
        self.assertEqual(len(traces.search(self.app / "traces.sqlite3", "current")), 1)
