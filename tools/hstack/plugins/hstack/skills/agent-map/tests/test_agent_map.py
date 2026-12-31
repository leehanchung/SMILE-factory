"""CLI integration tests for agent-map. Synthetic fixtures only; stdlib only."""
import json
import sqlite3
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory

SKILL = Path(__file__).resolve().parent.parent
AGENT_MAP = SKILL / "scripts" / "agent_map.py"
COLLECT = SKILL / "scripts" / "collect.py"

SECRET_IDS = ["zz-root-7f3a", "zz-child-91bc", "zz-peer-44de", "zz-grand-02aa"]
SECRET_TASK = "SECRET-PROMPT-please-summarise-the-quarterly-ledger"


def run(script, *args):
    return subprocess.run(
        [sys.executable, "-I", str(script), *map(str, args)],
        capture_output=True, text=True, cwd=SKILL, timeout=120,
    )


def sample():
    return {
        "nodes": [
            {"id": SECRET_IDS[0], "parent": "", "service": "Codex",
             "task": SECRET_TASK, "kind": "native"},
            {"id": SECRET_IDS[1], "parent": SECRET_IDS[0], "service": "Claude Code",
             "task": "Review & QA", "kind": "native"},
            {"id": SECRET_IDS[2], "parent": SECRET_IDS[0], "service": "Codex",
             "task": "Research & analysis", "kind": "matched"},
            {"id": SECRET_IDS[3], "parent": SECRET_IDS[1], "service": "Claude Code",
             "task": "Research & analysis", "kind": "native"},
        ],
        "talk": [
            {"src": SECRET_IDS[1], "dst": SECRET_IDS[2], "type": "send_message",
             "relation": "peer", "count": 3},
        ],
    }


@unittest.skipUnless(AGENT_MAP.exists(), "agent_map.py not present yet")
class RenderTests(unittest.TestCase):
    def render(self, data, extra=()):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        inp = root / "input.json"
        inp.write_text(json.dumps(data))
        out = root / "out"
        proc = run(AGENT_MAP, inp, "--out", out, "--owner", "Owner", *extra)
        return proc, out

    def test_outputs_svg_html_audit(self):
        proc, out = self.render(sample())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("index.html", "map.svg", "audit.json"):
            self.assertTrue((out / name).is_file(), name)
        # Verify standalone, parseable SVG and interactive HTML.
        root = ET.fromstring((out / "map.svg").read_text())
        self.assertTrue(root.tag.endswith("svg"))
        self.assertIsInstance(json.loads((out / "audit.json").read_text()), dict)
        html = (out / "index.html").read_text().lower()
        self.assertIn("<svg", html)
        self.assertIn("<script", html)

    def test_demo_mode(self):
        for extra in ((), ("--infer-context",)):
            with self.subTest(extra=extra), TemporaryDirectory() as tmp:
                out = Path(tmp) / "demo"
                proc = run(AGENT_MAP, "--demo", "--out", out, "--owner", "Owner", *extra)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                ET.fromstring((out / "map.svg").read_text())
                audit = json.loads((out / "audit.json").read_text())
                self.assertTrue(audit["reconciled"])
                src = audit["classification_sources"]
                flags = audit["flags"]
                self.assertEqual(
                    flags["context_sessions"],
                    sum(src.get(k, 0) for k in ("context", "inferred-parent", "inferred-children")),
                )
                self.assertEqual(flags["role_only_sessions"], src.get("role", 0))
                self.assertEqual(
                    flags["unclassified_sessions"],
                    audit["totals"]["tasks"].get("Unclassified", 0),
                )

    def test_alias_task_canonicalization(self):
        data = {
            "nodes": [
                {"id": "a1", "parent": "", "service": "Codex", "task": "QA", "kind": "native", "basis": "prompt"},
                {"id": "a2", "parent": "", "service": "Codex", "task": "Review & QA", "kind": "native", "basis": "prompt"},
                {"id": "a3", "parent": "a1", "service": "Codex", "task": "Build", "kind": "native", "basis": "prompt"},
                {"id": "a4", "parent": "a1", "service": "Codex", "task": "debug", "kind": "native", "basis": "role"},
                {"id": "a5", "parent": "", "service": "Codex", "task": "", "kind": "", "basis": "context"},
            ],
            "talk": [],
        }
        proc, out = self.render(data, extra=("--small", "1"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        audit = json.loads((out / "audit.json").read_text())
        self.assertEqual(
            audit["totals"]["tasks"],
            {"Debugging & setup": 1, "Engineering": 1, "Review & QA": 2, "Unclassified": 1},
        )
        # Missing task with basis="context" must not be counted as context-classified.
        self.assertEqual(audit["flags"]["context_sessions"], 0)
        self.assertEqual(audit["flags"]["role_only_sessions"], 1)
        svg = (out / "map.svg").read_text()
        # Palette colors for Review & QA, Engineering, and Debugging & setup.
        self.assertIn("#3B82F6", svg)
        self.assertIn("#A78BFA", svg)
        self.assertIn("#6366F1", svg)
        self.assertIn("Review coordination", svg)

    def test_render_direct_aliases_and_edge_cases(self):
        sys.path.insert(0, str(SKILL / "scripts"))
        import render as render_mod
        with TemporaryDirectory() as tmp:
            h, s = Path(tmp) / "i.html", Path(tmp) / "m.svg"
            svcs = ["Codex", "Claude Code", "Antigravity", "Alpha", "Other", "Zeta", "Omega"]
            gs = [
                {"i": i, "svc": sv, "task": "QA" if i == 0 else "Build", "role": "D", "n": 2,
                 "members": [f"s{i}a", f"s{i}b"]}
                for i, sv in enumerate(svcs)
            ]
            gs.append({"i": len(svcs), "svc": "\x00", "task": "Debug", "role": "W", "n": 2, "members": ["sx", "sy"]})
            render_mod.render(gs, [], '</script><img src=x> & "O"', h, s)
            svg = s.read_text()
            ET.fromstring(svg)
            self.assertIn("#3B82F6", svg)
            self.assertIn("Review coordination", svg)
            # Expect a single merged Other service bar.
            self.assertEqual(svg.count('fill="#FFFFFF">Other</text>'), 1)
            self.assertEqual(len([t for t in ET.fromstring(svg) if t.tag.endswith("rect") and t.attrib.get("fill") == "#2FA866"]), 6)
            html_text = h.read_text()
            self.assertNotIn("</script><img", html_text)
            self.assertEqual(render_mod.role_name("QA", "W"), "Quality checks")

    def test_anonymity_of_ids_and_prompts(self):
        proc, out = self.render(sample())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for name in ("index.html", "map.svg", "audit.json"):
            text = (out / name).read_text()
            for secret in SECRET_IDS + [SECRET_TASK]:
                self.assertNotIn(secret, text, f"{secret} leaked into {name}")
        self.assertIn("Owner", (out / "map.svg").read_text())

    def test_upstream_handoff_chain_renders(self):
        # root -> child -> grandchild plus a peer call between siblings
        proc, out = self.render(sample())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        audit = json.loads((out / "audit.json").read_text())
        self.assertTrue(audit)
        ET.fromstring((out / "map.svg").read_text())

    def test_unverified_node_not_attached_or_leaked(self):
        data = sample()
        data["nodes"].append({"id": "zz-loose-1", "parent": SECRET_IDS[0],
                              "service": "Codex", "task": "misc", "kind": ""})
        proc, out = self.render(data)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("zz-loose-1", (out / "map.svg").read_text())

    def test_malformed_inputs_rejected(self):
        node = {"id": "a", "parent": "", "service": "x", "task": "t", "kind": "native"}
        peer = dict(node, id="b")
        bad = [
            {"nodes": "nope", "talk": []},
            {"nodes": [dict(node, id=5)], "talk": []},
            {"nodes": [dict(node, kind="bogus")], "talk": []},
            {"nodes": [dict(node, kind=[])], "talk": []},
            {"nodes": [dict(node, kind={})], "talk": []},
            # Duplicate id.
            {"nodes": [node, dict(node)], "talk": []},
            # Dangling parent reference.
            {"nodes": [dict(node, parent="missing")], "talk": []},
            {"nodes": [node], "talk": [{"src": "a", "dst": "a", "type": "send_message",
                                        "relation": "peer", "count": "x"}]},
            {"nodes": [node], "talk": [{"src": "a", "dst": "a", "type": "send_message",
                                        "relation": "peer", "count": 1}]},
            {"nodes": [node, peer], "talk": [{"src": "a", "dst": "b", "type": "send_message",
                                              "relation": [], "count": 1}]},
            {"nodes": [node, peer], "talk": [{"src": "a", "dst": "b", "type": "send_message",
                                              "relation": {}, "count": 1}]},
        ]
        for data in bad:
            with self.subTest(data=data):
                proc, _ = self.render(data)
                self.assertEqual(proc.returncode, 2)
                self.assertNotIn("Traceback", proc.stderr)

    def test_invalid_json_file(self):
        with TemporaryDirectory() as tmp:
            inp = Path(tmp) / "bad.json"
            inp.write_text("{not json")
            proc = run(AGENT_MAP, inp, "--out", Path(tmp) / "o", "--owner", "O")
            self.assertNotEqual(proc.returncode, 0)
            self.assertNotIn("Traceback", proc.stderr)

    def test_cycles_terminate_cleanly(self):
        def n(i, p):
            return {"id": i, "parent": p, "service": "Codex", "task": "t", "kind": "native"}
        cases = [[n("a", "b"), n("b", "a")], [n("a", "a")]]
        for nodes in cases:
            with self.subTest(nodes=nodes):
                # Subprocess timeout in run() guards against infinite loops.
                proc, _ = self.render({"nodes": nodes, "talk": []})
                self.assertNotEqual(proc.returncode, 0)
                self.assertNotIn("Traceback", proc.stderr)


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows))


def msg(text):
    return {"type": "response_item", "payload": {"type": "message", "role": "user",
            "content": [{"type": "input_text", "text": text}]}}


@unittest.skipUnless(COLLECT.exists(), "collect.py not present yet")
class CollectTests(unittest.TestCase):
    def collect(self, *args):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name) / "input.json"
        return run(COLLECT, *args, "--out", out), out

    def test_codex_native_parent_link(self):
        with TemporaryDirectory() as d:
            d = Path(d)
            jl(d / "rollout-a.jsonl", [
                {"type": "session_meta", "payload": {"id": "root-1", "cwd": "/synthetic/path"}},
                msg("implement a parser")])
            jl(d / "rollout-b.jsonl", [
                {"type": "session_meta", "payload": {"id": "child-1", "source": {"subagent": {
                    "thread_spawn": {"parent_thread_id": "root-1"}}}}},
                msg("please review the diff")])
            proc, out = self.collect("--codex", d)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(out.read_text())
            self.assertEqual(len(data["nodes"]), 2)
            children = [n for n in data["nodes"] if n["parent"]]
            self.assertEqual(len(children), 1)
            self.assertEqual(children[0]["kind"], "native")
            self.assertIn(children[0]["parent"], {n["id"] for n in data["nodes"]})
            blob = out.read_text()
            for secret in ("root-1", "child-1", "/synthetic/path", "implement a parser"):
                self.assertNotIn(secret, blob)

    def test_claude_nested_subagent_link(self):
        with TemporaryDirectory() as d:
            d = Path(d)
            use = {"message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1",
                   "name": "Agent", "input": {"description": "investigate the cache"}}]}}
            res = {"message": {"role": "user", "content": [{"type": "tool_result",
                   "tool_use_id": "t1", "content": "x"}]}, "toolUseResult": {"agentId": "abc"}}
            jl(d / "proj" / "S1.jsonl", [use, res])
            jl(d / "proj" / "S1" / "subagents" / "agent-abc.jsonl", [])
            proc, out = self.collect("--claude", d)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(out.read_text())
            self.assertEqual(len(data["nodes"]), 2)
            self.assertEqual(sum(1 for n in data["nodes"] if n["parent"]), 1)
            self.assertNotIn("investigate the cache", out.read_text())

    def test_antigravity_sqlite(self):
        with TemporaryDirectory() as d:
            db = Path(d) / "conversation_summaries.db"
            con = sqlite3.connect(db)
            con.execute("create table conversation_summaries(conversation_id,"
                        "parent_conversation_id,agent_name,title,preview)")
            con.execute("create table conversation_parents(conversation_id,parent_id)")
            con.execute("insert into conversation_summaries values('A1',null,'','hello','')")
            con.execute("insert into conversation_summaries values('A2',null,'reviewer','x','')")
            con.execute("insert into conversation_parents values('A2','A1')")
            con.commit()
            con.close()
            proc, out = self.collect("--antigravity", db)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(out.read_text())
            self.assertEqual(len(data["nodes"]), 2)
            self.assertEqual(sum(1 for n in data["nodes"] if n["parent"]), 1)

    def test_missing_source_no_traceback(self):
        with TemporaryDirectory() as d:
            proc, out = self.collect("--codex", Path(d) / "does-not-exist")
            self.assertNotIn("Traceback", proc.stderr)
            if proc.returncode == 0:
                self.assertEqual(json.loads(out.read_text())["nodes"], [])

    @unittest.skipUnless(AGENT_MAP.exists(), "agent_map.py not present yet")
    def test_collected_input_renders(self):
        with TemporaryDirectory() as d:
            d = Path(d)
            jl(d / "cx" / "rollout-a.jsonl", [
                {"type": "session_meta", "payload": {"id": "root-1"}}, msg("do a thing")])
            jl(d / "cx" / "rollout-b.jsonl", [
                {"type": "session_meta", "payload": {"id": "child-1", "source": {"subagent": {
                    "thread_spawn": {"parent_thread_id": "root-1"}}}}}, msg("review it")])
            proc, out = self.collect("--codex", d / "cx")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = run(AGENT_MAP, out, "--out", d / "o", "--owner", "Owner")
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
