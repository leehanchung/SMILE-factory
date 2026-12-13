import json
import os
import plistlib
import sys
import tempfile
import tomllib
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import codex_project
from ops import preflight
from ops.mcp_snapshot import MODULES, SITE


class Preflight(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "projects/SMILE-factory"
        self.project = self.root / "data/delulu"
        self.app = self.root / "apps/delulu_local"
        self.data = self.home / "Library/Application Support/delulu-local"
        self.nightly = self.home / "projects/traces"
        self.agents = self.home / "Library/LaunchAgents"
        self.now = 1800000000
        stamp = datetime.fromtimestamp(self.now).isoformat()
        self.write(self.project / "AGENTS.md")
        self.project.chmod(0o700)
        self.write(self.root / ".gitignore", "/data/delulu/\n")
        preflight.git(self.root, "init", "-q")
        self.secret = self.project / ".env"
        self.write(self.secret, "DO_NOT_PRINT")
        self.write(self.project / "state/last_sweep", stamp)
        self.write(self.app / "Makefile", "setup:\n\tpython codex_project.py\napp:\n\tswiftc\n")
        self.python = self.app / ".venv/bin/python"
        self.python.parent.mkdir(parents=True)
        self.python.symlink_to(Path(sys.executable).resolve())
        self.data.parent.mkdir(parents=True)
        for module in MODULES:
            self.write(self.app / f"delulu/{module}.py")
        for name in ("ops/serve.py", "uv.lock", "pyproject.toml", SITE + "/mcp/__init__.py"):
            self.write(self.app / name)
        server = self.app / "tools_server.py"
        self.write(server)
        self.user = self.home / ".codex/config.toml"
        self.write(self.user, '[mcp_servers.example]\ncommand="DO_NOT_PRINT"')
        with (
            patch.object(codex_project, "CHIEF", self.project),
            patch.object(codex_project, "DATA", self.data),
            patch.object(codex_project, "USER_DIR", self.user.parent),
            patch.object(codex_project, "ROOT", self.app),
        ):
            codex_project.install()
        self.write(self.data / "traces.sqlite3")
        self.data.chmod(0o700)
        self.write(
            self.data / "index.json",
            json.dumps(
                {
                    "checked": self.now,
                    "errors": 0,
                    "extra_errors": 0,
                    "deferred": 0,
                    "agy_deferred": 0,
                    "bronze_deferred": 0,
                }
            ),
        )
        (self.nightly / "collected").mkdir(parents=True, mode=0o700)
        self.nightly.chmod(0o700)
        self.status = self.nightly / "bronze/_meta/status.json"
        self.write(
            self.status, json.dumps({"finished": stamp, "errors": [], "retention_issues": []})
        )
        jobs = {
            "test.delulu.sweep": [str(self.project / "bin/sweep.py")],
            "test.delulu.review": [str(self.project / "bin/review.py")],
            "local.delulu.archive": ["-IBS", str(self.data / "collector/scan.py")],
            "test.ai-trace-archive": [str(self.nightly / "src/bronze.py"), "scan"],
        }
        self.running = {}
        for name, args in jobs.items():
            self.write(Path(next(a for a in args if a.endswith(".py"))))
            meta = {
                "Label": name,
                "ProgramArguments": [str(self.python), *args],
                "StartInterval": 300,
                "WorkingDirectory": str(self.project),
            }
            self.write(self.agents / f"{name}.plist", plistlib.dumps(meta).decode())
            self.running[name] = "\n".join(
                [
                    f"path = {self.agents}/{name}.plist",
                    *meta["ProgramArguments"],
                    "runs = 1",
                    "last exit code = 0",
                ]
            )
        command = preflight.command

        def fake(*args):
            if args[:2] == ("/bin/launchctl", "print"):
                self.assertTrue(args[2].startswith(f"gui/{os.getuid()}/"))
                return self.running[args[2].split("/")[-1]].encode()
            self.assertEqual(args[0], "/usr/bin/git")
            return command(*args)

        self.enterContext(patch.object(preflight, "command", fake))
        self.enterContext(patch.object(preflight.shutil, "disk_usage")).return_value.free = 10**10

    def write(self, file, text=""):
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(text)
        file.chmod(0o600)

    def failures(self):
        report = preflight.checks(self.home, self.app, self.now)
        self.assertNotIn("DO_NOT_PRINT", str(report))
        self.assertEqual(sum(level == "WARN" for level, _ in report), 2)
        return [msg.split(" — ")[0] for level, msg in report if level == "FAIL"]

    def test_private_metadata_only(self):
        role = tomllib.loads((preflight.APP / "ops/devops.toml").read_text())
        self.assertEqual(role["name"], "devops")
        self.assertNotIn("model", role)
        self.assertIn("worktree list", role["developer_instructions"])
        before = {p: p.stat().st_mtime_ns for p in self.home.rglob("*")}
        read = preflight.read

        def guard(path):
            self.assertNotEqual(path, self.secret)
            return read(path)

        with patch.object(preflight, "read", guard):
            self.assertEqual(self.failures(), [])
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.home.rglob("*")})

    def test_storage_split(self):
        (self.data / "archive").symlink_to(self.nightly / "collected")
        self.assertEqual(self.failures(), ["Trace storage"])
        (self.data / "archive").unlink()
        (self.nightly / "collected").chmod(0o755)
        self.assertEqual(self.failures(), ["Trace storage"])

    def test_private_boundary(self):
        self.secret.chmod(0o644)
        self.assertEqual(self.failures(), ["Local secret files"])
        self.project.chmod(0o755)
        self.assertIn("Private project directory", self.failures())

    def test_unignored_project(self):
        self.write(self.root / ".gitignore", "/delulu/\n")
        self.assertEqual(self.failures(), ["Git isolation"])

    def test_tracked_file_even_when_ignored(self):
        preflight.git(self.root, "add", "-f", "--", "data/delulu/AGENTS.md")
        self.assertEqual(self.failures(), ["Git isolation"])

    def test_nested_repository(self):
        preflight.git(self.project, "init", "-q")
        self.assertEqual(self.failures(), ["Git isolation"])

    def test_git_pointer_or_dangling_link(self):
        marker = self.project / ".git"
        self.write(marker, "gitdir: ../.git\n")
        self.assertEqual(self.failures(), ["Git isolation"])
        marker.unlink()
        marker.symlink_to(self.root / "missing")
        self.assertEqual(self.failures(), ["Git isolation"])

    def test_linked_project(self):
        target = self.project.rename(self.home / "other")
        self.project.symlink_to(target, target_is_directory=True)
        failures = self.failures()
        self.assertIn("Private project directory", failures)
        self.assertIn("Git isolation", failures)

    def test_data_directory_boundary(self):
        data = self.project.parent
        data.chmod(0o775)
        self.assertIn("Git isolation", self.failures())
        data.chmod(0o755)
        marker = data / ".git"
        marker.symlink_to(self.root / "missing")
        self.assertIn("Git isolation", self.failures())
        marker.unlink()
        target = data.rename(self.home / "other")
        data.symlink_to(target, target_is_directory=True)
        failures = self.failures()
        self.assertIn("Private project directory", failures)
        self.assertIn("Git isolation", failures)

    def test_wrong_git_root(self):
        git = preflight.git

        def wrong_root(directory, *args):
            if directory == self.project and args == ("rev-parse", "--show-toplevel"):
                return os.fsencode(self.root.parent) + b"\n"
            return git(directory, *args)

        with patch.object(preflight, "git", wrong_root):
            self.assertEqual(self.failures(), ["Git isolation"])

    def test_stale_or_unsafe(self):
        self.now += 40 * 3600
        self.running["test.delulu.sweep"] = self.running["test.delulu.sweep"].replace(
            "exit code = 0", "exit code = 2"
        )
        self.write(self.app / "Makefile", "setup:\n\t$(MAKE) app\n")
        self.write(self.project / ".codex/config.toml", "DO_NOT_PRINT")
        preflight.shutil.disk_usage.return_value.free = 1
        self.assertEqual(
            self.failures(),
            [
                "MCP registration",
                "Headless setup",
                "delulu.sweep",
                "Last sweep within 24h",
                "Index within 15m",
                "Nightly archive within 36h",
                "Free space ≥2 GB",
            ],
        )

    def test_archive_issues_and_wrong_target(self):
        status = json.loads(self.status.read_text())
        status["retention_issues"] = ["DO_NOT_PRINT"]
        self.write(self.status, json.dumps(status))
        self.write(self.data / "index.json", json.dumps({"errors": 1}))
        self.write(self.agents / "test.delulu.review.plist", "DO_NOT_PRINT")
        self.assertEqual(
            self.failures(), ["delulu.review", "Index within 15m", "Nightly archive within 36h"]
        )

    def test_reloaded_job_and_stale_loaded_target(self):
        job = "test.delulu.sweep"
        self.running[job] = self.running[job].replace(
            "runs = 1\nlast exit code = 0", "runs = 0\nlast exit code = (never exited)"
        )
        report = preflight.checks(self.home, self.app, self.now)
        self.assertTrue(
            any(level == "WARN" and "delulu.sweep" in message for level, message in report)
        )
        self.running[job] = self.running[job].replace("bin/sweep.py", "bin/old.py")
        self.assertEqual(self.failures(), ["delulu.sweep"])

    def test_project_profile_and_inventory_drift(self):
        local = self.project / ".codex/config.toml"
        original = local.read_text()
        for old, new in (
            ("read-only", "workspace-write"),
            ("enabled = false", "enabled = true"),
            ("enabled = false", "enabled = 0"),
            ("shell_tool = false", "shell_tool = true"),
            ("serve.py", "delulu.app/Contents/serve.py"),
        ):
            with self.subTest(before=old):
                self.write(local, original.replace(old, new))
                self.assertEqual(self.failures(), ["MCP registration"])
        self.write(local, original)
        for value in ("", "[mcp_servers.new]", "DO_NOT_PRINT invalid"):
            self.write(self.user, value)
            self.assertEqual(self.failures(), ["MCP registration"])

    def test_stale_snapshot(self):
        source = self.app / "delulu/personal.py"
        self.write(source, "reviewed change")
        self.assertEqual(self.failures(), ["MCP registration"])
        self.write(source)
        runtime = preflight.Snapshot(self.app, self.data)
        self.write(runtime.path / "deps/mcp/__init__.py", "changed")
        self.assertEqual(self.failures(), ["MCP registration"])
