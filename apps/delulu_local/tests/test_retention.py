import json
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from delulu import retention


class RetentionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.data = self.home / "private"
        self.db = self.data / "agy-archive.sqlite3"
        self.legacy = self.home / ".claude/agy-logs/20261211-123456.jsonl"
        self.wrapper = self.home / ".claude/agy-logs/20261212-123456-999.jsonl"
        self.session = "af4fa328-5f44-440e-b35f-8ddf1ea89ddb"
        self.cli = self.home / ".gemini/antigravity-cli"
        self.desktop = self.home / ".gemini/antigravity"
        self.conversation = self.cli / "conversations" / (self.session + ".db")
        self.wal = self.conversation.with_suffix(".db-wal")
        self.temp = self.home / "temporary"

    def write(self, path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def sync(self):
        return retention.sync(self.data, self.home)

    def query(self, sql):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql).fetchall()

    def test_append_truncate_rotation_and_deletion(self):
        start = b"a" * 16384 + b"old"
        self.write(self.wrapper, start)
        counts = self.sync()
        self.assertEqual(counts["agy_copied"], 1)
        self.assertEqual(stat.S_IMODE(self.data.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)
        with patch.object(retention, "_capture", side_effect=AssertionError("unchanged")):
            self.assertEqual(self.sync()["agy_skipped"], 1)
        with self.wrapper.open("ab") as handle:
            handle.write(b"more")
        self.sync()
        self.write(self.wrapper, b"new")
        self.sync()
        replacement = self.wrapper.with_suffix(".tmp")
        replacement.write_bytes(b"end")
        replacement.replace(self.wrapper)
        self.sync()
        self.wrapper.unlink()
        counts = self.sync()
        self.assertEqual(counts["agy_files"], 0)
        self.assertEqual(counts["agy_stored"], 1)
        self.assertEqual(counts["agy_revisions"], 4)
        for ix, expected in enumerate((start, start + b"more", b"new", b"end"), 1):
            self.assertEqual(retention.read_revision(self.data, ix), expected)
        blocks = [
            json.loads(row[0]) for row in self.query("SELECT blocks FROM revisions ORDER BY id")
        ]
        self.assertEqual(blocks[0][0], blocks[1][0])
        self.assertEqual(self.query("SELECT count(*) FROM chunks"), [(5,)])

    def test_stable_sqlite_and_wal_recovered_after_source_disappears(self):
        with closing(sqlite3.connect(":memory:")) as source:
            source.execute("CREATE TABLE example (id INTEGER)")
            main = source.serialize()
        self.write(self.conversation, main)
        self.write(self.wal, b"first journal")
        self.write(self.conversation.with_suffix(".db-shm"), b"ignored")
        self.assertEqual(self.sync()["agy_files"], 1)
        self.write(self.wal, b"next journal")
        self.assertEqual(self.sync()["agy_copied"], 1)
        self.conversation.unlink()
        self.wal.unlink()
        self.assertEqual(self.sync()["agy_revisions"], 2)
        self.assertEqual(retention.read_revision(self.data, 1), main)
        self.assertEqual(retention.read_revision(self.data, 1, wal=True), b"first journal")
        self.assertEqual(retention.read_revision(self.data, 2, wal=True), b"next journal")
        self.assertEqual(self.query("SELECT count(*) FROM chunks"), [(3,)])

    def test_restored_database_replays_committed_wal(self):
        self.conversation.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.conversation)) as source:
            source.execute("PRAGMA journal_mode=WAL")
            source.execute("PRAGMA wal_autocheckpoint=0")
            source.execute("CREATE TABLE steps(idx INTEGER)")
            source.execute("INSERT INTO steps VALUES (1)")
            source.commit()
            self.assertGreater(self.wal.stat().st_size, 0)
            self.assertEqual(self.sync()["agy_copied"], 1)
        restored = self.home / "recovered.db"
        restored.write_bytes(retention.read_revision(self.data, 1))
        restored.with_suffix(".db-wal").write_bytes(retention.read_revision(self.data, 1, wal=True))
        with closing(sqlite3.connect(restored)) as recovered:
            self.assertEqual(recovered.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            self.assertEqual(recovered.execute("SELECT * FROM steps").fetchall(), [(1,)])

    def test_allowlist_and_deduplication(self):
        brain = self.cli / "brain" / self.session
        generated = brain / ".system_generated"
        selected = [
            self.legacy,
            self.wrapper,
            self.cli / "history.jsonl",
            generated / "logs/transcript.jsonl",
            self.cli / "log/cli-20261213_070001.log",
            self.desktop / "conversations" / (self.session + ".pb"),
            generated / "steps/1/output.txt",
            generated / "tasks/task-8.log",
            generated / "messages" / (self.session + ".json"),
            generated / "subagents" / (self.session + ".json"),
            brain / "implementation_plan.md",
            self.temp / "agy-logs" / self.legacy.name,
        ]
        for path in selected:
            self.write(path, b"duplicate")
        for path in [
            self.cli / "auth.json",
            self.cli / "conversations/other.db",
            self.cli / "credentials.db",
            self.wrapper.parent / "unknown.jsonl",
            brain / "secrets.txt",
            brain / "video.mp4",
            brain / ".user_uploaded/1",
            generated / "logs/transcript_full.jsonl",
            generated / "logs/chunks/transcript/0001.jsonl",
            self.temp / "other.jsonl",
        ]:
            self.write(path, b"excluded")
        roots = [(self.home, retention._HOME), (self.temp, retention._TEMP)]
        with patch.object(retention, "_roots", return_value=roots):
            self.assertEqual(self.sync()["agy_copied"], len(selected))
        self.assertEqual(
            {Path(row[0]) for row in self.query("SELECT path FROM revisions")}, set(selected)
        )
        self.assertEqual(self.query("SELECT count(*) FROM chunks"), [(1,)])

    def test_refuses_links_and_other_owners(self):
        outside = self.home / "outside"
        self.write(outside, b"private")
        self.wrapper.parent.mkdir(parents=True)
        self.wrapper.symlink_to(outside)
        self.legacy.hardlink_to(outside)
        self.cli.mkdir(parents=True)
        (self.cli / "conversations").symlink_to(self.home, target_is_directory=True)
        self.write(self.home / (self.session + ".db"), b"private")
        self.assertEqual(self.sync()["agy_stored"], 0)
        self.wrapper.unlink()
        self.write(self.wrapper, b"new")
        with patch.object(retention.os, "getuid", return_value=-1):
            self.assertEqual(list(retention._sources(self.home)), [])
        self.db.unlink()
        self.db.symlink_to(outside)
        with self.assertRaises(PermissionError):
            self.sync()
        self.assertEqual(outside.read_bytes(), b"private")

    def test_unstable_source_and_low_space_defer_without_overwriting(self):
        self.write(self.wrapper, b"safe")
        self.sync()
        self.write(self.wrapper, b"changing")
        capture = retention._capture

        def mutate(*args):
            blocks = capture(*args)
            self.write(self.wrapper, b"changed again")
            return blocks

        with patch.object(retention, "_capture", side_effect=mutate):
            self.assertEqual(self.sync()["agy_deferred"], 1)
        self.assertEqual(self.query("SELECT count(*) FROM chunks"), [(1,)])
        with patch.object(retention.shutil, "disk_usage", return_value=SimpleNamespace(free=1)):
            self.assertEqual(self.sync()["agy_deferred"], 1)
        self.assertEqual(retention.read_revision(self.data, 1), b"safe")
        self.assertEqual(self.sync()["agy_revisions"], 2)
        self.assertEqual(retention.read_revision(self.data, 2), b"changed again")
        with self.assertRaises(KeyError):
            retention.read_revision(self.data, 3)
