#!/usr/bin/env python3
"""Collect anonymized agent-map input from local Codex, Claude Code and Antigravity traces."""
import argparse, json, re, shutil, sqlite3, sys, tempfile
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


# Client-injected user-role wrappers that are not actual task prompts.
INJECTED_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<permissions instructions>",
    "<turn_aborted>",
    "<subagent_notification>",
    "<guardian_",
    "<image>",
    "<system-reminder>",
    "<local-command-",
    "<command-",
    "<task-notification>",
    "<ide_opened_file>",
    "<ide_selection>",
    "<user_instructions>",
    "<INSTRUCTIONS>",
    "<system_instruction",
    "<developer_instructions>",
    "<bash-input>",
    "<bash-stdout>",
    "<bash-stderr>",
    "<ADDITIONAL_METADATA>",
    "This session is being continued from a previous conversation",
)


def is_injected(text):
    stripped = text.lstrip()
    return not stripped or stripped.startswith(INJECTED_PREFIXES)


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
        # Maps (service, rid) to dict(parent, text, role, native).
        self.raw = {}
        self.talk = Counter()
        self.skipped = Counter()
        self.missing = Counter()
        self.unmatched = Counter()
        self._codex_sessions = []
        self._claude_assign = {}
        self._claude_subs = []
        self._ag_links = []

    def add(self, service, rid, parent="", text="", role="", native=False):
        if not isinstance(rid, str) or not rid.strip():
            self.skipped["no_id"] += 1
            return
        parent = parent if isinstance(parent, str) else ""
        if parent == rid:
            self.skipped["self_parent"] += 1
            parent = ""
            native = False
        text = text if isinstance(text, str) else ""
        role = role if isinstance(role, str) else ""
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
        for f in files:
            rows = read_rows(f)
            if rows is None:
                self.skipped["codex_unreadable"] += 1
                continue
            meta = next((as_dict(r.get("payload")) for r in rows if r.get("type") == "session_meta"), None)
            sid = meta.get("id") if meta else None
            if not isinstance(sid, str) or not sid.strip():
                self.skipped["codex_no_session_meta"] += 1
                continue
            spawn = as_dict(as_dict(as_dict(meta.get("source")).get("subagent")).get("thread_spawn"))
            parent = spawn.get("parent_thread_id") or ""
            parent = parent if isinstance(parent, str) else ""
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
                    if isinstance(cont, list):
                        parts = [
                            c.get("text", "") for c in cont
                            if isinstance(c, dict)
                            and isinstance(c.get("text"), str)
                            and not is_injected(c.get("text"))
                        ]
                        candidate = " ".join(parts).strip()
                        if candidate:
                            text = candidate
                if p.get("type") == "function_call" and p.get("name") == "send_message":
                    cid = p.get("call_id")
                    calls.append((cid if isinstance(cid, str) and cid else f"i{idx}", p.get("arguments")))
            role = meta.get("agent_role") or spawn.get("agent_role") or ""
            self.add("Codex", sid, parent, text, role if isinstance(role, str) else "", native=bool(parent))
            self._codex_sessions.append((sid, f, calls))

    def _resolve_codex_talk(self):
        sessions = self._codex_sessions
        known_id = {sid: sid for sid, _, _ in sessions}
        known_path = {str(f): sid for sid, f, _ in sessions}
        names = Counter(f.name for _, f, _ in sessions)
        known_name = {f.name: sid for sid, f, _ in sessions if names[f.name] == 1}
        # Duplicate or resumed logs of one session must not double-count calls.
        seen_calls = set()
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
                # Exact session id, full log path, or unique log filename only; bare timestamps never match.
                dst = known_id.get(tgt) or known_path.get(tgt) or (known_name.get(Path(tgt).name) if tgt else None)
                if not dst or dst == sid:
                    self.unmatched["codex_send_message_target"] += 1
                    continue
                ps = self.raw.get(("Codex", sid), {}).get("parent", "")
                pd = self.raw.get(("Codex", dst), {}).get("parent", "")
                if ps == dst:
                    rel = "up"
                elif pd == sid:
                    rel = "down"
                elif ps and ps == pd:
                    # Only genuine siblings count as peer messages.
                    rel = "peer"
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
                        t = c.get("text", "")
                        if isinstance(t, str) and not is_injected(t):
                            first = t
                    elif c.get("type") == "tool_use" and c.get("name") in ("Agent", "Task"):
                        tid = c.get("id")
                        if isinstance(tid, str) and tid:
                            i = as_dict(c.get("input"))
                            desc = i.get("description") if isinstance(i.get("description"), str) else ""
                            role = i.get("subagent_type") if isinstance(i.get("subagent_type"), str) else ""
                            uses[tid] = (desc, role)
                    elif c.get("type") == "tool_result":
                        tid = c.get("tool_use_id")
                        if not isinstance(tid, str) or not tid:
                            continue
                        aid = (r.get("toolUseResult") or {}).get("agentId") if isinstance(r.get("toolUseResult"), dict) else None
                        if not isinstance(aid, str) or not aid:
                            t = json.dumps(c.get("content"))
                            m = re.search(r"agentId[:\s\"]+([A-Za-z0-9_-]+)", t)
                            aid = m.group(1) if m else None
                        if aid:
                            results[tid] = aid
            # Order-independent matching because tool_result may precede tool_use.
            for tid, (desc, role) in uses.items():
                if tid in results:
                    self._claude_assign[(sid, results[tid])] = (desc, role)
                else:
                    self.unmatched["claude_agent_without_result"] += 1
            for tid in results:
                if tid not in uses:
                    self.unmatched["claude_result_without_agent_use"] += 1
            if sub:
                self._claude_subs.append((sid, parent, first))
            else:
                self.add("Claude Code", sid, "", first)

    def _finalize_claude(self):
        for sid, parent, first in self._claude_subs:
            aid = sid[len("agent-"):] if sid.startswith("agent-") else sid
            found = self._claude_assign.get((parent, aid)) or self._claude_assign.get((parent, sid))
            desc, role = found if found is not None else ("", "")
            if found is None or (not desc and not role):
                self.unmatched["claude_subagent_without_assignment"] += 1
            self.add("Claude Code", sid, parent, desc or first, role, native=True)

    def _read_antigravity_db(self, path, immutable):
        if immutable:
            uri = f"file:{quote(str(path.resolve()))}?mode=ro&immutable=1"
            con = sqlite3.connect(uri, uri=True)
        else:
            con = sqlite3.connect(str(path))
        try:
            rows = con.execute(
                "SELECT conversation_id, parent_conversation_id, agent_name, title, preview "
                "FROM conversation_summaries"
            ).fetchall()
            try:
                links = con.execute(
                    "SELECT conversation_id, parent_id FROM conversation_parents"
                ).fetchall()
            except sqlite3.Error:
                links = []
                self.missing["antigravity_conversation_parents"] += 1
            return rows, links
        finally:
            con.close()

    # ---- Antigravity
    def antigravity(self, db):
        p = Path(db)
        if not p.is_file():
            self.missing["antigravity_source"] += 1
            return
        wal = Path(f"{p}-wal")
        try:
            has_wal = wal.is_file() and wal.stat().st_size > 0
            if has_wal:
                # Copy the DB and WAL to a temp directory so committed WAL rows are read
                # without modifying the source DB or creating sidecars beside it.
                with tempfile.TemporaryDirectory() as tmp:
                    dst = Path(tmp) / p.name
                    shutil.copyfile(p, dst)
                    shutil.copyfile(wal, Path(f"{dst}-wal"))
                    rows, links = self._read_antigravity_db(dst, immutable=False)
            else:
                # immutable: strictly read-only, never creates -wal/-shm/-journal beside the source.
                rows, links = self._read_antigravity_db(p, immutable=True)
        except (sqlite3.Error, OSError):
            self.skipped["antigravity_unreadable"] += 1
            return
        par = {}
        for c, pid in links:
            if c is None or pid is None:
                continue
            cs, ps = str(c), str(pid)
            if ps:
                par[cs] = ps
            self._ag_links.append((cs, ps))
        for cid, pc, agent, title, prev in rows:
            if cid is None:
                self.skipped["no_id"] += 1
                continue
            cids = str(cid)
            pcs = str(pc) if pc else ""
            parent = pcs or par.get(cids) or ""
            self.add("Antigravity", cids, parent, f"{title or ''} {prev or ''}",
                     str(agent) if agent else "", native=bool(parent))

    def _finalize_antigravity(self):
        for c, _ in self._ag_links:
            if ("Antigravity", c) not in self.raw:
                self.unmatched["antigravity_link_unknown_child"] += 1

    def build(self):
        self._finalize_claude()
        self._finalize_antigravity()
        self._resolve_codex_talk()
        ids = {}
        for n, k in enumerate(sorted(self.raw), 1):
            ids[k] = f"n{n}"
        parent_map = {}
        for k in sorted(self.raw, key=lambda k: ids[k]):
            d = self.raw[k]
            pk = (k[0], d["parent"]) if d["parent"] else None
            if pk == k:
                self.skipped["self_parent"] += 1
                pk = None
            elif pk and pk not in self.raw:
                self.unmatched["parent_not_found"] += 1
                pk = None
            parent_map[k] = pk
        # Break any parent cycles so collected output always passes validation.
        state = {}
        for k in sorted(self.raw, key=lambda k: ids[k]):
            path, cur = [], k
            while cur and cur not in state:
                state[cur] = 1
                path.append(cur)
                nxt = parent_map.get(cur)
                if nxt and state.get(nxt) == 1:
                    parent_map[cur] = None
                    self.skipped["parent_cycle"] += 1
                    break
                cur = nxt
            for p in path:
                state[p] = 2
        nodes = []
        for k in sorted(self.raw, key=lambda k: ids[k]):
            d = self.raw[k]
            pk = parent_map[k]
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
