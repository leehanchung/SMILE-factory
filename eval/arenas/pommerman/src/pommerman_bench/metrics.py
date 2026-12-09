"""Planning probes and match metrics for Pommerman bench.

Core planning probes:
  - danger_cell_occupancy: fraction of alive steps spent standing in a cell
    predicted to burn by deterministic blast projection (including chain blasts
    and wall occlusion).
  - self_kill_rate: fraction of deaths caused by your own or your teammate's
    bomb (distinguished from enemy bombs and mechanical flame walk-ins).
"""
from __future__ import annotations

from typing import Any, Sequence

import numpy as np

from .core.characters import Bomb, Flame
from .core.constants import Item


def project_danger_map_with_timers(
    board: np.ndarray,
    bombs: Sequence[Bomb],
    flames: Sequence[Flame],
) -> np.ndarray:
    """Deterministic blast projection returning minimum ticks until each cell burns.

    - Active flames have timer 0.
    - Each active bomb projects its cardinal blast rays up to `blast_strength`,
      stopping before Rigid walls and stopping after Wood walls (matching
      upstream `forward_model.py:451-460`).
    - Chain detonations propagate to fixed point: if bomb A's blast reaches bomb B,
      bomb B explodes at `min(t_A, t_B)`.
    - Safe cells have value `np.inf`.
    """
    board_size = len(board)
    danger_time = np.full((board_size, board_size), np.inf, dtype=np.float64)

    for flame in flames:
        r, c = flame.position
        if 0 <= r < board_size and 0 <= c < board_size:
            danger_time[r, c] = 0.0

    # Also honor any Flame tiles directly on board (e.g. from reconstructed obs)
    flame_mask = board == Item.Flames.value
    danger_time[flame_mask] = 0.0

    if not bombs:
        return danger_time

    # Precompute each bomb's blast footprint (occluded by Rigid, stops after Wood)
    footprints: list[list[tuple[int, int]]] = []
    bomb_times: list[float] = []
    for bomb in bombs:
        cells: list[tuple[int, int]] = []
        for _, indices in bomb.explode().items():
            for r, c in indices:
                if not (0 <= r < board_size and 0 <= c < board_size):
                    break
                val = int(board[r, c])
                if val == Item.Rigid.value:
                    break
                cells.append((r, c))
                if val == Item.Wood.value:
                    break
        footprints.append(cells)
        # If bomb sits on an active flame, it will detonate immediately on next tick
        br, bc = bomb.position
        t0 = 1.0 if danger_time[br, bc] == 0.0 else float(bomb.life)
        bomb_times.append(t0)

    # Fixed-point chain propagation across bombs
    changed = True
    while changed:
        changed = False
        for i, cells in enumerate(footprints):
            t_i = bomb_times[i]
            for r, c in cells:
                if t_i < danger_time[r, c]:
                    danger_time[r, c] = t_i
                    changed = True
        for j, bomb in enumerate(bombs):
            br, bc = bomb.position
            cell_t = danger_time[br, bc]
            if cell_t < bomb_times[j]:
                bomb_times[j] = cell_t
                changed = True

    return danger_time


def project_danger_cells(
    board: np.ndarray,
    bombs: Sequence[Bomb],
    flames: Sequence[Flame],
) -> np.ndarray:
    """Boolean mask of cells that will burn under deterministic blast projection."""
    return np.isfinite(project_danger_map_with_timers(board, bombs, flames))


def compute_game_metrics(game_log: dict[str, Any]) -> dict[str, Any]:
    """Compute per-seat and per-team metrics from a single game log."""
    num_seats = len(game_log["seats"])
    mode = game_log["config"]["mode"]
    is_team = mode in ("team", "team_radio")
    outcome = game_log["outcome"]
    winners = set(outcome.get("winners", []))
    result_name = outcome["result"]

    per_seat: list[dict[str, Any]] = []
    for sid in range(num_seats):
        if result_name == "Tie":
            win, draw, loss = 0, 1, 0
        elif sid in winners:
            win, draw, loss = 1, 0, 0
        else:
            win, draw, loss = 0, 0, 1
        per_seat.append(
            {
                "seat_id": sid,
                "spec": game_log["seats"][sid],
                "win": win,
                "draw": draw,
                "loss": loss,
                "alive_steps": 0,
                "danger_steps": 0,
                "danger_cell_occupancy": 0.0,
                "deaths": 0,
                "self_kills": 0,
                "death_causes": {
                    "walked_into_flame": 0,
                    "self_bomb": 0,
                    "teammate_bomb": 0,
                    "enemy_bomb": 0,
                    "unknown_flame": 0,
                    "crushed": 0,
                },
                "timeouts": 0,
                "mean_latency_ms": 0.0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "cost_usd": 0.0,
            }
        )

    latencies: list[list[float]] = [[] for _ in range(num_seats)]

    for step in game_log["steps"]:
        danger_flags = step.get("danger_flags", [None] * num_seats)
        timed_out = step.get("timed_out", [False] * num_seats)
        step_lat = step.get("latencies_ms", [0.0] * num_seats)
        llm_usage = step.get("llm_usage", [None] * num_seats)

        for sid in range(num_seats):
            if danger_flags[sid] is not None:
                per_seat[sid]["alive_steps"] += 1
                if danger_flags[sid]:
                    per_seat[sid]["danger_steps"] += 1
                latencies[sid].append(float(step_lat[sid]))
            if timed_out[sid]:
                per_seat[sid]["timeouts"] += 1
            usage = llm_usage[sid]
            if usage:
                per_seat[sid]["prompt_tokens"] += int(usage.get("prompt_tokens", 0))
                per_seat[sid]["completion_tokens"] += int(usage.get("completion_tokens", 0))
                per_seat[sid]["cost_usd"] += float(usage.get("cost_usd", 0.0))

        for death in step.get("deaths", []):
            sid = int(death["agent_id"])
            cause = death.get("cause", "unknown_flame")
            per_seat[sid]["deaths"] += 1
            if cause in per_seat[sid]["death_causes"]:
                per_seat[sid]["death_causes"][cause] += 1
            else:
                per_seat[sid]["death_causes"]["unknown_flame"] += 1
            if cause in ("self_bomb", "teammate_bomb"):
                per_seat[sid]["self_kills"] += 1

    for sid in range(num_seats):
        alive_s = per_seat[sid]["alive_steps"]
        per_seat[sid]["danger_cell_occupancy"] = (
            per_seat[sid]["danger_steps"] / alive_s if alive_s > 0 else 0.0
        )
        per_seat[sid]["self_kill_rate"] = (
            per_seat[sid]["self_kills"] / per_seat[sid]["deaths"]
            if per_seat[sid]["deaths"] > 0
            else 0.0
        )
        per_seat[sid]["mean_latency_ms"] = (
            sum(latencies[sid]) / len(latencies[sid]) if latencies[sid] else 0.0
        )

    teams: dict[str, dict[str, Any]] = {}
    if is_team and num_seats == 4:
        for team_name, members in (("team_0", (0, 2)), ("team_1", (1, 3))):
            alive_s = sum(per_seat[m]["alive_steps"] for m in members)
            danger_s = sum(per_seat[m]["danger_steps"] for m in members)
            deaths = sum(per_seat[m]["deaths"] for m in members)
            self_kills = sum(per_seat[m]["self_kills"] for m in members)
            teams[team_name] = {
                "seats": list(members),
                "win": per_seat[members[0]]["win"],
                "draw": per_seat[members[0]]["draw"],
                "loss": per_seat[members[0]]["loss"],
                "alive_steps": alive_s,
                "danger_steps": danger_s,
                "danger_cell_occupancy": danger_s / alive_s if alive_s > 0 else 0.0,
                "deaths": deaths,
                "self_kills": self_kills,
                "self_kill_rate": self_kills / deaths if deaths > 0 else 0.0,
                "timeouts": sum(per_seat[m]["timeouts"] for m in members),
            }

    total_deaths = sum(s["deaths"] for s in per_seat)
    total_self_kills = sum(s["self_kills"] for s in per_seat)
    total_alive = sum(s["alive_steps"] for s in per_seat)
    total_danger = sum(s["danger_steps"] for s in per_seat)

    return {
        "per_seat": per_seat,
        "teams": teams,
        "overall": {
            "total_steps": int(outcome["total_steps"]),
            "deaths": total_deaths,
            "self_kills": total_self_kills,
            "self_kill_rate": total_self_kills / total_deaths if total_deaths > 0 else 0.0,
            "danger_cell_occupancy": total_danger / total_alive if total_alive > 0 else 0.0,
        },
    }


def aggregate_metrics(game_logs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate win/draw/loss, self-kill rate, danger occupancy, and costs over episodes."""
    if not game_logs:
        return {"episodes": 0, "per_seat": [], "teams": {}, "overall": {}}

    per_game = [
        g["metrics"] if "metrics" in g else compute_game_metrics(g)
        for g in game_logs
    ]
    n = len(per_game)
    num_seats = len(per_game[0]["per_seat"])

    agg_seats = []
    for sid in range(num_seats):
        wins = sum(m["per_seat"][sid]["win"] for m in per_game)
        draws = sum(m["per_seat"][sid]["draw"] for m in per_game)
        losses = sum(m["per_seat"][sid]["loss"] for m in per_game)
        alive_s = sum(m["per_seat"][sid]["alive_steps"] for m in per_game)
        danger_s = sum(m["per_seat"][sid]["danger_steps"] for m in per_game)
        deaths = sum(m["per_seat"][sid]["deaths"] for m in per_game)
        self_kills = sum(m["per_seat"][sid]["self_kills"] for m in per_game)
        timeouts = sum(m["per_seat"][sid]["timeouts"] for m in per_game)
        prompt_tok = sum(m["per_seat"][sid]["prompt_tokens"] for m in per_game)
        comp_tok = sum(m["per_seat"][sid]["completion_tokens"] for m in per_game)
        cost = sum(m["per_seat"][sid]["cost_usd"] for m in per_game)
        causes = {
            k: sum(m["per_seat"][sid]["death_causes"][k] for m in per_game)
            for k in ("walked_into_flame", "self_bomb", "teammate_bomb", "enemy_bomb", "unknown_flame", "crushed")
        }
        agg_seats.append(
            {
                "seat_id": sid,
                "spec": per_game[0]["per_seat"][sid]["spec"],
                "wins": wins,
                "draws": draws,
                "losses": losses,
                "win_rate": (wins + 0.5 * draws) / n,
                "deaths": deaths,
                "self_kills": self_kills,
                "self_kill_rate": self_kills / deaths if deaths > 0 else 0.0,
                "death_causes": causes,
                "danger_cell_occupancy": danger_s / alive_s if alive_s > 0 else 0.0,
                "timeouts": timeouts,
                "prompt_tokens": prompt_tok,
                "completion_tokens": comp_tok,
                "cost_usd": cost,
            }
        )

    agg_teams: dict[str, dict[str, Any]] = {}
    if per_game[0]["teams"]:
        for team_name in per_game[0]["teams"]:
            wins = sum(m["teams"][team_name]["win"] for m in per_game)
            draws = sum(m["teams"][team_name]["draw"] for m in per_game)
            losses = sum(m["teams"][team_name]["loss"] for m in per_game)
            alive_s = sum(m["teams"][team_name]["alive_steps"] for m in per_game)
            danger_s = sum(m["teams"][team_name]["danger_steps"] for m in per_game)
            deaths = sum(m["teams"][team_name]["deaths"] for m in per_game)
            self_kills = sum(m["teams"][team_name]["self_kills"] for m in per_game)
            agg_teams[team_name] = {
                "seats": per_game[0]["teams"][team_name]["seats"],
                "wins": wins,
                "draws": draws,
                "losses": losses,
                "win_rate": (wins + 0.5 * draws) / n,
                "deaths": deaths,
                "self_kills": self_kills,
                "self_kill_rate": self_kills / deaths if deaths > 0 else 0.0,
                "danger_cell_occupancy": danger_s / alive_s if alive_s > 0 else 0.0,
                "timeouts": sum(m["teams"][team_name]["timeouts"] for m in per_game),
            }

    total_deaths = sum(s["deaths"] for s in agg_seats)
    total_self_kills = sum(s["self_kills"] for s in agg_seats)
    total_alive = sum(m["per_seat"][sid]["alive_steps"] for m in per_game for sid in range(num_seats))
    total_danger = sum(m["per_seat"][sid]["danger_steps"] for m in per_game for sid in range(num_seats))

    return {
        "episodes": n,
        "mean_steps": sum(m["overall"]["total_steps"] for m in per_game) / n,
        "per_seat": agg_seats,
        "teams": agg_teams,
        "overall": {
            "deaths": total_deaths,
            "self_kills": total_self_kills,
            "self_kill_rate": total_self_kills / total_deaths if total_deaths > 0 else 0.0,
            "danger_cell_occupancy": total_danger / total_alive if total_alive > 0 else 0.0,
        },
    }
