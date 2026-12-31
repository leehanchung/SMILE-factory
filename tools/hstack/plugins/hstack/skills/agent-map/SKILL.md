---
name: agent-map
description: Build a local, METR-style circular map of how agents orchestrate other agents from Codex, Claude Code and Antigravity session logs. Produces index.html, map.svg and audit.json from verified parent links only. Use for "agent coworking infographic", "map my agent orchestration", "visualize subagents", "agent delegation map" or "who called whom across my agents". For general concept explainers use concept-infographic; for slide decks use open-kimi-ppt.
allowed-tools: "Read,Write,Edit,Bash,Glob,Grep"
---

# Agent Map

Render a circular map of agent orchestration. The owner and the services sit at the top and flow into one circular network shared across platforms. Delegated tasks are drawn as circles in that network, and services are not placed on rings. Everything runs locally with `python3` (3.10+, stdlib only), with no upload and no network.

## Workflow

Run from this skill directory. Every source is optional, so pass only what the user approved.

1. Collect (at least one source is required):
   ```
   python3 scripts/collect.py --codex DIR --claude DIR --antigravity FILE --out INPUT.json
   ```
   - `--codex DIR` is a Codex rollout `*.jsonl` directory (repeatable).
   - `--claude DIR` is a Claude Code project `*.jsonl` directory (repeatable).
   - `--antigravity FILE` is a `conversation_summaries.db` file (repeatable).
   - Ids are rewritten to anonymous `n1, n2, ...`.
   - stderr prints a JSON report with `nodes`, `talk`, `skipped`, `missing` and `unmatched`. Summarize it for the user.
2. Render:
   ```
   python3 scripts/agent_map.py INPUT.json --out DIR --owner NAME [--infer-context] [--small N] [--hub-threshold N]
   python3 scripts/agent_map.py --demo --out DIR --owner NAME
   ```
   Give exactly one of `INPUT.json` or `--demo` (synthetic data).
   - `--small` (default 30, 0 disables) shows every session individually on maps with fewer sessions.
   - `--hub-threshold` (default 10) keeps parents with at least this many children individual.
3. Open `DIR/index.html`. Outputs are `index.html`, `map.svg` and `audit.json`. Exit 2 means unreadable or invalid input, and errors cite list positions, never ids. Exit 3 means `render.py` is missing and only `audit.json` was written.

Use a neutral `--owner` label the user is happy to share. Write outputs outside any repo or git-ignore them.

For a PNG, use an SVG renderer only if one is already installed (check with `command -v rsvg-convert`), then run `rsvg-convert -w 3000 DIR/map.svg -o DIR/map.png` and check it for overlap. Never install tools unprompted.

## Input schema

```json
{
  "nodes": [
    {"id": "n1", "parent": "", "service": "Codex",
     "task": "Engineering", "kind": "native", "basis": "role"},
    {"id": "n2", "parent": "n1", "service": "Codex",
     "task": "Review & QA", "kind": "native", "basis": "context"},
    {"id": "n3", "parent": "n1", "service": "Codex",
     "task": "Review & QA", "kind": "native", "basis": "role"}
  ],
  "talk": [
    {"src": "n2", "dst": "n3", "type": "send_message",
     "relation": "peer", "count": 1}
  ]
}
```

- `nodes` is required. `id` is a unique non-empty string and `service` is a non-empty string (the collector emits `Codex`, `Claude Code` or `Antigravity`). `parent` is empty for roots, otherwise an existing id with no self-parent or cycles.
- `task` is one of Review & QA, Research & analysis, Unclassified, Engineering, Writing & editing, Notes & curation, Eval design, Visuals & media, Personal planning, Communications, Debugging & setup or Inbox triage. Empty or unknown labels become Unclassified.
- `kind` is `native` (the service recorded the parent link), `matched` (an explicit, auditable link drawn as inferred) or empty. A node with a parent and an empty `kind` is still drawn as delegation, so leave `parent` empty when the link is unverified.
- `basis` is `context` or `role` and only records the evidence behind the task label for the audit. It never splits otherwise identical groups.
- `talk` is optional. `src` and `dst` are existing ids, `type` is a non-empty string, `relation` is `peer`, `up` or `down`, and `count` is an integer of at least 1 (default 1).

## Edge rules

- Draw parent links only from `native` nodes or `matched` nodes the input states explicitly. Never infer links from timestamps.
- Run with `--infer-context` only when the user asks. It fills `Unclassified` task labels from an unambiguous parent or children and never creates links.
- The collector emits `send_message` as `up`, `down` or `peer`. Only sibling `peer` calls are drawn. `up` and `down` are counted as `followups_ignored` because the parent link already shows them.

## Layout rules

- Individual circles are peer participants, cross-service children, nested delegators, high-fanout parents, and every session on small maps.
- The rest are grouped by service, task and role (D delegator, W worker). Name groups by job function, never by session title.
- The legend has four ribbon keys (service ownership, delegation, inferred delegation, peer call) and no dot legend. Circle size scales with activity. The chart has no dates, no count labels and no raw ids or paths. Counts live in `audit.json`.

## Privacy

- Read only the directories and files the user names.
- The collector keeps only anonymous ids, service, a coarse task category, parent, kind and basis. Logs can still hold private prompts, so review `INPUT.json` and `map.svg` before sharing.
- Do not commit generated outputs or input JSON.

## Caveats

- A missing link means not verified, not absent. Logs rotate, some services record no parent, and Antigravity summaries and peer messages may be partial.
- Report every non-zero `unmatched` count from the collector, such as `parent_not_found`, `codex_send_message_target`, `codex_send_message_not_sibling`, `claude_agent_without_result`, `claude_result_without_agent_use`, `claude_subagent_without_assignment` and `antigravity_link_unknown_child`.
- Say that `matched` links and `--infer-context` labels are not native. The audit flags them in `flags.context_sessions`, `flags.role_only_sessions`, `edges.inferred_between_groups` and `edges.within_group_inferred`.
- Records without ids and duplicates are skipped or merged (see `skipped`). Invalid input is rejected whole.

## Quality checks

Tests live in `tests/`. Run them with `python3 -m unittest discover -s tests` from this directory.

- Confirm `audit.json` has `reconciled: true` and sensible `totals`, `edges` and `flags`.
- Check that `map.svg` has four legend keys, no dates and no count labels.
- Open `index.html` and check labels are readable and nothing overlaps.
- If a script fails or a source is unreadable, report the error and do not fabricate nodes.

## Reporting to the user

Give a short summary and link `index.html`, `map.svg` and `audit.json`. Mention non-zero unmatched, inferred or skipped counts in one line and leave the full audit in the file.
