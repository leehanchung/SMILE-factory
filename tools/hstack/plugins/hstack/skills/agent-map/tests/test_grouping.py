"""Grouping regression tests. Synthetic fixtures only; stdlib only."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

SKILL = Path(__file__).resolve().parent.parent
AGENT_MAP = SKILL / "scripts" / "agent_map.py"


def node(i, task, basis, service="Codex", parent=""):
    return {"id": f"syn-{i}", "parent": parent, "service": service,
            "task": task, "kind": "native", "basis": basis}


class GroupingTests(unittest.TestCase):
    def audit_and_groups(self, nodes):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "in.json").write_text(json.dumps({"nodes": nodes, "talk": []}))
            out = root / "out"
            proc = subprocess.run(
                [sys.executable, "-I", str(AGENT_MAP), str(root / "in.json"),
                 "--out", str(out), "--owner", "Owner", "--small", "1"],
                capture_output=True, text=True, cwd=SKILL, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads((out / "audit.json").read_text())

    def test_mixed_basis_merges_and_singletons_counted(self):
        nodes = [
            node(1, "Research & analysis", "prompt"),
            node(2, "Research & analysis", "context"),
            node(3, "Research & analysis", "role"),
            node(4, "Research & analysis", "prompt"),
            # Singleton bin.
            node(5, "Review & QA", "prompt"),
        ]
        a = self.audit_and_groups(nodes)
        t = a["totals"]
        self.assertEqual(t["sessions"], 5)
        # One merged group plus one singleton bin.
        self.assertEqual(t["groups"], 2)
        self.assertEqual(t["individual_satellites"], 1)
        self.assertEqual(a["classification_sources"],
                         {"context": 1, "prompt": 3, "role": 1})
        self.assertEqual(a["flags"]["context_sessions"], 1)
        self.assertEqual(a["flags"]["role_only_sessions"], 1)

    def test_unknown_fallback_and_no_user_text(self):
        a = self.audit_and_groups([
            node(1, "Research & analysis", "SECRET-basis-text"),
            node(2, "not-a-label", "prompt"),
        ])
        self.assertNotIn("SECRET-basis-text", json.dumps(a))
        self.assertEqual(a["classification_sources"]["unknown"], 1)
        self.assertEqual(a["classification_sources"]["unknown-label"], 1)


if __name__ == "__main__":
    unittest.main()
