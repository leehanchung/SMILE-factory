import json, sqlite3, subprocess, sys, tempfile, unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "collect.py"


def jl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows))


def msg(text):
    return {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": text}]}}


class T(unittest.TestCase):
    def test_all(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            jl(d / "cx" / "rollout-a.jsonl", [
                {"type": "session_meta", "payload": {"id": "P1"}}, msg("implement a parser"),
                {"type": "response_item", "payload": {"type": "function_call", "name": "send_message",
                 "arguments": json.dumps({"target": "C1"})}},
                {"type": "response_item", "payload": {"type": "function_call", "name": "send_message",
                 "arguments": json.dumps({"target": "ghost"})}}])
            jl(d / "cx" / "rollout-b.jsonl", [
                {"type": "session_meta", "payload": {"id": "C1", "source": {"subagent": {"thread_spawn": {
                    "parent_thread_id": "P1", "subagent_history_start_ordinal": 1}}}}},
                msg("inherited research"), msg("please review the diff")])
            use = {"message": {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Agent",
                   "input": {"description": "investigate the cache", "subagent_type": "explorer"}}]}}
            res = {"message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "x"}]},
                   "toolUseResult": {"agentId": "abc"}}
            jl(d / "cl" / "proj" / "S1.jsonl", [res, use])  # result first
            jl(d / "cl" / "proj" / "S1" / "subagents" / "agent-abc.jsonl", [])
            db = d / "ag.db"
            con = sqlite3.connect(db)
            con.execute("create table conversation_summaries(conversation_id,parent_conversation_id,agent_name,title,preview)")
            con.execute("create table conversation_parents(conversation_id,parent_id)")
            con.execute("insert into conversation_summaries values('A1',null,'','hello','')")
            con.execute("insert into conversation_summaries values('A2',null,'reviewer','x','')")
            con.execute("insert into conversation_parents values('A2','A1')")
            con.execute("insert into conversation_parents values('Z','A1')")
            con.commit(); con.close()
            out = d / "o.json"
            r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--codex", str(d / "cx"), "--claude", str(d / "cl"),
                                "--antigravity", str(db), "--out", str(out)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            o = json.loads(out.read_text())
            by = {(n["service"], n["task"], n["basis"]): n for n in o["nodes"]}
            self.assertEqual(len(o["nodes"]), 6)
            self.assertIn(("Codex", "Review & QA", "prompt"), by)  # inherited message skipped
            self.assertIn(("Claude Code", "Research & analysis", "prompt"), by)
            self.assertIn(("Antigravity", "Review & QA", "role"), by)
            self.assertIn(("Antigravity", "Unclassified", "unknown"), by)
            self.assertEqual(o["talk"][0]["count"], 1)
            self.assertEqual(o["talk"][0]["relation"], "down")  # parent -> child is not a peer message
            self.assertEqual(len(o["talk"]), 1)
            self.assertEqual(sum(1 for n in o["nodes"] if n["parent"]), 3)
            blob = json.dumps(o)
            for s in ("P1", "C1", "abc", "parser", str(d)):
                self.assertNotIn(s, blob)
            rep = json.loads(r.stderr)
            self.assertEqual(rep["unmatched"]["codex_send_message_target"], 1)
            self.assertEqual(rep["unmatched"]["antigravity_link_unknown_child"], 1)

    def run_collect(self, d, *extra, out=None):
        out = out or d / "o.json"
        r = subprocess.run([sys.executable, "-I", str(SCRIPT), *extra, "--out", str(out)], capture_output=True, text=True)
        return r, out

    def test_relations_dedupe_timestamp(self):
        def call(t, cid=None):
            p = {"type": "function_call", "name": "send_message", "arguments": json.dumps({"target": t})}
            if cid:
                p["call_id"] = cid
            return {"type": "response_item", "payload": p}

        def child(i, parent, rows):
            return [{"type": "session_meta", "payload": {"id": i, "source": {"subagent": {"thread_spawn": {
                "parent_thread_id": parent, "subagent_history_start_ordinal": 1}}}}}, msg("inherited")] + rows

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            jl(d / "cx" / "rollout-2026-01-01T00-00-00-P.jsonl", [{"type": "session_meta", "payload": {"id": "P"}}, msg("x")])
            # S1 -> S2 sibling (counted once despite duplicate log copy), S1 -> P up, S1 -> timestamp (excluded),
            # inherited call to S2 before start ordinal (excluded)
            body = [call("S2", "c1"), call("P", "c2"), call("2026-01-01T00-00-00", "c3")]
            jl(d / "cx" / "rollout-s1.jsonl", child("S1", "P", body))
            jl(d / "cx" / "copy" / "rollout-s1-copy.jsonl", child("S1", "P", body))
            jl(d / "cx" / "rollout-s2.jsonl", child("S2", "P", []))
            jl(d / "cx" / "rollout-s3.jsonl", child("S3", "OTHER", []))
            jl(d / "cx" / "rollout-s4.jsonl", child("S4", "P", []))
            rows = child("S5", "P", [call("S3", "c9")])  # S5 -> S3: different parents, not siblings
            rows.insert(1, call("S4", "inherited"))      # at index before start: inherited
            jl(d / "cx" / "rollout-s5.jsonl", rows)
            r, out = self.run_collect(d, "--codex", str(d / "cx"))
            self.assertEqual(r.returncode, 0, r.stderr)
            o = json.loads(out.read_text())
            self.assertEqual(sorted((t["relation"], t["count"]) for t in o["talk"]), [("peer", 1), ("up", 1)])
            rep = json.loads(r.stderr)
            self.assertEqual(rep["unmatched"]["codex_send_message_target"], 1)  # timestamp-only target, once
            self.assertEqual(rep["skipped"]["codex_duplicate_send_message"], 3)
            self.assertEqual(rep["unmatched"]["codex_send_message_not_sibling"], 1)

    def test_out_guard_and_sources_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            src = d / "cx" / "rollout-a.jsonl"
            jl(src, [{"type": "session_meta", "payload": {"id": "P"}}])
            db = d / "ag.db"
            con = sqlite3.connect(db)
            con.execute("create table conversation_summaries(conversation_id,parent_conversation_id,agent_name,title,preview)")
            con.commit(); con.close()
            before = (src.read_bytes(), db.read_bytes())
            for bad in (src, d / "cx" / "o.json", db, Path(str(db) + "-wal")):
                r, _ = self.run_collect(d, "--codex", str(d / "cx"), "--antigravity", str(db), out=bad)
                self.assertNotEqual(r.returncode, 0, bad)
            r, out = self.run_collect(d, "--codex", str(d / "cx"), "--antigravity", str(db))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(before, (src.read_bytes(), db.read_bytes()))
            self.assertEqual(sorted(p.name for p in d.iterdir()), ["ag.db", "cx", "o.json"])

    def test_malformed_rows(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            p = d / "cx" / "rollout-a.jsonl"
            p.parent.mkdir()
            p.write_text(
                '[1]\nnot json\n'
                '{"type":"session_meta","payload":{"id":"P"}}\n'
                '{"type":"response_item","payload":5}\n'
                '{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":null}]}}\n'
            )
            (d / "cx" / "rollout-bad.jsonl").write_text('{"type":"session_meta","payload":{"id":123}}\n')
            r, out = self.run_collect(d, "--codex", str(d / "cx"))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(len(json.loads(out.read_text())["nodes"]), 1)

    def test_multi_codex_dirs_resumed_parent_and_cycles(self):
        def call(t, cid):
            return {"type": "response_item", "payload": {"type": "function_call", "name": "send_message",
                    "call_id": cid, "arguments": json.dumps({"target": t})}}

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            # Dir 1 has parent P, child S1 (without parent in first copy), and self-parent X
            jl(d / "cx1" / "rollout-p.jsonl", [{"type": "session_meta", "payload": {"id": "P"}}, msg("implement")])
            jl(d / "cx1" / "rollout-s1-a.jsonl", [{"type": "session_meta", "payload": {"id": "S1"}}, call("S2", "c1")])
            jl(d / "cx1" / "rollout-self.jsonl", [
                {"type": "session_meta", "payload": {"id": "X", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "X"}}}}},
            ])
            # Dir 2 has resumed S1 with parent P + duplicate call c1, sibling S2, and cycle C1 <-> C2
            jl(d / "cx2" / "rollout-s1-b.jsonl", [
                {"type": "session_meta", "payload": {"id": "S1", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "P"}}}}},
                call("S2", "c1"),
            ])
            jl(d / "cx2" / "rollout-s2.jsonl", [
                {"type": "session_meta", "payload": {"id": "S2", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "P"}}}}},
            ])
            jl(d / "cx2" / "rollout-c1.jsonl", [
                {"type": "session_meta", "payload": {"id": "C1", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "C2"}}}}},
            ])
            jl(d / "cx2" / "rollout-c2.jsonl", [
                {"type": "session_meta", "payload": {"id": "C2", "source": {"subagent": {"thread_spawn": {"parent_thread_id": "C1"}}}}},
            ])
            r, out = self.run_collect(d, "--codex", str(d / "cx1"), "--codex", str(d / "cx2"))
            self.assertEqual(r.returncode, 0, r.stderr)
            o = json.loads(out.read_text())
            self.assertEqual([(t["relation"], t["count"]) for t in o["talk"]], [("peer", 1)])
            rep = json.loads(r.stderr)
            self.assertEqual(rep["skipped"]["codex_duplicate_send_message"], 1)
            self.assertEqual(rep["skipped"]["self_parent"], 1)
            self.assertEqual(rep["skipped"]["parent_cycle"], 1)
            # Collected output must pass agent_map validation and render cleanly.
            am = Path(__file__).resolve().parents[1] / "scripts" / "agent_map.py"
            res = subprocess.run(
                [sys.executable, "-I", str(am), str(out), "--out", str(d / "map"), "--owner", "Owner"],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
