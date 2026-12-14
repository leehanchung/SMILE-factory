import io
import json
import os
import sqlite3
import tempfile
import unittest
from compression import zstd
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from delulu import bronze, personal, recover, store, traces


class ArchiveAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.data = self.home / "data"
        self.source = self.home / ".claude/projects/test/test.jsonl"
        self.source.parent.mkdir(parents=True)

    def capture(self, body=b'{"type":"user","message":{"content":"hello"}}\n'):
        self.source.write_bytes(body)
        store.collect(self.data, self.home)
        (self.copy,) = (self.data / "archive").glob("*.jsonl.zst")
        return body

    def verify(self, repair=False):
        return store.verify_archive(self.data, repair=repair)

    def test_rebuild_preserves_provider_session_and_subagent_identity(self):
        db = self.data / "traces.sqlite3"
        agy = self.home / ".gemini/antigravity-cli/brain/real-session/.system_generated/logs"
        sources = {
            agy / "transcript_full.jsonl": {
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "content": "agy question",
            },
            self.data / "extras/cursor/editor.jsonl": {
                "type": "user",
                "message": {"content": "editor message"},
            },
            self.source.parent / "main/subagents/agent-child.jsonl": {
                "type": "user",
                "sessionId": "main",
                "message": {"content": "child task"},
            },
        }
        for path, record in sources.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record) + "\n")
            os.utime(path, (100, 100))
        self.assertEqual(store.collect(self.data, self.home)["copied"], 3)
        before = traces.search(db)
        self.assertEqual(len(before), 3)
        for path in sources:
            path.unlink()
        db.unlink()
        self.assertEqual(self.verify()["archive_only"], 3)
        with patch.object(store, "_mirror", side_effect=AssertionError("copied an archive")):
            result = store.collect(self.data, self.home)
        self.assertEqual((result["stored"], result["copied"], result["deferred"]), (3, 0, 0))
        self.assertEqual(traces.search(db), before)
        self.assertEqual(traces.search(db, "real-session")[0]["provider"], "agy")
        self.assertEqual({r["provider"] for r in personal.recent(db=db)}, {"agy", "cursor"})
        audit = self.verify(True)
        self.assertEqual((audit["checked"], audit["verified"], audit["archive_only"]), (3, 0, 3))

    def test_legacy_archive_without_metadata_is_never_its_own_source(self):
        self.capture()
        self.source.unlink()
        (self.data / "traces.sqlite3").unlink()
        # A first capture interrupted between file creation and schema setup.
        (self.data / "archive.sqlite3").write_bytes(b"")
        with patch.object(store, "_mirror", side_effect=AssertionError("copied an archive")):
            result = store.collect(self.data, self.home)
        self.assertEqual((result["stored"], result["traces"], result["deferred"]), (1, 1, 0))
        self.assertEqual(self.verify()["archive_only"], 1)
        self.copy.write_bytes(b"broken")
        self.assertEqual(self.verify(True)["unresolved"], 1)

    def test_previous_index_migrates_without_recapturing(self):
        self.capture()
        db = self.data / "traces.sqlite3"
        (self.data / "archive.sqlite3").unlink()
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE copies AS SELECT id,path,inode,size,mtime FROM traces")
        self.assertEqual(self.verify()["verified"], 1)
        self.source.unlink()
        self.assertEqual(store.collect(self.data, self.home)["deferred"], 0)
        db.unlink()
        store.collect(self.data, self.home)
        self.assertEqual(traces.search(db)[0]["path"], str(self.source))
        self.assertEqual(self.verify()["archive_only"], 1)

    def test_broken_retained_copy_does_not_hide_bronze_during_rebuild(self):
        self.source = self.source.with_name("12345678-1111-2222-3333-555555555555.jsonl")
        body = self.capture()
        backup = self.home / bronze.ROOT / "claude-code/projects/test" / self.source.name
        backup.parent.mkdir(parents=True)
        backup.write_bytes(body)
        self.source.unlink()
        (self.data / "traces.sqlite3").unlink()
        self.copy.write_bytes(self.copy.read_bytes()[:-1])
        result = store.collect(self.data, self.home)
        self.assertEqual((result["errors"], result["bronze_traces"], result["traces"]), (1, 1, 1))
        self.assertEqual(self.verify()["unresolved"], 1)
        backup.write_bytes(body.replace(b"hello", b"updated backup"))
        self.assertEqual(store.collect(self.data, self.home)["bronze_files"], 1)
        self.assertEqual(traces.search(self.data / "traces.sqlite3")[0]["title"], "updated backup")
        backup.unlink()
        self.assertEqual(store.collect(self.data, self.home)["traces"], 0)

    def test_empty_and_legacy_empty_frame_repair(self):
        self.capture(b"")
        self.assertEqual(self.verify()["verified"], 1)
        self.copy.write_bytes(b"")
        self.assertEqual(self.verify()["unresolved"], 1)
        self.assertEqual(self.copy.stat().st_size, 0)
        self.assertEqual(self.verify(True)["repaired"], 1)
        self.assertEqual(zstd.decompress(self.copy.read_bytes()), b"")
        (bad,) = self.copy.parent.glob("*.invalid.zst")
        self.assertEqual(bad.stat().st_size, 0)
        self.assertEqual(bad.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.verify()["verified"], 1)

    def test_active_prefix_does_not_absorb_later_writes(self):
        before = self.capture()
        with self.source.open("ab") as f:
            f.write(b'{"new":"pending"}\n')
        self.assertEqual(self.verify(True)["prefix"], 1)
        damaged = zstd.compress(b"unexpected")
        self.copy.write_bytes(damaged)
        self.assertEqual(self.verify(True)["repaired"], 1)
        with zstd.open(self.copy) as restored:
            self.assertEqual(restored.read(), before)
        (bad,) = self.copy.parent.glob("*.invalid.zst")
        self.assertEqual(bad.read_bytes(), damaged)

    def test_missing_source_does_not_overwrite_and_rotated_is_not_original(self):
        self.capture()
        self.source.unlink()
        self.assertEqual(self.verify(True)["archive_only"], 1)
        damaged = self.copy.read_bytes()[:-1]
        self.copy.write_bytes(damaged)
        self.assertEqual(self.verify(True)["unresolved"], 1)
        self.source.write_bytes(b"x")
        self.assertEqual(self.verify(True)["unresolved"], 1)
        self.assertEqual(self.copy.read_bytes(), damaged)

    def test_precompressed_frames_and_incomplete_stream(self):
        self.source = self.home / ".codex/archived_sessions/session.jsonl.zst"
        self.source.parent.mkdir(parents=True)
        original = self.capture(zstd.compress(b"{}\n") + zstd.compress(b"{}\n"))
        self.copy.write_bytes(original[:-1])
        self.assertEqual(self.verify()["unresolved"], 1)
        self.assertEqual(self.verify(True)["repaired"], 1)
        self.assertEqual(self.copy.read_bytes(), original)
        self.source.write_bytes(original[:-1])
        st = self.source.stat()
        with self.assertRaises((EOFError, zstd.ZstdError)):
            store._mirror(self.source, self.copy, (st.st_ino, st.st_size, st.st_mtime_ns))
        self.assertEqual(self.copy.read_bytes(), original)

    def test_cli_repair_missing_copy_and_no_follow(self):
        self.capture()
        self.copy.unlink()
        out = io.StringIO()
        with (
            patch.object(recover, "DATA", self.data),
            patch("sys.argv", ["recover", "--repair"]),
            redirect_stdout(out),
        ):
            recover.main()
        self.assertEqual(json.loads(out.getvalue())["repaired"], 1)
        self.copy.unlink()
        self.copy.symlink_to(self.source)
        self.assertEqual(self.verify(True)["unresolved"], 1)
        self.assertTrue(self.copy.is_symlink())
