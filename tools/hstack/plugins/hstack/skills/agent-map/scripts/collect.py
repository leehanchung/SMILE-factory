#!/usr/bin/env python3
"""Collect anonymized agent-map input from local Codex, Claude Code and Antigravity traces."""
import argparse, json, re, sqlite3, sys
from urllib.parse import quote
from collections import Counter
from pathlib import Path

CATS = ["Review & QA", "Research & analysis", "Unclassified", "Engineering", "Writing & editing",
        "Notes & curation", "Eval design", "Visuals & media", "Personal planning",
        "Communications", "Debugging & setup", "Inbox triage"]
# Task evidence (ordered; first match wins).
TASK_RULES = [
    ("Inbox triage", r"\b(inbox|triage|unread|email digest)\b"),
    ("Debugging & setup", r"\b(debug|traceback|stack trace|fix (the )?(bug|failure)|install|configure|set ?up|broken|crash)\b"),
    ("Review & QA", r"\b(review|audit|qa|verify|critique|code review|pull request|lint)\b"),
    ("Eval design", r"\b(eval|benchmark|rubric|grader|metric design)\b"),
    ("Visuals & media", r"\b(image|video|slide|diagram|infographic|chart|thumbnail|design)\b"),
    ("Notes & curation", r"\b(notes?|vault|obsidian|curate|tag|summari[sz]e)\b"),
    ("Communications", r"\b(draft (an? )?(email|message|reply)|reply|slack|teams message|announce)\b"),
    ("Personal planning", r"\b(calendar|schedule|itinerary|plan (my|the) (week|day|trip)|travel)\b"),
    ("Writing & editing", r"\b(write|draft|edit|rewrite|proofread|chapter|essay|copy)\b"),
    ("Research & analysis", r"\b(research|investigate|analy[sz]e|survey|compare|find out|explore|search)\b"),
    ("Engineering", r"\b(implement|refactor|build|code|add (a )?(feature|test)|function|script|api|migrate)\b"),
]
# Explicit role labels, used only when task text has no evidence.
ROLE_RULES = [
    ("Review & QA", r"review|qa|verif|critic|audit"),
    ("Research & analysis", r"research|explor|analy|investigat"),
    ("Debugging & setup", r"debug|setup|install"),
    ("Engineering", r"engineer|implement|coder|developer|builder|worker"),
    ("Writing & editing", r"writ|edit"),
    ("Eval design", r"eval"),
    ("Visuals & media", r"visual|media|design"),
    ("Notes & curation", r"notes?|curat"),
    ("Communications", r"comm|mail"),
    ("Inbox triage", r"triage|inbox"),
    ("Personal planning", r"plan"),
]


def read_rows(path):
    """Read-only JSONL parse; skips bad lines and non-object rows. Returns None if unreadable."""
    try:
        with open(path, "r", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return None
    rows = []
    for l in lines:
        if not l.strip():
            continue
        try:
            r = json.loads(l)
        except ValueError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    return rows


def as_dict(x):
    return x if isinstance(x, dict) else {}


def classify(task_text, role):
    t = (task_text or "").lower()
    for cat, pat in TASK_RULES:
        if re.search(pat, t):
            return cat, "prompt"
    r = (role or "").lower()
    if r:
        for cat, pat in ROLE_RULES:
            if re.search(pat, r):
                return cat, "role"
    return "Unclassified", "unknown"


class Collector:
    def __init__(self):
        self.raw = {}      # (service, rid) -> dict(parent, text, role, native)
        self.talk = Counter()
        self.skipped = Counter()
        self.missing = Counter()
        self.unmatched = Counter()
        self.parent_of = {}

    def add(self, service, rid, parent="", text="", role="", native=False):
        if not rid:
            self.skipped["no_id"] += 1
            return
        k = (service, rid)
        if k in self.raw:
            self.skipped["duplicate"] += 1
            cur = self.raw[k]
            for f, v in (("parent", parent), ("text", text), ("role", role)):
                if v and not cur[f]:
                    cur[f] = v
            cur["native"] = cur["native"] or native
            return
        self.raw[k] = dict(parent=parent, text=text, role=role, native=native)

    # ---- Codex
    def codex(self, root):
        files = sorted(Path(root).rglob("rollout*.jsonl")) if Path(root).is_dir() else []
        if not files:
            self.missing["codex_source"] += 1
        sessions = []
        for f in files:
            rows = read_rows(f)
            if rows is None:
                self.skipped["codex_unreadable"] += 1
                continue
            meta = next((as_dict(r.get("payload")) for r in rows if r.get("type") == "session_meta"), None)
            if not meta or not meta.get("id"):
                self.skipped["codex_no_session_meta"] += 1
                continue
            spawn = as_dict(as_dict(as_dict(meta.get("source")).get("subagent")).get("thread_spawn"))
            parent = spawn.get("parent_thread_id") or ""
            try:
                start = int(spawn.get("subagent_history_start_ordinal") or 0) if parent else 0
            except (TypeError, ValueError):
                start = 0
            # Items before `start` are inherited parent context: not this session's own text or calls.
            items = [r for r in rows if r.get("type") == "response_item"][max(start, 0):]
            text, calls = "", []
            for idx, r in enumerate(items):
                p = as_dict(r.get("payload"))
                if not text and p.get("type") == "message" and p.get("role") == "user":
                    cont = p.get("content")
                    text = " ".join(c.get("text", "") for c in cont if isinstance(c, dict)) if isinstance(cont, list) else ""
                if p.get("type") == "function_call" and p.get("name") == "send_message":
                    calls.append((p.get("call_id") or f"i{idx}", p.get("arguments")))
            role = meta.get("agent_role") or spawn.get("agent_role") or ""
            self.add("Codex", meta["id"], parent, text, role if isinstance(role, str) else "", native=bool(parent))
            self.parent_of.setdefault(meta["id"], parent)
            sessions.append((meta["id"], f, calls))
        known = {sid: sid for sid, _, _ in sessions}
        names = Counter(f.name for _, f, _ in sessions)
        for sid, f, _ in sessions:
            known[str(f)] = sid
            if names[f.name] == 1:
                known[f.name] = sid
        seen_calls = set()   # duplicate/resumed logs of one session must not double count
        for sid, _, calls in sessions:
            for cid, a in calls:
                if (sid, cid) in seen_calls:
                    self.skipped["codex_duplicate_send_message"] += 1
                    continue
                seen_calls.add((sid, cid))
                try:
                    args = json.loads(a) if isinstance(a, str) else (a or {})
                except ValueError:
                    self.skipped["codex_bad_send_args"] += 1
                    continue
                args = as_dict(args)
                tgt = args.get("target") or args.get("to") or args.get("thread_id") or ""
                tgt = tgt if isinstance(tgt, str) else ""
                # Exact session id or log file name only; bare timestamps never match.
                dst = known.get(tgt) or known.get(Path(tgt).name)
                if not dst or dst == sid:
                    self.unmatched["codex_send_message_target"] += 1
                    continue
                ps, pd = self.parent_of.get(sid, ""), self.parent_of.get(dst, "")
                if ps == dst:
                    rel = "up"
                elif pd == sid:
                    rel = "down"
                elif ps and ps == pd:
                    rel = "peer"       # genuine siblings only
                else:
                    self.unmatched["codex_send_message_not_sibling"] += 1
                    continue
                self.talk[("Codex", sid, dst, rel)] += 1

    # ---- Claude Code
    def claude(self, root):
        base = Path(root)
        files = sorted(base.rglob("*.jsonl")) if base.is_dir() else []
        if not files:
            self.missing["claude_source"] += 1
        assign = {}   # (parent, agent_id) -> (description, role)
        subs = []
        for f in files:
            sub = f.parent.name == "subagents"
            sid = f.stem
            parent = f.parent.parent.name if sub else ""
            rows = read_rows(f)
            if rows is None:
                self.skipped["claude_unreadable"] += 1
                continue
            first = ""
            uses, results = {}, {}
            for r in rows:
                msg = as_dict(r.get("message"))
                content = msg.get("content")
                if isinstance(content, str):
                    content = [{"type": "text", "text": content}]
                for c in content or []:
                    if not isinstance(c, dict):
                        continue
                    if c.get("type") == "text" and msg.get("role") == "user" and not first:
                        first = c.get("text", "")
                    elif c.get("type") == "tool_use" and c.get("name") in ("Agent", "Task"):
                        i = as_dict(c.get("input"))
                        uses[c.get("id")] = (i.get("description") or "", i.get("subagent_type") or "")
                    elif c.get("type") == "tool_result":
                        aid = (r.get("toolUseResult") or {}).get("agentId") if isinstance(r.get("toolUseResult"), dict) else None
                        if not aid:
                            t = json.dumps(c.get("content"))
                            m = re.search(r"agentId[:\s\"]+([A-Za-z0-9]+)", t)
                            aid = m.group(1) if m else None
                        if aid:
                            results[c.get("tool_use_id")] = aid
            for tid, (desc, role) in uses.items():   # order-independent: result may precede use
                if tid in results:
                    assign[(sid, results[tid])] = (desc, role)
                else:
                    self.unmatched["claude_agent_without_result"] += 1
            for tid in results:
                if tid not in uses:
                    self.unmatched["claude_result_without_agent_use"] += 1
            if sub:
                subs.append((sid, parent, first))
            else:
                self.add("Claude Code", sid, "", first)
        for sid, parent, first in subs:
            aid = sid[len("agent-"):] if sid.startswith("agent-") else sid
            desc, role = assign.get((parent, aid), ("", ""))
            if not desc:
                self.unmatched["claude_subagent_without_assignment"] += 1
            self.add("Claude Code", sid, parent, desc or first, role, native=True)

    # ---- Antigravity
    def antigravity(self, db):
        p = Path(db)
        if not p.is_file():
            self.missing["antigravity_source"] += 1
            return
        try:
            # immutable: strictly read-only, never creates -wal/-shm/-journal beside the source.
            con = sqlite3.connect(f"file:{quote(str(p.resolve()))}?mode=ro&immutable=1", uri=True)
            rows = con.execute("SELECT conversation_id, parent_conversation_id, agent_name, title, preview "
                               "FROM conversation_summaries").fetchall()
            try:
                links = con.execute("SELECT conversation_id, parent_id FROM conversation_parents").fetchall()
            except sqlite3.Error:
                links = []
                self.missing["antigravity_conversation_parents"] += 1
            con.close()
        except sqlite3.Error:
            self.skipped["antigravity_unreadable"] += 1
            return
        par = {c: pid for c, pid in links if pid}
        for cid, pc, agent, title, prev in rows:
            self.add("Antigravity", cid, pc or par.get(cid) or "", f"{title or ''} {prev or ''}", agent or "",
                     native=bool(pc or par.get(cid)))
        for c, pid in links:
            if (("Antigravity", c) not in self.raw):
                self.unmatched["antigravity_link_unknown_child"] += 1

    def build(self):
        ids = {}
        for n, k in enumerate(sorted(self.raw), 1):
            ids[k] = f"n{n}"
        nodes = []
        for k in sorted(self.raw, key=lambda k: ids[k]):
            d = self.raw[k]
            pk = (k[0], d["parent"]) if d["parent"] else None
            if pk and pk not in self.raw:
                self.unmatched["parent_not_found"] += 1
                pk = None
            task, basis = classify(d["text"], d["role"])
            nodes.append({"id": ids[k], "parent": ids[pk] if pk else "", "service": k[0], "task": task,
                          "kind": "native" if d["native"] and pk else "", "basis": basis})
        talk = [{"src": ids[(s, a)], "dst": ids[(s, b)], "type": "send_message", "relation": rel, "count": n}
                for (s, a, b, rel), n in sorted(self.talk.items())]
        return {"nodes": nodes, "talk": talk}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--codex", action="append", default=[], metavar="DIR")
    ap.add_argument("--claude", action="append", default=[], metavar="DIR")
    ap.add_argument("--antigravity", action="append", default=[], metavar="FILE")
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if not (a.codex or a.claude or a.antigravity):
        ap.error("give at least one source")
    out_path = Path(a.out).resolve()
    for src in a.codex + a.claude:
        sp = Path(src).resolve()
        if out_path == sp or sp in out_path.parents:
            ap.error("--out must not be inside or equal to a source directory")
    for src in a.antigravity:
        sp = Path(src).resolve()
        if out_path == sp or out_path.parent == sp.parent and out_path.name.startswith(sp.name):
            ap.error("--out must not overwrite or sit beside-as-sidecar a source database")
    if out_path.suffix in (".jsonl", ".db", ".sqlite", ".sqlite3"):
        ap.error("--out looks like a source file type; use a .json path")
    if out_path.is_dir() or not out_path.parent.is_dir():
        ap.error("--out must be a file path in an existing directory")
    c = Collector()
    for d in a.codex: c.codex(d)
    for d in a.claude: c.claude(d)
    for d in a.antigravity: c.antigravity(d)
    out = c.build()
    Path(a.out).write_text(json.dumps(out, indent=2))
    rep = {"nodes": len(out["nodes"]), "talk": len(out["talk"]), "skipped": dict(c.skipped),
           "missing": dict(c.missing), "unmatched": dict(c.unmatched)}
    print(json.dumps(rep), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
