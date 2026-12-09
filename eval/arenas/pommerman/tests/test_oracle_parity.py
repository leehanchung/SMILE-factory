"""Golden parity tests against upstream MultiAgentLearning/playground oracle logs.

Each test replays exact initial states and action sequences captured from upstream
Pommerman (`eval/arenas/pommerman/tools/oracle/record_oracle.py`) and asserts
bit-for-bit equality of board, bombs, flames, hidden items, agent attributes,
observations, rewards, done, and info at every step.
"""
from __future__ import annotations

import json
from pathlib import Path
import random

import numpy as np
import pytest

from pommerman_bench.agents import RandomAgent, SimpleAgent
from pommerman_bench.core import (
    PommermanConfig,
    PommermanEnv,
    forward,
)
from pommerman_bench.pettingzoo_env import PommermanParallelEnv

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "upstream_oracle.json"


@pytest.fixture(scope="module")
def oracle_data() -> dict:
    with open(FIXTURE_PATH, encoding="utf-8") as f:
        return json.load(f)


def _normalize_obs(obs_list: list[dict]) -> list[dict]:
    out = []
    for o in obs_list:
        entry = {
            "alive": [int(x) for x in o["alive"]],
            "board": np.asarray(o["board"], dtype=int).tolist(),
            "bomb_blast_strength": np.asarray(o["bomb_blast_strength"], dtype=int).tolist(),
            "bomb_life": np.asarray(o["bomb_life"], dtype=int).tolist(),
            "bomb_moving_direction": np.asarray(o["bomb_moving_direction"], dtype=int).tolist(),
            "flame_life": np.asarray(o["flame_life"], dtype=int).tolist(),
            "position": [int(o["position"][0]), int(o["position"][1])],
            "ammo": int(o["ammo"]),
            "blast_strength": int(o["blast_strength"]),
            "can_kick": bool(o["can_kick"]),
            "teammate": int(o["teammate"].value),
            "enemies": [int(e.value) for e in o["enemies"]],
            "step_count": int(o["step_count"]),
        }
        if "message" in o:
            entry["message"] = [int(m) for m in o["message"]]
        out.append(entry)
    return out


def _normalize_info(info: dict) -> dict:
    out = {"result": info["result"].name}
    if "winners" in info:
        out["winners"] = [int(w) for w in info["winners"]]
    return out


def _compare_state_dict(actual: dict, expected: dict, label: str) -> None:
    assert actual["step_count"] == expected["step_count"], f"{label}: step_count mismatch"
    assert actual["board"] == expected["board"], f"{label}: board mismatch"
    assert actual["items"] == expected["items"], f"{label}: hidden items mismatch"
    assert actual["agents"] == expected["agents"], f"{label}: agents mismatch"
    assert actual["bombs"] == expected["bombs"], f"{label}: bombs mismatch"
    assert actual["flames"] == expected["flames"], f"{label}: flames mismatch"


@pytest.mark.parametrize("game_idx", range(6))
def test_oracle_game_step_by_step_parity(oracle_data: dict, game_idx: int) -> None:
    """Replay upstream oracle game step-by-step (covers forward_model.py:126-673, v0.py:185-212, v2.py:75-100)."""
    game = oracle_data["games"][game_idx]
    config = PommermanConfig.from_mode(game["config_id"])
    env = PommermanEnv(config=config)

    init_obs = env.reset(init_state=game["init_state"])
    assert _normalize_obs(init_obs) == game["init_obs"], f"game {game_idx} init_obs mismatch"

    for step_idx, step_rec in enumerate(game["steps"]):
        label = f"game={game['config_id']} seed={game['seed']} step={step_idx + 1}"
        # Also verify pure functional forward(state, actions) on every 5th step
        if step_idx % 5 == 0:
            snap_before = env.get_state()
            digest_before = snap_before.digest()
            nxt_state, f_obs, f_rew, f_done, f_info = forward(snap_before, step_rec["actions"])
            assert snap_before.digest() == digest_before, "forward() must not mutate input GameState"
            _compare_state_dict(nxt_state.to_dict(), step_rec["state"], f"{label} [forward]")
            assert f_rew == step_rec["rewards"]
            assert f_done == step_rec["done"]
            assert _normalize_info(f_info) == step_rec["info"]
            if step_rec["obs"] is not None:
                assert _normalize_obs(f_obs) == step_rec["obs"]

        obs, rewards, done, info = env.step(step_rec["actions"])
        _compare_state_dict(env.state.to_dict(), step_rec["state"], label)
        assert rewards == step_rec["rewards"], f"{label}: rewards mismatch"
        assert done == step_rec["done"], f"{label}: done mismatch"
        assert _normalize_info(info) == step_rec["info"], f"{label}: info mismatch"
        if step_rec["obs"] is not None:
            assert _normalize_obs(obs) == step_rec["obs"], f"{label}: obs mismatch"


def test_simple_vs_random_win_rate_matches_oracle(oracle_data: dict) -> None:
    """Verify SimpleAgent win rate against RandomAgent over the same 20 upstream boards."""
    bench = oracle_data["simple_vs_random_team_20"]
    oracle_rate = bench["win_rate"]
    episodes = bench["episodes"]

    team0_wins = 0
    ties = 0
    config = PommermanConfig.from_mode("team")
    for ep in episodes:
        seed = ep["seed"]
        env = PommermanEnv(config=config)
        # Reconstruct exact initial state from upstream board & hidden items
        board = np.array(ep["init_board"], dtype=np.uint8)
        agents_data = []
        for aid in range(4):
            pos = np.where(board == 10 + aid)
            agents_data.append(
                {
                    "agent_id": aid,
                    "is_alive": True,
                    "position": [int(pos[0][0]), int(pos[1][0])],
                    "ammo": 1,
                    "blast_strength": 2,
                    "can_kick": False,
                }
            )
        init_state = {
            "step_count": 0,
            "board": ep["init_board"],
            "items": ep["init_items"],
            "agents": agents_data,
            "bombs": [],
            "flames": [],
        }
        obs = env.reset(init_state=init_state)
        agents = [
            SimpleAgent(seed=seed * 10 + 0),
            RandomAgent(seed=seed * 10 + 1),
            SimpleAgent(seed=seed * 10 + 2),
            RandomAgent(seed=seed * 10 + 3),
        ]
        done = False
        info = {}
        while not done:
            actions = [
                agents[i].act(obs[i]) if env.state.agents[i].is_alive else 0
                for i in range(4)
            ]
            obs, _rewards, done, info = env.step(actions)

        winners = info.get("winners", [])
        if winners == [0, 2]:
            team0_wins += 1
        elif info["result"].name == "Tie":
            ties += 1

    port_rate = (team0_wins + 0.5 * ties) / len(episodes)
    assert oracle_rate >= 0.90
    assert abs(port_rate - oracle_rate) <= 0.15, (
        f"Port SimpleAgent win rate {port_rate:.2f} diverged from upstream {oracle_rate:.2f}"
    )


def test_pettingzoo_parallel_env_api() -> None:
    """Validate PettingZoo ParallelEnv compatibility (including official parallel_api_test if installed)."""
    for mode in ("ffa", "team", "team_radio"):
        pz_env = PommermanParallelEnv(mode=mode)
        obs, infos = pz_env.reset(seed=7)
        assert set(obs.keys()) == {"agent_0", "agent_1", "agent_2", "agent_3"}
        assert set(infos.keys()) == set(obs.keys())

        cloned = pz_env.clone()
        rng = random.Random(7)
        for _ in range(10):
            if not pz_env.agents:
                break
            if mode == "team_radio":
                acts = {a: [rng.randint(0, 5), rng.randint(0, 7), rng.randint(0, 7)] for a in pz_env.agents}
            else:
                acts = {a: rng.randint(0, 5) for a in pz_env.agents}
            obs, rewards, terms, truncs, infos = pz_env.step(acts)
            assert set(rewards.keys()) == set(terms.keys()) == set(truncs.keys())
        # Cloned env remained at step 0
        assert cloned._env.state.step_count == 0

    try:
        from pettingzoo.test import parallel_api_test
    except ImportError:
        return

    parallel_api_test(PommermanParallelEnv(mode="team"), num_cycles=20)
    parallel_api_test(PommermanParallelEnv(mode="team_radio"), num_cycles=20)
