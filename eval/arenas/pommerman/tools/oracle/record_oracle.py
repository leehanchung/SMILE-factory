#!/usr/bin/env python3
"""Record golden parity traces and anchor win-rates from upstream Pommerman.

Reads the upstream clone at /tmp/pommerman-upstream (or --upstream-dir) and
writes compact golden fixtures to eval/arenas/pommerman/tests/fixtures/.

Usage (from repo root):
    uv run --python 3.9 \
      --with gym==0.10.5 --with numpy==1.23.5 --with jsonmerge==1.5.1 \
      --with Pillow --with ruamel.yaml --with pyglet==1.5.27 \
      --with "setuptools<70" --with docker --with flask --with requests \
      --with websockets --with websocket-client --with python-cli-ui \
      --with python-rapidjson --with click --with scipy \
      python3 eval/arenas/pommerman/tools/oracle/record_oracle.py
"""
from __future__ import annotations

import argparse
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pyglet

pyglet.options["shadow_window"] = False


def serialize_state(env) -> dict:
    return {
        "step_count": int(env._step_count),
        "board": env._board.tolist(),
        "items": [
            [[int(k[0]), int(k[1])], int(v)]
            for k, v in sorted(env._items.items())
        ],
        "agents": [
            {
                "agent_id": int(a.agent_id),
                "is_alive": bool(a.is_alive),
                "position": [int(a.position[0]), int(a.position[1])],
                "ammo": int(a.ammo),
                "blast_strength": int(a.blast_strength),
                "can_kick": bool(a.can_kick),
            }
            for a in env._agents
        ],
        "bombs": [
            {
                "position": [int(b.position[0]), int(b.position[1])],
                "bomber_id": int(b.bomber.agent_id),
                "life": int(b.life),
                "blast_strength": int(b.blast_strength),
                "moving_direction": (
                    int(b.moving_direction.value)
                    if b.moving_direction is not None
                    else None
                ),
            }
            for b in env._bombs
        ],
        "flames": [
            {
                "position": [int(f.position[0]), int(f.position[1])],
                "life": int(f.life),
            }
            for f in env._flames
        ],
    }


def serialize_obs(obs_list) -> list[dict]:
    out = []
    for o in obs_list:
        entry = {
            "alive": [int(x) for x in o["alive"]],
            "board": o["board"].tolist(),
            "bomb_blast_strength": o["bomb_blast_strength"].astype(int).tolist(),
            "bomb_life": o["bomb_life"].astype(int).tolist(),
            "bomb_moving_direction": o["bomb_moving_direction"].astype(int).tolist(),
            "flame_life": o["flame_life"].astype(int).tolist(),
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


def serialize_info(info) -> dict:
    out = {"result": info["result"].name}
    if "winners" in info:
        out["winners"] = [int(w) for w in info["winners"]]
    return out


def record_game(pommerman, pm_agents, np, config_id, agent_types, seed, max_record_steps=80, radio=False):
    random.seed(seed)
    np.random.seed(seed)
    agent_list = []
    for t in agent_types:
        if t == "simple":
            agent_list.append(pm_agents.SimpleAgent())
        elif t == "random":
            agent_list.append(pm_agents.RandomAgent())
        else:
            raise ValueError(t)

    env = pommerman.make(config_id, agent_list)
    env.seed(seed)
    obs = env.reset()

    init_state = serialize_state(env)
    init_obs = serialize_obs(obs)

    steps = []
    done = False
    step_idx = 0
    while not done and step_idx < max_record_steps:
        actions = []
        for idx, agent in enumerate(agent_list):
            if agent.is_alive:
                if agent_types[idx] == "simple":
                    act_move = int(agent.act(obs[idx], env.action_space))
                else:
                    act_move = int(random.randint(0, 5))
                if radio:
                    w0 = (step_idx + idx) % 8
                    w1 = (step_idx * 3 + idx) % 8
                    actions.append([act_move, w0, w1])
                else:
                    actions.append(act_move)
            else:
                actions.append([0, 0, 0] if radio else 0)

        obs, rewards, done, info = env.step(actions)
        keep_obs = step_idx in (0, 5, 10, 20, 35) or done
        steps.append(
            {
                "actions": actions,
                "state": serialize_state(env),
                "rewards": [int(r) for r in rewards],
                "done": bool(done),
                "info": serialize_info(info),
                "obs": serialize_obs(obs) if keep_obs else None,
            }
        )
        step_idx += 1

    env.close()
    return {
        "config_id": config_id,
        "agent_types": agent_types,
        "seed": seed,
        "radio": radio,
        "init_state": init_state,
        "init_obs": init_obs,
        "steps": steps,
    }


def record_mechanics_stress(pommerman, pm_agents, np, constants):
    """Hand-built scenario run through upstream Pomme to capture kicks, chains, collisions, powerups."""
    agent_list = [pm_agents.RandomAgent() for _ in range(4)]
    env = pommerman.make("PommeFFACompetition-v0", agent_list)
    env.reset()

    # Construct an open 11x11 board with controlled features:
    # - Agent0 at (2,2) with Kick at (2,3) and Wood at (2,6) hiding ExtraBomb
    # - Agent1 at (2,7) moving left to collide/cross
    # - Agent2 at (6,2) laying a bomb to chain with Agent3 at (6,3)
    # - Rigid wall at (2,9) to stop kicked bombs
    board = np.zeros((11, 11), dtype=np.uint8)
    board[2, 3] = constants.Item.Kick.value
    board[2, 6] = constants.Item.Wood.value
    board[2, 9] = constants.Item.Rigid.value
    board[4, 4] = constants.Item.IncrRange.value

    positions = [(2, 2), (4, 5), (6, 2), (6, 4)]
    for idx, pos in enumerate(positions):
        board[pos] = constants.Item.Agent0.value + idx
        env._agents[idx].set_start_position(pos)
        env._agents[idx].reset(ammo=2, is_alive=True, blast_strength=2, can_kick=False)

    env._board = board
    env._items = {(2, 6): constants.Item.ExtraBomb.value}
    env._bombs = []
    env._flames = []
    env._step_count = 0

    init_state = serialize_state(env)
    init_obs = serialize_obs(env.get_observations())

    # Action values: 0=Stop, 1=Up, 2=Down, 3=Left, 4=Right, 5=Bomb
    scripted_actions = [
        [4, 3, 5, 5],  # A0 picks Kick at (2,3); A1 picks IncrRange at (4,4); A2 & A3 lay bombs
        [5, 3, 1, 1],  # A0 lays bomb at (2,3); A1 moves left (4,3); A2/A3 step up
        [3, 1, 1, 1],  # A0 moves left (2,2); A1 moves up (3,3); A2/A3 step up
        [4, 1, 0, 0],  # A0 kicks bomb at (2,3) right -> (2,4); A1 tries to move up to (2,3) -> collides!
        [0, 0, 0, 0],  # Bomb slides right toward wood at (2,6)
        [0, 0, 0, 0],  # Bomb hits wood and stops
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],  # Chain / bomb detonations + flame ticking
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],
        [0, 0, 0, 0],  # Flames fade & ExtraBomb revealed at (2,6)
        [0, 0, 0, 0],
    ]

    steps = []
    for step_idx, actions in enumerate(scripted_actions):
        obs, rewards, done, info = env.step(actions)
        steps.append(
            {
                "actions": actions,
                "state": serialize_state(env),
                "rewards": [int(r) for r in rewards],
                "done": bool(done),
                "info": serialize_info(info),
                "obs": serialize_obs(obs) if step_idx in (0, 3, 9, 13, 14) else None,
            }
        )
        if done:
            break

    env.close()
    return {
        "config_id": "PommeFFACompetition-v0",
        "agent_types": ["scripted"] * 4,
        "seed": -1,
        "radio": False,
        "init_state": init_state,
        "init_obs": init_obs,
        "steps": steps,
    }


def record_simple_vs_random_benchmark(pommerman, pm_agents, np, seeds):
    results = []
    for seed in seeds:
        random.seed(seed)
        np.random.seed(seed)
        agent_list = [
            pm_agents.SimpleAgent(),
            pm_agents.RandomAgent(),
            pm_agents.SimpleAgent(),
            pm_agents.RandomAgent(),
        ]
        env = pommerman.make("PommeTeamCompetition-v0", agent_list)
        env.seed(seed)
        obs = env.reset()
        init_state = serialize_state(env)
        done = False
        while not done:
            actions = []
            for idx, agent in enumerate(agent_list):
                if agent.is_alive:
                    if idx in (0, 2):
                        actions.append(int(agent.act(obs[idx], env.action_space)))
                    else:
                        actions.append(int(random.randint(0, 5)))
                else:
                    actions.append(0)
            obs, rewards, done, info = env.step(actions)
        results.append(
            {
                "seed": seed,
                "steps": int(env._step_count),
                "result": info["result"].name,
                "winners": [int(w) for w in info.get("winners", [])],
                "init_board": init_state["board"],
                "init_items": init_state["items"],
            }
        )
        env.close()
    return results


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--upstream-dir", default="/tmp/pommerman-upstream")
    parser.add_argument(
        "--out",
        default=str(
            Path(__file__).resolve().parents[2]
            / "tests"
            / "fixtures"
            / "upstream_oracle.json"
        ),
    )
    args = parser.parse_args()

    sys.path.insert(0, args.upstream_dir)
    import numpy as np
    import pommerman
    from pommerman import agents as pm_agents
    from pommerman import constants

    commit = (
        subprocess.check_output(
            ["git", "-C", args.upstream_dir, "rev-parse", "HEAD"]
        )
        .decode()
        .strip()
    )
    games = [
        record_game(pommerman, pm_agents, np, "PommeFFACompetition-v0", ["simple", "simple", "simple", "simple"], seed=0, max_record_steps=60),
        record_game(pommerman, pm_agents, np, "PommeFFACompetition-v0", ["simple", "random", "simple", "random"], seed=1, max_record_steps=80),
        record_game(pommerman, pm_agents, np, "PommeTeamCompetition-v0", ["simple", "simple", "simple", "simple"], seed=2, max_record_steps=60),
        record_game(pommerman, pm_agents, np, "PommeTeamCompetition-v0", ["simple", "random", "simple", "random"], seed=3, max_record_steps=80),
        record_game(pommerman, pm_agents, np, "PommeRadioCompetition-v2", ["simple", "random", "simple", "random"], seed=4, max_record_steps=80, radio=True),
        record_mechanics_stress(pommerman, pm_agents, np, constants),
    ]

    bench = record_simple_vs_random_benchmark(pommerman, pm_agents, np, list(range(100, 120)))
    team0_wins = sum(1 for r in bench if r["winners"] == [0, 2])
    team1_wins = sum(1 for r in bench if r["winners"] == [1, 3])
    ties = sum(1 for r in bench if r["result"] == "Tie")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "upstream_repo": "https://github.com/MultiAgentLearning/playground",
        "upstream_commit": commit,
        "python_version": sys.version,
        "games": games,
        "simple_vs_random_team_20": {
            "team0_wins": team0_wins,
            "team1_wins": team1_wins,
            "ties": ties,
            "win_rate": (team0_wins + 0.5 * ties) / len(bench),
            "episodes": bench,
        },
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"))
    size_kb = os.path.getsize(out_path) / 1024.0
    print(f"Wrote {out_path} ({size_kb:.1f} KB)")
    for g in games:
        last = g["steps"][-1]
        print(
            f"  {g['config_id']} seed={g['seed']}: {len(g['steps'])} steps, done={last['done']}, info={last['info']}"
        )
    print(
        f"  Simple vs Random (20 Team games): W={team0_wins} L={team1_wins} T={ties} rate={(team0_wins + 0.5 * ties) / len(bench):.2f}"
    )


if __name__ == "__main__":
    main()
