import io
import json
import tempfile
import unittest
from compression import zstd
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from delulu import recover, store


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
