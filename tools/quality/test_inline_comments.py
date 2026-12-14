"""Exercise the inline comment CLI against real Git snapshots."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CHECKER = Path(__file__).resolve().with_name("inline_comments.py")
BASELINE = "value = 1  # legacy\n"


class InlineCommentsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": temp.name,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.stage("existing.py", BASELINE)
        self.git("commit", "-qm", "baseline")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True)

    def stage(self, name, contents):
        (self.root / name).write_text(contents, encoding="utf-8")
        self.git("add", "--", name)

    def check_cli(self, *args, fails=False):
        result = subprocess.run(
            [sys.executable, str(CHECKER), *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            check=False,
            text=True,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode != 0, fails, output)
        self.assertNotIn("Traceback", output)
        return output

    def test_new_comments_report_locations_only_locally_and_in_ci(self):
        lines = {
            "example.py": 'private_value = "#"  # private_note',
            "example.sh": 'echo "private_value #"  # private_note',
            "example.swift": 'let private_value = "//" // private_note',
            "example.js": 'const private_value = "//"; // private_note',
            "example.ts": "const private_value = 1; // private_note",
            "example.tsx": "const private_value = <div />; // private_note",
        }
        for name, line in lines.items():
            self.stage(name, "\n" + line + "\n")
        staged = self.check_cli("--staged", fails=True)
        self.git("commit", "-qm", "add comments")
        for name in lines:
            self.stage(name, "\n")
        committed = self.check_cli("--base", "HEAD^", fails=True)
        for output in (staged, committed):
            for name in lines:
                self.assertIn(f"{name}:2", output)
            self.assertNotIn("private_value", output)
            self.assertNotIn("private_note", output)

    def test_staged_snapshot_ignores_unstaged_edits_in_both_directions(self):
        clean = BASELINE + "other = 2\n"
        dirty = BASELINE + BASELINE
        path = self.root / "existing.py"
        self.stage(path.name, clean)
        path.write_text(dirty, encoding="utf-8")
        self.check_cli("--staged")
        self.stage(path.name, dirty)
        path.write_text(clean, encoding="utf-8")
        output = self.check_cli("--staged", fails=True)
        self.assertIn("existing.py:2", output)
        self.assertNotIn("existing.py:1", output)

    def test_standalone_comments_strings_and_directives_are_allowed(self):
        self.stage("allowed.py", '# note\nvalue = "#"  # noqa: E501\n')
        self.stage("allowed.sh", '# note\necho "#"\n')
        self.stage("allowed.swift", '// note\nlet url = "https://example.org"\n')
        for suffix in ("js", "ts", "tsx"):
            self.stage(
                f"allowed.{suffix}", "// note\nconst url = 'https://example.org';\n"
            )
        self.check_cli("--staged")

    def test_multiline_literals_and_shell_expansion(self):
        self.stage("prompt.py", 'text = """start\ntext # literal\nend"""\n')
        self.stage("sample.swift", 'let text = """\n  hi // text\n  """\n')
        self.stage(
            "script.sh",
            '#!/bin/sh\necho "${arg#prefix}"\ncat <<EOF\nx # literal\nEOF\n',
        )
        self.stage("sample.ts", "const pattern = /https?:\\/\\//;\n")
        self.check_cli("--staged")
        self.stage("sample.ts", "const value = 2; /* trailing */\n")
        self.assertIn("sample.ts:1", self.check_cli("--staged", fails=True))

    def test_pure_rename_and_new_line_with_spaces_in_path(self):
        self.git("mv", "existing.py", "new name.py")
        self.check_cli("--staged")
        self.stage("new name.py", BASELINE + "x = 1  # new\n")
        result = self.check_cli("--staged", fails=True)
        self.assertIn("new name.py:2", result)
        self.assertNotIn("new name.py:1", result)

    def test_language_specific_comment_boundaries(self):
        self.stage(
            "raw.swift",
            'let s = #"quote " // literal"#\nlet v = 2 /* outer /* nested */ */\n',
        )
        self.stage(
            "view.tsx",
            "const a = <div>\n  {/* standalone */}\n  <p>https://example.org</p>\n  <p>ok {/* inline */}</p>\n</div>\n",
        )
        self.stage("shell.sh", "cat <<'EOF' # opener\nkey=value # literal\nEOF\n")
        result = self.check_cli("--staged", fails=True)
        self.assertEqual(
            {line.split(": ", 1)[0] for line in result.splitlines()},
            {"raw.swift:2", "view.tsx:4", "shell.sh:1"},
        )

    def test_ci_ignores_changes_unique_to_base_branch(self):
        self.git("checkout", "-qb", "upstream")
        self.stage("existing.py", "value = 1\n")
        self.git("commit", "-qm", "remove legacy comment")
        self.git("checkout", "-qb", "feature", "HEAD^")
        self.stage("existing.py", BASELINE + "other = 2\n")
        self.git("commit", "-qm", "keep legacy comment")
        self.check_cli("--base", "upstream")

    def test_missing_or_unknown_base_fails(self):
        self.check_cli("--base", fails=True)
        self.check_cli("--base", "", fails=True)
        self.check_cli("--base", "missing-revision", fails=True)


if __name__ == "__main__":
    unittest.main()
