import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import codex_project as project
from delulu import store
from ops.mcp_snapshot import MODULES, SITE


class CodexProject(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.app = self.home / "app"
        self.data = self.home / "Library/Application Support/delulu-local"
        self.data.parent.mkdir(parents=True)
        self.enterContext(patch.object(project, "DATA", self.data))
        self.enterContext(patch.object(project, "ROOT", self.app))
        (self.app / ".venv/bin").mkdir(parents=True)
        (self.app / ".venv/bin/python").symlink_to(Path(sys.executable).resolve())
        (self.app / "ops").mkdir()
        (self.app / "ops/serve.py").write_bytes(
            (Path(__file__).parents[1] / "ops/serve.py").read_bytes()
        )
        (self.app / "delulu").mkdir()
        for name in MODULES:
            (self.app / f"delulu/{name}.py").touch()
        (self.app / "pyproject.toml").touch()
        (self.app / "uv.lock").touch()
        self.source = self.app / "tools_server.py"
        self.source.write_text("import mcp\nprint(mcp.MESSAGE)")
        self.dep = self.app / SITE / "mcp/__init__.py"
        self.dep.parent.mkdir(parents=True)
        self.dep.write_text("MESSAGE = 'installed'")
        self.projects = self.home / "projects"
        self.repo = self.projects / "SMILE-factory"
        self.chief = self.repo / "data/delulu"
        self.settings = self.chief / ".codex"
        self.config = self.settings / "config.toml"
        self.enterContext(patch.object(project, "CHIEF", self.chief))
        self.user_dir = self.home / ".codex"
        self.user_config = self.user_dir / "config.toml"
        self.enterContext(patch.object(project, "USER_DIR", self.user_dir))
        self.settings.mkdir(parents=True)
        (self.repo / ".git").mkdir(mode=0o700)
        self.modes = {
            self.projects: 0o755,
            self.repo: 0o755,
            self.chief.parent: 0o755,
            self.chief: 0o700,
            self.settings: 0o755,
        }
        for folder, mode in self.modes.items():
            folder.chmod(mode)
        self.original = {
            self.chief / "AGENTS.md": "Original instructions",
            self.chief / "CLAUDE.md": "Existing local changes",
            self.settings / "hooks.json": '{"hooks": {"Sentinel": []}}',
        }
        for path, body in self.original.items():
            path.write_text(body)

    def test_only_the_nested_project_is_targeted(self):
        self.assertEqual(store.CHIEF, Path.home() / "projects/SMILE-factory/data/delulu")
        others = (self.projects / "delulu", self.repo / "delulu")
        for other in others:
            other.mkdir(mode=0o700)
        project.install()
        for other in others:
            self.assertEqual(list(other.iterdir()), [])
        self.assertFalse((self.chief / ".git").exists())

    def test_bridge_uses_existing_project_only(self):
        import bridge

        request = {"action": "codexProject", "path": str(self.home / "unexpected")}
        self.assertEqual(bridge.main(request), {"text": str(self.chief)})
        self.assertEqual(bridge.main(request), {"text": str(self.chief)})
        self.assertEqual(set(self.home.iterdir()), {self.projects, self.app, self.home / "Library"})
        self.assertEqual(list(self.projects.iterdir()), [self.repo])
        self.assertEqual(set(self.repo.iterdir()), {self.repo / ".git", self.chief.parent})
        self.assertEqual(list(self.chief.parent.iterdir()), [self.chief])

    def test_project_restrictions_and_repeat_is_noop(self):
        before = {path: path.stat().st_ino for path in self.original}
        self.assertEqual(project.install(), self.chief)
        config = tomllib.loads(self.config.read_text())
        self.assertEqual(config["sandbox_mode"], "read-only")
        self.assertEqual(config["approval_policy"], "on-request")
        self.assertEqual(config["web_search"], "disabled")
        for feature in (
            "shell_tool",
            "apps",
            "plugins",
            "computer_use",
            "browser_use",
            "in_app_browser",
        ):
            self.assertIs(config["features"][feature], False)
        servers = config["mcp_servers"]
        runtime = project.Snapshot(self.app, self.data)
        runtime.verify()
        self.assertEqual(
            servers.pop("delulu"),
            {
                "command": str(Path(sys.executable).resolve()),
                "args": ["-IBS", str(runtime.path / "serve.py")],
            },
        )
        self.assertNotIn(str(self.app), self.config.read_text())
        self.assertTrue({"cua_repl", "node_repl"} <= servers.keys())
        for entry in servers.values():
            self.assertEqual(entry, {"enabled": False, "command": "/usr/bin/false"})
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        inode = self.config.stat().st_ino
        self.assertEqual(project.install(), self.chief)
        self.assertEqual(self.config.stat().st_ino, inode)
        for path, body in self.original.items():
            self.assertEqual(path.stat().st_ino, before[path])
            self.assertEqual(path.read_text(), body)
        for folder, mode in self.modes.items():
            self.assertEqual(folder.stat().st_mode & 0o777, mode)
        self.assertEqual(
            {p for p in self.projects.rglob("*") if p.is_file()}, set(self.original) | {self.config}
        )

    def test_only_disable_user_server_names(self):
        self.user_dir.mkdir(mode=0o700)
        original = (
            '[mcp_servers.node_repl]\nurl="https://fixture.invalid"\n'
            '[mcp_servers."other.tool"]\ncommand="NEVER_COPY"\n'
            '[mcp_servers."other.tool".env]\nEXAMPLE="SECRET"\n'
        )
        self.user_config.write_text(original)
        project.install()
        body = self.config.read_text()
        for marker in ("fixture.invalid", "NEVER_COPY", "SECRET"):
            self.assertNotIn(marker, body)
        servers = tomllib.loads(body)["mcp_servers"]
        for name in ("other.tool", "node_repl"):
            self.assertEqual(servers[name], {"enabled": False})
        self.assertEqual(self.user_config.read_text(), original)
        self.user_config.write_text(original + '[mcp_servers.new]\ncommand="example"')
        with self.assertRaisesRegex(ValueError, "preserved"):
            project.install()
        self.assertEqual(self.config.read_text(), body)

    def test_unreadable_or_conflicting_global_config_fails_closed(self):
        self.user_dir.mkdir(mode=0o700)
        for content in (
            '[mcp_servers.delulu]\ncommand="SECRET"',
            "SECRET malformed",
            "mcp_servers = []",
        ):
            self.user_config.write_text(content)
            with self.assertRaises(ValueError) as error:
                project.install()
            self.assertNotIn("SECRET", str(error.exception))
            self.assertFalse(self.config.exists())
        self.user_config.unlink()
        self.user_config.symlink_to(self.home / "missing")
        with self.assertRaises(OSError):
            project.install()
        self.assertFalse(self.config.exists())

    def test_atomic_upgrade_of_exact_legacy_only(self):
        self.config.touch(mode=0o600)
        self.config.write_bytes(project._legacy_config())
        inode = self.config.stat().st_ino
        project.install()
        self.assertNotEqual(self.config.stat().st_ino, inode)
        self.assertEqual(tomllib.loads(self.config.read_text())["sandbox_mode"], "read-only")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertFalse(list(self.settings.glob(".setup-*")))

    def test_changed_legacy_file_during_setup_is_preserved(self):
        self.config.touch(mode=0o600)
        self.config.write_bytes(project._legacy_config())
        read = project._existing

        def competing_write(folder):
            original = read(folder)
            self.config.write_text("# changed")
            return original

        with (
            patch.object(project, "_existing", competing_write),
            self.assertRaisesRegex(ValueError, "preserved"),
        ):
            project.install()
        self.assertEqual(self.config.read_text(), "# changed")
        self.assertFalse(list(self.settings.glob(".setup-*")))

    def test_preserve_custom_config_and_surface_conflicts(self):
        self.config.touch(mode=0o600)
        legacy = project._legacy_config().decode()
        for custom in (
            "# custom",
            '[mcp_servers.delulu]\ncommand = "custom"',
            "broken [",
            legacy + "\n",
            'sandbox_mode = "workspace-write"\n' + legacy,
        ):
            self.config.write_text(custom)
            with self.assertRaisesRegex(ValueError, "preserved"):
                project.install()
            self.assertEqual(self.config.read_text(), custom)
        self.assertFalse(list(self.settings.glob(".setup-*")))

    def test_concurrent_configuration_is_never_overwritten(self):
        publish = os.link

        def competing_write(*args, **kwargs):
            self.config.touch(mode=0o600)
            self.config.write_text("# another process")
            publish(*args, **kwargs)

        with (
            patch.object(os, "link", competing_write),
            self.assertRaisesRegex(ValueError, "preserved"),
        ):
            project.install()
        self.assertEqual(self.config.read_text(), "# another process")
        self.assertEqual(list(self.settings.glob(".setup-*")), [])

    def test_no_creation_of_missing_project(self):
        missing = self.chief.parent / "missing"
        with patch.object(project, "CHIEF", missing), self.assertRaises(FileNotFoundError):
            project.install()
        self.assertFalse(missing.exists())
        with patch.object(project, "ROOT", self.home), self.assertRaises(ValueError):
            project.install()
        self.assertFalse(self.config.exists())

    def test_refuse_links_at_each_level(self):
        outside = self.home / "outside"
        outside.mkdir(mode=0o700)
        for path in self.modes:
            with self.subTest(path=path):
                backup = path.with_name("original")
                path.rename(backup)
                path.symlink_to(backup)
                with self.assertRaises(OSError):
                    project.install()
                self.assertFalse(self.config.exists())
                path.unlink()
                backup.rename(path)
        self.config.symlink_to(outside / "missing")
        with self.assertRaises(OSError):
            project.install()
        self.assertTrue(self.config.is_symlink())
        self.assertEqual(list(outside.iterdir()), [])

    def test_refuse_writable_directories_and_shared_or_linked_config(self):
        for folder, mode in self.modes.items():
            folder.chmod(0o775)
            with self.assertRaises(PermissionError):
                project.install()
            self.assertFalse(self.config.exists())
            folder.chmod(mode)
        project.install()
        self.config.chmod(0o644)
        with self.assertRaises(PermissionError):
            project.install()
        self.config.chmod(0o600)
        os.link(self.config, self.home / "another-link")
        with self.assertRaises(PermissionError):
            project.install()

    def test_hardened_upgrade_and_isolated_runtime(self):
        self.config.touch(mode=0o600)
        self.config.write_bytes(project._config(project._legacy_config()))
        project.install()
        before = tomllib.loads(self.config.read_text())["mcp_servers"]["delulu"]
        self.source.write_text("raise RuntimeError('worktree changed')")
        self.dep.write_text("MESSAGE = 'changed'")
        result = subprocess.run(
            [before["command"], *before["args"]],
            cwd=self.app,
            timeout=10,
            env={"HOME": str(self.home), "PYTHONPATH": str(self.app / SITE)},
            capture_output=True,
            check=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), "installed")
        project.install()
        after = tomllib.loads(self.config.read_text())["mcp_servers"]["delulu"]
        self.assertNotEqual(before["args"], after["args"])
        self.assertTrue(Path(before["args"][1]).is_file())
        self.assertTrue(Path(after["args"][1]).is_file())

    def test_refuse_links_and_editable_dependencies(self):
        self.dep.unlink()
        self.dep.symlink_to(self.source)
        with self.assertRaises(PermissionError):
            project.install()
        self.dep.unlink()
        self.dep.touch()
        editable = self.app / SITE / "editable.pth"
        editable.touch()
        with self.assertRaises(ValueError):
            project.install()
        editable.unlink()
        self.data.symlink_to(self.app)
        with self.assertRaises(PermissionError):
            project.install()
        self.assertFalse((self.app / "mcp").exists())
        self.assertFalse(self.config.exists())

    def test_corrupt_or_added_runtime_code_is_preserved_and_rejected(self):
        project.install()
        runtime = project.Snapshot(self.app, self.data)
        extra = runtime.path / "mcp.py"
        extra.write_text("changed")
        with self.assertRaises(ValueError):
            project.install()
        self.assertEqual(extra.read_text(), "changed")
        extra.unlink()
        (runtime.path / "serve.py").write_text("changed")
        with self.assertRaises(ValueError):
            project.install()

    def test_reject_unknown_interpreter(self):
        python = self.app / ".venv/bin/python"
        python.unlink()
        candidate = self.home / "fake-interpreter"
        candidate.touch(mode=0o700)
        python.symlink_to(candidate)
        with self.assertRaises(PermissionError):
            project.install()
        self.assertFalse(self.data.exists())
        self.assertFalse(self.config.exists())
