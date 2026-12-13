import io
import json
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from delulu import modal_import as importer

ROOT = importer.REMOTE
PROJECT = "-example"
SESSION = "0db9a4a1-1632-47ba-8959-d4ea523dfdf1"
DIRECTORY = f"{ROOT}/{PROJECT}"
TRANSCRIPT = f"{DIRECTORY}/{SESSION}.jsonl"
SUBAGENTS = f"{DIRECTORY}/{SESSION}/subagents"
AGENT = f"{SUBAGENTS}/agent-a121278.jsonl"
CONTENT = b'{"type":"user","message":{"content":"hello"}}\n'


def entry(path, kind="FILE"):
    return SimpleNamespace(
        path=path.lstrip("/"), type=SimpleNamespace(name=kind), mtime=1770000000, size=len(CONTENT)
    )


class ModalImportTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name).resolve() / "local"
        self.project = self.data / "modal/projects" / PROJECT
        self.file = self.project / (SESSION + ".jsonl")
        self.tree = {
            ROOT: [
                entry(DIRECTORY, "DIRECTORY"),
                entry(f"{ROOT}/other", "DIRECTORY"),
                entry(f"{ROOT}/link", "SYMLINK"),
                entry(f"{ROOT}/../outside", "DIRECTORY"),
            ],
            DIRECTORY: [entry(TRANSCRIPT)],
        }
        self.volume = Mock(spec_set=["listdir", "read_file"])
        self.volume.listdir.side_effect = self.list_directory
        self.volume.read_file.return_value = [CONTENT[:10], CONTENT[10:]]

    def list_directory(self, path, *, recursive):
        self.assertFalse(recursive)
        return self.tree[path]

    def pull(self):
        return importer.import_projects(self.volume, [PROJECT], self.data)

    def test_cli_lists_metadata_only_and_requires_selection(self):
        sdk = Mock()
        sdk.Volume.from_name.return_value = self.volume
        out = io.StringIO()
        with (
            patch.dict(sys.modules, {"modal": sdk}),
            redirect_stdout(out),
            redirect_stderr(io.StringIO()),
        ):
            importer.main(["list"])
            sdk.Volume.from_name.assert_called_once_with(
                "claude-workspaces", create_if_missing=False
            )
            self.assertEqual(out.getvalue().splitlines(), [PROJECT, "other"])
            with self.assertRaises(SystemExit):
                importer.main(["import"])
            self.volume.listdir.assert_called_once_with(ROOT, recursive=False)
            self.volume.read_file.assert_not_called()
            with patch.object(importer, "import_projects", return_value={}) as pull:
                importer.main(["import", "--", PROJECT])
                pull.assert_called_once_with(self.volume, [PROJECT])

    def test_refuses_wildcards_unknowns_links_and_traversal_before_download(self):
        for names in ([], ["*"], [".."], ["../other"], ["link"], [PROJECT, "unknown"], ["/root"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                importer.import_projects(self.volume, names, self.data)
        self.volume.read_file.assert_not_called()
        self.assertFalse(self.data.exists())

    def test_only_regular_sessions_and_subagents_in_selected_project(self):
        self.tree[DIRECTORY].extend(
            [
                entry(f"{DIRECTORY}/.credentials.json"),
                entry(f"{DIRECTORY}/secrets.jsonl"),
                entry(f"{DIRECTORY}/../other/{SESSION}.jsonl"),
                entry(f"{ROOT}/other/{SESSION}.jsonl"),
                entry(f"{DIRECTORY}/notes", "DIRECTORY"),
                entry(f"{DIRECTORY}/{SESSION}", "DIRECTORY"),
                entry(f"{DIRECTORY}/11111111-aaaa-aaaa-aaaa-aaaaaaaaaaaa.jsonl", "SYMLINK"),
            ]
        )
        self.tree[f"{DIRECTORY}/{SESSION}"] = [
            entry(SUBAGENTS, "DIRECTORY"),
            entry(f"{DIRECTORY}/{SESSION}/tool-results", "DIRECTORY"),
        ]
        self.tree[SUBAGENTS] = [
            entry(AGENT),
            entry(f"{SUBAGENTS}/agent-x.jsonl", "SYMLINK"),
            entry(f"{SUBAGENTS}/private.jsonl"),
        ]
        self.assertEqual(self.pull(), {"imported": 2, "skipped": 0})
        self.assertEqual(
            [c.args[0] for c in self.volume.read_file.call_args_list], [TRANSCRIPT, AGENT]
        )
        self.assertEqual(self.file.read_bytes(), CONTENT)
        self.assertEqual(
            (self.project / SESSION / "subagents/agent-a121278.jsonl").read_bytes(), CONTENT
        )
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.project.stat().st_mode), 0o700)
        self.assertEqual(self.pull(), {"imported": 0, "skipped": 2})
        self.assertEqual(self.volume.read_file.call_count, 2)
        self.tree[DIRECTORY] = []
        self.pull()
        self.assertEqual(self.file.read_bytes(), CONTENT)

    def test_atomic_replacement_on_change_and_failed_download(self):
        self.pull()
        updated = CONTENT.replace(b"hello", b"world")
        self.tree[DIRECTORY][0].mtime += 1
        self.volume.read_file.return_value = [updated[:3]]
        with self.assertRaises(OSError):
            self.pull()
        self.assertEqual(self.file.read_bytes(), CONTENT)
        self.assertEqual(list(self.project.iterdir()), [self.file])
        self.volume.read_file.return_value = [updated]
        self.assertEqual(self.pull()["imported"], 1)
        self.assertEqual(self.file.read_bytes(), updated)

    def test_local_symlinks_are_never_followed(self):
        outside = self.data.parent / "outside"
        outside.mkdir()
        self.project.parent.mkdir(parents=True)
        self.project.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.pull()
        self.project.unlink()
        self.project.mkdir()
        self.file.symlink_to(outside / "outside.jsonl")
        with self.assertRaises(ValueError):
            self.pull()
        self.assertFalse(list(outside.iterdir()))
        self.volume.read_file.assert_not_called()


class DiscordSyncTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name).resolve() / "private"
        self.project = "-vol-workspaces-103"
        self.root = f"{ROOT}/{self.project}"
        self.path = f"{self.root}/{SESSION}.jsonl"
        self.local = self.data / "modal/projects" / self.project / (SESSION + ".jsonl")
        self.entries = [entry(self.path), entry(self.root, "DIRECTORY")]
        self.volume = Mock(spec_set=["listdir", "read_file"])
        self.volume.listdir.return_value = self.entries
        self.volume.read_file.return_value = [CONTENT]
        self.disk = self.enterContext(patch.object(importer.shutil, "disk_usage"))
        self.disk.return_value.free = importer._RESERVE + 100_000

    def sync(self, *, dry_run=False):
        return importer.sync_discord(self.volume, self.data, dry_run=dry_run)

    def test_one_snapshot_exact_families_dry_run_and_idempotency(self):
        legacy = "---aB1cD-aB3dE9a-X9-" + "Z" * 22 + "-workspaces-9"
        for name in (
            legacy,
            "-vol-unbound-2",
            legacy + "x",
            "-vol-unbound-0",
            "-vol-workspaces-01",
            "-vol-workspaces-" + "9" * 21,
            "-vol-workspaces-x",
            "-vol-workspaces-９",
            "-vol-unbound-2/../other",
            "private-project",
        ):
            path = ROOT + "/" + name
            self.entries += [entry(path, "DIRECTORY"), entry(f"{path}/{SESSION}.jsonl")]
        child = f"{self.root}/{SESSION}"
        agent = f"{child}/subagents/agent-worker_A2.jsonl"
        self.entries += [
            entry(child, "DIRECTORY"),
            entry(child + "/subagents", "DIRECTORY"),
            entry(agent),
            entry(self.path),
            entry(self.root + "/.credentials.json"),
            entry(self.root + "/private.jsonl"),
            entry(child + "/subagents/other.jsonl"),
            entry(child + "/subagents/agent-x.jsonl", "SYMLINK"),
            entry(child + "/tool-results/agent-y.jsonl"),
            entry(self.root + "/../" + SESSION + ".jsonl"),
            entry(f"{ROOT}/-vol-workspaces-55", "SYMLINK"),
            entry(f"{ROOT}/-vol-workspaces-55/{SESSION}.jsonl"),
        ]
        counts = self.sync(dry_run=True)
        self.volume.listdir.assert_called_once_with(ROOT, recursive=True)
        self.assertEqual(
            (counts["projects"], counts["pending"], counts["bytes"]), (3, 4, 4 * len(CONTENT))
        )
        self.volume.read_file.assert_not_called()
        self.assertFalse(self.data.exists())
        self.assertEqual(self.sync()["imported"], 4)
        self.assertEqual(self.sync()["skipped"], 4)
        self.assertCountEqual(
            [c.args[0] for c in self.volume.read_file.call_args_list],
            [
                self.path,
                agent,
                f"{ROOT}/{legacy}/{SESSION}.jsonl",
                f"{ROOT}/-vol-unbound-2/{SESSION}.jsonl",
            ],
        )
        self.assertEqual(self.local.read_bytes(), CONTENT)
        self.assertEqual(stat.S_IMODE(self.local.stat().st_mode), 0o600)

    def test_disk_budget_covers_all_staged_files(self):
        self.entries.append(entry(f"{self.root}/11111111-aaaa-aaaa-aaaa-aaaaaaaaaaaa.jsonl"))
        self.disk.return_value.free = importer._RESERVE + len(CONTENT)
        self.assertFalse(self.sync()["space_ok"])
        self.volume.read_file.assert_not_called()
        self.assertFalse(self.data.exists())

    def test_size_errors_preserve_previous_copy_and_skip_unknown_sizes(self):
        self.assertEqual(self.sync()["imported"], 1)
        self.entries[0].mtime += 1
        for chunks in ([CONTENT[:-1]], [CONTENT, b"more"]):
            self.volume.read_file.return_value = chunks
            self.assertEqual(self.sync()["errors"], 1)
            self.assertEqual(self.local.read_bytes(), CONTENT)
            self.assertEqual(list(self.local.parent.iterdir()), [self.local])
        self.volume.read_file.reset_mock()
        for size in (-1, None):
            self.entries[0].size = size
            self.assertEqual(self.sync()["errors"], 1)
        self.volume.read_file.assert_not_called()

    def test_local_symlink_blocked_even_in_dry_run(self):
        self.data.symlink_to(self.data.parent, target_is_directory=True)
        for dry in (True, False):
            self.assertEqual(self.sync(dry_run=dry)["errors"], 1)
        self.volume.read_file.assert_not_called()

    def test_standalone_destination_is_the_existing_private_trace_collection(self):
        from delulu.locations import TRACES

        self.assertEqual(importer.DATA_DIR, TRACES / "collected")
        self.data.mkdir(mode=0o700)
        with patch.object(importer, "DATA_DIR", self.data):
            self.data.chmod(0o755)
            self.assertEqual(self.sync()["errors"], 1)
            self.data.rmdir()
            self.assertEqual(self.sync()["errors"], 1)
            self.assertFalse(self.data.exists())
            self.volume.read_file.assert_not_called()
            self.data.mkdir(mode=0o700)
            self.assertEqual(self.sync()["imported"], 1)

    def test_cli_counts_only_even_on_provider_error(self):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(importer, "_volume", return_value=self.volume),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            self.volume.listdir.return_value = []
            importer.main(["sync-discord", "--dry-run"])
            self.assertTrue(json.loads(out.getvalue())["dry_run"])
            self.volume.listdir.side_effect = RuntimeError("private-sdk-detail")
            with self.assertRaises(SystemExit):
                importer.main(["sync-discord"])
        self.assertNotIn("private-sdk-detail", out.getvalue() + err.getvalue())
        self.assertNotIn(ROOT, out.getvalue() + err.getvalue())
        self.volume.read_file.assert_not_called()
