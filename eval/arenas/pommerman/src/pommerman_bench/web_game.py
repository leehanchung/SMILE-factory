"""Interactive Pommerman Web Game & Live Arena Viewer (`pommerman-web`).

Serves a gorgeous, zero-CDN HTML5 Canvas web application where you can:
  1. Play Pommerman directly in your browser against bots (WASD/Arrows + Space,
     Turn-Based or Real-Time pacing, FFA / Team 2v2 / TeamRadio 2v2, with
     optional blast-danger projection & move-safety hints).
  2. Spectate live matches of up to 4 bots/models competing simultaneously,
     with live telemetry, combat event feed, hover cell inspector, fog-of-war
     POV switching, and instant step-by-step scrubbing.
  3. Browse and watch saved match archives / JSONL replays (including per-agent
     LLM thoughts and BenchFlow ACP trajectories), and download any played or
     watched game as a standalone offline `replay.html`.

Usage:
    pommerman-web
    pommerman-web --mode team --human-seat 0 --seats human,simple,simple,simple --port 8765
    pommerman-web --spectate --seats simple,simple,random,random --open
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import http.server
import json
from pathlib import Path
import threading
import time
from typing import Any, Sequence
from urllib.parse import parse_qs, urlparse
import webbrowser

import numpy as np

from .core import Action, GameType, Item, PommermanConfig, PommermanEnv
from .core.forward_model import forward
from .core.round_rules import DEFAULT_ROUND_STEPS
from .metrics import (
    compute_game_metrics,
    project_danger_cells,
    project_danger_map_with_timers,
)
from .replay import build_replay_payload, render_replay_html
from .seats import make_seat
from .seats.protocol import Seat, SeatAction
from .super_bomberman_gfx import SUPER_BOMBERMAN_RENDERER_JS
from .traces import load_match_archive, save_match_archive

_ACTION_NAMES = {a.value: a.name for a in Action}
_ITEM_LABELS = {
    Item.ExtraBomb.value: "+B",
    Item.IncrRange.value: "+R",
    Item.Kick.value: "K",
}
_ITEM_FULL = {
    Item.ExtraBomb.value: "Extra Bomb (+1 Ammo)",
    Item.IncrRange.value: "Increase Blast Range (+1)",
    Item.Kick.value: "Can Kick Bombs",
}
_POWERUP_VALUES = {
    Item.ExtraBomb.value,
    Item.IncrRange.value,
    Item.Kick.value,
}


def _agent_team(mode: str, agent_id: int) -> int | None:
    if mode in ("team", "team_radio"):
        return 0 if agent_id in (0, 2) else 1
    return None


def _compute_move_hints(env: PommermanEnv, seat_id: int) -> list[dict[str, Any]]:
    """Compute per-action legality and next-step danger projection for a human seat."""
    st = env.get_state()
    if seat_id < 0 or seat_id >= len(st.agents) or not st.agents[seat_id].is_alive:
        return []

    agent = st.agents[seat_id]
    r0, c0 = int(agent.position[0]), int(agent.position[1])
    board = st.board
    h, w = board.shape
    danger_now = project_danger_map_with_timers(board, st.bombs, st.flames)

    # Preview 1-step forward danger assuming other agents stop (fast tactical hint)
    hints: list[dict[str, Any]] = []
    deltas = {
        Action.Stop.value: (0, 0),
        Action.Up.value: (-1, 0),
        Action.Down.value: (1, 0),
        Action.Left.value: (0, -1),
        Action.Right.value: (0, 1),
        Action.Bomb.value: (0, 0),
    }
    bomb_positions = {(int(b.position[0]), int(b.position[1])) for b in st.bombs}

    for act in range(6):
        dr, dc = deltas[act]
        nr, nc = r0 + dr, c0 + dc
        valid = True
        note = ""
        if act == Action.Bomb.value:
            if agent.ammo <= 0:
                valid = False
                note = "No ammo"
            elif (r0, c0) in bomb_positions:
                valid = False
                note = "Bomb already here"
            else:
                note = f"Drop bomb (range {agent.blast_strength})"
        elif act != Action.Stop.value:
            if not (0 <= nr < h and 0 <= nc < w):
                valid = False
                note = "Out of bounds"
            else:
                tile = int(board[nr, nc])
                if tile in (Item.Rigid.value, Item.Wood.value):
                    valid = False
                    note = "Blocked"
                elif tile == Item.Bomb.value and not agent.can_kick:
                    valid = False
                    note = "Bomb (no kick)"
                elif tile == Item.Bomb.value and agent.can_kick:
                    note = "Kick bomb"
                elif tile == Item.Flames.value:
                    note = "Lethal flame!"
                elif tile in _POWERUP_VALUES:
                    note = _ITEM_FULL.get(tile, "Power-up")

        # Project danger at landing cell after simulating this move
        danger_eta: int | None = None
        if valid:
            actions = [0, 0, 0, 0]
            actions[seat_id] = act
            nxt_st, _, _, _, _ = forward(st, actions)
            nxt_agent = nxt_st.agents[seat_id]
            if not nxt_agent.is_alive:
                danger_eta = 0
            else:
                nxt_danger = project_danger_map_with_timers(
                    nxt_st.board, nxt_st.bombs, nxt_st.flames
                )
                ar, ac = int(nxt_agent.position[0]), int(nxt_agent.position[1])
                v = nxt_danger[ar, ac]
                if np.isfinite(v):
                    danger_eta = int(v)
        else:
            v0 = danger_now[r0, c0]
            if np.isfinite(v0):
                danger_eta = int(v0)

        hints.append(
            {
                "action": act,
                "name": _ACTION_NAMES[act],
                "valid": valid,
                "target": [nr if 0 <= nr < h else r0, nc if 0 <= nc < w else c0],
                "danger_eta": danger_eta,
                "note": note,
            }
        )
    return hints


def _serialize_state_frame(
    st: Any,
    *,
    frame_idx: int,
    mode: str,
    seat_stats: list[dict[str, Any]],
    actions: list[int] | None = None,
    radio: list[list[int] | None] | None = None,
    latencies_ms: list[float] | None = None,
    timed_out: list[bool] | None = None,
    danger_flags: list[bool] | None = None,
    deaths: list[dict[str, Any]] | None = None,
    events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Serialize one `GameState` plus telemetry & combat events for the browser UI."""
    board = np.asarray(st.board, dtype=int)
    danger_timers = project_danger_map_with_timers(board, st.bombs, st.flames)
    h, w = danger_timers.shape
    danger_cells: list[list[int]] = []
    for r in range(h):
        for c in range(w):
            v = danger_timers[r, c]
            if np.isfinite(v):
                danger_cells.append([r, c, int(v)])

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
            "label": _ITEM_LABELS.get(int(item.value if hasattr(item, "value") else item), "?"),
        }
        for pos, item in st.items.items()
    ]
    agents_ser = []
    for a in st.agents:
        aid = int(a.agent_id)
        stat = seat_stats[aid]
        ar, ac = int(a.position[0]), int(a.position[1])
        cur_danger = danger_timers[ar, ac] if a.is_alive else np.inf
        agents_ser.append(
            {
                "id": aid,
                "r": ar,
                "c": ac,
                "alive": bool(a.is_alive),
                "ammo": int(a.ammo),
                "max_ammo": int(stat["max_ammo"]),
                "range": int(a.blast_strength),
                "kick": bool(a.can_kick),
                "team": _agent_team(mode, aid),
                "danger_eta": int(cur_danger) if np.isfinite(cur_danger) else None,
                "kills": int(stat["kills"]),
                "wood_destroyed": int(stat["wood_destroyed"]),
                "powerups": int(stat["powerups"]),
                "bombs_placed": int(stat["bombs_placed"]),
                "danger_steps": int(stat["danger_steps"]),
                "alive_steps": int(stat["alive_steps"]),
                "death_cause": stat["death_cause"],
                "death_step": stat["death_step"],
            }
        )

    wood_count = int(np.sum(board == Item.Wood.value))
    powerup_count = int(
        np.sum(
            (board == Item.ExtraBomb.value)
            | (board == Item.IncrRange.value)
            | (board == Item.Kick.value)
        )
    )
    return {
        "k": frame_idx,
        "step": int(st.step_count),
        "board": board.tolist(),
        "bombs": bombs_ser,
        "flames": flames_ser,
        "hidden_items": hidden_items,
        "danger": danger_cells,
        "agents": agents_ser,
        "actions": actions,
        "radio": radio,
        "latencies_ms": latencies_ms,
        "timed_out": timed_out,
        "danger_flags": danger_flags,
        "deaths": deaths or [],
        "events": events or [],
        "stats": {
            "wood": wood_count,
            "bombs": len(bombs_ser),
            "flames": len(flames_ser),
            "powerups": powerup_count,
            "hidden_items": len(hidden_items),
            "alive": sum(1 for a in agents_ser if a["alive"]),
        },
    }


def _extract_step_events(
    prev_st: Any,
    next_st: Any,
    actions: list[int],
    radio: list[list[int] | None],
    deaths: list[dict[str, Any]],
    seat_stats: list[dict[str, Any]],
    step_num: int,
) -> list[dict[str, Any]]:
    """Diff two consecutive `GameState` snapshots into human-readable tactical events."""
    events: list[dict[str, Any]] = []
    prev_board = np.asarray(prev_st.board, dtype=int)
    next_board = np.asarray(next_st.board, dtype=int)

    # Track per-seat ammo / stats / powerups / bombs
    prev_bombs_count = len(prev_st.bombs)
    next_bombs_count = len(next_st.bombs)
    exploded = max(0, prev_bombs_count - next_bombs_count)
    # Count newly dropped bombs
    for aid in range(4):
        pa = prev_st.agents[aid]
        na = next_st.agents[aid]
        if pa.is_alive:
            seat_stats[aid]["alive_steps"] += 1
        if pa.is_alive and actions[aid] == Action.Bomb.value and na.ammo < pa.ammo:
            seat_stats[aid]["bombs_placed"] += 1
        # Power-up pickups (detected via stat increase or landing on power-up tile)
        if pa.is_alive and na.is_alive:
            nr, nc = int(na.position[0]), int(na.position[1])
            prev_tile = int(prev_board[nr, nc])
            if prev_tile in _POWERUP_VALUES and (nr, nc) != (int(pa.position[0]), int(pa.position[1])):
                seat_stats[aid]["powerups"] += 1
                if prev_tile == Item.ExtraBomb.value:
                    seat_stats[aid]["max_ammo"] += 1
                events.append(
                    {
                        "step": step_num,
                        "kind": "powerup",
                        "seat": aid,
                        "text": f"Seat {aid} picked up {_ITEM_FULL.get(prev_tile, 'power-up')} at ({nr},{nc})",
                    }
                )
        # Kick detection: bomb gained a moving_direction
        for nb in next_st.bombs:
            if nb.moving_direction is not None:
                matched_prev = next(
                    (
                        pb
                        for pb in prev_st.bombs
                        if pb.bomber.agent_id == nb.bomber.agent_id
                        and pb.life == nb.life + 1
                        and pb.moving_direction is None
                    ),
                    None,
                )
                if matched_prev is not None and aid == 0:
                    events.append(
                        {
                            "step": step_num,
                            "kind": "kick",
                            "seat": int(nb.bomber.agent_id),
                            "text": f"Bomb kicked {_ACTION_NAMES.get(int(nb.moving_direction.value), '')} to ({nb.position[0]},{nb.position[1]})",
                        }
                    )

    # Wood destroyed attribution (approximate via newly detonated bombs' owners)
    prev_wood = int(np.sum(prev_board == Item.Wood.value))
    next_wood = int(np.sum(next_board == Item.Wood.value))
    wood_cleared = max(0, prev_wood - next_wood)
    if wood_cleared > 0:
        # Attribute to any bombs that disappeared this tick
        prev_keys = {(int(b.position[0]), int(b.position[1]), int(b.bomber.agent_id)) for b in prev_st.bombs}
        next_keys = {(int(b.position[0]), int(b.position[1]), int(b.bomber.agent_id)) for b in next_st.bombs}
        # Find owners whose bombs detonated (life == 1 or vanished while flames appeared)
        detonators = [int(b.bomber.agent_id) for b in prev_st.bombs if b.life <= 1]
        if not detonators and exploded > 0:
            detonators = list({k[2] for k in prev_keys - next_keys})
        if detonators:
            seat_stats[detonators[0]]["wood_destroyed"] += wood_cleared
        if len(detonators) >= 2:
            events.append(
                {
                    "step": step_num,
                    "kind": "blast",
                    "seat": detonators[0],
                    "text": f"Chain detonation ({len(detonators)} bombs) cleared {wood_cleared} wood crate(s)",
                }
            )
        elif wood_cleared >= 2:
            events.append(
                {
                    "step": step_num,
                    "kind": "blast",
                    "seat": detonators[0] if detonators else None,
                    "text": f"Explosion cleared {wood_cleared} wood crates",
                }
            )

    # Radio broadcasts (non-zero words)
    for aid, msg in enumerate(radio):
        if msg and any(int(x) != 0 for x in msg) and prev_st.agents[aid].is_alive:
            events.append(
                {
                    "step": step_num,
                    "kind": "radio",
                    "seat": aid,
                    "text": f"Seat {aid} radioed [{msg[0]}, {msg[1]}]",
                }
            )

    # Deaths & kill attribution
    for d in deaths:
        victim = int(d["agent_id"])
        cause = str(d.get("cause", "unknown"))
        killer_ids = d.get("killer_ids")
        if isinstance(killer_ids, list) and killer_ids:
            non_self = [int(k) for k in killer_ids if int(k) != victim]
            killer = non_self[0] if non_self else int(killer_ids[0])
        else:
            killer = d.get("killer_id")
        seat_stats[victim]["death_cause"] = cause
        seat_stats[victim]["death_step"] = step_num
        if killer is not None and int(killer) != victim and cause == "enemy_bomb":
            seat_stats[int(killer)]["kills"] += 1
        if killer is not None and int(killer) != victim:
            txt = f"P{int(victim) + 1} eliminated by P{int(killer) + 1} ({cause.replace('_', ' ')})"
        else:
            txt = f"P{int(victim) + 1} eliminated ({cause.replace('_', ' ')})"
        events.append(
            {
                "step": step_num,
                "kind": "death",
                "seat": victim,
                "cause": cause,
                "killer": killer,
                "text": txt,
            }
        )

    return events


class WebGameSession:
    """Thread-safe interactive Pommerman game session backing the web game UI."""

    def __init__(
        self,
        *,
        mode: str = "team",
        seed: int = 0,
        max_steps: int = 800,
        seat_specs: Sequence[str] | None = None,
        human_seat: int | None = 0,
        timeout_ms: int = 200,
        llm_timeout_s: float = 30.0,
        rules: str = "arcade",
    ) -> None:
        self.lock = threading.Lock()
        self.env: PommermanEnv | None = None
        self.rules: str = rules
        self.config: PommermanConfig = PommermanConfig.from_mode(mode, max_steps=max_steps, rules=rules)
        self.mode: str = mode
        self.seed: int = int(seed)
        self.max_steps: int = int(max_steps)
        self.timeout_ms: int = int(timeout_ms)
        self.llm_timeout_s: float = float(llm_timeout_s)
        self.human_seat: int | None = human_seat
        self.seat_specs: list[str] = []
        self._bot_seats: dict[int, Seat] = {}
        self._last_obs: list[dict[str, Any]] = []
        self._init_state_dict: dict[str, Any] = {}
        self._init_digest: str = ""
        self._step_records: list[dict[str, Any]] = []
        self._frames: list[dict[str, Any]] = []
        self._events_all: list[dict[str, Any]] = []
        self._seat_stats: list[dict[str, Any]] = []
        self._agent_traces: dict[int, list[dict[str, Any]]] = {i: [] for i in range(4)}
        self._done: bool = False
        self._outcome: dict[str, Any] | None = None
        self._match_id: str = ""
        self._wood_initial: int = 0
        self.reset(
            mode=mode,
            seed=seed,
            max_steps=max_steps,
            seat_specs=seat_specs,
            human_seat=human_seat,
            timeout_ms=timeout_ms,
        )

    def close(self) -> None:
        with self.lock:
            self._close_bots()

    def _close_bots(self) -> None:
        for s in self._bot_seats.values():
            try:
                s.close()
            except Exception:
                pass
        self._bot_seats.clear()

    def reset(
        self,
        *,
        mode: str = "team",
        seed: int = 0,
        max_steps: int = 800,
        seat_specs: Sequence[str] | None = None,
        human_seat: int | None = 0,
        timeout_ms: int | None = None,
        rules: str | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            self._close_bots()
            if rules is not None:
                if rules not in ("arcade", "classic"):
                    raise ValueError(f"Unsupported rules: {rules!r}")
                self.rules = rules
            if mode not in ("ffa", "team", "team_radio"):
                raise ValueError(f"Unsupported mode: {mode!r}")
            self.mode = mode
            self.seed = int(seed)
            self.max_steps = max(1, int(max_steps))
            if timeout_ms is not None:
                self.timeout_ms = max(20, int(timeout_ms))

            if seat_specs is None:
                specs = ["simple", "simple", "simple", "simple"]
                if human_seat is not None:
                    specs[int(human_seat)] = "human"
            else:
                specs = [str(s).strip() for s in seat_specs]
                if len(specs) != 4:
                    raise ValueError(f"Expected 4 seats, got {len(specs)}")

            # Reconcile `human` seat marker and `human_seat` index
            if human_seat is not None:
                hs = int(human_seat)
                if not (0 <= hs <= 3):
                    raise ValueError(f"human_seat must be 0..3 or None, got {hs}")
                for i in range(4):
                    if i == hs:
                        specs[i] = "human"
                    elif specs[i].lower() == "human":
                        specs[i] = "simple"
                self.human_seat = hs
            else:
                # Check if user explicitly put "human" in seat_specs
                found = [i for i, s in enumerate(specs) if s.lower() == "human"]
                self.human_seat = found[0] if found else None
                if len(found) > 1:
                    for extra in found[1:]:
                        specs[extra] = "simple"

            self.seat_specs = specs
            self.config = PommermanConfig.from_mode(self.mode, max_steps=self.max_steps, rules=self.rules)
            self.env = PommermanEnv(config=self.config)
            obs_list = self.env.reset(seed=self.seed)
            self._last_obs = obs_list

            # Instantiate non-human bot seats
            for sid, spec in enumerate(self.seat_specs):
                if sid == self.human_seat:
                    continue
                seat = make_seat(
                    spec,
                    timeout_ms=self.timeout_ms,
                    llm_timeout_s=self.llm_timeout_s,
                )
                seat.reset(seat_id=sid, config=self.config, seed=self.seed + sid)
                self._bot_seats[sid] = seat

            st0 = self.env.get_state()
            self._init_state_dict = st0.to_dict()
            self._init_digest = self.env.state_digest()
            self._step_records = []
            self._events_all = []
            self._agent_traces = {i: [] for i in range(4)}
            self._done = False
            self._outcome = None
            self._match_id = (
                f"web_{self.mode}_s{self.seed}_{datetime.now(timezone.utc).strftime('%H%M%S')}"
            )
            self._wood_initial = int(np.sum(np.asarray(st0.board) == Item.Wood.value))
            self._seat_stats = [
                {
                    "max_ammo": int(st0.agents[i].ammo),
                    "kills": 0,
                    "wood_destroyed": 0,
                    "powerups": 0,
                    "bombs_placed": 0,
                    "danger_steps": 0,
                    "alive_steps": 0,
                    "death_cause": None,
                    "death_step": None,
                }
                for i in range(4)
            ]
            frame0 = _serialize_state_frame(
                st0,
                frame_idx=0,
                mode=self.mode,
                seat_stats=self._seat_stats,
            )
            self._frames = [frame0]
            return self._snapshot_locked()

    def step(
        self,
        *,
        human_action: int | None = None,
        human_radio: list[int] | None = None,
    ) -> dict[str, Any]:
        """Advance the match by one step (querying all bots concurrently)."""
        with self.lock:
            if self.env is None:
                raise RuntimeError("Session not initialized")
            if self._done:
                return self._snapshot_locked()

            prev_state = self.env.get_state()
            step_idx = int(prev_state.step_count)
            danger_before = project_danger_cells(
                prev_state.board, prev_state.bombs, prev_state.flames
            )
            danger_flags = [
                bool(a.is_alive and danger_before[a.position[0], a.position[1]])
                for a in prev_state.agents
            ]
            for sid, in_danger in enumerate(danger_flags):
                if in_danger:
                    self._seat_stats[sid]["danger_steps"] += 1

            # Query active seats concurrently
            decisions: dict[int, SeatAction] = {}
            bot_ids = [
                sid
                for sid in range(4)
                if sid != self.human_seat and prev_state.agents[sid].is_alive
            ]

            def _query_bot(sid: int) -> SeatAction:
                t0 = time.perf_counter()
                try:
                    return self._bot_seats[sid].act(self._last_obs[sid], timeout_ms=self.timeout_ms)
                except Exception as exc:
                    return SeatAction(
                        action=Action.Stop.value,
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                        error=f"{type(exc).__name__}: {exc}",
                    )

            if len(bot_ids) <= 1:
                for sid in bot_ids:
                    decisions[sid] = _query_bot(sid)
            else:
                with ThreadPoolExecutor(max_workers=len(bot_ids)) as pool:
                    futs = {sid: pool.submit(_query_bot, sid) for sid in bot_ids}
                    for sid, fut in futs.items():
                        decisions[sid] = fut.result()

            # Fill human seat and dead seats
            for sid in range(4):
                if sid in decisions:
                    continue
                if not prev_state.agents[sid].is_alive:
                    decisions[sid] = SeatAction(action=Action.Stop.value, latency_ms=0.0)
                elif sid == self.human_seat:
                    act_val = Action.Stop.value if human_action is None else int(human_action)
                    if act_val < 0 or act_val > 5:
                        act_val = Action.Stop.value
                    rad_tuple: tuple[int, int] | None = None
                    if self.config.game_type == GameType.TeamRadio:
                        if human_radio and len(human_radio) == 2:
                            rad_tuple = (
                                max(0, min(7, int(human_radio[0]))),
                                max(0, min(7, int(human_radio[1]))),
                            )
                        else:
                            rad_tuple = (0, 0)
                    decisions[sid] = SeatAction(action=act_val, radio=rad_tuple, latency_ms=0.0)
                else:
                    decisions[sid] = SeatAction(action=Action.Stop.value, latency_ms=0.0)

            actions: list[int] = []
            env_actions: list[Any] = []
            radio_log: list[list[int] | None] = []
            latencies_ms: list[float] = []
            timed_out: list[bool] = []
            llm_usage: list[dict[str, Any] | None] = []

            for sid in range(4):
                sa = decisions[sid]
                actions.append(int(sa.action))
                latencies_ms.append(round(float(sa.latency_ms), 3))
                timed_out.append(bool(sa.timed_out))
                if self.config.game_type == GameType.TeamRadio:
                    r_msg = list(sa.radio) if sa.radio is not None else [0, 0]
                    env_actions.append([int(sa.action), int(r_msg[0]), int(r_msg[1])])
                    radio_log.append(r_msg)
                else:
                    env_actions.append(int(sa.action))
                    radio_log.append(None)

                if sa.prompt_tokens or sa.completion_tokens or sa.cost_usd:
                    llm_usage.append(
                        {
                            "prompt_tokens": int(sa.prompt_tokens),
                            "completion_tokens": int(sa.completion_tokens),
                            "cost_usd": round(float(sa.cost_usd), 8),
                        }
                    )
                else:
                    llm_usage.append(None)

                if prev_state.agents[sid].is_alive:
                    self._agent_traces[sid].append(
                        {
                            "schema": "pommerman-agent-trace/1",
                            "seat_id": sid,
                            "seat_name": self.seat_specs[sid],
                            "step": step_idx,
                            "action": int(sa.action),
                            "action_name": _ACTION_NAMES.get(int(sa.action), str(sa.action)),
                            "radio": radio_log[-1],
                            "thought": sa.thought,
                            "raw_output": sa.raw_output,
                            "prompt": sa.prompt,
                            "retries": sa.retries,
                            "error": sa.error,
                            "latency_ms": round(float(sa.latency_ms), 3),
                            "timed_out": bool(sa.timed_out),
                            "danger": bool(danger_flags[sid]),
                            "prompt_tokens": int(sa.prompt_tokens),
                            "completion_tokens": int(sa.completion_tokens),
                            "thinking_tokens": int(sa.thinking_tokens),
                            "cost_usd": round(float(sa.cost_usd), 8),
                        }
                    )

            obs_list, rewards, done, info = self.env.step(env_actions)
            self._last_obs = obs_list
            next_state = self.env.get_state()
            deaths = list(self.env.last_step_events)
            new_events = _extract_step_events(
                prev_state,
                next_state,
                actions,
                radio_log,
                deaths,
                self._seat_stats,
                int(next_state.step_count),
            )
            self._events_all.extend(new_events)

            self._step_records.append(
                {
                    "step": int(next_state.step_count),
                    "actions": actions,
                    "radio": radio_log if self.config.game_type == GameType.TeamRadio else None,
                    "state_digest": self.env.state_digest(),
                    "latencies_ms": latencies_ms,
                    "timed_out": timed_out,
                    "danger_flags": danger_flags,
                    "deaths": deaths,
                    "llm_usage": llm_usage,
                }
            )

            frame = _serialize_state_frame(
                next_state,
                frame_idx=len(self._frames),
                mode=self.mode,
                seat_stats=self._seat_stats,
                actions=actions,
                radio=radio_log if self.config.game_type == GameType.TeamRadio else None,
                latencies_ms=latencies_ms,
                timed_out=timed_out,
                danger_flags=danger_flags,
                deaths=deaths,
                events=new_events,
            )
            self._frames.append(frame)

            if done:
                self._done = True
                result_enum = info.get("result")
                result_name = (
                    result_enum.name if hasattr(result_enum, "name") else str(result_enum)
                )
                self._outcome = {
                    "result": result_name,
                    "winners": [int(w) for w in info.get("winners", [])],
                    "rewards": [int(r) for r in rewards],
                    "steps": int(next_state.step_count),
                    "total_steps": int(next_state.step_count),
                }
                win_txt = (
                    "Match ended in a Tie"
                    if result_name == "Tie"
                    else f"Victory! Winner seat(s): {self._outcome['winners']}"
                )
                end_ev = {
                    "step": int(next_state.step_count),
                    "kind": "gameover",
                    "seat": None,
                    "text": win_txt,
                }
                self._events_all.append(end_ev)
                frame["events"].append(end_ev)

            return self._snapshot_locked()

    def build_game_log(self) -> dict[str, Any]:
        """Build a canonical digest-verifiable `game_log` dict of the current session."""
        with self.lock:
            return self._build_game_log_locked()

    def _build_game_log_locked(self) -> dict[str, Any]:
        outcome = self._outcome or {
            "result": "Incomplete",
            "winners": [],
            "rewards": [0, 0, 0, 0],
            "total_steps": len(self._step_records),
        }
        game_log: dict[str, Any] = {
            "schema_version": "1.0",
            "config": {
                "mode": self.mode,
                "board_size": self.config.board_size,
                "max_steps": self.config.max_steps,
                "is_partially_observable": self.config.is_partially_observable,
                "agent_view_size": self.config.agent_view_size,
                "radio_vocab_size": self.config.radio_vocab_size,
                "radio_num_words": self.config.radio_num_words,
                **self.config.round_rule_fields(),
                "max_blast_strength": self.config.effective_max_blast_strength,
                "timeout_ms": self.timeout_ms,
            },
            "seats": list(self.seat_specs),
            "seed": self.seed,
            "init_state": self._init_state_dict,
            "init_digest": self._init_digest,
            "steps": list(self._step_records),
            "outcome": outcome,
        }
        game_log["metrics"] = compute_game_metrics(game_log)
        return game_log

    def get_frame(self, k: int) -> dict[str, Any]:
        with self.lock:
            idx = max(0, min(len(self._frames) - 1, int(k)))
            return dict(self._frames[idx])

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        assert self.env is not None
        hints: list[dict[str, Any]] = []
        if self.human_seat is not None and not self._done:
            hints = _compute_move_hints(self.env, self.human_seat)

        sparkline = [
            {
                "k": f["k"],
                "wood": f["stats"]["wood"],
                "bombs": f["stats"]["bombs"],
                "alive": f["stats"]["alive"],
            }
            for f in self._frames
        ]
        latest = self._frames[-1]
        return {
            "match_id": self._match_id,
            "config": {
                "mode": self.mode,
                "board_size": int(self.config.board_size),
                "max_steps": int(self.max_steps),
                "is_partially_observable": bool(self.config.is_partially_observable),
                "agent_view_size": int(self.config.agent_view_size or 4),
                **self.config.round_rule_fields(),
            },
            "seed": self.seed,
            "seats": list(self.seat_specs),
            "human_seat": self.human_seat,
            "done": self._done,
            "outcome": self._outcome,
            "wood_initial": self._wood_initial,
            "total_frames": len(self._frames),
            "frame": latest,
            "hints": hints,
            "events": self._events_all[-80:],
            "sparkline": sparkline,
            "action_names": _ACTION_NAMES,
        }

    def export_replay_html(self) -> str:
        with self.lock:
            gl = self._build_game_log_locked()
            return render_replay_html(
                gl,
                agent_traces=self._agent_traces,
                match_id=self._match_id,
                verify_digests=True,
            )

    def save_archive(self, out_root: str | Path) -> dict[str, Any]:
        with self.lock:
            gl = self._build_game_log_locked()
            target = Path(out_root) / f"match_{self._match_id}"
            manifest = save_match_archive(
                target,
                gl,
                agent_traces=self._agent_traces,
                match_id=self._match_id,
                render_replay=True,
                verify_digests=True,
            )
            return {
                "ok": True,
                "match_id": self._match_id,
                "archive_dir": str(target),
                "replay_html": str(target / "replay.html"),
                "manifest": manifest,
            }


def discover_replays(search_dirs: Sequence[Path]) -> list[dict[str, Any]]:
    """Find saved Pommerman match archives and JSONL logs across `search_dirs`."""
    found: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for root in search_dirs:
        if not root.exists():
            continue
        # 1. Unified match archives (`match_trace.json`)
        for p in sorted(root.rglob("match_trace.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            parent = p.parent.resolve()
            if parent in seen:
                continue
            seen.add(parent)
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                cfg = data.get("config") or {}
                out = data.get("outcome") or {}
                found.append(
                    {
                        "id": len(found),
                        "name": parent.name,
                        "path": str(parent),
                        "mode": cfg.get("mode", "team"),
                        "seed": data.get("seed", 0),
                        "seats": data.get("seats") or [],
                        "steps": len(data.get("steps") or []),
                        "result": out.get("result", "?"),
                        "winners": out.get("winners", []),
                        "mtime": p.stat().st_mtime,
                    }
                )
            except Exception:
                continue
        # 2. Standalone `.jsonl` match files (excluding per-seat `agents/*.jsonl` & `events.jsonl`)
        for p in sorted(root.rglob("*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.parent.name in ("agents", "state") or p.name in ("events.jsonl", "acp_trajectory.jsonl", "llm_trajectory.jsonl"):
                continue
            if p.parent.resolve() in seen:
                continue
            rp = p.resolve()
            if rp in seen:
                continue
            try:
                first_line = ""
                with p.open("r", encoding="utf-8") as f:
                    for ln in f:
                        if ln.strip():
                            first_line = ln
                            break
                if not first_line:
                    continue
                data = json.loads(first_line)
                if "init_state" not in data or "steps" not in data:
                    continue
                seen.add(rp)
                cfg = data.get("config") or {}
                out = data.get("outcome") or {}
                found.append(
                    {
                        "id": len(found),
                        "name": p.name,
                        "path": str(rp),
                        "mode": cfg.get("mode", "team"),
                        "seed": data.get("seed", 0),
                        "seats": data.get("seats") or [],
                        "steps": len(data.get("steps") or []),
                        "result": out.get("result", "?"),
                        "winners": out.get("winners", []),
                        "mtime": p.stat().st_mtime,
                    }
                )
            except Exception:
                continue
    found.sort(key=lambda r: r["mtime"], reverse=True)
    for idx, item in enumerate(found):
        item["id"] = idx
    return found


def discover_scoreboards(search_dirs: Sequence[Path]) -> list[dict[str, Any]]:
    """Find saved `leaderboard.json` tournament scoreboards across `search_dirs`."""
    found: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for root in search_dirs:
        if not root.exists():
            continue
        for p in sorted(root.rglob("leaderboard.json"), key=lambda x: x.stat().st_mtime, reverse=True):
            rp = p.resolve()
            if rp in seen:
                continue
            seen.add(rp)
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(data, dict) or "leaderboard" not in data:
                    continue
                data["name"] = p.parent.name
                data["dir"] = str(p.parent.resolve())
                found.append(data)
            except Exception:
                continue
    return found


def create_web_handler(
    session: WebGameSession,
    *,
    replay_dirs: Sequence[Path],
    export_dir: Path,
):
    """Build an HTTP request handler class bound to `session`."""

    class PommermanWebHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, obj: Any, status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html_text: str, *, download_name: str | None = None) -> None:
            raw = html_text.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            if download_name:
                self.send_header(
                    "Content-Disposition", f'attachment; filename="{download_name}"'
                )
            self.end_headers()
            self.wfile.write(raw)

        def _read_json_body(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length <= 0:
                return {}
            raw = self.rfile.read(min(length, 2_000_000))
            return json.loads(raw.decode("utf-8")) if raw else {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            try:
                if path in ("/", "/index.html"):
                    self._send_html(render_web_app_html())
                elif path == "/api/state":
                    self._send_json(session.snapshot())
                elif path == "/api/frame":
                    k = int((qs.get("k") or ["0"])[0])
                    self._send_json({"ok": True, "frame": session.get_frame(k)})
                elif path == "/api/scoreboards":
                    boards = discover_scoreboards(replay_dirs)
                    self._send_json({"ok": True, "scoreboards": boards})
                elif path == "/api/replays":
                    items = discover_replays(replay_dirs)
                    self._send_json({"ok": True, "replays": items})
                elif path == "/api/replay":
                    items = discover_replays(replay_dirs)
                    by_path = (qs.get("path") or [None])[0]
                    if by_path:
                        match_item = next(
                            (it for it in items if it["path"] == by_path or Path(it["path"]).name == Path(by_path).name),
                            None,
                        )
                        if match_item is None:
                            self._send_json({"ok": False, "error": "Replay not found"}, status=404)
                            return
                        target = Path(match_item["path"])
                    else:
                        idx = int((qs.get("id") or ["0"])[0])
                        if idx < 0 or idx >= len(items):
                            self._send_json({"ok": False, "error": "Replay not found"}, status=404)
                            return
                        target = Path(items[idx]["path"])
                    loaded = load_match_archive(target, episode=0)
                    payload = build_replay_payload(
                        loaded["game_log"],
                        agent_traces=loaded["agent_traces"],
                        benchflow_acp=loaded["benchflow_acp"],
                        match_id=loaded["match_id"],
                        verify_digests=False,
                    )
                    self._send_json({"ok": True, "replay": payload})
                elif path == "/api/export/html":
                    html_doc = session.export_replay_html()
                    self._send_html(html_doc, download_name=f"{session._match_id}_replay.html")
                else:
                    self._send_json({"ok": False, "error": f"Unknown path: {path}"}, status=404)
            except Exception as exc:
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json_body()
                if path == "/api/new":
                    snap = session.reset(
                        mode=str(body.get("mode", "team")),
                        seed=int(body.get("seed", 0)),
                        max_steps=int(body.get("max_steps", 800)),
                        seat_specs=body.get("seats"),
                        human_seat=body.get("human_seat"),
                        timeout_ms=int(body["timeout_ms"]) if body.get("timeout_ms") else None,
                        rules=body.get("rules"),
                    )
                    self._send_json({"ok": True, **snap})
                elif path == "/api/step":
                    snap = session.step(
                        human_action=body.get("action"),
                        human_radio=body.get("radio"),
                    )
                    self._send_json({"ok": True, **snap})
                elif path == "/api/export/save":
                    res = session.save_archive(export_dir)
                    self._send_json(res)
                else:
                    self._send_json({"ok": False, "error": f"Unknown path: {path}"}, status=404)
            except Exception as exc:
                self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, status=400)

    return PommermanWebHandler


_WEB_GAME_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Pommerman Arena — Live Web Game &amp; Replay Studio</title>
<style>
:root {
  --bg: #070b14;
  --bg-grad: radial-gradient(circle at 20% 0%, #142240 0%, #070b14 55%);
  --panel: rgba(17, 25, 42, 0.92);
  --panel-solid: #11192a;
  --panel-alt: #0b1120;
  --border: rgba(148, 163, 184, 0.16);
  --border-hi: rgba(56, 189, 248, 0.45);
  --text: #f1f5f9;
  --muted: #94a3b8;
  --accent: #38bdf8;
  --accent-2: #818cf8;
  --danger: #f43f5e;
  --warn: #f59e0b;
  --ok: #10b981;
  --s0: #38bdf8;
  --s1: #fb7185;
  --s2: #34d399;
  --s3: #fbbf24;
  --shadow: 0 14px 40px rgba(0, 0, 0, 0.45);
}
* { box-sizing: border-box; }
html, body { height: 100%; }
body {
  margin: 0;
  background: var(--bg);
  background-image: var(--bg-grad);
  background-attachment: fixed;
  color: var(--text);
  font: 13px/1.45 -apple-system, BlinkMacSystemFont, "Inter", "Segoe UI", Roboto, sans-serif;
}

/* Topbar */
header {
  position: sticky; top: 0; z-index: 20;
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  padding: 10px 18px;
  background: rgba(11, 17, 32, 0.88);
  backdrop-filter: blur(12px);
  border-bottom: 1px solid var(--border);
}
.brand { display: flex; align-items: center; gap: 10px; }
.logo {
  width: 34px; height: 34px; border-radius: 10px;
  background: linear-gradient(135deg, #38bdf8 0%, #6366f1 55%, #f43f5e 100%);
  display: grid; place-items: center; font-size: 18px; font-weight: 800;
  box-shadow: 0 4px 16px rgba(56, 189, 248, 0.35);
}
.brand h1 { margin: 0; font-size: 15px; font-weight: 800; letter-spacing: 0.01em; }
.brand .sub { font-size: 11px; color: var(--muted); }

.mode-tabs {
  display: inline-flex; gap: 4px; padding: 3px;
  background: var(--panel-alt); border: 1px solid var(--border); border-radius: 10px;
}
.mode-tab {
  border: none; background: transparent; color: var(--muted);
  padding: 6px 12px; border-radius: 7px; font: inherit; font-weight: 600;
  cursor: pointer; transition: all 0.15s;
}
.mode-tab:hover { color: var(--text); }
.mode-tab.active {
  background: linear-gradient(135deg, #0284c7, #4f46e5);
  color: #fff; box-shadow: 0 2px 10px rgba(56, 189, 248, 0.3);
}

.top-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 7px; }
.pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700;
  background: rgba(51, 65, 85, 0.6); border: 1px solid var(--border); color: var(--text);
}
.pill.mode { background: rgba(29, 78, 216, 0.35); border-color: rgba(96, 165, 250, 0.4); color: #bfdbfe; }
.pill.ok { background: rgba(6, 95, 70, 0.45); border-color: rgba(52, 211, 153, 0.45); color: #a7f3d0; }
.pill.warn { background: rgba(146, 64, 14, 0.45); border-color: rgba(251, 191, 36, 0.45); color: #fde68a; }
.pill.danger { background: rgba(159, 18, 57, 0.45); border-color: rgba(251, 113, 133, 0.45); color: #fecdd3; }

button, select, input[type=number], input[type=text] {
  font: inherit; color: var(--text);
  background: var(--panel-alt); border: 1px solid var(--border); border-radius: 7px;
  padding: 5px 10px;
}
button {
  cursor: pointer; font-weight: 600; transition: transform 0.08s, border-color 0.15s, background 0.15s;
}
button:hover:not(:disabled) { border-color: var(--border-hi); background: #172338; }
button:active:not(:disabled) { transform: scale(0.97); }
button:disabled { opacity: 0.45; cursor: not-allowed; }
button.primary {
  background: linear-gradient(135deg, #0284c7, #4f46e5);
  border-color: rgba(125, 211, 252, 0.45); color: #fff;
}
button.primary:hover:not(:disabled) { filter: brightness(1.1); }
button.danger-btn {
  background: linear-gradient(135deg, #be123c, #e11d48);
  border-color: rgba(253, 164, 175, 0.4); color: #fff;
}
button.good-btn {
  background: linear-gradient(135deg, #047857, #059669);
  border-color: rgba(110, 231, 183, 0.4); color: #fff;
}

/* Main Grid */
.shell {
  display: grid;
  grid-template-columns: 280px minmax(480px, 600px) minmax(320px, 1fr);
  gap: 14px;
  max-width: 1620px;
  margin: 0 auto;
  padding: 14px 16px 26px;
  align-items: start;
}
@media (max-width: 1260px) {
  .shell { grid-template-columns: minmax(440px, 580px) minmax(320px, 1fr); }
  .col-left { grid-column: 1 / -1; display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
}
@media (max-width: 900px) {
  .shell { grid-template-columns: 1fr; }
  .col-left { grid-template-columns: 1fr; }
}

.card {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 12px 13px;
  box-shadow: var(--shadow);
  margin-bottom: 12px;
}
.card:last-child { margin-bottom: 0; }
.card-title {
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  margin: 0 0 9px;
  font-size: 11px; font-weight: 800; text-transform: uppercase; letter-spacing: 0.08em;
  color: var(--muted);
}

/* Setup form */
.form-row { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; margin-bottom: 8px; }
.field { display: flex; flex-direction: column; gap: 3px; }
.field label { font-size: 10.5px; color: var(--muted); font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; }
.seat-select-row {
  display: grid; grid-template-columns: 52px 1fr; align-items: center; gap: 6px;
  margin-bottom: 5px;
}
.seat-chip {
  display: inline-flex; align-items: center; gap: 5px; font-weight: 700; font-size: 11px;
}
.dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block; flex-shrink: 0; }

/* Board Card */
.board-wrap {
  position: relative;
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: #060a12;
  box-shadow: inset 0 0 30px rgba(0,0,0,0.6), 0 10px 28px rgba(0,0,0,0.45);
}
#pos-lbl.hurry { color: #fca5a5; font-weight: 800; }
canvas#board {
  display: block; width: 100%; height: auto; aspect-ratio: 1 / 1;
  cursor: crosshair;
}
.gameover-banner {
  position: absolute; inset: auto 14px 14px 14px;
  padding: 12px 16px; border-radius: 10px;
  background: rgba(11, 17, 32, 0.92);
  border: 1px solid var(--border-hi);
  backdrop-filter: blur(8px);
  display: none; align-items: center; justify-content: space-between; gap: 12px;
  box-shadow: 0 12px 30px rgba(0,0,0,0.6);
}
.gameover-banner.show { display: flex; }
.gameover-banner .go-title { font-size: 15px; font-weight: 800; }
.gameover-banner .go-sub { font-size: 12px; color: var(--muted); }

/* Hover cell inspector */
.inspector-bar {
  margin-top: 8px; padding: 7px 10px; border-radius: 8px;
  background: var(--panel-alt); border: 1px solid var(--border);
  font-size: 11.5px; color: var(--muted);
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px;
  min-height: 34px;
}
.inspector-bar strong { color: var(--text); }

/* Playback / scrub bar */
.bar {
  display: flex; flex-wrap: wrap; align-items: center; gap: 6px;
  margin-top: 9px;
}
input[type=range] { flex: 1; min-width: 120px; accent-color: var(--accent); cursor: pointer; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }

.toggles-row {
  display: flex; flex-wrap: wrap; gap: 10px; align-items: center;
  margin-top: 8px; font-size: 11.5px; color: var(--muted);
}
.toggles-row label { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; }
.toggles-row label:hover { color: var(--text); }

/* Legend */
.legend {
  display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px;
  padding-top: 8px; border-top: 1px solid var(--border);
  font-size: 11px; color: var(--muted);
}
.leg-item { display: inline-flex; align-items: center; gap: 4px; }
.sw { width: 11px; height: 11px; border-radius: 3px; display: inline-block; border: 1px solid rgba(255,255,255,0.18); }

/* Human Controls */
.dpad-wrap {
  display: grid; grid-template-columns: 1fr auto; gap: 10px; align-items: center;
}
.dpad {
  display: grid; grid-template-columns: repeat(3, 46px); grid-template-rows: repeat(3, 40px);
  gap: 5px; justify-content: center;
}
.dpad button {
  padding: 0; font-size: 14px; font-weight: 800; border-radius: 8px;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  line-height: 1.05;
}
.dpad button small { font-size: 9px; font-weight: 600; opacity: 0.72; }
.dpad button.hint-safe { border-color: rgba(52, 211, 153, 0.55); box-shadow: inset 0 0 10px rgba(16, 185, 129, 0.16); }
.dpad button.hint-danger { border-color: rgba(244, 63, 94, 0.7); box-shadow: inset 0 0 12px rgba(244, 63, 94, 0.28); }
.dpad button.hint-blocked { opacity: 0.35; }
.bomb-col { display: flex; flex-direction: column; gap: 6px; }
.bomb-big {
  padding: 12px 14px; border-radius: 10px; font-size: 13px; font-weight: 800;
  min-width: 100px;
}
.kbd-help {
  margin-top: 8px; font-size: 11px; color: var(--muted); line-height: 1.6;
}
kbd {
  display: inline-block; padding: 1px 5px; border-radius: 4px;
  background: var(--panel-alt); border: 1px solid var(--border);
  font-family: ui-monospace, Menlo, monospace; font-size: 10.5px; color: var(--text);
}

/* Radio selector */
.radio-box {
  margin-top: 8px; padding-top: 8px; border-top: 1px solid var(--border);
  display: none; align-items: center; gap: 6px; flex-wrap: wrap;
}
.radio-box.show { display: flex; }

/* Agent cards */
.agent-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
@media (max-width: 1450px) { .agent-grid { grid-template-columns: 1fr; } }
.acard {
  background: var(--panel-alt);
  border: 1px solid var(--border);
  border-left: 3.5px solid var(--s0);
  border-radius: 9px;
  padding: 8px 10px;
  transition: border-color 0.15s, opacity 0.2s, transform 0.12s;
  cursor: pointer;
}
.acard:hover { border-color: var(--border-hi); }
.acard.dead { opacity: 0.56; filter: saturate(0.5); }
.acard.human-card { box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.35); }
.acard.selected-seat { box-shadow: 0 0 0 1.5px var(--accent); }
.acard-head { display: flex; justify-content: space-between; align-items: center; gap: 6px; margin-bottom: 4px; }
.acard-name { font-weight: 700; font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.acard-stats {
  display: flex; flex-wrap: wrap; gap: 6px; font-size: 11px; color: var(--muted);
  margin-bottom: 4px;
}
.stat-chip {
  background: rgba(30, 41, 59, 0.8); padding: 1px 6px; border-radius: 5px; color: var(--text);
  font-weight: 600; font-size: 10.5px;
}
.stat-chip.danger-chip { background: rgba(159, 18, 57, 0.65); color: #fecdd3; }
.acard-meta { display: flex; justify-content: space-between; align-items: center; font-size: 10.5px; color: var(--muted); }
.radio-pill {
  margin-top: 4px; font-size: 10.5px; padding: 2px 6px; border-radius: 5px;
  background: rgba(99, 102, 241, 0.22); border: 1px solid rgba(129, 140, 248, 0.35);
  color: #c7d2fe; display: inline-block;
}

/* Telemetry strip & sparkline */
.kpi-strip {
  display: grid; grid-template-columns: repeat(4, 1fr); gap: 6px; margin-bottom: 8px;
}
.kpi {
  background: var(--panel-alt); border: 1px solid var(--border); border-radius: 8px;
  padding: 6px 8px; text-align: center;
}
.kpi .val { font-size: 16px; font-weight: 800; line-height: 1.1; }
.kpi .lbl { font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; margin-top: 2px; }
canvas#spark { width: 100%; height: 54px; display: block; border-radius: 6px; background: var(--panel-alt); border: 1px solid var(--border); }

/* Events / Replay / Trace tabs */
.subtabs { display: flex; gap: 4px; margin-bottom: 8px; border-bottom: 1px solid var(--border); padding-bottom: 6px; }
.subtab {
  border: none; background: transparent; color: var(--muted);
  padding: 4px 9px; border-radius: 6px; font-size: 11.5px; font-weight: 700; cursor: pointer;
}
.subtab.active { background: rgba(56, 189, 248, 0.16); color: var(--accent); }

.feed {
  max-height: 290px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px;
}
.ev-row {
  display: flex; align-items: baseline; gap: 7px;
  padding: 5px 8px; border-radius: 6px;
  background: var(--panel-alt); border-left: 3px solid var(--border);
  font-size: 11.5px; cursor: pointer;
}
.ev-row:hover { background: #162033; }
.ev-row.ev-death { border-left-color: var(--danger); background: rgba(159, 18, 57, 0.18); }
.ev-row.ev-powerup { border-left-color: var(--ok); }
.ev-row.ev-blast { border-left-color: var(--warn); }
.ev-row.ev-kick { border-left-color: var(--accent); }
.ev-row.ev-radio { border-left-color: var(--accent-2); }
.ev-row.ev-gameover { border-left-color: #fde047; background: rgba(113, 63, 18, 0.25); font-weight: 700; }
.ev-step { font-size: 10px; color: var(--muted); min-width: 34px; }

.replay-list { max-height: 260px; overflow-y: auto; display: flex; flex-direction: column; gap: 6px; }
.rep-item {
  padding: 8px 10px; border-radius: 8px; background: var(--panel-alt);
  border: 1px solid var(--border); cursor: pointer; transition: border-color 0.15s;
}
.rep-item:hover, .rep-item.active { border-color: var(--border-hi); background: #152238; }
.rep-name { font-weight: 700; font-size: 12px; margin-bottom: 2px; word-break: break-all; }
.rep-meta { font-size: 11px; color: var(--muted); }

/* Scoreboard full-width overlay view */
.scoreboard-view {
  max-width: 1460px; margin: 14px auto 26px; padding: 0 16px; display: none;
}
.scoreboard-view.show { display: block; }
table.sb-table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
table.sb-table th, table.sb-table td {
  padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left;
}
table.sb-table th {
  font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted);
}
table.sb-table tr:hover td { background: rgba(56, 189, 248, 0.06); }
.elo-pill {
  display: inline-block; padding: 2px 8px; border-radius: 999px; font-weight: 800;
  background: linear-gradient(135deg, #0284c7, #4f46e5); color: #fff;
}

pre.trace-pre {
  margin: 0; padding: 8px 10px; border-radius: 8px;
  background: var(--panel-alt); border: 1px solid var(--border);
  white-space: pre-wrap; word-break: break-word;
  max-height: 280px; overflow: auto;
  font: 11px/1.4 ui-monospace, Menlo, Consolas, monospace; color: #cbd5e1;
}
.toast {
  position: fixed; right: 18px; bottom: 18px; z-index: 40;
  padding: 9px 14px; border-radius: 9px;
  background: #0f172a; border: 1px solid var(--border-hi);
  color: var(--text); font-weight: 600; font-size: 12px;
  box-shadow: 0 10px 30px rgba(0,0,0,0.55);
  opacity: 0; pointer-events: none; transition: opacity 0.2s;
}
.toast.show { opacity: 1; }
</style>
</head>
<body>

<header>
  <div class="brand">
    <div class="logo">💣</div>
    <div>
      <h1>Pommerman Arena</h1>
      <div class="sub" id="hdr-sub">Live Web Engine &amp; Multi-Agent Replay Studio</div>
    </div>
  </div>

  <div class="mode-tabs" role="tablist">
    <button class="mode-tab active" data-appmode="play" id="tab-play">🎮 Play vs Bots</button>
    <button class="mode-tab" data-appmode="spectate" id="tab-spectate">👀 Watch Live Bots</button>
    <button class="mode-tab" data-appmode="replay" id="tab-replay">📼 Saved Replays</button>
    <button class="mode-tab" data-appmode="scoreboard" id="tab-scoreboard">🏆 Scoreboard</button>
  </div>

  <div class="top-actions">
    <span class="pill mode" id="pill-mode">TEAM</span>
    <span class="pill" id="pill-seed">seed 0</span>
    <span class="pill ok" id="pill-status">LIVE</span>
    <button id="btn-download-html" title="Download standalone offline replay.html">⬇ replay.html</button>
    <button id="btn-save-archive" title="Save full trace archive to disk">💾 Save</button>
  </div>
</header>

<div class="scoreboard-view" id="scoreboard-view">
  <div class="card">
    <div class="card-title">
      <span id="sb-title">🏆 Tournament Scoreboard</span>
      <button id="btn-refresh-sb" style="padding:3px 9px;font-size:11px;">↻ Refresh</button>
    </div>
    <div id="sb-body" style="overflow-x:auto;">Loading scoreboards...</div>
  </div>
  <div class="card">
    <div class="card-title"><span>Tournament Matches (Click Watch to load in Super Bomberman Replay)</span></div>
    <div id="sb-matches" style="overflow-x:auto;"></div>
  </div>
</div>

<div class="shell" id="main-shell">
  <!-- LEFT COLUMN: Match Setup / Controls / Replay Picker -->
  <div class="col-left">
    <div class="card" id="card-setup">
      <div class="card-title">
        <span>Match Configuration</span>
        <button id="btn-rand-seed" style="padding:2px 7px;font-size:10.5px;">🎲 Seed</button>
      </div>
      <div class="form-row">
        <div class="field">
          <label for="cfg-mode">Game Mode</label>
          <select id="cfg-mode">
            <option value="team">Team 2v2 (Fog 9×9)</option>
            <option value="ffa">FFA 4-Way (Full)</option>
            <option value="team_radio">TeamRadio 2v2</option>
          </select>
        </div>
        <div class="field">
          <label for="cfg-seed">Seed</label>
          <input type="number" id="cfg-seed" value="0" min="0" max="999999">
        </div>
      </div>
      <div class="form-row">
        <div class="field">
          <label for="cfg-human-seat">Your Seat</label>
          <select id="cfg-human-seat">
            <option value="0">P1 (Top-Left, Blue)</option>
            <option value="1">P2 (Top-Right, Red)</option>
            <option value="2">P3 (Bot-Right, Green)</option>
            <option value="3">P4 (Bot-Left, Gold)</option>
            <option value="none">None (Spectate Only)</option>
          </select>
        </div>
        <div class="field">
          <label for="cfg-max-steps">Max Steps</label>
          <input type="number" id="cfg-max-steps" value="400" min="20" max="2000" step="20">
        </div>
        <div class="field">
          <label for="cfg-rules">Rules</label>
          <select id="cfg-rules">
            <option value="arcade">Arcade (2:00 + Hurry Up)</option>
            <option value="classic">Classic Pommerman</option>
          </select>
        </div>
      </div>

      <div style="margin:8px 0 6px;font-size:10.5px;color:var(--muted);font-weight:700;text-transform:uppercase;">Seat Roster</div>
      <div class="seat-select-row">
        <span class="seat-chip"><span class="dot" style="background:var(--s0)"></span>P1</span>
        <select id="seat-0"><option value="human">Human (You)</option><option value="simple">SimpleAgent</option><option value="random">RandomAgent</option><option value="stop">Stop (Idle)</option></select>
      </div>
      <div class="seat-select-row">
        <span class="seat-chip"><span class="dot" style="background:var(--s1)"></span>P2</span>
        <select id="seat-1"><option value="simple" selected>SimpleAgent</option><option value="random">RandomAgent</option><option value="stop">Stop (Idle)</option><option value="human">Human (You)</option></select>
      </div>
      <div class="seat-select-row">
        <span class="seat-chip"><span class="dot" style="background:var(--s2)"></span>P3</span>
        <select id="seat-2"><option value="simple" selected>SimpleAgent</option><option value="random">RandomAgent</option><option value="stop">Stop (Idle)</option><option value="human">Human (You)</option></select>
      </div>
      <div class="seat-select-row">
        <span class="seat-chip"><span class="dot" style="background:var(--s3)"></span>P4</span>
        <select id="seat-3"><option value="simple" selected>SimpleAgent</option><option value="random">RandomAgent</option><option value="stop">Stop (Idle)</option><option value="human">Human (You)</option></select>
      </div>

      <div class="bar" style="margin-top:10px;">
        <button class="primary" id="btn-start" style="flex:1;">▶ Start New Match</button>
        <button id="btn-restart" title="Restart with same seed (R)">↺</button>
      </div>
    </div>

    <!-- Human Controls Card -->
    <div class="card" id="card-controls">
      <div class="card-title">
        <span>Player Controls</span>
        <select id="play-pacing" style="padding:2px 6px;font-size:11px;">
          <option value="turn">Turn-Based</option>
          <option value="realtime">Real-Time</option>
        </select>
      </div>

      <div id="rt-speed-wrap" style="display:none;margin-bottom:8px;">
        <div style="display:flex;justify-content:space-between;font-size:11px;color:var(--muted);margin-bottom:3px;">
          <span>Real-Time Tick Rate</span>
          <span class="mono" id="rt-ms-lbl">450 ms / tick</span>
        </div>
        <div class="bar" style="margin-top:0;">
          <input type="range" id="rt-ms" min="160" max="1200" step="40" value="440">
          <button id="btn-rt-toggle" class="good-btn" style="padding:4px 9px;">▶ Go</button>
        </div>
      </div>

      <div class="dpad-wrap">
        <div class="dpad">
          <div></div>
          <button id="act-1" data-act="1" title="Up (W / ↑)">↑<small>W</small></button>
          <div></div>
          <button id="act-3" data-act="3" title="Left (A / ←)">←<small>A</small></button>
          <button id="act-0" data-act="0" title="Wait / Stop (X / .)">●<small>Stop</small></button>
          <button id="act-4" data-act="4" title="Right (D / →)">→<small>D</small></button>
          <div></div>
          <button id="act-2" data-act="2" title="Down (S / ↓)">↓<small>S</small></button>
          <div></div>
        </div>
        <div class="bomb-col">
          <button id="act-5" data-act="5" class="danger-btn bomb-big" title="Drop Bomb (Space / B)">💣 BOMB<br><small style="font-weight:500;opacity:.85;">Space</small></button>
          <button id="btn-ai-step" title="Let bots finish or advance 1 tick">⏭ Step</button>
        </div>
      </div>

      <div class="radio-box" id="radio-box">
        <span style="font-size:11px;color:var(--muted);font-weight:700;">Radio:</span>
        <select id="radio-w0" style="padding:2px 6px;"><option value="0">0</option><option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5</option><option value="6">6</option><option value="7">7</option></select>
        <select id="radio-w1" style="padding:2px 6px;"><option value="0">0</option><option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5</option><option value="6">6</option><option value="7">7</option></select>
        <span style="font-size:10.5px;color:var(--muted);">sent to teammate</span>
      </div>

      <div class="kbd-help">
        <kbd>W</kbd><kbd>A</kbd><kbd>S</kbd><kbd>D</kbd> or <kbd>↑</kbd><kbd>↓</kbd><kbd>←</kbd><kbd>→</kbd> Move ·
        <kbd>Space</kbd> Bomb · <kbd>X</kbd> Wait · <kbd>P</kbd> Pause · <kbd>R</kbd> Restart
      </div>
    </div>

    <!-- Saved Replays Card (shown in Saved Replays mode) -->
    <div class="card" id="card-replays" style="display:none;">
      <div class="card-title">
        <span>Saved Matches</span>
        <button id="btn-refresh-replays" style="padding:2px 7px;font-size:10.5px;">↻ Refresh</button>
      </div>
      <div class="replay-list" id="replay-list">
        <div style="color:var(--muted);font-size:12px;">Click Refresh to scan for saved matches...</div>
      </div>
    </div>
  </div>

  <!-- CENTER COLUMN: High-DPI 11x11 Animated Board + Timeline + Inspector -->
  <div class="col-center">
    <div class="card">
      <div class="board-wrap">
        <canvas id="board" width="660" height="660"></canvas>
        <div class="gameover-banner" id="gameover-banner">
          <div>
            <div class="go-title" id="go-title">Match Complete</div>
            <div class="go-sub" id="go-sub"></div>
          </div>
          <div style="display:flex;gap:6px;">
            <button class="primary" id="btn-go-rematch">↺ Play Again</button>
            <button id="btn-go-review">📼 Scrub Replay</button>
          </div>
        </div>
      </div>

      <div class="inspector-bar" id="inspector-bar">
        <span id="hover-info">Hover any tile on the 11×11 board for live cell, bomb fuse, hidden item &amp; blast-ETA inspection.</span>
        <span class="mono" id="pos-lbl">Step 0 / 0</span>
      </div>

      <!-- Timeline / Spectate Playback Controls -->
      <div class="bar">
        <button id="btn-first" title="First frame">⏮</button>
        <button id="btn-prev" title="Previous frame">◀</button>
        <button id="btn-play-pause" class="primary" title="Play / Pause (P)">▶ Play</button>
        <button id="btn-next" title="Next frame / Step">▶</button>
        <button id="btn-live" title="Jump to live frame">⏭ Live</button>
        <input type="range" id="scrubber" min="0" max="0" value="0">
        <select id="speed-sel" title="Playback / Spectate speed">
          <option value="2">2 fps</option>
          <option value="5" selected>5 fps</option>
          <option value="10">10 fps</option>
          <option value="20">20 fps</option>
        </select>
      </div>

      <div class="toggles-row">
        <label>POV:
          <select id="pov-sel" style="padding:2px 6px;font-size:11.5px;">
            <option value="god">God View (Full)</option>
            <option value="0">P1 (9×9 Fog)</option>
            <option value="1">P2 (9×9 Fog)</option>
            <option value="2">P3 (9×9 Fog)</option>
            <option value="3">P4 (9×9 Fog)</option>
          </select>
        </label>
        <label><input type="checkbox" id="chk-danger" checked> Blast Projection</label>
        <label><input type="checkbox" id="chk-hidden" checked> Hidden Items</label>
        <label><input type="checkbox" id="chk-hints" checked> Move Assist</label>
        <label><input type="checkbox" id="chk-coords" checked> Coords</label>
      </div>

      <div class="legend">
        <span class="leg-item"><span class="sw" style="background:#31ad43"></span>Turf</span>
        <span class="leg-item"><span class="sw" style="background:#94a3b8;border-color:#0f172a"></span>Hard Block</span>
        <span class="leg-item"><span class="sw" style="background:#d97706;border-color:#7c2d12"></span>Soft Brick</span>
        <span class="leg-item"><span class="sw" style="background:#1e293b;border-color:#facc15"></span>Bomb</span>
        <span class="leg-item"><span class="sw" style="background:#f97316;border-color:#fef08a"></span>Blast Beam</span>
        <span class="leg-item"><span class="sw" style="background:#0369a1;border-color:#facc15"></span>+B Bomb</span>
        <span class="leg-item"><span class="sw" style="background:#c2410c;border-color:#facc15"></span>+R Fire</span>
        <span class="leg-item"><span class="sw" style="background:#047857;border-color:#facc15"></span>K Kick</span>
      </div>
    </div>
  </div>

  <!-- RIGHT COLUMN: Live Agent Cards + Telemetry Sparkline + Combat Log / Trace Inspector -->
  <div class="col-right">
    <div class="card">
      <div class="card-title">
        <span>Live Telemetry</span>
        <span class="mono" id="match-id-lbl" style="font-size:10.5px;"></span>
      </div>
      <div class="kpi-strip">
        <div class="kpi"><div class="val" id="kpi-alive">4</div><div class="lbl">Alive</div></div>
        <div class="kpi"><div class="val" id="kpi-wood">36</div><div class="lbl">Wood</div></div>
        <div class="kpi"><div class="val" id="kpi-bombs">0</div><div class="lbl">Bombs</div></div>
        <div class="kpi"><div class="val" id="kpi-pups">0</div><div class="lbl">Items</div></div>
      </div>
      <canvas id="spark" width="380" height="54"></canvas>
    </div>

    <div class="card">
      <div class="card-title">
        <span>Agents (click to inspect / focus)</span>
        <span id="team-badge" style="font-size:10.5px;color:var(--accent);">Team 1: P1+P3 · Team 2: P2+P4</span>
      </div>
      <div class="agent-grid" id="agent-grid"></div>
    </div>

    <div class="card">
      <div class="subtabs">
        <button class="subtab active" data-rtab="feed">Combat Feed</button>
        <button class="subtab" data-rtab="trace">Agent Trace</button>
        <button class="subtab" data-rtab="acp">BenchFlow ACP</button>
        <button class="subtab" data-rtab="metrics">Metrics</button>
      </div>
      <div id="rtab-feed">
        <div class="feed" id="event-feed"></div>
      </div>
      <div id="rtab-trace" style="display:none;">
        <div style="display:flex;align-items:center;gap:6px;margin-bottom:6px;">
          <span style="font-size:11px;color:var(--muted);">Inspect seat:</span>
          <select id="trace-seat" style="padding:2px 7px;font-size:11.5px;">
            <option value="0">P1</option>
            <option value="1">P2</option>
            <option value="2">P3</option>
            <option value="3">P4</option>
          </select>
        </div>
        <pre class="trace-pre" id="trace-view">(Load a saved LLM/BenchFlow replay or finish a match to inspect agent traces.)</pre>
      </div>
      <div id="rtab-acp" style="display:none;">
        <pre class="trace-pre" id="acp-view">(No BenchFlow ACP trajectory loaded.)</pre>
      </div>
      <div id="rtab-metrics" style="display:none;">
        <pre class="trace-pre" id="metrics-view"></pre>
      </div>
    </div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
__SUPER_BOMBERMAN_GFX__
(() => {
  const SEAT_COLORS = ['#38bdf8', '#fb7185', '#34d399', '#fbbf24'];
  const SEAT_DARK   = ['#0369a1', '#be123c', '#047857', '#b45309'];
  const ACT_NAMES   = ['Stop', 'Up', 'Down', 'Left', 'Right', 'Bomb'];
  const TILE_NAMES  = {
    0:'Passage', 1:'Rigid Wall', 2:'Wood Crate', 3:'Bomb', 4:'Flames', 5:'Fog',
    6:'ExtraBomb (+1 Ammo)', 7:'IncrRange (+1 Blast)', 8:'Kick Boot',
    10:'Agent 0', 11:'Agent 1', 12:'Agent 2', 13:'Agent 3'
  };

  const $ = id => document.getElementById(id);
  const canvas = $('board');
  const ctx = canvas.getContext('2d');
  const sparkCanvas = $('spark');
  const sparkCtx = sparkCanvas.getContext('2d');

  // Application state
  let appMode = 'play';        // 'play' | 'spectate' | 'replay'
  let liveSnap = null;         // latest /api/state snapshot
  let frameCache = new Map();  // k -> frame
  let viewFrameIdx = 0;        // currently displayed frame index
  let isFollowingLive = true;
  let replayData = null;       // loaded saved replay payload (when appMode === 'replay')
  let selectedSeat = 0;
  let hoverCell = null;        // {r, c} or null
  let stepBusy = false;
  let queuedAction = null;     // buffered human action for realtime mode
  let spectateTimer = null;
  let rtTimer = null;
  let replayTimer = null;
  let lastDir = [2, 2, 1, 1];  // visual facing direction per agent

  function showToast(msg) {
    const t = $('toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(t._tid);
    t._tid = setTimeout(() => t.classList.remove('show'), 2600);
  }

  // Surface UI errors instead of silently leaving half-updated panels on screen.
  function reportUiError(where, err) {
    console.error(`[pommerman-web] ${where}:`, err);
    try { showToast(`UI error in ${where}: ${err && err.message ? err.message : err}`); } catch (_) {}
  }
  window.addEventListener('error', e => reportUiError('page', e.error || e.message));
  window.addEventListener('unhandledrejection', e => reportUiError('async', e.reason));

  async function apiGet(url) {
    const r = await fetch(url);
    return await r.json();
  }
  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    });
    return await r.json();
  }

  function activeFrame() {
    if (appMode === 'replay' && replayData && replayData.frames.length) {
      const k = Math.max(0, Math.min(replayData.frames.length - 1, viewFrameIdx));
      return replayData.frames[k];
    }
    if (frameCache.has(viewFrameIdx)) return frameCache.get(viewFrameIdx);
    return liveSnap ? liveSnap.frame : null;
  }

  function activeConfig() {
    if (appMode === 'replay' && replayData) return replayData.config;
    return liveSnap ? liveSnap.config : { mode: 'team', board_size: 11, max_steps: 400, agent_view_size: 4 };
  }

  function activeSeats() {
    if (appMode === 'replay' && replayData) return replayData.seats;
    return liveSnap ? liveSnap.seats : ['human', 'simple', 'simple', 'simple'];
  }

  function totalFrames() {
    if (appMode === 'replay' && replayData) return replayData.frames.length;
    return liveSnap ? liveSnap.total_frames : 0;
  }

  function updateFacingFromFrame(frame) {
    if (!frame || !frame.actions) return;
    for (let i = 0; i < 4; i++) {
      const a = frame.actions[i];
      if (a >= 1 && a <= 4) lastDir[i] = a;
    }
  }

  function stopAllTimers() {
    clearInterval(spectateTimer); spectateTimer = null;
    clearInterval(rtTimer); rtTimer = null;
    clearInterval(replayTimer); replayTimer = null;
    $('btn-play-pause').textContent = '▶ Play';
    $('btn-rt-toggle').textContent = '▶ Go';
  }

  function applyLiveSnapshot(snap) {
    liveSnap = snap;
    // A live step that was in flight when the user switched to Saved Replays must
    // not repaint the screen with live data.
    if (appMode === 'replay') return;
    if (snap && snap.frame) {
      frameCache.set(snap.frame.k, snap.frame);
      updateFacingFromFrame(snap.frame);
      if (isFollowingLive) viewFrameIdx = snap.frame.k;
    }
    syncHeaderAndUI();
    if (snap && snap.done) {
      stopAllTimers();
    }
  }

  async function selectFrame(k) {
    const maxK = Math.max(0, totalFrames() - 1);
    const clamped = Math.max(0, Math.min(maxK, k));
    viewFrameIdx = clamped;
    isFollowingLive = (appMode !== 'replay' && clamped === maxK);
    if (appMode !== 'replay' && !frameCache.has(clamped)) {
      const res = await apiGet(`/api/frame?k=${clamped}`);
      if (res.ok && res.frame) frameCache.set(clamped, res.frame);
    }
    syncHeaderAndUI();
  }

  async function doStep(humanAction = null) {
    if (stepBusy || !liveSnap || liveSnap.done) return;
    stepBusy = true;
    try {
      const radio = [+$('radio-w0').value, +$('radio-w1').value];
      const res = await apiPost('/api/step', { action: humanAction, radio });
      if (res.ok) {
        isFollowingLive = true;
        applyLiveSnapshot(res);
      } else if (res.error) {
        showToast(res.error);
      }
    } finally {
      stepBusy = false;
    }
  }

  async function startNewMatch(seedOverride = null) {
    stopAllTimers();
    frameCache.clear();
    isFollowingLive = true;
    viewFrameIdx = 0;
    lastDir = [2, 2, 1, 1];

    const mode = $('cfg-mode').value;
    const seed = seedOverride !== null ? seedOverride : (+$('cfg-seed').value || 0);
    $('cfg-seed').value = seed;
    const maxSteps = +$('cfg-max-steps').value || 400;
    const hsVal = $('cfg-human-seat').value;
    const humanSeat = (appMode === 'spectate' || hsVal === 'none') ? null : +hsVal;
    const seats = [0, 1, 2, 3].map(i => $(`seat-${i}`).value);
    if (humanSeat === null) {
      for (let i = 0; i < 4; i++) if (seats[i] === 'human') seats[i] = 'simple';
    } else {
      for (let i = 0; i < 4; i++) {
        if (i === humanSeat) seats[i] = 'human';
        else if (seats[i] === 'human') seats[i] = 'simple';
      }
    }

    const rules = $('cfg-rules').value;
    const res = await apiPost('/api/new', {
      mode, seed, max_steps: maxSteps, human_seat: humanSeat, seats, rules
    });
    if (res.ok) {
      applyLiveSnapshot(res);
      if (humanSeat !== null && mode !== 'ffa') {
        $('pov-sel').value = 'god';
      }
      showToast(`Started ${mode.toUpperCase()} match (seed ${seed})`);
    } else {
      showToast(res.error || 'Failed to start match');
    }
  }

  function togglePlayPause() {
    if (appMode === 'replay') {
      if (replayTimer) {
        clearInterval(replayTimer); replayTimer = null;
        $('btn-play-pause').textContent = '▶ Play';
      } else {
        const fps = +$('speed-sel').value || 5;
        $('btn-play-pause').textContent = '⏸ Pause';
        replayTimer = setInterval(() => {
          if (!replayData || viewFrameIdx >= replayData.frames.length - 1) {
            clearInterval(replayTimer); replayTimer = null;
            $('btn-play-pause').textContent = '▶ Play';
            return;
          }
          selectFrame(viewFrameIdx + 1);
        }, Math.round(1000 / fps));
      }
      return;
    }

    // Live spectate / auto-advance
    if (spectateTimer) {
      clearInterval(spectateTimer); spectateTimer = null;
      $('btn-play-pause').textContent = '▶ Play';
    } else {
      if (!liveSnap) return;
      if (liveSnap.done && viewFrameIdx < totalFrames() - 1) {
        const fps = +$('speed-sel').value || 5;
        $('btn-play-pause').textContent = '⏸ Pause';
        spectateTimer = setInterval(() => {
          if (viewFrameIdx >= totalFrames() - 1) {
            clearInterval(spectateTimer); spectateTimer = null;
            $('btn-play-pause').textContent = '▶ Play';
            return;
          }
          selectFrame(viewFrameIdx + 1);
        }, Math.round(1000 / fps));
        return;
      }
      const fps = +$('speed-sel').value || 5;
      $('btn-play-pause').textContent = '⏸ Pause';
      spectateTimer = setInterval(() => {
        if (!liveSnap || liveSnap.done) {
          stopAllTimers();
          return;
        }
        const act = queuedAction !== null ? queuedAction : 0;
        queuedAction = null;
        doStep(act);
      }, Math.round(1000 / fps));
    }
  }

  function toggleRealtime() {
    if (rtTimer) {
      clearInterval(rtTimer); rtTimer = null;
      $('btn-rt-toggle').textContent = '▶ Go';
    } else {
      const ms = +$('rt-ms').value || 440;
      $('btn-rt-toggle').textContent = '⏸ Pause';
      rtTimer = setInterval(() => {
        if (!liveSnap || liveSnap.done) {
          stopAllTimers();
          return;
        }
        const act = queuedAction !== null ? queuedAction : 0;
        queuedAction = null;
        doStep(act);
      }, ms);
    }
  }

  function triggerHumanAction(act) {
    if (appMode === 'replay' || !liveSnap || liveSnap.done) return;
    if (liveSnap.human_seat === null) {
      doStep(null);
      return;
    }
    const humanAgent = liveSnap.frame.agents[liveSnap.human_seat];
    if (!humanAgent || !humanAgent.alive) {
      doStep(0);
      return;
    }
    if ($('play-pacing').value === 'realtime') {
      queuedAction = act;
      if (!rtTimer) toggleRealtime();
    } else {
      doStep(act);
    }
  }

  function setAppMode(nextMode) {
    stopAllTimers();
    appMode = nextMode;
    document.querySelectorAll('.mode-tab').forEach(b => {
      b.classList.toggle('active', b.dataset.appmode === nextMode);
    });
    const isSb = nextMode === 'scoreboard';
    $('scoreboard-view').classList.toggle('show', isSb);
    $('main-shell').style.display = isSb ? 'none' : '';
    $('card-setup').style.display = nextMode === 'replay' ? 'none' : 'block';
    $('card-controls').style.display = nextMode === 'play' ? 'block' : 'none';
    $('card-replays').style.display = nextMode === 'replay' ? 'block' : 'none';

    if (nextMode === 'spectate') {
      $('cfg-human-seat').value = 'none';
      if (liveSnap && liveSnap.human_seat !== null) {
        startNewMatch(liveSnap.seed);
      }
    } else if (nextMode === 'play') {
      if ($('cfg-human-seat').value === 'none') $('cfg-human-seat').value = '0';
      if (liveSnap && liveSnap.human_seat === null) {
        startNewMatch(liveSnap.seed);
      }
    } else if (nextMode === 'replay') {
      refreshReplays();
    } else if (nextMode === 'scoreboard') {
      refreshScoreboards();
    }
    syncHeaderAndUI();
  }

  async function refreshScoreboards() {
    const res = await apiGet('/api/scoreboards');
    const body = $('sb-body');
    const mEl = $('sb-matches');
    if (!res.ok || !res.scoreboards || !res.scoreboards.length) {
      body.innerHTML = '<div style="color:var(--muted);padding:10px;">No tournament leaderboard.json files found in replay directories yet.</div>';
      mEl.innerHTML = '';
      return;
    }
    const sb = res.scoreboards[0];
    $('sb-title').textContent = `🏆 Tournament Scoreboard — ${sb.name} (${sb.num_matches} matches · ${(sb.roster || []).length} models)`;
    const rows = (sb.leaderboard || []).map((r, idx) => `
      <tr>
        <td><b>#${idx + 1}</b></td>
        <td><b>${esc(r.agent)}</b></td>
        <td><span class="elo-pill">${Number(r.elo).toFixed(1)}</span></td>
        <td>${r.games}</td>
        <td>${Number(r.points).toFixed(2)}</td>
        <td>${r.wins}</td>
        <td>${r.ties_alive}</td>
        <td>${Number(r.avg_rank).toFixed(2)}</td>
        <td>${Number(r.avg_survival).toFixed(1)}</td>
        <td>${r.kills}</td>
        <td>${r.self_kills}</td>
        <td>${r.timeouts}</td>
        <td>${Number(r.danger_pct).toFixed(1)}%</td>
        <td>${Number(r.mean_latency_s).toFixed(2)}s</td>
      </tr>
    `).join('');
    body.innerHTML = `
      <table class="sb-table">
        <thead><tr><th>Rank</th><th>Model</th><th>Elo</th><th>Games</th><th>Pts</th><th>Wins</th><th>Ties</th><th>Avg Rank</th><th>Avg Surv</th><th>Kills</th><th>Self-Kill</th><th>Timeouts</th><th>Danger</th><th>Latency</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>
    `;
    const mRows = (sb.matches || []).map(m => {
      const out = m.outcome || {};
      const seatsTxt = (m.seats || []).map((s, i) => `P${i + 1}: ${s}`).join(' · ');
      const steps = out.total_steps || out.steps || '?';
      const archName = (m.archive_rel || '').split('/').pop();
      return `
        <tr>
          <td class="mono">${esc(m.match_id)}</td>
          <td>${m.seed}</td>
          <td style="font-size:11.5px;">${esc(seatsTxt)}</td>
          <td>${esc(out.result || '?')}</td>
          <td>${steps}</td>
          <td><button class="primary sb-watch-btn" data-arch="${esc(archName)}">▶ Watch</button></td>
        </tr>
      `;
    }).join('');
    mEl.innerHTML = `
      <table class="sb-table">
        <thead><tr><th>Match</th><th>Seed</th><th>Seats</th><th>Result</th><th>Steps</th><th>Replay</th></tr></thead>
        <tbody>${mRows}</tbody>
      </table>
    `;
    mEl.querySelectorAll('.sb-watch-btn').forEach(btn => {
      btn.onclick = async () => {
        const arch = btn.dataset.arch;
        const loaded = await apiGet(`/api/replay?path=${encodeURIComponent(arch)}`);
        if (loaded.ok && loaded.replay) {
          replayData = loaded.replay;
          viewFrameIdx = 0;
          lastDir = [2, 2, 1, 1];
          setAppMode('replay');
          showToast(`Loaded replay: ${replayData.match_id}`);
        } else {
          showToast(loaded.error || 'Could not load replay');
        }
      };
    });
  }

  async function refreshReplays() {
    const res = await apiGet('/api/replays');
    const el = $('replay-list');
    if (!res.ok || !res.replays || !res.replays.length) {
      el.innerHTML = '<div style="color:var(--muted);font-size:12px;">No saved replays found yet. Play or save a match first!</div>';
      return;
    }
    el.innerHTML = res.replays.map(r => `
      <div class="rep-item" data-rid="${r.id}">
        <div class="rep-name">${esc(r.name)}</div>
        <div class="rep-meta">${esc(String(r.mode).toUpperCase())} · seed ${r.seed} · ${r.steps} steps · ${esc(r.result)} ${r.winners && r.winners.length ? '(W: '+r.winners.join(',')+')' : ''}</div>
      </div>
    `).join('');
    el.querySelectorAll('.rep-item').forEach(item => {
      item.onclick = async () => {
        el.querySelectorAll('.rep-item').forEach(x => x.classList.remove('active'));
        item.classList.add('active');
        const loaded = await apiGet(`/api/replay?id=${item.dataset.rid}`);
        if (loaded.ok && loaded.replay) {
          stopAllTimers();
          replayData = loaded.replay;
          viewFrameIdx = 0;
          isFollowingLive = false;
          lastDir = [2, 2, 1, 1];
          if (appMode !== 'replay') setAppMode('replay');
          $('gameover-banner').classList.remove('show');
          syncHeaderAndUI();
          showToast(`Loaded replay: ${replayData.match_id}`);
        } else {
          showToast(loaded.error || 'Failed to load replay');
        }
      };
    });
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
  }

  function syncHeaderAndUI() {
    try {
      syncHeaderAndUIUnsafe();
    } catch (err) {
      reportUiError('syncHeaderAndUI', err);
    }
  }

  function syncHeaderAndUIUnsafe() {
    const frame = activeFrame();
    const cfg = activeConfig();
    const seats = activeSeats();
    const nFrames = totalFrames();

    $('pill-mode').textContent = String(cfg.mode || 'team').toUpperCase();
    $('pill-seed').textContent = `seed ${appMode === 'replay' && replayData ? replayData.seed : (liveSnap ? liveSnap.seed : 0)}`;
    $('team-badge').textContent = cfg.mode === 'ffa' ? 'Free-For-All (Every seat solo)' : 'Team 1: P1+P3 · Team 2: P2+P4';
    $('match-id-lbl').textContent = appMode === 'replay' && replayData ? replayData.match_id : (liveSnap ? liveSnap.match_id : '');
    $('radio-box').classList.toggle('show', appMode === 'play' && cfg.mode === 'team_radio');

    const statusPill = $('pill-status');
    const done = appMode === 'replay' ? true : Boolean(liveSnap && liveSnap.done);
    const outcome = appMode === 'replay' && replayData ? replayData.outcome : (liveSnap ? liveSnap.outcome : null);
    if (appMode === 'replay') {
      statusPill.textContent = 'REPLAY';
      statusPill.className = 'pill warn';
    } else if (done) {
      statusPill.textContent = outcome && outcome.result === 'Tie' ? 'TIE' : 'FINISHED';
      statusPill.className = 'pill warn';
    } else if (!isFollowingLive) {
      statusPill.textContent = 'SCRUBBING';
      statusPill.className = 'pill warn';
    } else {
      statusPill.textContent = 'LIVE';
      statusPill.className = 'pill ok';
    }

    const scrub = $('scrubber');
    scrub.max = Math.max(0, nFrames - 1);
    scrub.value = Math.min(viewFrameIdx, Math.max(0, nFrames - 1));
    const clockTxt = frame ? roundClockLabel(cfg, frame.step) : '';
    $('pos-lbl').textContent = frame
      ? `${clockTxt ? clockTxt + ' · ' : ''}Step ${frame.step} / ${cfg.max_steps} (frame ${frame.k}/${Math.max(0, nFrames - 1)})`
      : 'Step 0';
    $('pos-lbl').classList.toggle('hurry', Boolean(clockTxt && clockTxt.includes('HURRY')));

    // Game-over banner
    const banner = $('gameover-banner');
    if (appMode !== 'replay' && liveSnap && liveSnap.done && isFollowingLive && outcome) {
      banner.classList.add('show');
      if (outcome.result === 'Tie') {
        $('go-title').textContent = '🤝 Match Drawn (Tie)';
      } else {
        const humanWon = liveSnap.human_seat !== null && outcome.winners.includes(liveSnap.human_seat);
        const humanPlayed = liveSnap.human_seat !== null;
        $('go-title').textContent = humanPlayed
          ? (humanWon ? '🏆 Victory! You Won!' : '💥 Defeat — Better Luck Next Round')
          : `🏆 Winner: ${outcome.winners.map(w => 'P' + (w + 1)).join(' & ')}`;
      }
      $('go-sub').textContent = `Finished in ${outcome.steps} steps · Winners: [${outcome.winners.join(', ')}]`;
    } else {
      banner.classList.remove('show');
    }

    // Move hints on D-pad
    const hints = (appMode === 'play' && liveSnap && isFollowingLive) ? (liveSnap.hints || []) : [];
    for (let a = 0; a < 6; a++) {
      const btn = $(`act-${a}`);
      if (!btn) continue;
      btn.classList.remove('hint-safe', 'hint-danger', 'hint-blocked');
      const h = hints.find(x => x.action === a);
      if (h && $('chk-hints').checked) {
        if (!h.valid) btn.classList.add('hint-blocked');
        else if (h.danger_eta !== null && h.danger_eta <= 2) btn.classList.add('hint-danger');
        else if (h.danger_eta === null) btn.classList.add('hint-safe');
      }
    }

    if (!frame) return;

    // Telemetry KPIs
    const st = frame.stats || {
      alive: frame.agents.filter(a => a.alive).length,
      wood: frame.board.flat().filter(v => v === 2).length,
      bombs: frame.bombs.length,
      powerups: frame.board.flat().filter(v => v === 6 || v === 7 || v === 8).length,
    };
    $('kpi-alive').textContent = st.alive;
    $('kpi-wood').textContent = st.wood;
    $('kpi-bombs').textContent = st.bombs;
    $('kpi-pups').textContent = st.powerups;

    // Render each panel independently so one failing panel cannot leave the others stale.
    const panels = [
      ['sparkline', () => renderSparkline()],
      ['agent cards', () => renderAgentCards(frame, seats, cfg)],
      ['combat feed', () => renderFeed()],
      ['trace panels', () => renderTracePanels(frame)],
      ['hover bar', () => updateHoverBar()],
    ];
    for (const [name, fn] of panels) {
      try { fn(); } catch (err) { reportUiError(name, err); }
    }
  }

  function renderAgentCards(frame, seats, cfg) {
    const grid = $('agent-grid');
    const humanSeat = (appMode !== 'replay' && liveSnap) ? liveSnap.human_seat : null;
    grid.innerHTML = frame.agents.map(a => {
      const id = a.id;
      const isHuman = humanSeat === id;
      const teamTxt = cfg.mode === 'ffa' ? 'FFA' : (id === 0 || id === 2 ? 'T0' : 'T1');
      const act = frame.actions ? ACT_NAMES[frame.actions[id]] || '-' : '-';
      const lat = frame.latencies_ms ? `${Number(frame.latencies_ms[id] || 0).toFixed(1)}ms` : '';
      const rad = frame.radio && frame.radio[id] ? frame.radio[id] : null;
      const dangerPct = a.alive_steps ? Math.round(100 * (a.danger_steps || 0) / a.alive_steps) : 0;
      const statusBadge = a.alive
        ? (a.danger_eta !== null && a.danger_eta !== undefined
            ? `<span class="stat-chip danger-chip">⚠ T-${a.danger_eta}</span>`
            : `<span class="stat-chip" style="color:#6ee7b7;">● ALIVE</span>`)
        : `<span class="stat-chip danger-chip">☠ ${esc((a.death_cause || 'DEAD').replace(/_/g, ' '))}</span>`;

      return `
        <div class="acard ${a.alive ? '' : 'dead'} ${isHuman ? 'human-card' : ''} ${selectedSeat === id ? 'selected-seat' : ''}"
             data-sid="${id}" style="border-left-color:${SEAT_COLORS[id]}">
          <div class="acard-head">
            <div class="acard-name">
              <span style="color:${SEAT_COLORS[id]}">P${id + 1}</span>
              ${isHuman ? '👤 YOU' : esc(seats[id] || 'bot')}
              <span style="font-size:10px;color:var(--muted);">(${teamTxt})</span>
            </div>
            ${statusBadge}
          </div>
          <div class="acard-stats">
            <span class="stat-chip" title="Bomb Ammo">💣 ${a.ammo}${a.max_ammo ? '/'+a.max_ammo : ''}</span>
            <span class="stat-chip" title="Blast Range">🔥 R${a.range}</span>
            <span class="stat-chip" title="Kick Ability">${a.kick ? '🥾 Kick' : '—'}</span>
            ${a.kills ? `<span class="stat-chip" style="color:#fde047;">⚔ ${a.kills}</span>` : ''}
            ${a.wood_destroyed ? `<span class="stat-chip">🪵 ${a.wood_destroyed}</span>` : ''}
          </div>
          <div class="acard-meta">
            <span>Pos (${a.r},${a.c}) · Act <b>${esc(act)}</b></span>
            <span class="mono">${lat}${dangerPct ? ' · ⚠'+dangerPct+'%' : ''}</span>
          </div>
          ${rad ? `<div class="radio-pill">📡 Radio: [${rad[0]}, ${rad[1]}]</div>` : ''}
        </div>
      `;
    }).join('');

    grid.querySelectorAll('.acard').forEach(card => {
      card.onclick = () => {
        selectedSeat = +card.dataset.sid;
        $('trace-seat').value = String(selectedSeat);
        syncHeaderAndUI();
      };
    });
  }

  function renderSparkline() {
    const W = sparkCanvas.width, H = sparkCanvas.height;
    sparkCtx.clearRect(0, 0, W, H);
    let pts = [];
    if (appMode === 'replay' && replayData) {
      pts = replayData.frames.map(f => ({
        k: f.k,
        wood: f.board.flat().filter(v => v === 2).length,
        bombs: f.bombs.length
      }));
    } else if (liveSnap && liveSnap.sparkline) {
      pts = liveSnap.sparkline;
    }
    if (pts.length < 2) {
      sparkCtx.fillStyle = '#64748b';
      sparkCtx.font = '11px system-ui';
      sparkCtx.fillText('Live Wood & Bomb activity chart appears as match progresses', 10, 30);
      return;
    }
    const maxWood = Math.max(1, ...pts.map(p => p.wood));
    const maxBombs = Math.max(4, ...pts.map(p => p.bombs));

    // Wood area
    sparkCtx.beginPath();
    pts.forEach((p, i) => {
      const x = (i / (pts.length - 1)) * (W - 8) + 4;
      const y = H - 6 - (p.wood / maxWood) * (H - 14);
      if (i === 0) sparkCtx.moveTo(x, y); else sparkCtx.lineTo(x, y);
    });
    sparkCtx.strokeStyle = '#d97706';
    sparkCtx.lineWidth = 1.8;
    sparkCtx.stroke();

    // Active bombs line
    sparkCtx.beginPath();
    pts.forEach((p, i) => {
      const x = (i / (pts.length - 1)) * (W - 8) + 4;
      const y = H - 6 - (p.bombs / maxBombs) * (H - 14);
      if (i === 0) sparkCtx.moveTo(x, y); else sparkCtx.lineTo(x, y);
    });
    sparkCtx.strokeStyle = '#f43f5e';
    sparkCtx.lineWidth = 1.5;
    sparkCtx.stroke();

    // Current frame marker
    const curX = (Math.min(viewFrameIdx, pts.length - 1) / (pts.length - 1)) * (W - 8) + 4;
    sparkCtx.strokeStyle = 'rgba(56,189,248,0.85)';
    sparkCtx.lineWidth = 1.5;
    sparkCtx.beginPath(); sparkCtx.moveTo(curX, 2); sparkCtx.lineTo(curX, H - 2); sparkCtx.stroke();

    sparkCtx.fillStyle = '#94a3b8';
    sparkCtx.font = '10px ui-monospace, monospace';
    sparkCtx.fillText('Wood (amber) · Bombs (rose)', 8, 12);
  }

  function renderFeed() {
    const el = $('event-feed');
    let events = [];
    if (appMode === 'replay' && replayData) {
      for (const dm of replayData.death_markers || []) {
        events.push({ step: dm.frame, kind: 'death', text: `P${dm.agent_id + 1} eliminated (${dm.cause})` });
      }
      for (const tm of replayData.timeout_markers || []) {
        events.push({ step: tm, kind: 'blast', text: `Timeout occurred on frame ${tm}` });
      }
      events.sort((a, b) => b.step - a.step);
    } else if (liveSnap && liveSnap.events) {
      events = [...liveSnap.events].reverse();
    }

    if (!events.length) {
      el.innerHTML = '<div style="color:var(--muted);font-size:11.5px;padding:6px;">No combat events yet — move or plant bombs to get started!</div>';
      return;
    }
    el.innerHTML = events.slice(0, 60).map(ev => `
      <div class="ev-row ev-${esc(ev.kind || 'info')}" data-step="${ev.step}">
        <span class="ev-step mono">t=${ev.step}</span>
        <span>${esc(ev.text)}</span>
      </div>
    `).join('');
    el.querySelectorAll('.ev-row').forEach(row => {
      row.onclick = () => selectFrame(+row.dataset.step);
    });
  }

  function renderTracePanels(frame) {
    const sid = String(selectedSeat);
    if (appMode === 'replay' && replayData) {
      const seatTraces = (replayData.agent_traces || {})[sid] || {};
      const rec = seatTraces[String(Math.max(0, frame.k - 1))] || seatTraces[String(frame.k)];
      $('trace-view').textContent = rec
        ? JSON.stringify(rec, null, 2)
        : `(No per-step LLM/agent trace recorded for P${+sid + 1} at frame ${frame.k}.)`;
      const acp = (replayData.benchflow_acp || {})[sid];
      $('acp-view').textContent = acp && acp.length
        ? JSON.stringify(acp, null, 2)
        : `(No BenchFlow ACP trajectory for P${+sid + 1}.)`;
      $('metrics-view').textContent = JSON.stringify(replayData.metrics || {}, null, 2);
    } else if (liveSnap) {
      const a = frame.agents[selectedSeat];
      $('trace-view').textContent = JSON.stringify({
        seat: selectedSeat,
        spec: liveSnap.seats[selectedSeat],
        step: frame.step,
        action: frame.actions ? ACT_NAMES[frame.actions[selectedSeat]] : null,
        latency_ms: frame.latencies_ms ? frame.latencies_ms[selectedSeat] : null,
        agent_state: a,
      }, null, 2);
      $('acp-view').textContent = '(Switch to "Saved Replays" and load a BenchFlow arena match to inspect full ACP trajectories.)';
      $('metrics-view').textContent = JSON.stringify({
        match_id: liveSnap.match_id,
        mode: liveSnap.config.mode,
        seed: liveSnap.seed,
        step: frame.step,
        stats: frame.stats,
        outcome: liveSnap.outcome,
      }, null, 2);
    }
  }

  function updateHoverBar() {
    // Only rewrite the hover text; #pos-lbl lives in the same bar and must survive.
    const info = $('hover-info');
    const frame = activeFrame();
    if (!frame || !hoverCell) return;
    const { r, c } = hoverCell;
    const tile = frame.board[r][c];
    const parts = [`<strong>(${r}, ${c})</strong>`, TILE_NAMES[tile] || `Tile ${tile}`];
    const bomb = frame.bombs.find(b => b.r === r && b.c === c);
    if (bomb) parts.push(`💣 Owner P${bomb.owner + 1} · Fuse <strong>${bomb.life}</strong> · Range ${bomb.range}${bomb.dir ? ' · Sliding '+ACT_NAMES[bomb.dir] : ''}`);
    const flame = frame.flames.find(f => f.r === r && f.c === c);
    if (flame) parts.push(`🔥 Flame life ${flame.life}`);
    const dCell = (frame.danger || []).find(d => d[0] === r && d[1] === c);
    if (dCell) parts.push(`<span style="color:#fb7185;">⚠ Burns in <strong>T-${dCell[2]}</strong></span>`);
    if ($('pov-sel').value === 'god' && $('chk-hidden').checked) {
      const hi = (frame.hidden_items || []).find(x => x.r === r && x.c === c);
      if (hi && tile === 2) parts.push(`🎁 Hidden: <strong>${hi.label}</strong>`);
    }
    const ag = frame.agents.find(a => a.alive && a.r === r && a.c === c);
    if (ag) parts.push(`Agent <strong style="color:${SEAT_COLORS[ag.id]}">P${ag.id + 1}</strong> (Ammo ${ag.ammo}, R${ag.range}${ag.kick ? ', Kick' : ''})`);
    info.innerHTML = parts.join(' · ');
  }

  // ============== SUPER BOMBERMAN 16-BIT CANVAS RENDERER ==============
  function drawBoard(nowMs) {
    const frame = activeFrame();
    const cfg = activeConfig();
    const pov = $('pov-sel').value;
    const povSeat = pov === 'god' ? null : +pov;
    const humanSeat = (appMode !== 'replay' && liveSnap) ? liveSnap.human_seat : null;
    const outcome = (appMode === 'replay' && replayData) ? replayData.outcome : (liveSnap ? liveSnap.outcome : null);
    const isEndFrame = frame && viewFrameIdx === Math.max(0, totalFrames() - 1);
    const winners = (isEndFrame && outcome && outcome.winners) ? outcome.winners : [];
    const showHints = appMode === 'play' && liveSnap && liveSnap.human_seat !== null && isFollowingLive && $('chk-hints').checked;

    renderSuperBombermanBoard(ctx, canvas, frame, cfg, nowMs, {
      povSeat,
      showCoords: $('chk-coords').checked,
      showDanger: $('chk-danger').checked,
      showHidden: $('chk-hidden').checked,
      showHints,
      hints: showHints ? (liveSnap.hints || []) : [],
      humanSeat,
      selectedSeat,
      lastDir,
      winners,
      hoverCell,
    });
  }

  function animate(now) {
    drawBoard(now);
    requestAnimationFrame(animate);
  }

  // ============== EVENT LISTENERS ==============
  document.querySelectorAll('.mode-tab').forEach(btn => {
    btn.onclick = () => setAppMode(btn.dataset.appmode);
  });

  document.querySelectorAll('.subtab').forEach(btn => {
    btn.onclick = () => {
      document.querySelectorAll('.subtab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const target = btn.dataset.rtab;
      ['feed', 'trace', 'acp', 'metrics'].forEach(t => {
        $(`rtab-${t}`).style.display = t === target ? 'block' : 'none';
      });
    };
  });

  $('cfg-human-seat').onchange = () => {
    const v = $('cfg-human-seat').value;
    for (let i = 0; i < 4; i++) {
      const sel = $(`seat-${i}`);
      if (v !== 'none' && +v === i) sel.value = 'human';
      else if (sel.value === 'human') sel.value = 'simple';
    }
  };

  $('btn-rand-seed').onclick = () => {
    $('cfg-seed').value = Math.floor(Math.random() * 100000);
  };
  $('btn-start').onclick = () => startNewMatch();
  $('btn-restart').onclick = () => startNewMatch(+$('cfg-seed').value || 0);
  $('btn-go-rematch').onclick = () => startNewMatch((+$('cfg-seed').value || 0) + 1);
  $('btn-go-review').onclick = () => {
    $('gameover-banner').classList.remove('show');
    selectFrame(0);
  };

  $('play-pacing').onchange = () => {
    stopAllTimers();
    $('rt-speed-wrap').style.display = $('play-pacing').value === 'realtime' ? 'block' : 'none';
  };
  $('rt-ms').oninput = () => {
    $('rt-ms-lbl').textContent = `${$('rt-ms').value} ms / tick`;
    if (rtTimer) { stopAllTimers(); toggleRealtime(); }
  };
  $('btn-rt-toggle').onclick = toggleRealtime;

  for (let a = 0; a < 6; a++) {
    $(`act-${a}`).onclick = () => triggerHumanAction(a);
  }
  $('btn-ai-step').onclick = () => doStep(0);

  $('btn-first').onclick = () => { stopAllTimers(); selectFrame(0); };
  $('btn-prev').onclick = () => { stopAllTimers(); selectFrame(viewFrameIdx - 1); };
  $('btn-next').onclick = () => {
    if (appMode !== 'replay' && isFollowingLive && liveSnap && !liveSnap.done) {
      doStep(0);
    } else {
      selectFrame(viewFrameIdx + 1);
    }
  };
  $('btn-live').onclick = () => { stopAllTimers(); selectFrame(Math.max(0, totalFrames() - 1)); };
  $('btn-play-pause').onclick = togglePlayPause;
  $('scrubber').oninput = e => { stopAllTimers(); selectFrame(+e.target.value); };
  $('speed-sel').onchange = () => {
    if (spectateTimer || replayTimer) { togglePlayPause(); togglePlayPause(); }
  };

  ['pov-sel', 'chk-danger', 'chk-hidden', 'chk-hints', 'chk-coords'].forEach(id => {
    $(id).onchange = () => syncHeaderAndUI();
  });
  $('trace-seat').onchange = e => { selectedSeat = +e.target.value; syncHeaderAndUI(); };
  $('btn-refresh-replays').onclick = refreshReplays;
  $('btn-refresh-sb').onclick = refreshScoreboards;

  $('btn-download-html').onclick = () => {
    window.location.href = '/api/export/html';
  };
  $('btn-save-archive').onclick = async () => {
    const res = await apiPost('/api/export/save', {});
    if (res.ok) {
      showToast(`Saved archive -> ${res.archive_dir}`);
    } else {
      showToast(res.error || 'Save failed');
    }
  };

  // Board mouse hover inspector
  canvas.addEventListener('mousemove', e => {
    const rect = canvas.getBoundingClientRect();
    const N = activeConfig().board_size || 11;
    const pad = $('chk-coords').checked ? 24 : 14;
    const cell = (rect.width - pad * 2) / N;
    const c = Math.floor((e.clientX - rect.left - pad) / cell);
    const r = Math.floor((e.clientY - rect.top - pad) / cell);
    if (r >= 0 && r < N && c >= 0 && c < N) {
      hoverCell = { r, c };
      updateHoverBar();
    } else {
      hoverCell = null;
    }
  });
  canvas.addEventListener('mouseleave', () => { hoverCell = null; });

  // Keyboard controls
  window.addEventListener('keydown', e => {
    const tag = (e.target && e.target.tagName) || '';
    if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return;
    const k = e.key.toLowerCase();
    if (appMode === 'play' && liveSnap && liveSnap.human_seat !== null && !liveSnap.done) {
      if (k === 'w' || e.key === 'ArrowUp')    { e.preventDefault(); triggerHumanAction(1); return; }
      if (k === 's' || e.key === 'ArrowDown')  { e.preventDefault(); triggerHumanAction(2); return; }
      if (k === 'a' || e.key === 'ArrowLeft')  { e.preventDefault(); triggerHumanAction(3); return; }
      if (k === 'd' || e.key === 'ArrowRight') { e.preventDefault(); triggerHumanAction(4); return; }
      if (e.key === ' ' || k === 'b')          { e.preventDefault(); triggerHumanAction(5); return; }
      if (k === 'x' || k === '.')              { e.preventDefault(); triggerHumanAction(0); return; }
    } else {
      if (e.key === 'ArrowLeft')  { e.preventDefault(); stopAllTimers(); selectFrame(viewFrameIdx - 1); return; }
      if (e.key === 'ArrowRight') { e.preventDefault(); $('btn-next').click(); return; }
      if (e.key === ' ')          { e.preventDefault(); togglePlayPause(); return; }
    }
    if (k === 'p') { e.preventDefault(); ($('play-pacing').value === 'realtime' && appMode === 'play') ? toggleRealtime() : togglePlayPause(); }
    if (k === 'r' && appMode !== 'replay') { e.preventDefault(); startNewMatch(+$('cfg-seed').value || 0); }
  });

  // Boot
  (async () => {
    const snap = await apiGet('/api/state');
    if (snap && snap.frame) {
      $('cfg-mode').value = snap.config.mode;
      $('cfg-seed').value = snap.seed;
      $('cfg-max-steps').value = snap.config.max_steps;
      $('cfg-human-seat').value = snap.human_seat === null ? 'none' : String(snap.human_seat);
      for (let i = 0; i < 4; i++) {
        const s = snap.seats[i];
        const sel = $(`seat-${i}`);
        if (![...sel.options].some(o => o.value === s)) {
          const opt = document.createElement('option');
          opt.value = s; opt.textContent = s;
          sel.appendChild(opt);
        }
        sel.value = s;
      }
      $('cfg-rules').value = (snap.config && snap.config.rules) || 'classic';
      if (snap.human_seat === null) setAppMode('spectate');
      applyLiveSnapshot(snap);
    }
    $('cfg-rules').addEventListener('change', () => {
      $('cfg-max-steps').value = $('cfg-rules').value === 'arcade' ? __ARCADE_STEPS__ : 400;
    });
    requestAnimationFrame(animate);
  })();
})();
</script>
</body>
</html>
"""


def render_web_app_html() -> str:
    """Return the self-contained HTML for the live Pommerman Web Game & Viewer."""
    return _WEB_GAME_HTML.replace("__SUPER_BOMBERMAN_GFX__", SUPER_BOMBERMAN_RENDERER_JS).replace(
        "__ARCADE_STEPS__", str(DEFAULT_ROUND_STEPS)
    )


def start_web_server(
    session: WebGameSession,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    replay_dirs: Sequence[Path] = (),
    export_dir: Path | None = None,
) -> http.server.ThreadingHTTPServer:
    """Create and return a configured `ThreadingHTTPServer` (call `.serve_forever()`)."""
    out_dir = export_dir or (Path.cwd() / ".scratch" / "web_matches")
    handler = create_web_handler(session, replay_dirs=list(replay_dirs), export_dir=out_dir)
    http.server.ThreadingHTTPServer.allow_reuse_address = True
    return http.server.ThreadingHTTPServer((host, int(port)), handler)


def _default_replay_dirs() -> list[Path]:
    here = Path(__file__).resolve()
    candidates = [
        Path.cwd() / ".scratch",
        here.parents[2] / ".scratch",
        here.parents[4] / "_runs",
    ]
    seen: set[Path] = set()
    out: list[Path] = []
    for p in candidates:
        try:
            rp = p.resolve()
        except OSError:
            continue
        if rp not in seen and rp.exists():
            seen.add(rp)
            out.append(rp)
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pommerman-web",
        description="Launch the interactive Pommerman Web Game & Live Arena Viewer.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument(
        "--mode",
        choices=["ffa", "team", "team_radio"],
        default="team",
        help="Initial game mode (default: team)",
    )
    parser.add_argument("--seed", type=int, default=0, help="Initial random seed")
    parser.add_argument(
        "--rules",
        choices=["arcade", "classic"],
        default="arcade",
        help="arcade = 2:00 round clock + Hurry Up! arena collapse at 0:30 left (default); classic = upstream rules",
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help=f"Steps per round (default: {DEFAULT_ROUND_STEPS} for arcade = 2:00; 400 for classic)",
    )
    parser.add_argument(
        "--seats",
        default=None,
        help="4 comma-separated seat specs (e.g. human,simple,simple,simple or simple,simple,random,random)",
    )
    parser.add_argument(
        "--human-seat",
        type=int,
        default=0,
        choices=[0, 1, 2, 3],
        help="Which seat the human controls (default: 0; ignored if --spectate)",
    )
    parser.add_argument(
        "--spectate",
        action="store_true",
        help="Start in Watch Live Bots mode (no human seat)",
    )
    parser.add_argument(
        "--replay-dir",
        action="append",
        default=[],
        help="Extra directory to scan for saved match replays (repeatable)",
    )
    parser.add_argument(
        "--export-dir",
        type=Path,
        default=None,
        help="Directory where saved match archives are written",
    )
    parser.add_argument("--open", action="store_true", help="Open browser automatically")
    args = parser.parse_args(argv)
    if args.max_steps is None:
        args.max_steps = DEFAULT_ROUND_STEPS if args.rules == "arcade" else 400

    seat_specs = [s.strip() for s in args.seats.split(",")] if args.seats else None
    human_seat = None if args.spectate else args.human_seat
    if seat_specs is not None and not args.spectate and all(s.lower() != "human" for s in seat_specs):
        # Respect explicit 4-bot --seats list unless --human-seat was forced
        human_seat = None

    session = WebGameSession(
        mode=args.mode,
        seed=args.seed,
        max_steps=args.max_steps,
        seat_specs=seat_specs,
        human_seat=human_seat,
        rules=args.rules,
    )
    replay_dirs = _default_replay_dirs() + [Path(d) for d in args.replay_dir]
    export_dir = args.export_dir or (Path(__file__).resolve().parents[2] / ".scratch" / "web_matches")
    server = start_web_server(
        session,
        host=args.host,
        port=args.port,
        replay_dirs=replay_dirs,
        export_dir=export_dir,
    )
    url = f"http://{args.host}:{server.server_address[1]}/"
    print(f"Pommerman Web Arena running at {url}  (Ctrl+C to stop)")
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        session.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
