#!/usr/bin/env python3
"""Build an anonymous agent-session map (index.html, map.svg, audit.json).

Usage:
    agent_map.py INPUT.json --out DIR [--owner NAME] [--small N] [--hub-threshold N]
                 [--infer-context]
    agent_map.py --demo --out DIR [--owner NAME]

Input JSON:
    {"nodes": [{"id", "parent", "service", "task", "kind", "basis"?}],
     "talk":  [{"src", "dst", "type", "relation": "peer|up|down", "count"}]}

Only anonymous refs (s1, s2, ...) leave this script. Real ids are never exported.
The layout/HTML/SVG are produced by ``render.render`` (sibling module).
Stdlib only, Python 3.10+.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

TASKS = [
    "Review & QA", "Research & analysis", "Unclassified", "Engineering",
    "Writing & editing", "Notes & curation", "Eval design", "Visuals & media",
    "Personal planning", "Communications", "Debugging & setup", "Inbox triage",
]
ALIASES = [
    "QA", "Research", "Unclassified", "Build", "Writing", "Notes",
    "Eval", "Visuals", "Planning", "Comms", "Debug", "Inbox",
]
TASK_CANON = {t.lower(): t for t in TASKS}
TASK_CANON.update({a.lower(): t for a, t in zip(ALIASES, TASKS)})
UNCLASSIFIED = "Unclassified"
KINDS = {"native", "matched", ""}
RELATIONS = {"peer", "up", "down"}
# Maps with fewer sessions than this show every session individually.
DEFAULT_SMALL = 30
# Parents with at least this many children stay individual.
DEFAULT_HUB = 10


class InputError(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate(data):
    """Return (nodes, talk) normalised; raise InputError listing every problem.

    Error messages use list positions, never ids, so logs stay anonymous.
    """
    errs = []
    if not isinstance(data, dict):
        raise InputError(["top level must be an object"])
    raw_nodes = data.get("nodes")
    raw_talk = data.get("talk", [])
    if not isinstance(raw_nodes, list):
        raise InputError(["'nodes' must be a list"])
    if raw_talk is None:
        raw_talk = []
    if not isinstance(raw_talk, list):
        raise InputError(["'talk' must be a list"])

    nodes, seen = [], {}
    for i, n in enumerate(raw_nodes):
        if not isinstance(n, dict):
            errs.append(f"nodes[{i}]: not an object")
            continue
        nid = n.get("id")
        if not isinstance(nid, str) or not nid:
            errs.append(f"nodes[{i}]: id must be a non-empty string")
            continue
        if nid in seen:
            errs.append(f"nodes[{i}]: duplicate id (first at nodes[{seen[nid]}])")
            continue
        seen[nid] = i
        parent = n.get("parent") or ""
        if not isinstance(parent, str):
            errs.append(f"nodes[{i}]: parent must be a string or empty")
            parent = ""
        svc = n.get("service")
        if not isinstance(svc, str) or not svc.strip():
            errs.append(f"nodes[{i}]: service must be a non-empty string")
            svc = ""
        task = n.get("task", "")
        if task is None:
            task = ""
        if not isinstance(task, str):
            errs.append(f"nodes[{i}]: task must be a string")
            task = ""
        kind = n.get("kind", "")
        if kind is None:
            kind = ""
        if not isinstance(kind, str) or kind not in KINDS:
            errs.append(f"nodes[{i}]: kind must be native, matched or empty")
            kind = ""
        basis = n.get("basis", "")
        if basis is None:
            basis = ""
        if not isinstance(basis, str):
            errs.append(f"nodes[{i}]: basis must be a string")
            basis = ""
        nodes.append({"id": nid, "parent": parent, "service": svc.strip(),
                      "task": task, "kind": kind, "basis": basis, "pos": i})

    ids = {n["id"] for n in nodes}
    for n in nodes:
        p = n["parent"]
        if p and p == n["id"]:
            errs.append(f"nodes[{n['pos']}]: parent refers to itself")
        elif p and p not in ids:
            errs.append(f"nodes[{n['pos']}]: parent references unknown id")

    # cycles (only meaningful when refs are otherwise sane)
    by_id = {n["id"]: n for n in nodes}
    state = {}
    for n in nodes:
        path, cur = [], n["id"]
        while cur and cur in by_id and cur not in state:
            state[cur] = 1
            path.append(cur)
            cur = by_id[cur]["parent"]
            if cur == path[-1]:
                break
        if cur and state.get(cur) == 1 and cur in path:
            errs.append(f"nodes[{by_id[cur]['pos']}]: parent cycle detected")
        for p in path:
            state[p] = 2

    talk = []
    for i, t in enumerate(raw_talk):
        if not isinstance(t, dict):
            errs.append(f"talk[{i}]: not an object")
            continue
        src, dst = t.get("src"), t.get("dst")
        for label, v in (("src", src), ("dst", dst)):
            if not isinstance(v, str) or v not in ids:
                errs.append(f"talk[{i}]: {label} references unknown id")
        if isinstance(src, str) and src in ids and src == dst:
            errs.append(f"talk[{i}]: src and dst cannot refer to the same node")
        typ = t.get("type")
        if not isinstance(typ, str) or not typ.strip():
            errs.append(f"talk[{i}]: type must be a non-empty string")
        rel = t.get("relation")
        if not isinstance(rel, str) or rel not in RELATIONS:
            errs.append(f"talk[{i}]: relation must be peer, up or down")
        cnt = t.get("count", 1)
        if not _is_int(cnt) or cnt < 1:
            errs.append(f"talk[{i}]: count must be an integer >= 1")
        talk.append({"src": src, "dst": dst, "type": typ, "relation": rel,
                     "count": cnt})
    if errs:
        raise InputError(errs)
    return nodes, talk


# --------------------------------------------------------------------------- #
# Classification
# --------------------------------------------------------------------------- #
def classify(nodes, infer_context):
    """Set n['task'], n['source'], n['context'], n['roleOnly'] for every node."""
    by_id = {n["id"]: n for n in nodes}
    children = defaultdict(list)
    for n in nodes:
        if n["parent"]:
            children[n["parent"]].append(n["id"])
    for n in nodes:
        raw = n["task"].strip()
        canon = TASK_CANON.get(raw.lower()) if raw else None
        if raw == "":
            n["_task"], n["source"] = UNCLASSIFIED, "missing"
        elif canon == UNCLASSIFIED:
            n["_task"], n["source"] = UNCLASSIFIED, "declared-unclassified"
        elif canon is not None:
            b = n["basis"]
            n["_task"], n["source"] = canon, (
                b if b in ("prompt", "context", "role") else "unknown")
        else:
            n["_task"], n["source"] = UNCLASSIFIED, "unknown-label"
        n["context"] = n["source"] == "context"
    originals = {n["id"]: n["_task"] for n in nodes}
    if infer_context:
        for n in nodes:
            if originals[n["id"]] != UNCLASSIFIED:
                continue
            cands = set()
            src = None
            if n["parent"] and originals[n["parent"]] != UNCLASSIFIED:
                cands.add(originals[n["parent"]])
                src = "inferred-parent"
            for c in children.get(n["id"], []):
                if originals[c] != UNCLASSIFIED:
                    cands.add(originals[c])
                    src = src or "inferred-children"
            if len(cands) == 1:
                n["_task"], n["source"], n["context"] = cands.pop(), src, True
    for n in nodes:
        n["task"] = n["_task"]
        n["roleOnly"] = n["source"] == "role"
        del n["_task"]
    return by_id, children


# --------------------------------------------------------------------------- #
# Grouping + links
# --------------------------------------------------------------------------- #
def build(nodes, talk, small, hub, infer_context):
    by_id, children = classify(nodes, infer_context)
    # Assign anonymous refs in input order.
    ref = {n["id"]: f"s{i + 1}" for i, n in enumerate(nodes)}

    peer_ids = set()
    ignored_followups = 0
    peer_edges = []
    for t in talk:
        if t["relation"] == "peer":
            peer_ids.update((t["src"], t["dst"]))
            peer_edges.append(t)
        else:
            ignored_followups += t["count"]

    small_map = len(nodes) < small
    reasons = {}
    for n in nodes:
        why = []
        if small_map:
            why.append("small-map")
        if n["id"] in peer_ids:
            why.append("peer")
        p = by_id.get(n["parent"])
        if p and p["service"] != n["service"]:
            why.append("cross-service")
        if children.get(n["id"]) and n["parent"]:
            why.append("nested-delegator")
        if len(children.get(n["id"], [])) >= hub:
            why.append("hub")
        reasons[n["id"]] = why

    gkey = {}
    members = defaultdict(list)
    for n in nodes:
        role = "D" if children.get(n["id"]) else "W"
        n["role"] = role
        if reasons[n["id"]]:
            key = ("single", ref[n["id"]])
        else:
            key = ("grp", n["service"], n["task"], role)
        gkey[n["id"]] = key
        members[key].append(n)

    def sort_key(item):
        key, ms = item
        m = ms[0]
        return (m["service"], TASKS.index(m["task"]), m["role"] != "D",
                key[0] == "single", -len(ms), key)

    ordered = sorted(members.items(), key=sort_key)
    gindex = {key: i for i, (key, _) in enumerate(ordered)}
    groups = []
    for key, ms in ordered:
        groups.append({
            "i": gindex[key],
            "svc": ms[0]["service"],
            "task": ms[0]["task"],
            "role": ms[0]["role"],
            "n": len(ms),
            "members": [ref[m["id"]] for m in ms],
            # group is context-based if any member's task came from context
            "context": any(m["context"] for m in ms),
            "roleOnly": any(m["roleOnly"] for m in ms),
        })

    agg = Counter()
    within = Counter()
    for n in nodes:
        p = n["parent"]
        if not p:
            continue
        typ = "inferred" if n["kind"] == "matched" else "delegation"
        f, t = gindex[gkey[p]], gindex[gkey[n["id"]]]
        if f == t:
            within[typ] += 1
        else:
            agg[(f, t, typ)] += 1
    for e in peer_edges:
        f, t = gindex[gkey[e["src"]]], gindex[gkey[e["dst"]]]
        if f == t:
            within["peer"] += e["count"]
        else:
            agg[(f, t, "peer")] += e["count"]
    links = [{"f": f, "t": t, "type": ty, "c": c}
             for (f, t, ty), c in sorted(agg.items())]

    # ---- reconciliation (hard checks) ---------------------------------- #
    assert sum(g["n"] for g in groups) == len(nodes)
    assert [g["i"] for g in groups] == list(range(len(groups)))
    tree_edges = sum(1 for n in nodes if n["parent"])
    cross_tree = sum(l["c"] for l in links if l["type"] != "peer")
    assert cross_tree + within["delegation"] + within["inferred"] == tree_edges
    peer_total = sum(e["count"] for e in peer_edges)
    cross_peer = sum(l["c"] for l in links if l["type"] == "peer")
    assert cross_peer + within["peer"] == peer_total

    audit = {
        "refs_only": True,
        "params": {"small_map_threshold": small, "hub_threshold": hub,
                   "infer_context": infer_context},
        "totals": {
            "sessions": len(nodes),
            "groups": len(groups),
            "individual_satellites": sum(1 for g in groups if g["n"] == 1),
            "small_map": small_map,
            "roots": sum(1 for n in nodes if not n["parent"]),
            "delegators": sum(1 for n in nodes if n["role"] == "D"),
            "workers": sum(1 for n in nodes if n["role"] == "W"),
            "services": dict(sorted(Counter(n["service"] for n in nodes).items())),
            "tasks": dict(sorted(Counter(n["task"] for n in nodes).items())),
        },
        "classification_sources": dict(sorted(
            Counter(n["source"] for n in nodes).items())),
        "flags": {
            "context_sessions": sum(1 for n in nodes if n["context"]),
            "role_only_sessions": sum(1 for n in nodes if n["roleOnly"]),
            "unclassified_sessions": sum(1 for n in nodes
                                         if n["task"] == UNCLASSIFIED),
        },
        "satellite_reasons": dict(sorted(Counter(
            r for n in nodes for r in reasons[n["id"]]).items())),
        "edges": {
            "tree_edges": tree_edges,
            "delegation_between_groups": sum(
                l["c"] for l in links if l["type"] == "delegation"),
            "inferred_between_groups": sum(
                l["c"] for l in links if l["type"] == "inferred"),
            "within_group_delegation": within["delegation"],
            "within_group_inferred": within["inferred"],
            "peer_total": peer_total,
            "peer_between_groups": cross_peer,
            "peer_within_group": within["peer"],
            "followups_ignored": ignored_followups,
            "link_count": len(links),
        },
        "reconciled": True,
        "groups": [{"i": g["i"], "n": g["n"], "svc": g["svc"], "task": g["task"],
                    "role": g["role"], "members": g["members"]} for g in groups],
    }
    return groups, links, audit


# --------------------------------------------------------------------------- #
# Demo data (synthetic)
# --------------------------------------------------------------------------- #
def demo_input():
    rnd = random.Random(2026)
    svcs = ["Claude Code", "Codex", "Cursor"]
    nodes, talk = [], []
    counter = [0]

    def add(parent, svc, task, kind="native", basis=""):
        counter[0] += 1
        nid = f"demo-{counter[0]:04d}"
        nodes.append({"id": nid, "parent": parent, "service": svc, "task": task,
                      "kind": kind, "basis": basis})
        return nid

    def wtask(base):
        r = rnd.random()
        if r < 0.06:
            return "", ""
        if r < 0.10:
            return base, "context"
        if r < 0.16:
            return base, "role"
        return base, ""

    # hubs: big orchestrators with many workers
    hubs = [("Claude Code", "Engineering", 34), ("Claude Code", "Research & analysis", 26),
            ("Codex", "Review & QA", 22), ("Cursor", "Engineering", 18),
            ("Codex", "Debugging & setup", 14), ("Claude Code", "Eval design", 12)]
    hub_ids = []
    for svc, task, k in hubs:
        h = add("", svc, task)
        hub_ids.append(h)
        for _ in range(k):
            t, b = wtask(task)
            roll = rnd.random()
            cs = svc if roll > 0.07 else rnd.choice([s for s in svcs if s != svc])
            kind = "matched" if rnd.random() < 0.12 else "native"
            add(h, cs, t, kind, b)
    # nested delegators under hubs
    for h in hub_ids[:4]:
        sub = add(h, nodes[[n["id"] for n in nodes].index(h)]["service"],
                  "Review & QA")
        for _ in range(rnd.randint(3, 6)):
            add(sub, nodes[[n["id"] for n in nodes].index(h)]["service"],
                "Review & QA", "native", "")
    # recurring jobs: many similar roots with a few children each
    recurring = [("Claude Code", "Inbox triage", 36), ("Codex", "Notes & curation", 28),
                 ("Cursor", "Writing & editing", 22), ("Claude Code", "Personal planning", 20),
                 ("Claude Code", "Communications", 18)]
    for svc, task, k in recurring:
        for _ in range(k):
            r = add("", svc, task)
            for _ in range(rnd.choice([0, 1, 2, 2, 3])):
                add(r, svc, task, "native", rnd.choice(["", "", "role"]))
    # one-off solo sessions across platforms
    for _ in range(70):
        svc = rnd.choice(svcs)
        t = rnd.choice([x for x in TASKS if x != UNCLASSIFIED] + [""])
        add("", svc, t, "native", "")
    for _ in range(18):
        add("", rnd.choice(svcs), rnd.choice(["Visuals & media", "Eval design"]))
    # peers: a handful of sessions that message each other
    solos = [n["id"] for n in nodes if not n["parent"]]
    peers = rnd.sample(solos, 12) + hub_ids[:3]
    for i in range(0, len(peers) - 1, 2):
        talk.append({"src": peers[i], "dst": peers[i + 1], "type": "message",
                     "relation": "peer", "count": rnd.randint(1, 7)})
        talk.append({"src": peers[i + 1], "dst": peers[i], "type": "reply",
                     "relation": "peer", "count": rnd.randint(1, 4)})
    talk.append({"src": peers[0], "dst": peers[5], "type": "handoff",
                 "relation": "peer", "count": 3})
    # follow-ups along the tree (must NOT be drawn)
    for n in rnd.sample([n for n in nodes if n["parent"]], 40):
        talk.append({"src": n["parent"], "dst": n["id"], "type": "followup",
                     "relation": "down", "count": rnd.randint(1, 3)})
        talk.append({"src": n["id"], "dst": n["parent"], "type": "report",
                     "relation": "up", "count": 1})
    return {"nodes": nodes, "talk": talk}


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("input", nargs="?", help="input JSON (omit with --demo)")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--owner", default=None, help="owner label shown in the map")
    ap.add_argument("--demo", action="store_true", help="use synthetic demo data")
    ap.add_argument("--small", type=int, default=DEFAULT_SMALL,
                    help="maps with fewer sessions than this show every session "
                         f"(default {DEFAULT_SMALL}; 0 disables)")
    ap.add_argument("--hub-threshold", type=int, default=DEFAULT_HUB,
                    help=f"parents with at least this many children stay individual "
                         f"(default {DEFAULT_HUB})")
    ap.add_argument("--infer-context", action="store_true",
                    help="give Unclassified sessions the task of an unambiguous "
                         "parent/children (marked context)")
    args = ap.parse_args(argv)
    if args.demo == bool(args.input):
        ap.error("give exactly one of INPUT.json or --demo")
    if args.small < 0 or args.hub_threshold < 1:
        ap.error("--small must be >= 0 and --hub-threshold >= 1")

    try:
        data = demo_input() if args.demo else json.loads(
            Path(args.input).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        print(f"error: cannot read input: {type(e).__name__}", file=sys.stderr)
        return 2
    try:
        nodes, talk = validate(data)
    except InputError as e:
        print("error: invalid input:", file=sys.stderr)
        for m in e.errors[:50]:
            print(f"  - {m}", file=sys.stderr)
        if len(e.errors) > 50:
            print(f"  ... {len(e.errors) - 50} more", file=sys.stderr)
        return 2

    groups, links, audit = build(nodes, talk, args.small, args.hub_threshold,
                                 args.infer_context)
    owner = args.owner if args.owner is not None else ("Demo" if args.demo else "")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "audit.json").write_text(
        json.dumps(audit, indent=2, sort_keys=False) + "\n", encoding="utf-8")

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        from render import render  # noqa: E402
    except ImportError:
        print("error: render.py (render(groups, links, owner, html_path, "
              "svg_path)) not found next to agent_map.py; audit.json written",
              file=sys.stderr)
        return 3
    render(groups, links, owner, str(out / "index.html"), str(out / "map.svg"))

    t = audit["totals"]
    print(f"{t['sessions']} sessions -> {t['groups']} groups, {len(links)} links "
          f"({t['individual_satellites']} individual); wrote index.html, "
          f"map.svg, audit.json to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
