"""The development handoff is a text formatter, separate from private context tools."""

import asyncio
import json
import unittest
from unittest.mock import patch

import tools_server
from delulu import smile_handoff


class HandoffTests(unittest.TestCase):
    def test_scope_is_the_only_input(self):
        tools = asyncio.run(tools_server.app.list_tools())
        tool = next(item for item in tools if item.name == "delulu_smile_handoff")
        self.assertEqual(list(tool.inputSchema["properties"]), ["scope"])
        self.assertEqual(tool.inputSchema["required"], ["scope"])
        self.assertTrue(tool.annotations.readOnlyHint)
        self.assertFalse(tool.annotations.openWorldHint)
        self.assertFalse(tool.annotations.destructiveHint)

    def test_no_context_files_or_commands(self):
        text = 'Fix "Retry" in apps/delulu_discord — keep existing labels.'
        with (
            patch("builtins.open", side_effect=AssertionError),
            patch("os.open", side_effect=AssertionError),
            patch("pathlib.Path.open", side_effect=AssertionError),
            patch("os.system", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
            patch("sqlite3.connect", side_effect=AssertionError),
            patch("delulu.personal.context", side_effect=AssertionError),
            patch("delulu.vault.read", side_effect=AssertionError),
        ):
            result = asyncio.run(tools_server.delulu_smile_handoff(text))
        self.assertEqual(result.count(json.dumps(text, ensure_ascii=False)), 1)
        self.assertLess(len(result), 1200)
        for boundary in (
            "SMILE-factory",
            "Codex Worktree",
            "primary checkout",
            "nested data/delulu/",
            ".codex/",
            ".agents/",
            "notes",
            "traces",
            "lint and tests",
            "DevOps review",
            "push",
            "deploy",
            "separate authorization",
            "only the outcome",
        ):
            self.assertIn(boundary, result)

    def test_rejects_nonportable_scope_without_echoing_it(self):
        for text in ("  ", "x" * 321, "a\nb", "a\tb", "a\u202eb", "api_key=synthetic"):
            with self.subTest(length=len(text)), self.assertRaises(ValueError) as error:
                smile_handoff.render(text)
            self.assertNotIn(text, str(error.exception))
        self.assertIn("x" * 320, smile_handoff.render("x" * 320))
