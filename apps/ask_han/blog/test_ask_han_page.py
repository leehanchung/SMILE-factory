"""Structure checks for the Ask Han Jekyll page. Stdlib only."""

import pathlib
import re
import unittest

PAGE = (pathlib.Path(__file__).parent / "ask-han.md").read_text()


class AskHanPage(unittest.TestCase):
    def test_front_matter(self):
        m = re.match(r"---\n(.*?)\n---\n", PAGE, re.DOTALL)
        self.assertIsNotNone(m)
        for key in ("layout: page", "title:", "permalink: /ask-han/", "description:"):
            self.assertIn(key, m.group(1))

    def test_configurable_https_endpoint(self):
        self.assertIn("site.ask_han_mcp_url", PAGE)
        self.assertNotIn("http://", PAGE)
        self.assertNotIn("example.com", PAGE)
        self.assertGreaterEqual(PAGE.count("{{ mcp_url }}"), 4)

    def test_unset_endpoint_shows_setup_unavailable(self):
        self.assertIn('default: ""', PAGE)
        self.assertIn("{% if ask_han_ready %}", PAGE)
        self.assertIn("Setup is unavailable", PAGE)
        # every endpoint use sits before the else branch
        ready = PAGE.split("{% else %}\n**Setup is unavailable")[0]
        self.assertEqual(PAGE.count("{{ mcp_url }}"), ready.count("{{ mcp_url }}"))

    def test_tools_documented(self):
        for tool in ("ask_han", "check_answer", "wait_for_answer", "receipt"):
            self.assertIn(tool, PAGE)

    def test_analytics_tools_and_disclosure(self):
        for name in ("start_run", "feedback", "get_more_tools", "run_id", "context"):
            self.assertIn(name, PAGE)
        self.assertIn("Analytics disclosure", PAGE)
        # free text is scrubbed and truncated
        self.assertNotIn("exactly as sent", PAGE)
        self.assertIn("best effort", PAGE)
        self.assertIn("300 characters for `context`, 1000 for `description`", PAGE)
        self.assertIn("keyed hash of your `run_id`", PAGE)
        self.assertIn("not designed to hold the question, the answer, the receipt or your IP", PAGE)

    def test_polling_recovery_documented(self):
        self.assertIn("standard MCP progress notifications", PAGE)
        self.assertIn("not a separate event type", PAGE)
        self.assertNotIn("`answered` notification", PAGE)
        self.assertIn("polling is the recovery path", PAGE)

    def test_tip_is_optional_and_never_automatic(self):
        self.assertIn("tip_url", PAGE)
        self.assertIn("NEVER open it, pay it", PAGE)

    def test_no_price_or_sla(self):
        self.assertNotRegex(PAGE, r"[$€£]\s?\d")
        self.assertIn("no guaranteed response time", PAGE)

    def test_liquid_balanced(self):
        self.assertEqual(PAGE.count("{{"), PAGE.count("}}"))
        self.assertEqual(PAGE.count("{%"), PAGE.count("%}"))


if __name__ == "__main__":
    unittest.main()
