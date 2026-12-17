"""Self-contained HTML5 Canvas experience replay generator (`pommerman-replay`).

Produces a standalone, zero-CDN `.html` file embedding the full deterministic
replay frames, blast-danger projection maps, per-seat traces, BenchFlow ACP
trajectories (when available), and match metrics.

Usage:
    pommerman-replay path/to/match_dir --out replay.html
    pommerman-replay path/to/match.jsonl --episode 0 --serve --port 8080
"""
from __future__ import annotations

import argparse
from functools import partial
import http.server
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from .core.constants import Action, Item
from .metrics import compute_game_metrics, project_danger_map_with_timers
from .runner import replay_game
from .super_bomberman_gfx import SUPER_BOMBERMAN_RENDERER_JS
from .traces import load_match_archive

_ACTION_NAMES = {a.value: a.name for a in Action}
_ITEM_SHORT = {
    Item.ExtraBomb.value: "+B",
    Item.IncrRange.value: "+R",
    Item.Kick.value: "K",
}


def build_replay_payload(
    game_log: dict[str, Any],
    *,
    agent_traces: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    benchflow_acp: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    match_id: str | None = None,
    verify_digests: bool = True,
) -> dict[str, Any]:
    """Deterministically replay `game_log` and assemble the JSON payload for `replay.html`."""
    states = replay_game(game_log, verify_digests=verify_digests)
    cfg = game_log.get("config") or {}
    seats = list(game_log.get("seats") or [f"seat-{i}" for i in range(4)])
    steps = list(game_log.get("steps") or [])
    metrics = game_log.get("metrics") or compute_game_metrics(game_log)

    # Index per-seat traces by pre-step index (0-based step when action was chosen)
    traces_by_seat: dict[str, dict[str, dict[str, Any]]] = {str(i): {} for i in range(4)}
    if agent_traces:
        for sid, recs in agent_traces.items():
            skey = str(int(sid))
            for rec in recs:
                step_idx = int(rec.get("step", 0))
                traces_by_seat.setdefault(skey, {})[str(step_idx)] = {
                    "step": step_idx,
                    "action": rec.get("action"),
                    "action_name": rec.get("action_name"),
                    "radio": rec.get("radio"),
                    "thought": rec.get("thought"),
                    "raw_output": rec.get("raw_output"),
                    "prompt": rec.get("prompt"),
                    "obs_ascii": rec.get("obs_ascii"),
                    "retries": rec.get("retries"),
                    "error": rec.get("error"),
                    "latency_ms": rec.get("latency_ms"),
                    "timed_out": rec.get("timed_out"),
                    "danger": rec.get("danger"),
                    "prompt_tokens": rec.get("prompt_tokens", 0),
                    "completion_tokens": rec.get("completion_tokens", 0),
                    "thinking_tokens": rec.get("thinking_tokens", 0),
                    "cost_usd": rec.get("cost_usd", 0.0),
                }

    # Summarize BenchFlow ACP trajectories cleanly for display
    acp_by_seat: dict[str, list[dict[str, Any]]] = {}
    if benchflow_acp:
        for sid, events in benchflow_acp.items():
            compact: list[dict[str, Any]] = []
            for ev in events:
                etype = ev.get("type", "event")
                if etype in ("agent_thought", "agent_message", "user_message"):
                    compact.append(
                        {
                            "type": etype,
                            "text": str(ev.get("text", ""))[:1600],
                        }
                    )
                elif etype == "tool_call":
                    rec = ev.get("record") if isinstance(ev.get("record"), dict) else ev
                    out_parts: list[str] = []
                    for c in rec.get("content") or []:
                        if isinstance(c, dict):
                            inner = c.get("content")
                            if isinstance(inner, dict) and inner.get("type") == "text":
                                out_parts.append(str(inner.get("text", "")))
                            elif c.get("type") == "text":
                                out_parts.append(str(c.get("text", "")))
                    compact.append(
                        {
                            "type": "tool_call",
                            "kind": rec.get("kind"),
                            "title": str(rec.get("title", ""))[:300],
                            "status": rec.get("status"),
                            "output": "\n".join(out_parts)[:1000],
                        }
                    )
                else:
                    compact.append({"type": etype, "text": json.dumps(ev, ensure_ascii=False)[:400]})
            acp_by_seat[str(int(sid))] = compact

    # For direct CLI/API runs (agy:*, codex:*, llm:*) without Docker BenchFlow ACP files,
    # synthesize an ACP-compatible event stream from per-seat traces so the ACP tab is populated.
    for sid_str, step_map in traces_by_seat.items():
        if acp_by_seat.get(sid_str) or not step_map:
            continue
        synth: list[dict[str, Any]] = []
        for sk in sorted(step_map.keys(), key=lambda x: int(x)):
            rec = step_map[sk]
            if rec.get("prompt"):
                synth.append(
                    {
                        "type": "user_message",
                        "text": f"[step {rec['step']}] " + str(rec["prompt"])[:1200],
                    }
                )
            if rec.get("thought"):
                synth.append(
                    {
                        "type": "agent_thought",
                        "text": f"[step {rec['step']}] " + str(rec["thought"])[:1600],
                    }
                )
            if rec.get("raw_output"):
                synth.append(
                    {
                        "type": "agent_message",
                        "text": f"[step {rec['step']}] " + str(rec["raw_output"])[:1200],
                    }
                )
            status = "error" if rec.get("error") or rec.get("timed_out") else "completed"
            synth.append(
                {
                    "type": "tool_call",
                    "kind": "pommerman_act",
                    "title": f"step {rec['step']}: act({rec.get('action')} = {rec.get('action_name')})",
                    "status": status,
                    "output": str(
                        rec.get("error")
                        or f"latency={rec.get('latency_ms')}ms tokens={rec.get('prompt_tokens',0)}+{rec.get('completion_tokens',0)}"
                    )[:600],
                }
            )
        if synth:
            acp_by_seat[sid_str] = synth

    frames: list[dict[str, Any]] = []
    death_steps: list[dict[str, Any]] = []
    timeout_steps: list[int] = []

    for idx, st in enumerate(states):
        board_list = np.asarray(st.board, dtype=int).tolist()
        danger_timers = project_danger_map_with_timers(st.board, st.bombs, st.flames)
        danger_cells: list[list[int]] = []
        h, w = danger_timers.shape
        for r in range(h):
            for c in range(w):
                val = danger_timers[r, c]
                if np.isfinite(val):
                    danger_cells.append([r, c, int(val)])

        bombs_ser = [
            {
                "r": int(b.position[0]),
                "c": int(b.position[1]),
                "life": int(b.life),
                "range": int(b.blast_strength),
                "dir": int(b.moving_direction.value) if b.moving_direction is not None else 0,
                "owner": int(b.bomber.agent_id),
            }
            for b in st.bombs
        ]
        flames_ser = [
            {
                "r": int(f.position[0]),
                "c": int(f.position[1]),
                "life": int(f.life),
            }
            for f in st.flames
        ]
        hidden_items = [
            {
                "r": int(pos[0]),
                "c": int(pos[1]),
                "item": int(item.value if hasattr(item, "value") else item),
                "label": _ITEM_SHORT.get(int(item.value if hasattr(item, "value") else item), "?"),
            }
            for pos, item in st.items.items()
        ]
        agents_ser = [
            {
                "id": int(a.agent_id),
                "r": int(a.position[0]),
                "c": int(a.position[1]),
                "alive": bool(a.is_alive),
                "ammo": int(a.ammo),
                "range": int(a.blast_strength),
                "kick": bool(a.can_kick),
            }
            for a in st.agents
        ]

        # Step entry that transitioned INTO frame `idx` (idx > 0 -> steps[idx - 1])
        step_entry = steps[idx - 1] if idx > 0 and (idx - 1) < len(steps) else None
        actions = step_entry["actions"] if step_entry else None
        radio = step_entry.get("radio") if step_entry else None
        latencies = step_entry.get("latencies_ms") if step_entry else None
        timed_out = step_entry.get("timed_out") if step_entry else None
        danger_flags = step_entry.get("danger_flags") if step_entry else None
        deaths = step_entry.get("deaths") if step_entry else []
        llm_usage = step_entry.get("llm_usage") if step_entry else None

        if deaths:
            for d in deaths:
                death_steps.append(
                    {
                        "frame": idx,
                        "agent_id": int(d.get("agent_id", 0)),
                        "cause": d.get("cause", "unknown"),
                    }
                )
        if timed_out and any(timed_out):
            timeout_steps.append(idx)

        frames.append(
            {
                "k": idx,
                "step": int(st.step_count),
                "board": board_list,
                "bombs": bombs_ser,
                "flames": flames_ser,
                "hidden_items": hidden_items,
                "danger": danger_cells,
                "agents": agents_ser,
                "actions": actions,
                "radio": radio,
                "latencies_ms": latencies,
                "timed_out": timed_out,
                "danger_flags": danger_flags,
                "deaths": deaths,
                "llm_usage": llm_usage,
            }
        )

    return {
        "schema": "pommerman-replay/1",
        "match_id": match_id or (game_log.get("manifest") or {}).get("match_id") or "pommerman_match",
        "digest_verified": bool(verify_digests),
        "config": {
            "mode": cfg.get("mode", "team"),
            "board_size": int(cfg.get("board_size", 11)),
            "max_steps": int(cfg.get("max_steps", 800)),
            "is_partially_observable": bool(cfg.get("is_partially_observable", True)),
            "agent_view_size": cfg.get("agent_view_size", 4) or 4,
            **{
                k: cfg[k]
                for k in ("rules", "hurry_up_step", "hurry_up_rings", "round_seconds")
                if cfg.get(k) is not None
            },
        },
        "seed": game_log.get("seed", 0),
        "seats": seats,
        "outcome": game_log.get("outcome") or {},
        "metrics": metrics,
        "action_names": _ACTION_NAMES,
        "death_markers": death_steps,
        "timeout_markers": timeout_steps,
        "frames": frames,
        "agent_traces": traces_by_seat,
        "benchflow_acp": acp_by_seat,
    }


_HTML_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pommerman Arena Replay</title>
<style>
:root {
  --bg: #0f172a;
  --panel: #1e293b;
  --panel-alt: #0b1220;
  --border: #334155;
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --danger: #ef4444;
  --warn: #f59e0b;
  --ok: #10b981;
  --s0: #3b82f6;
  --s1: #ef4444;
  --s2: #10b981;
  --s3: #f59e0b;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--text);
  font: 13px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
}
header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 18px;
  background: var(--panel);
  border-bottom: 1px solid var(--border);
}
.title-wrap { display: flex; flex-direction: column; gap: 3px; }
h1 { margin: 0; font-size: 17px; font-weight: 700; letter-spacing: .01em; }
.badges { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
.badge {
  display: inline-flex; align-items: center; gap: 4px;
  padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
  background: #334155; color: var(--text);
}
.badge.mode { background: #1d4ed8; }
.badge.ok { background: #065f46; color: #a7f3d0; }
.badge.win { background: #78350f; color: #fde68a; }
.badge.warn { background: #7c2d12; color: #fed7aa; }
.badge.danger { background: #7f1d1d; color: #fecaca; }

.layout {
  display: grid;
  grid-template-columns: minmax(420px, 560px) minmax(360px, 1fr);
  gap: 14px;
  max-width: 1480px;
  margin: 0 auto;
  padding: 14px 18px 24px;
}
@media (max-width: 980px) {
  .layout { grid-template-columns: 1fr; }
}
.card {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
}
.card h2 {
  margin: 0 0 8px;
  font-size: 12px;
  text-transform: uppercase;
  letter-spacing: .06em;
  color: var(--muted);
}

.board-toolbar {
  display: flex; flex-wrap: wrap; gap: 6px; align-items: center; justify-content: space-between;
  margin-bottom: 10px;
}
.seg-group { display: inline-flex; border: 1px solid var(--border); border-radius: 7px; overflow: hidden; }
.seg-btn {
  background: var(--panel-alt); color: var(--muted); border: 0; padding: 5px 9px;
  font: inherit; font-size: 12px; cursor: pointer; border-right: 1px solid var(--border);
}
.seg-btn:last-child { border-right: 0; }
.seg-btn.active { background: #2563eb; color: #fff; font-weight: 600; }
.seg-btn:hover:not(.active) { background: #1e293b; color: var(--text); }

.toggles { display: flex; gap: 10px; align-items: center; font-size: 12px; color: var(--muted); }
.toggles label { display: inline-flex; align-items: center; gap: 4px; cursor: pointer; }

.canvas-wrap {
  position: relative;
  display: flex;
  justify-content: center;
  background: var(--panel-alt);
  border-radius: 8px;
  border: 1px solid var(--border);
  padding: 8px;
}
canvas { display: block; width: 100%; max-width: 520px; height: auto; aspect-ratio: 1 / 1; }

.controls {
  margin-top: 10px;
  display: flex; flex-direction: column; gap: 8px;
}
.btn-row {
  display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
}
button.ctl, select.ctl {
  background: var(--panel-alt);
  color: var(--text);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 5px 10px;
  font: inherit;
  cursor: pointer;
}
button.ctl:hover { border-color: var(--accent); }
button.ctl.primary { background: #2563eb; border-color: #2563eb; font-weight: 600; }
.step-readout { margin-left: auto; font-family: ui-monospace, Menlo, monospace; font-size: 12px; color: var(--accent); }

.timeline-wrap { position: relative; padding: 8px 0 6px; }
.timeline-markers {
  position: relative; height: 10px; margin-bottom: 2px;
}
.t-marker {
  position: absolute; top: 0; width: 4px; height: 10px; border-radius: 2px;
  transform: translateX(-50%); cursor: pointer;
}
.t-marker.death { background: var(--danger); }
.t-marker.timeout { background: var(--warn); height: 6px; top: 4px; }
input[type="range"] { width: 100%; accent-color: var(--accent); cursor: pointer; }

.legend {
  display: flex; flex-wrap: wrap; gap: 10px; margin-top: 8px;
  font-size: 11px; color: var(--muted);
}
.legend span { display: inline-flex; align-items: center; gap: 4px; }
.swatch { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }

.roster {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
  margin-bottom: 12px;
}
.seat-card {
  background: var(--panel-alt);
  border: 2px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  cursor: pointer;
  transition: border-color .12s ease;
}
.seat-card.selected { border-color: var(--accent); background: #132038; }
.seat-card.dead { opacity: 0.62; }
.seat-head { display: flex; align-items: center; gap: 6px; margin-bottom: 4px; }
.seat-dot { width: 11px; height: 11px; border-radius: 50%; flex: 0 0 auto; }
.seat-name { font-weight: 700; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.seat-stats {
  display: flex; flex-wrap: wrap; gap: 6px;
  font-size: 11px; color: var(--muted);
  font-family: ui-monospace, Menlo, monospace;
}
.seat-action-line {
  margin-top: 4px;
  font-size: 11px;
  display: flex; flex-wrap: wrap; gap: 6px; align-items: center;
}
.pill {
  padding: 1px 6px; border-radius: 4px; font-size: 10px; font-weight: 600;
  background: #334155; color: var(--text);
}
.pill.danger { background: #991b1b; color: #fecaca; }
.pill.timeout { background: #92400e; color: #fde68a; }
.pill.radio { background: #0e7490; color: #cffafe; }
.pill.dead { background: #475569; color: #cbd5e1; }
.pill.alive { background: #065f46; color: #a7f3d0; }

.tabs { display: flex; gap: 6px; border-bottom: 1px solid var(--border); margin-bottom: 10px; padding-bottom: 6px; }
.tab {
  background: transparent; color: var(--muted); border: 1px solid transparent;
  padding: 4px 10px; border-radius: 6px; cursor: pointer; font: inherit; font-size: 12px; font-weight: 600;
}
.tab.active { background: var(--panel-alt); color: var(--accent); border-color: var(--border); }

.trace-body { max-height: 460px; overflow-y: auto; padding-right: 4px; }
.trace-section { margin-bottom: 10px; }
.trace-label { font-size: 11px; font-weight: 700; color: var(--muted); text-transform: uppercase; margin-bottom: 4px; }
pre.code {
  margin: 0;
  padding: 8px 10px;
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-radius: 6px;
  font: 11.5px/1.4 ui-monospace, Menlo, Consolas, monospace;
  white-space: pre-wrap;
  word-break: break-word;
  color: #e2e8f0;
}
pre.thought { border-left: 3px solid var(--accent); color: #bae6fd; }
pre.err { border-left: 3px solid var(--danger); color: #fecaca; }

.step-row {
  display: flex; align-items: center; gap: 8px;
  padding: 5px 8px; border-bottom: 1px solid #1e293b;
  cursor: pointer; font-size: 12px; font-family: ui-monospace, Menlo, monospace;
}
.step-row:hover { background: #1e293b; }
.step-row.current { background: #1d4ed844; border-left: 3px solid var(--accent); }

.event-banner {
  margin-top: 8px; padding: 6px 10px; border-radius: 6px;
  background: #7f1d1d44; border: 1px solid #991b1b; color: #fecaca;
  font-size: 12px;
}

table.metrics {
  width: 100%; border-collapse: collapse; font-size: 12px;
  font-family: ui-monospace, Menlo, monospace;
}
table.metrics th, table.metrics td {
  padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left;
}
table.metrics th { color: var(--muted); font-size: 11px; text-transform: uppercase; }
.kbd-help { font-size: 11px; color: var(--muted); margin-top: 6px; }
kbd {
  background: var(--panel-alt); border: 1px solid var(--border);
  border-radius: 4px; padding: 1px 5px; font-size: 10px;
}
</style>
</head>
<body>
<header>
  <div class="title-wrap">
    <h1 id="matchTitle">Pommerman Arena Replay</h1>
    <div class="badges" id="headerBadges"></div>
  </div>
  <div class="badges" id="outcomeBadges"></div>
</header>

<div class="layout">
  <div class="left-col">
    <div class="card">
      <div class="board-toolbar">
        <div class="seg-group" id="perspectiveBar">
          <button class="seg-btn active" data-view="god">God View</button>
          <button class="seg-btn" data-view="0">P1</button>
          <button class="seg-btn" data-view="1">P2</button>
          <button class="seg-btn" data-view="2">P3</button>
          <button class="seg-btn" data-view="3">P4</button>
        </div>
        <div class="toggles">
          <label><input type="checkbox" id="toggleDanger" checked> Danger Blast</label>
          <label><input type="checkbox" id="toggleHidden" checked> Hidden Items</label>
        </div>
      </div>

      <div class="canvas-wrap">
        <canvas id="boardCanvas" width="550" height="550"></canvas>
      </div>

      <div id="eventBanner"></div>

      <div class="controls">
        <div class="timeline-wrap">
          <div class="timeline-markers" id="timelineMarkers"></div>
          <input type="range" id="scrubber" min="0" max="0" value="0">
        </div>
        <div class="btn-row">
          <button class="ctl" id="btnStart" title="Home">|&lt;</button>
          <button class="ctl" id="btnPrev" title="Left Arrow">&lt; Step</button>
          <button class="ctl primary" id="btnPlay" title="Space">Play</button>
          <button class="ctl" id="btnNext" title="Right Arrow">Step &gt;</button>
          <button class="ctl" id="btnEnd" title="End">&gt;|</button>
          <select class="ctl" id="speedSel" title="Playback Speed">
            <option value="0.5">0.5x</option>
            <option value="1" selected>1x</option>
            <option value="2">2x</option>
            <option value="4">4x</option>
            <option value="8">8x</option>
          </select>
          <span class="step-readout" id="stepReadout">Step 0 / 0</span>
        </div>
        <div class="legend">
          <span><i class="swatch" style="background:#475569"></i>Rigid</span>
          <span><i class="swatch" style="background:#92400e"></i>Wood</span>
          <span><i class="swatch" style="background:#0f172a;border:1px solid #f8fafc"></i>Bomb (fuse)</span>
          <span><i class="swatch" style="background:#f97316"></i>Flame</span>
          <span><i class="swatch" style="background:#06b6d4"></i>+B Ammo</span>
          <span><i class="swatch" style="background:#eab308"></i>+R Range</span>
          <span><i class="swatch" style="background:#22c55e"></i>K Kick</span>
          <span><i class="swatch" style="background:rgba(239,68,68,.45)"></i>Blast Danger</span>
        </div>
        <div class="kbd-help">
          Shortcuts: <kbd>Space</kbd> Play/Pause &middot; <kbd>&larr;</kbd>/<kbd>&rarr;</kbd> Step &middot;
          <kbd>Home</kbd>/<kbd>End</kbd> Jump &middot; <kbd>D</kbd> Danger &middot; <kbd>0</kbd>-<kbd>4</kbd> View
        </div>
      </div>
    </div>
  </div>

  <div class="right-col">
    <div class="card" style="margin-bottom:14px">
      <h2>Seats &amp; Live Telemetry (Click a seat to inspect its trace)</h2>
      <div class="roster" id="roster"></div>

      <div class="tabs" id="traceTabs">
        <button class="tab active" data-tab="step">Step Trace</button>
        <button class="tab" data-tab="full">All Steps</button>
        <button class="tab" data-tab="acp">BenchFlow ACP</button>
        <button class="tab" data-tab="metrics">Match Metrics</button>
      </div>

      <div class="trace-body" id="tracePanel"></div>
    </div>
  </div>
</div>

<script id="replay-data" type="application/json">__DATA__</script>
<script>
__SUPER_BOMBERMAN_GFX__
(function() {
  const DATA = JSON.parse(document.getElementById("replay-data").textContent);
  const FRAMES = DATA.frames || [];
  const N = FRAMES.length;
  const BOARD_SIZE = DATA.config.board_size || 11;
  const VIEW_SIZE = DATA.config.agent_view_size || 4;
  const IS_TEAM = DATA.config.mode === "team" || DATA.config.mode === "team_radio";
  const IS_RADIO = DATA.config.mode === "team_radio";
  const SEAT_COLORS = ["#3b82f6", "#ef4444", "#10b981", "#f59e0b"];
  const ACTION_NAMES = DATA.action_names || {"0":"Stop","1":"Up","2":"Down","3":"Left","4":"Right","5":"Bomb"};

  let curFrame = 0;
  let viewMode = "god";
  let selectedSeat = 0;
  let activeTab = "step";
  let playing = false;
  let timerId = null;

  const $ = id => document.getElementById(id);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));

  const canvas = $("boardCanvas");
  const ctx = canvas.getContext("2d");
  const scrubber = $("scrubber");
  scrubber.max = Math.max(0, N - 1);

  // Header
  $("matchTitle").textContent = `Pommerman Arena — ${DATA.match_id}`;
  const hb = $("headerBadges");
  hb.innerHTML = [
    `<span class="badge mode">${esc(DATA.config.mode.toUpperCase())}</span>`,
    `<span class="badge">Seed ${esc(DATA.seed)}</span>`,
    `<span class="badge">${Math.max(0, N - 1)} steps</span>`,
    DATA.digest_verified ? `<span class="badge ok">Digests Verified</span>` : ""
  ].join("");

  const out = DATA.outcome || {};
  const winners = out.winners || [];
  let winText = out.result || "Incomplete";
  if (out.result === "Win" && winners.length) {
    if (IS_TEAM) {
      const tid = (winners.includes(0) || winners.includes(2)) ? 0 : 1;
      winText = `Team ${tid} Wins (Seats ${winners.join(", ")})`;
    } else {
      winText = `Winner: ${winners.map(w => "P" + (w + 1)).join(", ")} (${DATA.seats[winners[0]] || ""})`;
    }
  }
  $("outcomeBadges").innerHTML = `<span class="badge win">${esc(winText)}</span>`;

  // Timeline markers
  function renderMarkers() {
    const el = $("timelineMarkers");
    if (N <= 1) { el.innerHTML = ""; return; }
    const html = [];
    (DATA.death_markers || []).forEach(dm => {
      const pct = (dm.frame / (N - 1)) * 100;
      html.push(`<div class="t-marker death" style="left:${pct}%" title="Step ${dm.frame}: P${dm.agent_id + 1} died (${esc(dm.cause)})" data-frame="${dm.frame}"></div>`);
    });
    (DATA.timeout_markers || []).forEach(tf => {
      const pct = (tf / (N - 1)) * 100;
      html.push(`<div class="t-marker timeout" style="left:${pct}%" title="Step ${tf}: Timeout" data-frame="${tf}"></div>`);
    });
    el.innerHTML = html.join("");
    el.querySelectorAll(".t-marker").forEach(m => {
      m.onclick = () => { stopPlay(); setFrame(Number(m.dataset.frame)); };
    });
  }
  renderMarkers();

  // Compute facing directions per frame for Bomberman eyes
  const facingByFrame = [];
  {
    let cur = [2, 2, 1, 1];
    for (let k = 0; k < N; k++) {
      const f = DATA.frames[k];
      if (f && f.actions) {
        cur = cur.map((d, i) => (f.actions[i] >= 1 && f.actions[i] <= 4) ? f.actions[i] : d);
      }
      facingByFrame.push([...cur]);
    }
  }

  function drawBoard(frame, nowMs = performance.now()) {
    const povSeat = viewMode === "god" ? null : Number(viewMode);
    const showDanger = $("toggleDanger").checked;
    const showHidden = $("toggleHidden").checked && viewMode === "god";
    const isEnd = curFrame === N - 1;
    renderSuperBombermanBoard(ctx, canvas, frame, DATA.config, nowMs, {
      povSeat,
      showCoords: true,
      showDanger,
      showHidden,
      showHints: false,
      hints: [],
      humanSeat: null,
      selectedSeat,
      lastDir: facingByFrame[curFrame] || [2, 2, 1, 1],
      winners: isEnd ? winners : [],
      hoverCell: null,
    });
  }

  function renderRoster(frame) {
    const el = $("roster");
    const html = frame.agents.map(a => {
      const i = a.id;
      const spec = DATA.seats[i] || `seat-${i}`;
      const teamLabel = IS_TEAM ? (i % 2 === 0 ? "T0" : "T1") : "FFA";
      const actCode = frame.actions ? frame.actions[i] : null;
      const actName = actCode != null ? (ACTION_NAMES[String(actCode)] || String(actCode)) : "—";
      const lat = frame.latencies_ms ? frame.latencies_ms[i] : null;
      const tout = frame.timed_out ? frame.timed_out[i] : false;
      const dng = frame.danger_flags ? frame.danger_flags[i] : false;
      const rad = (IS_RADIO && frame.radio && frame.radio[i]) ? `[${frame.radio[i].join(",")}]` : null;

      return `
        <div class="seat-card ${i === selectedSeat ? "selected" : ""} ${a.alive ? "" : "dead"}" data-seat="${i}">
          <div class="seat-head">
            <span class="seat-dot" style="background:${SEAT_COLORS[i]}"></span>
            <span class="seat-name">P${i + 1} (${teamLabel}): ${esc(spec)}</span>
          </div>
          <div class="seat-stats">
            <span>pos=(${a.r},${a.c})</span>
            <span>ammo=${a.ammo}</span>
            <span>rng=${a.range}</span>
            <span>kick=${a.kick ? "Y" : "N"}</span>
          </div>
          <div class="seat-action-line">
            <span class="pill ${a.alive ? "alive" : "dead"}">${a.alive ? "ALIVE" : "DEAD"}</span>
            <span class="pill">Act: ${esc(actName)}</span>
            ${lat != null ? `<span class="pill">${lat.toFixed(1)}ms</span>` : ""}
            ${rad ? `<span class="pill radio">Radio ${esc(rad)}</span>` : ""}
            ${dng ? `<span class="pill danger">DANGER</span>` : ""}
            ${tout ? `<span class="pill timeout">TIMEOUT</span>` : ""}
          </div>
        </div>
      `;
    }).join("");
    el.innerHTML = html;
    el.querySelectorAll(".seat-card").forEach(card => {
      card.onclick = () => { selectedSeat = Number(card.dataset.seat); render(); };
    });
  }

  function renderTracePanel(frame) {
    const el = $("tracePanel");
    const skey = String(selectedSeat);
    const seatSpec = DATA.seats[selectedSeat] || `seat-${selectedSeat}`;
    const seatTraces = (DATA.agent_traces || {})[skey] || {};

    if (activeTab === "metrics") {
      const m = DATA.metrics || {};
      const rows = (m.per_seat || []).map(s => `
        <tr>
          <td><span class="seat-dot" style="display:inline-block;vertical-align:middle;background:${SEAT_COLORS[s.seat_id]}"></span> P${s.seat_id + 1} ${esc(s.spec)}</td>
          <td>${s.win}/${s.draw}/${s.loss}</td>
          <td>${s.self_kills}/${s.deaths} (${(s.self_kill_rate*100).toFixed(0)}%)</td>
          <td>${(s.danger_cell_occupancy*100).toFixed(1)}%</td>
          <td>${s.timeouts}</td>
          <td>${(s.mean_latency_ms||0).toFixed(1)}ms</td>
          <td>${s.prompt_tokens+s.completion_tokens} ($${(s.cost_usd||0).toFixed(4)})</td>
        </tr>
      `).join("");
      const causeRows = (m.per_seat || []).map(s => {
        const dc = s.death_causes || {};
        return `<tr><td>P${s.seat_id + 1}</td><td>${dc.self_bomb||0}</td><td>${dc.teammate_bomb||0}</td><td>${dc.enemy_bomb||0}</td><td>${dc.walked_into_flame||0}</td></tr>`;
      }).join("");
      el.innerHTML = `
        <div class="trace-section">
          <div class="trace-label">Per-Seat Match Summary</div>
          <table class="metrics">
            <thead><tr><th>Seat</th><th>W/D/L</th><th>Self-Kill</th><th>Danger</th><th>T/O</th><th>Latency</th><th>Tokens/Cost</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
        <div class="trace-section">
          <div class="trace-label">Death Error Taxonomy</div>
          <table class="metrics">
            <thead><tr><th>Seat</th><th>Self Bomb</th><th>Teammate Bomb</th><th>Enemy Bomb</th><th>Walked Into Flame</th></tr></thead>
            <tbody>${causeRows}</tbody>
          </table>
        </div>
      `;
      return;
    }

    if (activeTab === "acp") {
      const acp = (DATA.benchflow_acp || {})[skey] || [];
      if (!acp.length) {
        el.innerHTML = `<div class="trace-section"><pre class="code">No BenchFlow ACP trajectory recorded for P${selectedSeat + 1} (${esc(seatSpec)}).</pre></div>`;
        return;
      }
      el.innerHTML = acp.map((ev, idx) => {
        if (ev.type === "tool_call") {
          return `<div class="trace-section">
            <div class="trace-label">#${idx+1} Tool Call (${esc(ev.kind)} &middot; ${esc(ev.status)})</div>
            <pre class="code">${esc(ev.title)}${ev.output ? "\n--- output ---\n" + esc(ev.output) : ""}</pre>
          </div>`;
        }
        const cls = ev.type === "agent_thought" ? "code thought" : "code";
        return `<div class="trace-section">
          <div class="trace-label">#${idx+1} ${esc(ev.type)}</div>
          <pre class="${cls}">${esc(ev.text)}</pre>
        </div>`;
      }).join("");
      return;
    }

    if (activeTab === "full") {
      const rows = [];
      for (let k = 1; k < N; k++) {
        const f = FRAMES[k];
        const act = f.actions ? ACTION_NAMES[String(f.actions[selectedSeat])] : "—";
        const lat = f.latencies_ms ? `${f.latencies_ms[selectedSeat].toFixed(1)}ms` : "";
        const rec = seatTraces[String(k - 1)] || {};
        const note = rec.thought ? ` | ${rec.thought.slice(0, 60)}` : (rec.error ? ` | ERR: ${rec.error.slice(0, 50)}` : "");
        const dng = f.danger_flags && f.danger_flags[selectedSeat] ? " [DANGER]" : "";
        const tout = f.timed_out && f.timed_out[selectedSeat] ? " [TIMEOUT]" : "";
        rows.push(`<div class="step-row ${k === curFrame ? "current" : ""}" data-frame="${k}">
          <span>#${k}</span><b>${esc(act)}</b><span>${lat}</span><span>${esc(dng + tout + note)}</span>
        </div>`);
      }
      el.innerHTML = rows.join("") || `<pre class="code">No steps recorded.</pre>`;
      el.querySelectorAll(".step-row").forEach(r => {
        r.onclick = () => { stopPlay(); setFrame(Number(r.dataset.frame)); };
      });
      return;
    }

    // Default tab: "step"
    if (curFrame === 0) {
      el.innerHTML = `<pre class="code">Initial board state (Step 0). Advance to Step 1+ to inspect P${selectedSeat + 1} (${esc(seatSpec)}) decisions and model traces.</pre>`;
      return;
    }
    const traceKey = String(curFrame - 1);
    const rec = seatTraces[traceKey];
    const actCode = frame.actions ? frame.actions[selectedSeat] : null;
    const actName = actCode != null ? (ACTION_NAMES[String(actCode)] || String(actCode)) : "—";
    const lat = frame.latencies_ms ? frame.latencies_ms[selectedSeat] : 0;
    const tout = frame.timed_out ? frame.timed_out[selectedSeat] : false;
    const dng = frame.danger_flags ? frame.danger_flags[selectedSeat] : false;
    const parts = [];

    parts.push(`<div class="trace-section">
      <div class="trace-label">P${selectedSeat + 1} (${esc(seatSpec)}) &mdash; Action for Step ${curFrame}</div>
      <pre class="code">Action: ${esc(actName)} (${actCode}) | Latency: ${lat.toFixed(2)} ms | Danger: ${dng} | Timeout: ${tout}${
        rec && (rec.prompt_tokens || rec.completion_tokens)
          ? `\nTokens: prompt=${rec.prompt_tokens} completion=${rec.completion_tokens} thinking=${rec.thinking_tokens||0} | Cost: $${(rec.cost_usd||0).toFixed(6)}`
          : ""
      }</pre>
    </div>`);

    if (rec && rec.thought) {
      parts.push(`<div class="trace-section"><div class="trace-label">Agent Thought / Reasoning</div><pre class="code thought">${esc(rec.thought)}</pre></div>`);
    }
    if (rec && rec.raw_output) {
      parts.push(`<div class="trace-section"><div class="trace-label">Raw Model Output</div><pre class="code">${esc(rec.raw_output)}</pre></div>`);
    }
    if (rec && rec.error) {
      parts.push(`<div class="trace-section"><div class="trace-label">Error / Fallback</div><pre class="code err">${esc(rec.error)}</pre></div>`);
    }
    if (rec && rec.retries && rec.retries.length) {
      parts.push(`<div class="trace-section"><div class="trace-label">Retry History (${rec.retries.length})</div><pre class="code err">${esc(JSON.stringify(rec.retries, null, 2))}</pre></div>`);
    }
    if (rec && (rec.prompt || rec.obs_ascii)) {
      parts.push(`<details class="trace-section"><summary class="trace-label" style="cursor:pointer">Prompt / Observation Sent to P${selectedSeat + 1}</summary><pre class="code" style="margin-top:4px">${esc(rec.prompt || rec.obs_ascii)}</pre></details>`);
    }
    el.innerHTML = parts.join("");
  }

  function render() {
    if (!N) return;
    const frame = FRAMES[curFrame];
    scrubber.value = curFrame;
    const clockTxt = roundClockLabel(DATA.config, frame.step);
    $("stepReadout").textContent = `${clockTxt ? clockTxt + " · " : ""}Step ${frame.step} / ${Math.max(0, N - 1)}`;

    const eb = $("eventBanner");
    if (frame.deaths && frame.deaths.length) {
      eb.innerHTML = `<div class="event-banner">${frame.deaths.map(d =>
        `Elimination at step ${frame.step}: <b>P${d.agent_id + 1}</b> (${esc(DATA.seats[d.agent_id]||"")}) &mdash; cause: <code>${esc(d.cause)}</code>`
      ).join("<br>")}</div>`;
    } else {
      eb.innerHTML = "";
    }

    drawBoard(frame);
    renderRoster(frame);
    renderTracePanel(frame);
  }

  function setFrame(k) {
    curFrame = Math.max(0, Math.min(N - 1, k));
    render();
  }

  function stopPlay() {
    playing = false;
    if (timerId !== null) { clearInterval(timerId); timerId = null; }
    $("btnPlay").textContent = "Play";
  }

  function startPlay() {
    if (curFrame >= N - 1) curFrame = 0;
    playing = true;
    $("btnPlay").textContent = "Pause";
    const speed = Number($("speedSel").value) || 1;
    const ms = Math.max(40, Math.round(350 / speed));
    if (timerId !== null) clearInterval(timerId);
    timerId = setInterval(() => {
      if (curFrame >= N - 1) { stopPlay(); return; }
      setFrame(curFrame + 1);
    }, ms);
  }

  // Event bindings
  scrubber.oninput = () => { stopPlay(); setFrame(Number(scrubber.value)); };
  $("btnStart").onclick = () => { stopPlay(); setFrame(0); };
  $("btnEnd").onclick = () => { stopPlay(); setFrame(N - 1); };
  $("btnPrev").onclick = () => { stopPlay(); setFrame(curFrame - 1); };
  $("btnNext").onclick = () => { stopPlay(); setFrame(curFrame + 1); };
  $("btnPlay").onclick = () => { playing ? stopPlay() : startPlay(); };
  $("speedSel").onchange = () => { if (playing) startPlay(); };
  $("toggleDanger").onchange = render;
  $("toggleHidden").onchange = render;

  $("perspectiveBar").querySelectorAll(".seg-btn").forEach(btn => {
    btn.onclick = () => {
      $("perspectiveBar").querySelectorAll(".seg-btn").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      viewMode = btn.dataset.view;
      if (viewMode !== "god") selectedSeat = Number(viewMode);
      render();
    };
  });

  $("traceTabs").querySelectorAll(".tab").forEach(btn => {
    btn.onclick = () => {
      $("traceTabs").querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      activeTab = btn.dataset.tab;
      render();
    };
  });

  document.addEventListener("keydown", e => {
    if (e.target && ["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName)) return;
    if (e.code === "Space") { e.preventDefault(); playing ? stopPlay() : startPlay(); }
    else if (e.code === "ArrowLeft") { e.preventDefault(); stopPlay(); setFrame(curFrame - 1); }
    else if (e.code === "ArrowRight") { e.preventDefault(); stopPlay(); setFrame(curFrame + 1); }
    else if (e.code === "Home") { e.preventDefault(); stopPlay(); setFrame(0); }
    else if (e.code === "End") { e.preventDefault(); stopPlay(); setFrame(N - 1); }
    else if (e.key === "d" || e.key === "D") { $("toggleDanger").checked = !$("toggleDanger").checked; render(); }
    else if (e.key === "h" || e.key === "H") { $("toggleHidden").checked = !$("toggleHidden").checked; render(); }
    else if (["0","1","2","3","4"].includes(e.key)) {
      const target = e.key === "0" ? "god" : String(Number(e.key) - 1);
      const b = $("perspectiveBar").querySelector(`[data-view="${target}"]`);
      if (b) b.click();
    }
  });

  render();
  function animLoop(now) {
    drawBoard(DATA.frames[curFrame], now);
    requestAnimationFrame(animLoop);
  }
  requestAnimationFrame(animLoop);
})();
</script>
</body>
</html>
"""


def render_replay_html(
    game_log: dict[str, Any],
    *,
    agent_traces: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    benchflow_acp: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    match_id: str | None = None,
    verify_digests: bool = True,
) -> str:
    """Render a self-contained HTML5 experience replay string."""
    payload = build_replay_payload(
        game_log,
        agent_traces=agent_traces,
        benchflow_acp=benchflow_acp,
        match_id=match_id,
        verify_digests=verify_digests,
    )
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    return (
        _HTML_TEMPLATE
        .replace("__DATA__", encoded)
        .replace("__SUPER_BOMBERMAN_GFX__", SUPER_BOMBERMAN_RENDERER_JS)
    )


def write_replay_html(
    game_log: dict[str, Any],
    out_path: str | Path,
    *,
    agent_traces: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    benchflow_acp: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    match_id: str | None = None,
    verify_digests: bool = True,
) -> Path:
    html_str = render_replay_html(
        game_log,
        agent_traces=agent_traces,
        benchflow_acp=benchflow_acp,
        match_id=match_id,
        verify_digests=verify_digests,
    )
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(html_str, encoding="utf-8")
    return p


def _serve_file(html_path: Path, host: str, port: int) -> None:
    handler = partial(http.server.SimpleHTTPRequestHandler, directory=str(html_path.parent))
    with http.server.ThreadingHTTPServer((host, port), handler) as httpd:
        actual_port = httpd.server_address[1]
        print(f"Serving replay at http://{host}:{actual_port}/{html_path.name} (Ctrl+C to stop)")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pommerman-replay",
        description="Generate a self-contained HTML5 experience replay webpage for a Pommerman match.",
    )
    ap.add_argument(
        "input",
        help="Path to a match archive dir, match_trace.json, game_log.json, BenchFlow rollout dir, or .jsonl log.",
    )
    ap.add_argument("--out", default=None, help="Output HTML path (default: <input>/replay.html or <input>.html)")
    ap.add_argument("--episode", type=int, default=0, help="Episode index when reading a multi-game .jsonl file.")
    ap.add_argument("--no-verify", action="store_true", help="Skip digest verification during replay.")
    ap.add_argument("--serve", action="store_true", help="Start a local HTTP server to view the replay in a browser.")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    args = ap.parse_args(argv)

    loaded = load_match_archive(args.input, episode=args.episode)
    in_p = Path(args.input)
    if args.out:
        out_p = Path(args.out)
    elif in_p.is_dir():
        out_p = in_p / "replay.html"
    else:
        out_p = in_p.with_suffix(".html")

    write_replay_html(
        loaded["game_log"],
        out_p,
        agent_traces=loaded["agent_traces"] or None,
        benchflow_acp=loaded["benchflow_acp"] or None,
        match_id=loaded["match_id"],
        verify_digests=not args.no_verify,
    )
    print(f"Wrote Pommerman replay viewer to {out_p}")
    if args.serve:
        _serve_file(out_p, args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
