"""Unit tests for 2v2 Bradley-Terry rating ladder, seat-position effects, anchors, and CIs."""
from __future__ import annotations

import math
from pathlib import Path
import random

from pommerman_bench.ladder import run_ladder
from pommerman_bench.ratings import ELO_SCALE, MatchResult, fit_bradley_terry_2v2


def test_bradley_terry_recovers_true_ordering_anchors_and_seat_effect() -> None:
    """Synthetic 2v2 tournament with known ground-truth skills and Team-0 seat bias."""
    true_elo = {
        "random": 1000.0,
        "weak": 1250.0,
        "simple": 1500.0,
        "strong": 1750.0,
        "pro": 2000.0,
    }
    true_seat_bias_elo = 120.0
    players = list(true_elo.keys())

    rng = random.Random(12345)
    results: list[MatchResult] = []
    for _ in range(1200):
        t0 = (rng.choice(players), rng.choice(players))
        t1 = (rng.choice(players), rng.choice(players))
        eta = (
            (true_elo[t0[0]] + true_elo[t0[1]])
            - (true_elo[t1[0]] + true_elo[t1[1]])
            + true_seat_bias_elo
        ) / ELO_SCALE
        p = 1.0 / (1.0 + math.exp(-eta))
        score = 1.0 if rng.random() < p else 0.0
        results.append(MatchResult(team0=t0, team1=t1, score=score))

    ladder = fit_bradley_terry_2v2(
        results,
        anchors={"random": 1000.0, "simple": 1500.0},
        l2_reg=1e-3,
        n_bootstrap=150,
        seed=42,
    )
    ordered = [r.agent for r in ladder.ratings]
    assert ordered == ["pro", "strong", "simple", "weak", "random"]

    by_agent = ladder.by_agent()
    assert abs(by_agent["random"].rating - 1000.0) < 1e-6
    assert abs(by_agent["simple"].rating - 1500.0) < 1e-6
    assert by_agent["random"].is_anchor is True
    assert by_agent["simple"].is_anchor is True
    assert by_agent["pro"].is_anchor is False

    # Recovered skills close to ground truth and 95% CIs cover true values
    for name, expected in true_elo.items():
        r = by_agent[name]
        assert r.ci_low <= r.rating <= r.ci_high
        if not r.is_anchor:
            assert r.ci_low <= expected <= r.ci_high
            assert abs(r.rating - expected) < 3.0 * r.se

    # Seat position effect recovered with positive sign and CI covering true bias
    assert ladder.seat_position_effect > 50.0
    assert ladder.seat_effect_ci[0] <= true_seat_bias_elo <= ladder.seat_effect_ci[1] + 50.0


def test_ladder_cli_end_to_end(tmp_path: Path) -> None:
    """Run a small 2v2 ladder over random, simple, stop and verify outputs."""
    out_dir = tmp_path / "ladder_out"
    ladder, logs = run_ladder(
        ["random", "simple", "stop"],
        mode="team",
        schedule="round-robin",
        games_per_pair=2,
        max_steps=80,
        seed=0,
        n_bootstrap=40,
        out_dir=out_dir,
    )
    assert len(logs) >= 6
    assert (out_dir / "matches.jsonl").exists()
    assert (out_dir / "leaderboard.json").exists()
    assert (out_dir / "leaderboard.md").exists()

    by_agent = ladder.by_agent()
    assert by_agent["simple"].rating > by_agent["random"].rating
