"""Practice harness CLI (`pommerman-try`) for Track C coding-agent containers.

Enforces a game budget (default 20 games) persisted in a budget state file so
a Track C agent can test `/app/agent.py` against anchor opponents without
exceeding its practice budget or touching sealed verifier seeds.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

from .core import PommermanConfig
from .metrics import aggregate_metrics
from .runner import run_match
from .seats import make_seat


def _read_budget(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        return int(json.loads(path.read_text(encoding="utf-8")).get("games_used", 0))
    except Exception:
        return 0


def _write_budget(path: Path, used: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"games_used": used}), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Test a Track C agent.py against anchor opponents within a practice budget."
    )
    parser.add_argument("--agent", default="/app/agent.py", help="Path to agent.py")
    parser.add_argument(
        "--opponents",
        default=os.environ.get("POMMERMAN_ANCHOR_OPPONENTS", "simple,simple"),
        help="Comma-separated opponent specs for seats 1 and 3",
    )
    parser.add_argument(
        "--teammate",
        default=os.environ.get("POMMERMAN_ANCHOR_TEAMMATE", "self"),
        help="'self' (copy of --agent) or an anchor spec (e.g. 'simple')",
    )
    parser.add_argument("--episodes", type=int, default=2)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--timeout-ms", type=int, default=100)
    parser.add_argument(
        "--budget",
        type=int,
        default=int(os.environ.get("POMMERMAN_TRY_BUDGET", "20")),
        help="Maximum total practice games allowed",
    )
    parser.add_argument(
        "--budget-file",
        default=os.environ.get("POMMERMAN_TRY_BUDGET_FILE", "/app/.pommerman_try_budget.json"),
    )
    args = parser.parse_args(argv)

    budget_path = Path(args.budget_file)
    used = _read_budget(budget_path)
    remaining = args.budget - used
    if args.episodes <= 0:
        print(f"Budget remaining: {remaining}/{args.budget}")
        return 0
    if args.episodes > remaining:
        print(
            f"Budget exceeded: requested {args.episodes} games, only {remaining}/{args.budget} remaining.",
            file=sys.stderr,
        )
        return 1

    opp = [s.strip() for s in args.opponents.split(",") if s.strip()]
    if len(opp) != 2:
        parser.error("--opponents must specify exactly 2 seats (e.g. 'random,random')")

    agent_spec = f"code:{args.agent}"
    teammate_spec = agent_spec if args.teammate == "self" else args.teammate
    seat_specs = [agent_spec, opp[0], teammate_spec, opp[1]]

    config = PommermanConfig.from_mode("team", max_steps=args.max_steps)
    seats = [make_seat(s, timeout_ms=args.timeout_ms) for s in seat_specs]
    logs = []
    try:
        for ep in range(args.episodes):
            # Practice seeds stay in [0, 9999]; sealed verifier uses >= 100000
            practice_seed = (args.seed + ep) % 10000
            logs.append(run_match(seats, config, seed=practice_seed, timeout_ms=args.timeout_ms))
    finally:
        for s in seats:
            s.close()

    used += args.episodes
    _write_budget(budget_path, used)
    agg = aggregate_metrics(logs)
    t0 = agg["teams"]["team_0"]
    print(
        f"Practice ({args.episodes} games, budget {used}/{args.budget}): "
        f"Team0 W={t0['wins']} D={t0['draws']} L={t0['losses']} "
        f"score={t0['win_rate']:.3f} | self_kill={t0['self_kill_rate']:.2f} | "
        f"danger={t0['danger_cell_occupancy']:.3f} | timeouts={t0['timeouts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
