"""Balanced 4-way FFA multi-model Pommerman tournament runner (`pommerman-tournament`).

Schedules balanced 4-seat FFA matches across N>=4 agents (using an exact (7,4,2)
symmetric block design for N=7 so every model plays 4 games, once in each corner
seat, meeting every opponent exactly twice), executes each match with 4 concurrent
seats, saves full per-seat & whole-game traces + `replay.html` per match, and
produces `leaderboard.json`, `leaderboard.md`, and an interactive `index.html`.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import html as html_lib
import json
from pathlib import Path
import random
from typing import Any, Sequence

import numpy as np

from .environment.arena import run_direct_arena


def schedule_ffa_matches(
    agents: Sequence[str],
    *,
    num_matches: int | None = None,
    seed: int = 0,
) -> list[list[str]]:
    """Build a balanced schedule of 4-seat FFA lineups for `agents` (len >= 4).

    Special exact balanced design for N=7 and default `num_matches=7`:
    Cyclic shifts of (0, 1, 2, 4) mod 7 with Latin seat rotation — every model
    plays exactly 4 games, sits in seats 0, 1, 2, 3 once each, and faces every
    other model exactly 2 times.
    """
    roster = list(agents)
    n = len(roster)
    if n < 4:
        raise ValueError(f"FFA tournament requires at least 4 agents, got {n}")

    rng = random.Random(seed)
    if n == 4:
        k = num_matches or 4
        # Cyclic corner rotations so every agent plays every corner seat
        return [[roster[(i + r) % 4] for i in range(4)] for r in range(k)]

    if n == 7 and (num_matches is None or num_matches == 7):
        # Complement of Fano plane: (7, 4, 2) BIBD; column offsets [0, 1, 2, 4]
        # give every player 1 appearance in seat 0, 1 in seat 1, 1 in seat 2, 1 in seat 3.
        base = (0, 1, 2, 4)
        perm = list(range(7))
        rng.shuffle(perm)
        return [[roster[perm[(shift + off) % 7]] for off in base] for shift in range(7)]

    # General greedy balanced scheduler for any N >= 5
    target = num_matches or max(n, 7)
    play_count = {a: 0 for a in roster}
    seat_count = {a: [0, 0, 0, 0] for a in roster}
    pair_count: dict[tuple[str, str], int] = defaultdict(int)
    schedule: list[list[str]] = []

    for _ in range(target):
        # Pick 4 distinct agents minimizing plays & pair overlap
        chosen: list[str] = []
        pool = list(roster)
        rng.shuffle(pool)
        for _slot in range(4):
            best = min(
                (a for a in pool if a not in chosen),
                key=lambda a: (
                    play_count[a],
                    sum(pair_count[(min(a, c), max(a, c))] for c in chosen),
                    rng.random(),
                ),
            )
            chosen.append(best)
        # Assign chosen 4 to corner seats minimizing seat imbalance
        best_perm = chosen
        best_score = (10**9, 0.0)
        import itertools

        for perm in itertools.permutations(chosen):
            sc = (sum(seat_count[perm[s]][s] for s in range(4)), rng.random())
            if sc < best_score:
                best_score = sc
                best_perm = list(perm)
        schedule.append(best_perm)
        for s, a in enumerate(best_perm):
            play_count[a] += 1
            seat_count[a][s] += 1
        for i in range(4):
            for j in range(i + 1, 4):
                a, b = best_perm[i], best_perm[j]
                pair_count[(min(a, b), max(a, b))] += 1

    return schedule


def _seat_placement_and_points(game_log: dict[str, Any]) -> list[dict[str, Any]]:
    """Compute per-seat rank (1=best), FFA points, survival step, and kills."""
    steps = game_log.get("steps") or []
    total_steps = int((game_log.get("outcome") or {}).get("total_steps", len(steps)))
    outcome = game_log.get("outcome") or {}
    winners = set(int(w) for w in (outcome.get("winners") or []))
    result = str(outcome.get("result", "Tie"))

    death_step: dict[int, int] = {}
    death_cause: dict[int, str] = {}
    kills: dict[int, int] = {i: 0 for i in range(4)}

    for entry in steps:
        st_num = int(entry.get("step", 0))
        for d in entry.get("deaths") or []:
            vid = int(d["agent_id"])
            if vid not in death_step:
                death_step[vid] = st_num
                death_cause[vid] = str(d.get("cause", "unknown"))
            cause = str(d.get("cause", ""))
            k_ids = d.get("killer_ids") or []
            if cause == "enemy_bomb" and k_ids:
                for kid in k_ids:
                    if int(kid) != vid:
                        kills[int(kid)] += 1

    alive_at_end = [i for i in range(4) if i not in death_step]
    rows: list[dict[str, Any]] = []
    for sid in range(4):
        survived = total_steps if sid not in death_step else death_step[sid]
        is_winner = (result != "Tie") and (sid in winners)
        is_survivor_tie = (result == "Tie") and (sid in alive_at_end)
        if is_winner:
            pts = 1.0 / max(1, len(winners))
        elif is_survivor_tie:
            pts = 1.0 / max(1, len(alive_at_end))
        else:
            pts = 0.0
        rows.append(
            {
                "seat_id": sid,
                "spec": game_log["seats"][sid],
                "win": 1 if is_winner else 0,
                "tie_alive": 1 if is_survivor_tie else 0,
                "points": pts,
                "survived_steps": survived,
                "alive_at_end": sid not in death_step,
                "kills": kills[sid],
                "death_cause": death_cause.get(sid),
            }
        )

    # Sort descending by (points, alive_at_end, survived_steps, kills) to assign 1..4 ranks
    order = sorted(
        range(4),
        key=lambda i: (
            rows[i]["points"],
            1 if rows[i]["alive_at_end"] else 0,
            rows[i]["survived_steps"],
            rows[i]["kills"],
        ),
        reverse=True,
    )
    for rank_idx, sid in enumerate(order):
        rows[sid]["rank"] = rank_idx + 1
    return rows


def _fit_ffa_elo(
    match_records: Sequence[dict[str, Any]],
    roster: Sequence[str],
    *,
    l2: float = 0.25,
) -> dict[str, float]:
    """Fit pairwise Bradley-Terry / Plackett-Luce Elo scores from FFA match rankings."""
    idx = {a: i for i, a in enumerate(roster)}
    n = len(roster)
    if n == 0:
        return {}
    wins = np.zeros((n, n), dtype=float)
    for rec in match_records:
        placements = rec["placements"]
        for i in range(len(placements)):
            for j in range(i + 1, len(placements)):
                pi, pj = placements[i], placements[j]
                ai, aj = idx.get(pi["spec"]), idx.get(pj["spec"])
                if ai is None or aj is None or ai == aj:
                    continue
                ki = (pi["points"], pi["survived_steps"], pi["kills"])
                kj = (pj["points"], pj["survived_steps"], pj["kills"])
                if ki > kj:
                    wins[ai, aj] += 1.0
                elif kj > ki:
                    wins[aj, ai] += 1.0
                else:
                    wins[ai, aj] += 0.5
                    wins[aj, ai] += 0.5

    theta = np.zeros(n, dtype=float)
    for _ in range(250):
        grad = -l2 * theta
        hess = np.full(n, l2, dtype=float)
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                total = wins[i, j] + wins[j, i]
                if total <= 0:
                    continue
                diff = float(np.clip(theta[i] - theta[j], -20.0, 20.0))
                p = 1.0 / (1.0 + float(np.exp(-diff)))
                grad[i] += wins[i, j] - total * p
                hess[i] += total * p * (1.0 - p)
        step = grad / np.maximum(hess, 1e-6)
        theta += 0.5 * step
        theta -= float(np.mean(theta))
        if float(np.max(np.abs(step))) < 1e-6:
            break

    scale = 400.0 / float(np.log(10.0))
    return {a: round(1000.0 + float(theta[i]) * scale, 1) for i, a in enumerate(roster)}


def summarize_tournament(
    roster: Sequence[str],
    match_records: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Aggregate per-model stats, FFA points, survival, kills, latency, and Elo."""
    stats: dict[str, dict[str, Any]] = {
        a: {
            "agent": a,
            "games": 0,
            "wins": 0,
            "ties_alive": 0,
            "points": 0.0,
            "rank_sum": 0,
            "survived_steps": 0,
            "alive_end": 0,
            "kills": 0,
            "deaths": 0,
            "self_kills": 0,
            "timeouts": 0,
            "danger_occ_sum": 0.0,
            "latency_ms_sum": 0.0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }
        for a in roster
    }

    for rec in match_records:
        metrics_per_seat = (rec.get("metrics") or {}).get("per_seat") or []
        for p in rec["placements"]:
            a = p["spec"]
            if a not in stats:
                continue
            s = stats[a]
            sid = p["seat_id"]
            s["games"] += 1
            s["wins"] += int(p["win"])
            s["ties_alive"] += int(p["tie_alive"])
            s["points"] += float(p["points"])
            s["rank_sum"] += int(p["rank"])
            s["survived_steps"] += int(p["survived_steps"])
            s["alive_end"] += 1 if p["alive_at_end"] else 0
            s["kills"] += int(p["kills"])
            if sid < len(metrics_per_seat):
                ms = metrics_per_seat[sid]
                s["deaths"] += int(ms.get("deaths", 0))
                s["self_kills"] += int(ms.get("self_kills", 0))
                s["timeouts"] += int(ms.get("timeouts", 0))
                s["danger_occ_sum"] += float(ms.get("danger_cell_occupancy", 0.0))
                s["latency_ms_sum"] += float(ms.get("mean_latency_ms", 0.0))
                s["prompt_tokens"] += int(ms.get("prompt_tokens", 0))
                s["completion_tokens"] += int(ms.get("completion_tokens", 0))

    elos = _fit_ffa_elo(match_records, roster)
    board: list[dict[str, Any]] = []
    for a, s in stats.items():
        g = max(1, s["games"])
        board.append(
            {
                "agent": a,
                "elo": elos.get(a, 1000.0),
                "games": s["games"],
                "points": round(s["points"], 3),
                "avg_points": round(s["points"] / g, 3),
                "wins": s["wins"],
                "ties_alive": s["ties_alive"],
                "avg_rank": round(s["rank_sum"] / g, 2),
                "avg_survival": round(s["survived_steps"] / g, 1),
                "survival_rate": round(s["alive_end"] / g, 3),
                "kills": s["kills"],
                "deaths": s["deaths"],
                "self_kills": s["self_kills"],
                "timeouts": s["timeouts"],
                "danger_pct": round(100.0 * s["danger_occ_sum"] / g, 1),
                "mean_latency_s": round((s["latency_ms_sum"] / g) / 1000.0, 2),
                "total_tokens": s["prompt_tokens"] + s["completion_tokens"],
            }
        )

    board.sort(
        key=lambda r: (r["elo"], r["points"], -r["avg_rank"], r["kills"], r["avg_survival"]),
        reverse=True,
    )
    return {
        "schema": "pommerman-tournament/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "roster": list(roster),
        "num_matches": len(match_records),
        "leaderboard": board,
        "matches": [
            {
                "match_id": r["match_id"],
                "seed": r["seed"],
                "seats": r["seats"],
                "outcome": r["outcome"],
                "placements": r["placements"],
                "replay_rel": r["replay_rel"],
                "archive_rel": r["archive_rel"],
            }
            for r in match_records
        ],
    }


def render_leaderboard_md(summary: dict[str, Any]) -> str:
    lines = [
        f"# Pommerman 4-Way FFA Arena Tournament ({summary['num_matches']} matches)",
        "",
        "| Rank | Model | Elo | Games | Points | Wins | Ties (Alive) | Avg Rank | Avg Surv | Kills | Self-Kills | Timeouts | Danger % | Latency |",
        "|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for i, r in enumerate(summary["leaderboard"], 1):
        lines.append(
            f"| {i} | `{r['agent']}` | **{r['elo']:.1f}** | {r['games']} | {r['points']:.2f} "
            f"| {r['wins']} | {r['ties_alive']} | {r['avg_rank']:.2f} | {r['avg_survival']:.1f} "
            f"| {r['kills']} | {r['self_kills']} | {r['timeouts']} | {r['danger_pct']:.1f}% | {r['mean_latency_s']:.2f}s |"
        )
    lines += ["", "## Matches & Replays", "", "| Match | Seed | Seats (S0 / S1 / S2 / S3) | Result | Steps | Replay |", "|---|---:|---|---|---:|---|"]
    for m in summary["matches"]:
        out = m["outcome"]
        res = out.get("result", "?")
        winners = out.get("winners") or []
        res_txt = f"{res} ({','.join(f'S{w}' for w in winners)})" if winners else res
        steps = out.get("total_steps", out.get("steps", "?"))
        lines.append(
            f"| `{m['match_id']}` | {m['seed']} | {' / '.join(m['seats'])} | {res_txt} | {steps} | [replay.html]({m['replay_rel']}) |"
        )
    return "\n".join(lines) + "\n"


def render_tournament_html(summary: dict[str, Any]) -> str:
    esc = html_lib.escape
    rows_html = []
    for i, r in enumerate(summary["leaderboard"], 1):
        rows_html.append(
            f"<tr><td>#{i}</td><td><strong>{esc(r['agent'])}</strong></td>"
            f"<td><span class='elo'>{r['elo']:.1f}</span></td><td>{r['games']}</td>"
            f"<td>{r['points']:.2f}</td><td>{r['wins']}</td><td>{r['ties_alive']}</td>"
            f"<td>{r['avg_rank']:.2f}</td><td>{r['avg_survival']:.1f}</td>"
            f"<td>{r['kills']}</td><td>{r['self_kills']}</td><td>{r['timeouts']}</td>"
            f"<td>{r['danger_pct']:.1f}%</td><td>{r['mean_latency_s']:.2f}s</td></tr>"
        )
    match_rows = []
    for m in summary["matches"]:
        out = m["outcome"]
        winners = set(out.get("winners") or [])
        seat_pills = " ".join(
            f"<span class='seat {'win' if sid in winners else ''}'>S{sid}: {esc(sp)}</span>"
            for sid, sp in enumerate(m["seats"])
        )
        steps = out.get("total_steps", out.get("steps", "?"))
        match_rows.append(
            f"<tr><td><code>{esc(m['match_id'])}</code></td><td>{m['seed']}</td>"
            f"<td>{seat_pills}</td><td>{esc(str(out.get('result', '?')))}</td>"
            f"<td>{steps}</td><td><a class='btn' href='{esc(m['replay_rel'])}'>▶ Watch Replay</a></td></tr>"
        )

    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pommerman 4-Way FFA Arena Tournament</title>
<style>
body{{margin:0;background:#070b14;color:#f1f5f9;font:13px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif;padding:24px}}
main{{max-width:1360px;margin:0 auto}}
h1{{margin:0 0 6px;font-size:22px}} .sub{{color:#94a3b8;margin-bottom:20px}}
.card{{background:#11192a;border:1px solid rgba(148,163,184,.18);border-radius:12px;padding:16px;margin-bottom:18px;overflow-x:auto}}
table{{width:100%;border-collapse:collapse}} th,td{{padding:9px 10px;border-bottom:1px solid rgba(148,163,184,.12);text-align:left}}
th{{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:#94a3b8}}
.elo{{background:linear-gradient(135deg,#0284c7,#4f46e5);padding:2px 8px;border-radius:999px;font-weight:800}}
.seat{{display:inline-block;padding:2px 7px;margin:2px;border-radius:6px;background:#1e293b;font-size:11.5px}}
.seat.win{{background:#065f46;color:#a7f3d0;font-weight:700}}
a.btn{{display:inline-block;padding:4px 10px;border-radius:7px;background:#0284c7;color:#fff;text-decoration:none;font-weight:700;font-size:12px}}
a.btn:hover{{background:#0369a1}}
</style></head><body><main>
<h1>💣 Pommerman 4-Way FFA Model Arena</h1>
<div class="sub">{summary['num_matches']} balanced 4-player matches · {len(summary['roster'])} models · generated {esc(summary['generated_at'])}</div>
<div class="card"><h2>Leaderboard</h2><table>
<thead><tr><th>Rank</th><th>Model</th><th>Elo</th><th>Games</th><th>Pts</th><th>Wins</th><th>Ties</th><th>Avg Rank</th><th>Avg Surv</th><th>Kills</th><th>Self-Kill</th><th>Timeouts</th><th>Danger</th><th>Latency</th></tr></thead>
<tbody>{''.join(rows_html)}</tbody></table></div>
<div class="card"><h2>Matches &amp; Experience Replays</h2><table>
<thead><tr><th>Match</th><th>Seed</th><th>Seats</th><th>Result</th><th>Steps</th><th>Replay</th></tr></thead>
<tbody>{''.join(match_rows)}</tbody></table></div>
</main></body></html>
"""


def run_ffa_tournament(
    *,
    agents: Sequence[str],
    out_dir: str | Path,
    num_matches: int | None = None,
    seed: int = 100,
    max_steps: int = 60,
    llm_timeout_s: float = 90.0,
    max_retries: int = 1,
    obs_encoding: str = "ascii",
    match_concurrency: int = 1,
    resume: bool = True,
) -> dict[str, Any]:
    """Execute a balanced multi-match 4-way FFA tournament and save full traces + replays."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    schedule = schedule_ffa_matches(agents, num_matches=num_matches, seed=seed)

    def _run_one(idx: int, seat_specs: list[str]) -> dict[str, Any]:
        mid = f"m{idx:02d}_seed{seed + idx}"
        archive_dir = out / f"match_{mid}"
        trace_path = archive_dir / "match_trace.json"
        if resume and trace_path.exists():
            game_log = json.loads(trace_path.read_text(encoding="utf-8"))
            print(f"[tournament] RESUME {mid}: {seat_specs} -> {game_log['outcome']['result']}", flush=True)
        else:
            print(f"[tournament] START  {mid} (seed={seed + idx}): {seat_specs}", flush=True)
            res = run_direct_arena(
                seat_specs=seat_specs,
                mode="ffa",
                seed=seed + idx,
                max_steps=max_steps,
                out_dir=out,
                match_id=mid,
                concurrency=4,
                llm_timeout_s=llm_timeout_s,
                obs_encoding=obs_encoding,
                max_retries=max_retries,
                render_replay=True,
            )
            game_log = res["game_log"]
            out_info = game_log["outcome"]
            print(
                f"[tournament] DONE   {mid}: result={out_info['result']} "
                f"winners={out_info['winners']} steps={out_info.get('total_steps')}",
                flush=True,
            )

        placements = _seat_placement_and_points(game_log)
        return {
            "idx": idx,
            "match_id": mid,
            "seed": seed + idx,
            "seats": list(seat_specs),
            "outcome": game_log["outcome"],
            "metrics": game_log.get("metrics") or {},
            "placements": placements,
            "replay_rel": f"match_{mid}/replay.html",
            "archive_rel": f"match_{mid}",
        }

    records_by_idx: dict[int, dict[str, Any]] = {}
    if match_concurrency <= 1:
        for idx, lineup in enumerate(schedule):
            rec = _run_one(idx, lineup)
            records_by_idx[idx] = rec
            # Write incremental leaderboard after every match!
            partial = summarize_tournament(agents, [records_by_idx[k] for k in sorted(records_by_idx)])
            _write_outputs(out, partial)
    else:
        with ThreadPoolExecutor(max_workers=match_concurrency) as pool:
            futs = {pool.submit(_run_one, idx, lineup): idx for idx, lineup in enumerate(schedule)}
            for fut in as_completed(futs):
                rec = fut.result()
                records_by_idx[rec["idx"]] = rec
                partial = summarize_tournament(agents, [records_by_idx[k] for k in sorted(records_by_idx)])
                _write_outputs(out, partial)

    ordered = [records_by_idx[k] for k in sorted(records_by_idx)]
    summary = summarize_tournament(agents, ordered)
    _write_outputs(out, summary)
    return summary


def _write_outputs(out: Path, summary: dict[str, Any]) -> None:
    (out / "leaderboard.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (out / "leaderboard.md").write_text(render_leaderboard_md(summary), encoding="utf-8")
    (out / "index.html").write_text(render_tournament_html(summary), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pommerman-tournament",
        description="Run a balanced multi-match 4-way FFA Pommerman model tournament.",
    )
    parser.add_argument("--agents", required=True, help="Comma-separated list of >=4 seat specs")
    parser.add_argument("--out", type=Path, required=True, help="Output tournament directory")
    parser.add_argument("--matches", type=int, default=None, help="Number of FFA matches (default: exact balanced)")
    parser.add_argument("--seed", type=int, default=100, help="Base seed")
    parser.add_argument("--max-steps", type=int, default=60, help="Max steps per match")
    parser.add_argument("--llm-timeout-s", type=float, default=90.0, help="Per-turn LLM timeout seconds")
    parser.add_argument("--max-retries", type=int, default=1, help="Parse retries per turn")
    parser.add_argument("--obs-encoding", choices=["ascii", "json"], default="ascii")
    parser.add_argument("--match-concurrency", type=int, default=1, help="Matches to run concurrently")
    parser.add_argument("--no-resume", action="store_true", help="Re-run matches even if archive exists")
    args = parser.parse_args(argv)

    agents = [a.strip() for a in args.agents.split(",") if a.strip()]
    summary = run_ffa_tournament(
        agents=agents,
        out_dir=args.out,
        num_matches=args.matches,
        seed=args.seed,
        max_steps=args.max_steps,
        llm_timeout_s=args.llm_timeout_s,
        max_retries=args.max_retries,
        obs_encoding=args.obs_encoding,
        match_concurrency=args.match_concurrency,
        resume=not args.no_resume,
    )
    print(render_leaderboard_md(summary))
    print(f"Tournament dashboard -> {args.out / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
