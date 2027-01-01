"""Bradley-Terry 2v2 rating model with seat-position effects, fixed anchors, and bootstrap CIs.

Model:
    For a 2v2 match between Team 0 = (a, b) and Team 1 = (c, d):
        eta = (theta_a + theta_b) - (theta_c + theta_d) + beta_team0
        P(Team 0 wins) = sigmoid(eta)

    Draws are treated as score = 0.5 (fractional binary cross-entropy).
    Maximum penalized likelihood (tiny L2 ridge for identifiability when graphs
    are sparse or players have 100%/0% win rates) is solved with damped
    Newton-Raphson in pure numpy.

Anchoring:
    Fixed anchor ratings (default: random=1000.0, simple=1500.0) map latent
    log-odds strengths onto a comparable Elo-like scale as new agents join the
    ladder.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping, Sequence

import numpy as np

ELO_SCALE = 400.0 / math.log(10.0)
DEFAULT_ANCHORS: dict[str, float] = {
    "random": 1000.0,
    "simple": 1500.0,
}


@dataclass(frozen=True)
class MatchResult:
    """One 2v2 team match outcome: score=1.0 (team0 win), 0.5 (draw), 0.0 (team1 win)."""

    team0: tuple[str, str]
    team1: tuple[str, str]
    score: float


@dataclass
class AgentRating:
    agent: str
    rating: float
    ci_low: float
    ci_high: float
    se: float
    games: int
    wins: int
    draws: int
    losses: int
    is_anchor: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "agent": self.agent,
            "rating": round(self.rating, 2),
            "ci_low": round(self.ci_low, 2),
            "ci_high": round(self.ci_high, 2),
            "se": round(self.se, 2),
            "games": self.games,
            "wins": self.wins,
            "draws": self.draws,
            "losses": self.losses,
            "is_anchor": self.is_anchor,
        }


@dataclass
class LadderRatings:
    ratings: list[AgentRating]
    seat_position_effect: float
    seat_effect_ci: tuple[float, float]
    anchors_used: dict[str, float]
    num_matches: int

    def by_agent(self) -> dict[str, AgentRating]:
        return {r.agent: r for r in self.ratings}

    def to_dict(self) -> dict[str, Any]:
        return {
            "num_matches": self.num_matches,
            "anchors_used": dict(self.anchors_used),
            "seat_position_effect": round(self.seat_position_effect, 2),
            "seat_effect_ci": [
                round(self.seat_effect_ci[0], 2),
                round(self.seat_effect_ci[1], 2),
            ],
            "leaderboard": [r.to_dict() for r in self.ratings],
        }


def _solve_bt_latent(
    X: np.ndarray,
    y: np.ndarray,
    l2_reg: float = 1e-2,
    max_iter: int = 80,
    tol: float = 1e-8,
) -> np.ndarray:
    """Solve regularized logistic regression via damped Newton-Raphson."""
    n_params = X.shape[1]
    w = np.zeros(n_params, dtype=np.float64)
    eye = np.eye(n_params, dtype=np.float64)

    def neg_log_lik(weights: np.ndarray) -> float:
        eta = np.clip(X @ weights, -30.0, 30.0)
        # stable log(1 + exp(eta)) - y * eta
        ll = np.sum(np.logaddexp(0.0, eta) - y * eta)
        return float(ll + 0.5 * l2_reg * float(np.dot(weights, weights)))

    curr_loss = neg_log_lik(w)
    for _ in range(max_iter):
        eta = np.clip(X @ w, -30.0, 30.0)
        p = 1.0 / (1.0 + np.exp(-eta))
        grad = X.T @ (p - y) + l2_reg * w
        if float(np.max(np.abs(grad))) < tol:
            break
        weights_diag = np.maximum(p * (1.0 - p), 1e-9)
        H = (X.T * weights_diag) @ X + l2_reg * eye
        try:
            step = np.linalg.solve(H, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(H, grad, rcond=None)[0]

        alpha = 1.0
        while alpha > 1e-4:
            cand = w - alpha * step
            cand_loss = neg_log_lik(cand)
            if cand_loss <= curr_loss + 1e-12:
                w = cand
                curr_loss = cand_loss
                break
            alpha *= 0.5
        if float(np.max(np.abs(alpha * step))) < tol:
            break
    return w


def _calibrate_to_anchors(
    theta: np.ndarray,
    beta_seat: float,
    players: list[str],
    anchors: Mapping[str, float],
) -> tuple[np.ndarray, float, dict[str, float]]:
    """Map latent strengths onto fixed anchor scale (affine for >=2 anchors, shift for 1)."""
    idx_map = {name: i for i, name in enumerate(players)}
    present = [(name, float(val)) for name, val in anchors.items() if name in idx_map]

    if len(present) >= 2:
        # Sort by target anchor value to pick well-separated pair (min & max anchor)
        present.sort(key=lambda kv: kv[1])
        lo_name, lo_target = present[0]
        hi_name, hi_target = present[-1]
        t_lo = float(theta[idx_map[lo_name]])
        t_hi = float(theta[idx_map[hi_name]])
        if abs(t_hi - t_lo) > 1e-6 and (t_hi - t_lo) * (hi_target - lo_target) > 0:
            scale = (hi_target - lo_target) / (t_hi - t_lo)
            ratings = lo_target + (theta - t_lo) * scale
            return ratings, beta_seat * scale, {lo_name: lo_target, hi_name: hi_target}

    if len(present) >= 1:
        a_name, a_target = present[0]
        t_a = float(theta[idx_map[a_name]])
        ratings = a_target + (theta - t_a) * ELO_SCALE
        return ratings, beta_seat * ELO_SCALE, {a_name: a_target}

    ratings = 1500.0 + (theta - float(np.mean(theta))) * ELO_SCALE
    return ratings, beta_seat * ELO_SCALE, {}


def _build_design(
    results: Sequence[MatchResult],
    idx_map: dict[str, int],
) -> tuple[np.ndarray, np.ndarray]:
    n = len(results)
    p = len(idx_map)
    # Last column is seat_position_effect (Team 0 advantage)
    X = np.zeros((n, p + 1), dtype=np.float64)
    y = np.zeros(n, dtype=np.float64)
    for row, m in enumerate(results):
        for a in m.team0:
            X[row, idx_map[a]] += 1.0
        for b in m.team1:
            X[row, idx_map[b]] -= 1.0
        X[row, p] = 1.0
        y[row] = float(m.score)
    return X, y


def fit_bradley_terry_2v2(
    results: Sequence[MatchResult],
    *,
    anchors: Mapping[str, float] | None = DEFAULT_ANCHORS,
    l2_reg: float = 1e-2,
    n_bootstrap: int = 200,
    ci_level: float = 0.95,
    seed: int = 0,
) -> LadderRatings:
    """Fit 2v2 Bradley-Terry ratings with seat-position effect and bootstrap CIs."""
    if not results:
        raise ValueError("Cannot fit ratings on empty match list.")

    players_set: set[str] = set()
    for m in results:
        players_set.update(m.team0)
        players_set.update(m.team1)
    players = sorted(players_set)
    idx_map = {name: i for i, name in enumerate(players)}
    anchors_map = dict(anchors) if anchors is not None else {}

    X, y = _build_design(results, idx_map)
    w = _solve_bt_latent(X, y, l2_reg=l2_reg)
    theta, beta_seat = w[:-1], float(w[-1])
    ratings_vec, seat_eff, anchors_used = _calibrate_to_anchors(
        theta, beta_seat, players, anchors_map
    )

    # Bootstrap confidence intervals by resampling match outcomes
    p_count = len(players)
    if n_bootstrap > 0 and len(results) >= 2:
        rng = np.random.default_rng(seed)
        boot_ratings = np.zeros((n_bootstrap, p_count), dtype=np.float64)
        boot_seat = np.zeros(n_bootstrap, dtype=np.float64)
        n = len(results)
        for b in range(n_bootstrap):
            idxs = rng.integers(0, n, size=n)
            wb = _solve_bt_latent(X[idxs], y[idxs], l2_reg=l2_reg)
            rb, sb, _ = _calibrate_to_anchors(wb[:-1], float(wb[-1]), players, anchors_map)
            boot_ratings[b] = rb
            boot_seat[b] = sb
        alpha = (1.0 - ci_level) / 2.0
        ci_lo = np.quantile(boot_ratings, alpha, axis=0)
        ci_hi = np.quantile(boot_ratings, 1.0 - alpha, axis=0)
        se = np.std(boot_ratings, axis=0, ddof=1)
        seat_ci = (
            float(np.quantile(boot_seat, alpha)),
            float(np.quantile(boot_seat, 1.0 - alpha)),
        )
    else:
        ci_lo = ratings_vec.copy()
        ci_hi = ratings_vec.copy()
        se = np.zeros(p_count, dtype=np.float64)
        seat_ci = (seat_eff, seat_eff)

    # Count per-agent W/D/L
    stats = {name: [0, 0, 0, 0] for name in players}  # games, W, D, L
    for m in results:
        for a in set(m.team0):
            stats[a][0] += 1
            if m.score > 0.75:
                stats[a][1] += 1
            elif m.score < 0.25:
                stats[a][3] += 1
            else:
                stats[a][2] += 1
        for b in set(m.team1):
            stats[b][0] += 1
            if m.score < 0.25:
                stats[b][1] += 1
            elif m.score > 0.75:
                stats[b][3] += 1
            else:
                stats[b][2] += 1

    entries: list[AgentRating] = []
    for i, name in enumerate(players):
        g, wins, draws, losses = stats[name]
        entries.append(
            AgentRating(
                agent=name,
                rating=float(ratings_vec[i]),
                ci_low=float(ci_lo[i]),
                ci_high=float(ci_hi[i]),
                se=float(se[i]),
                games=g,
                wins=wins,
                draws=draws,
                losses=losses,
                is_anchor=name in anchors_used,
            )
        )
    entries.sort(key=lambda r: r.rating, reverse=True)
    return LadderRatings(
        ratings=entries,
        seat_position_effect=seat_eff,
        seat_effect_ci=seat_ci,
        anchors_used=anchors_used,
        num_matches=len(results),
    )


def match_results_from_game_logs(game_logs: Sequence[dict[str, Any]]) -> list[MatchResult]:
    """Extract 2v2 MatchResults from replayable game logs."""
    out: list[MatchResult] = []
    for g in game_logs:
        seats = g["seats"]
        if len(seats) != 4:
            continue
        outcome = g["outcome"]
        winners = set(outcome.get("winners", []))
        if outcome["result"] == "Tie":
            score = 0.5
        elif 0 in winners or 2 in winners:
            score = 1.0
        else:
            score = 0.0
        out.append(MatchResult(team0=(seats[0], seats[2]), team1=(seats[1], seats[3]), score=score))
    return out
