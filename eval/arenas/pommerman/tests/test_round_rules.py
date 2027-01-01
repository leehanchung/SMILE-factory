"""Arcade round rules: 2:00 round clock + Hurry Up! arena collapse."""
from __future__ import annotations

import numpy as np

from pommerman_bench.core import PommermanConfig, PommermanEnv
from pommerman_bench.core.constants import Item
from pommerman_bench.core.forward_model import forward
from pommerman_bench.core.round_rules import (
    collapse_schedule,
    format_clock,
    ring_spiral,
)
from pommerman_bench.runner import replay_game, run_match
from pommerman_bench.seats import make_seat
from pommerman_bench.seats.agy_seat import AgySeat
from pommerman_bench.seats.claude_seat import ClaudeSeat
from pommerman_bench.seats.codex_seat import CodexSeat
from pommerman_bench.seats.llm_seat import format_obs_ascii
from pommerman_bench.seats.protocol import deserialize_obs, serialize_obs


def _arcade(mode: str = "ffa") -> PommermanConfig:
    return PommermanConfig.from_mode(mode, rules="arcade")


def test_arcade_defaults_match_two_minute_round() -> None:
    cfg = _arcade()
    assert cfg.max_steps == 240  # 2:00 round, half a second per step
    assert cfg.round_seconds == 120.0
    assert cfg.hurry_up_step == 180  # 1:30 elapsed, 0:30 left
    assert PommermanConfig.from_mode("ffa").hurry_up_step is None


def test_spiral_covers_outer_rings_once_and_schedule_fits_window() -> None:
    tiles = ring_spiral(11, 3)
    assert len(tiles) == 40 + 32 + 24 == len(set(tiles))
    assert tiles[0] == (0, 0) and tiles[1] == (0, 1)
    sched = collapse_schedule(11, 90, 120, 3)
    steps = [s for s, _, _ in sched]
    assert min(steps) == 91 and max(steps) <= 120
    assert steps == sorted(steps)


def test_wall_crushes_agent_and_refunds_bomb() -> None:
    env = PommermanEnv(_arcade())
    env.reset(seed=3)
    st = env.state
    step0, r, c = collapse_schedule(11, st.hurry_up_step, st.max_steps, st.hurry_up_rings)[0]
    agent = st.agents[0]
    st.board[agent.position] = Item.Passage.value
    agent.position = (r, c)
    st.board[r, c] = Item.Agent0.value
    st.step_count = step0 - 1
    env.step([0, 0, 0, 0])
    assert not st.agents[0].is_alive
    assert st.board[r, c] == Item.Rigid.value
    assert any(e["cause"] == "crushed" for e in env.last_step_events)


def test_classic_observations_unchanged_and_arcade_adds_round_keys() -> None:
    classic = PommermanEnv(PommermanConfig.from_mode("ffa", max_steps=120))
    assert "time_left_s" not in classic.reset(seed=1)[0]
    obs = PommermanEnv(_arcade()).reset(seed=1)[0]
    assert obs["steps_left"] == 240 and obs["time_left_s"] == 120.0
    assert obs["hurry_up"] is False and obs["hurry_up_in"] == 180
    assert obs["collapse_next"][0] == [0, 0, 181]
    restored = deserialize_obs(serialize_obs(obs))
    assert restored["collapse_next"] == obs["collapse_next"]
    assert "Hurry Up in 180 steps" in format_obs_ascii(obs, 0)
    assert format_clock(30) == "0:30"


def test_env_step_and_forward_agree_through_collapse() -> None:
    env = PommermanEnv(_arcade("team"))
    env.reset(seed=5)
    state = env.get_state()
    rng = np.random.default_rng(0)
    for _ in range(240):
        actions = [int(a) for a in rng.integers(0, 5, size=4)]
        state, _, _, done_f, _ = forward(state, actions)
        _, _, done_e, _ = env.step(actions)
        assert state.digest() == env.state_digest()
        assert done_f == done_e
        if done_e:
            break


def test_arcade_match_replays_with_digest_verification() -> None:
    log = run_match([make_seat("simple") for _ in range(4)], _arcade(), seed=0)
    assert log["config"]["hurry_up_step"] == 180
    states = replay_game(log, verify_digests=True)
    assert len(states) == len(log["steps"]) + 1


def test_cli_seats_default_to_lowest_effort() -> None:
    agy_cmd = AgySeat("gemini-4-carbon-low").provider.build_command("p")
    assert agy_cmd[agy_cmd.index("--effort") + 1] == "low"
    claude_cmd = ClaudeSeat("claude-sonnet-5-5").provider.build_command("s", "u")
    assert claude_cmd[claude_cmd.index("--effort") + 1] == "low"
    codex = CodexSeat("gpt-6.2-sol").provider
    assert codex.effort == "low"
    assert CodexSeat("gpt-6.2-sol@high").provider.effort == "high"
