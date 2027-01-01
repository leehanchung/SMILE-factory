"""Ladder CLI: schedule 2v2 matches among registered agents and rank them via Bradley-Terry.

Usage:
    python3 -m pommerman_bench.ladder --agents random,simple,stop \
        --schedule round-robin --games-per-pair 4 --mode team --out .scratch/ladder
"""
from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path
import random
from typing import Any

from .core import PommermanConfig
from .ratings import (
    DEFAULT_ANCHORS,
    LadderRatings,
    fit_bradley_terry_2v2,
    match_results_from_game_logs,
)
from .runner import run_match, write_jsonl
from .seats import make_seat


def schedule_matches(
    agents: list[str],
    *,
    schedule: str = "round-robin",
    games_per_pair: int = 2,
    total_games: int | None = None,
    seed: int = 0,
) -> list[tuple[tuple[str, str], tuple[str, str]]]:
    """Generate 2v2 team matchups: list of ((t0_a, t0_b), (t1_a, t1_b)).

    For `round-robin`, each pair of agents (A, B) plays mirror-team matches
    (A, A) vs (B, B) AND mixed-team matches when >=3 agents exist, always
    swapping team sides to balance seat-position effects.
    """
    if len(agents) < 2:
        raise ValueError("Ladder requires at least 2 agents.")
    rng = random.Random(seed)
    matchups: list[tuple[tuple[str, str], tuple[str, str]]] = []

    if schedule == "round-robin":
        for a, b in itertools.combinations(agents, 2):
            for k in range(games_per_pair):
                if k % 2 == 0:
                    matchups.append(((a, a), (b, b)))
                else:
                    matchups.append(((b, b), (a, a)))
        # Include cross-teammate games when >= 3 agents exist so individual synergy is exercised
        if len(agents) >= 3:
            for a, b, c in itertools.combinations(agents, 3):
                matchups.append(((a, b), (c, c)))
                matchups.append(((c, c), (a, b)))
    elif schedule == "random":
        n_games = total_games or max(10, len(agents) * games_per_pair * 2)
        for _ in range(n_games):
            t0 = (rng.choice(agents), rng.choice(agents))
            t1 = (rng.choice(agents), rng.choice(agents))
            # Avoid exact identical 4-of-a-kind matchups
            while set(t0) == set(t1) and len(set(t0)) == 1:
                t1 = (rng.choice(agents), rng.choice(agents))
            matchups.append((t0, t1))
    else:
        raise ValueError(f"Unknown schedule {schedule!r}; expected 'round-robin' or 'random'")

    return matchups


def format_leaderboard_markdown(ladder: LadderRatings) -> str:
    lines = [
        "# Pommerman 2v2 Rating Ladder",
        "",
        f"Matches: **{ladder.num_matches}** | "
        f"Seat-0 team effect: **{ladder.seat_position_effect:+.1f}** "
        f"(95% CI [{ladder.seat_effect_ci[0]:+.1f}, {ladder.seat_effect_ci[1]:+.1f}])",
        "",
        "| Rank | Agent | Rating | 95% CI | Games | W-D-L | Anchor |",
        "|---:|---|---:|---|---:|---|:---:|",
    ]
    for rank, r in enumerate(ladder.ratings, start=1):
        anchor_flag = "yes" if r.is_anchor else ""
        lines.append(
            f"| {rank} | `{r.agent}` | {r.rating:.1f} | "
            f"[{r.ci_low:.1f}, {r.ci_high:.1f}] | {r.games} | "
            f"{r.wins}-{r.draws}-{r.losses} | {anchor_flag} |"
        )
    return "\n".join(lines) + "\n"


def run_ladder(
    agent_specs: list[str],
    *,
    mode: str = "team",
    schedule: str = "round-robin",
    games_per_pair: int = 2,
    total_games: int | None = None,
    max_steps: int = 800,
    timeout_ms: int = 100,
    seed: int = 0,
    n_bootstrap: int = 200,
    out_dir: str | Path | None = None,
) -> tuple[LadderRatings, list[dict[str, Any]]]:
    """Execute scheduled 2v2 matches, fit Bradley-Terry ratings, and optionally write outputs."""
    if mode not in ("team", "team_radio"):
        raise ValueError("2v2 rating ladder requires --mode team or team_radio.")
    config = PommermanConfig.from_mode(mode, max_steps=max_steps)
    matchups = schedule_matches(
        agent_specs,
        schedule=schedule,
        games_per_pair=games_per_pair,
        total_games=total_games,
        seed=seed,
    )

    logs: list[dict[str, Any]] = []
    for idx, (t0, t1) in enumerate(matchups):
        # Pommerman Team 0 = seats (0, 2); Team 1 = seats (1, 3)
        specs = [t0[0], t1[0], t0[1], t1[1]]
        seats = [make_seat(s, timeout_ms=timeout_ms) for s in specs]
        try:
            logs.append(run_match(seats, config, seed=seed + idx, timeout_ms=timeout_ms))
        finally:
            for s in seats:
                s.close()

    results = match_results_from_game_logs(logs)
    ladder = fit_bradley_terry_2v2(
        results,
        anchors=DEFAULT_ANCHORS,
        n_bootstrap=n_bootstrap,
        seed=seed,
    )

    if out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        write_jsonl(out_path / "matches.jsonl", logs)
        (out_path / "leaderboard.json").write_text(
            json.dumps(ladder.to_dict(), indent=2) + "\n", encoding="utf-8"
        )
        (out_path / "leaderboard.md").write_text(
            format_leaderboard_markdown(ladder), encoding="utf-8"
        )

    return ladder, logs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a Pommerman 2v2 rating ladder.")
    parser.add_argument(
        "--agents",
        required=True,
        help="Comma-separated list of agent specs (e.g. random,simple,stop,code:/path/agent.py)",
    )
    parser.add_argument("--mode", default="team", choices=["team", "team_radio"])
    parser.add_argument("--schedule", default="round-robin", choices=["round-robin", "random"])
    parser.add_argument("--games-per-pair", type=int, default=2)
    parser.add_argument("--total-games", type=int, default=None)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--timeout-ms", type=int, default=100)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--bootstrap", type=int, default=200)
    parser.add_argument("--out", default=None, help="Output directory for matches.jsonl + leaderboard")
    args = parser.parse_args(argv)

    agent_specs = [s.strip() for s in args.agents.split(",") if s.strip()]
    ladder, _ = run_ladder(
        agent_specs,
        mode=args.mode,
        schedule=args.schedule,
        games_per_pair=args.games_per_pair,
        total_games=args.total_games,
        max_steps=args.max_steps,
        timeout_ms=args.timeout_ms,
        seed=args.seed,
        n_bootstrap=args.bootstrap,
        out_dir=args.out,
    )
    print(format_leaderboard_markdown(ladder))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
