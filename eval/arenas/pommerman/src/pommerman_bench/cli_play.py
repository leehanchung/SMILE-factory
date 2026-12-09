"""Turn-based CLI (`pommerman-play`) for Track A inside a BenchFlow container.

Lets a tool-calling agent play seat 0 step-by-step against rule-based anchors:
    pommerman-play obs              # Print current observation (ASCII or JSON)
    pommerman-play act <0-5>        # Submit seat 0 action; steps other seats & logs turn
    pommerman-play status           # Show step count, alive status, and outcome

Game state is persisted atomically in a JSON session file (default
`/app/.pommerman_session.json`) and completed games write a standard replayable
log to `/logs/artifacts/tracka_game.jsonl` for the BenchFlow verifier.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
from typing import Any

from .core import Action, GameState, PommermanConfig, PommermanEnv
from .metrics import compute_game_metrics, project_danger_cells
from .seats import format_obs_ascii, format_obs_json, make_seat


def _default_session_path() -> Path:
    return Path(os.environ.get("POMMERMAN_PLAY_SESSION", "/app/.pommerman_session.json"))


def _default_log_path() -> Path:
    return Path(os.environ.get("POMMERMAN_PLAY_LOG", "/logs/artifacts/tracka_game.jsonl"))


def init_session(
    session_path: Path,
    *,
    mode: str = "team",
    seed: int = 0,
    max_steps: int = 40,
    other_seats: list[str] | None = None,
) -> dict[str, Any]:
    others = other_seats or ["random", "simple", "random"]
    if len(others) != 3:
        raise ValueError("other_seats must have 3 specs for seats 1, 2, 3")
    config = PommermanConfig.from_mode(mode, max_steps=max_steps)
    env = PommermanEnv(config=config)
    env.reset(seed=seed)

    session = {
        "config": {
            "mode": mode,
            "board_size": config.board_size,
            "max_steps": config.max_steps,
            "is_partially_observable": config.is_partially_observable,
            "agent_view_size": config.agent_view_size,
            "radio_vocab_size": config.radio_vocab_size,
            "radio_num_words": config.radio_num_words,
            **config.round_rule_fields(),
            "max_blast_strength": config.effective_max_blast_strength,
            "timeout_ms": 0,
        },
        "seats": ["tracka-agent", others[0], others[1], others[2]],
        "seed": seed,
        "init_state": env.state.to_dict(),
        "init_digest": env.state_digest(),
        "current_state": env.state.to_dict(),
        "steps": [],
        "done": False,
        "outcome": None,
    }
    session_path.parent.mkdir(parents=True, exist_ok=True)
    session_path.write_text(json.dumps(session), encoding="utf-8")
    return session


def _load_env_from_session(session: dict[str, Any]) -> tuple[PommermanEnv, PommermanConfig]:
    c = session["config"]
    config = PommermanConfig.from_mode(
        c["mode"],
        board_size=c["board_size"],
        max_steps=c["max_steps"],
        is_partially_observable=c["is_partially_observable"],
        agent_view_size=c["agent_view_size"],
        max_blast_strength=c.get("max_blast_strength"),
    )
    env = PommermanEnv(config=config)
    env.reset(init_state=session["current_state"])
    return env, config


def _should_use_referee(argv: list[str]) -> bool:
    if "--session" in argv or "init" in argv:
        return False
    if "--addr" in argv or "--token" in argv:
        return True
    if os.environ.get("POMMERMAN_ADDR"):
        return True
    for cmd in ("brief", "autoplay", "simulate", "final-log"):
        if cmd in argv:
            return True
    if Path("/run/pommerman/referee.sock").exists():
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if _should_use_referee(raw_argv):
        from .environment.client import run_referee_cli

        return run_referee_cli(raw_argv)

    parser = argparse.ArgumentParser(description="Turn-based Pommerman CLI for Track A.")
    parser.add_argument("--session", type=Path, default=_default_session_path())
    parser.add_argument("--log", type=Path, default=_default_log_path())
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="Start a new turn-based game session.")
    p_init.add_argument("--mode", default="team", choices=["ffa", "team"])
    p_init.add_argument("--seed", type=int, default=0)
    p_init.add_argument("--max-steps", type=int, default=40)
    p_init.add_argument("--others", default="random,simple,random")

    p_obs = sub.add_parser("obs", help="Print seat 0 observation.")
    p_obs.add_argument("--encoding", choices=["ascii", "json"], default="ascii")

    p_act = sub.add_parser("act", help="Take seat 0 action (0-5) and advance 1 step.")
    p_act.add_argument("action", type=int)
    p_act.add_argument("--encoding", choices=["ascii", "json"], default="ascii")

    sub.add_parser("status", help="Show game status.")

    args = parser.parse_args(argv)

    if args.cmd == "init":
        others = [s.strip() for s in args.others.split(",") if s.strip()]
        init_session(
            args.session,
            mode=args.mode,
            seed=args.seed,
            max_steps=args.max_steps,
            other_seats=others,
        )
        print(f"Initialized session at {args.session}")
        return 0

    if not args.session.exists():
        print(f"Session not found at {args.session}. Run `pommerman-play init` first.", file=sys.stderr)
        return 1

    session = json.loads(args.session.read_text(encoding="utf-8"))
    env, config = _load_env_from_session(session)

    if args.cmd == "status":
        print(
            json.dumps(
                {
                    "step": env.state.step_count,
                    "max_steps": config.max_steps,
                    "done": session["done"],
                    "seat0_alive": env.state.agents[0].is_alive,
                    "outcome": session["outcome"],
                }
            )
        )
        return 0

    if args.cmd == "obs":
        obs = env.get_observations()[0]
        print(
            format_obs_ascii(obs, 0)
            if args.encoding == "ascii"
            else format_obs_json(obs, 0)
        )
        return 0

    if args.cmd == "act":
        if session["done"]:
            print("GAME_OVER:", json.dumps(session["outcome"]))
            return 0
        move0 = int(args.action) if 0 <= int(args.action) <= 5 else Action.Stop.value
        obs_list = env.get_observations()
        danger_map = project_danger_cells(
            env.state.board, env.state.bombs, env.state.flames
        )
        danger_flags = [
            bool(danger_map[a.position[0], a.position[1]]) if a.is_alive else None
            for a in env.state.agents
        ]

        actions = [move0 if env.state.agents[0].is_alive else Action.Stop.value]
        for sid in (1, 2, 3):
            if env.state.agents[sid].is_alive:
                seat = make_seat(session["seats"][sid])
                seat.reset(
                    seat_id=sid,
                    config=config,
                    seed=session["seed"] * 1000 + env.state.step_count * 7 + sid,
                )
                actions.append(seat.act(obs_list[sid]).action)
                seat.close()
            else:
                actions.append(Action.Stop.value)

        next_obs, rewards, done, info = env.step(actions)
        session["current_state"] = env.state.to_dict()
        session["steps"].append(
            {
                "step": env.state.step_count,
                "actions": actions,
                "radio": None,
                "state_digest": env.state_digest(),
                "latencies_ms": [0.0, 0.0, 0.0, 0.0],
                "timed_out": [False, False, False, False],
                "danger_flags": danger_flags,
                "deaths": list(env.last_step_events),
                "llm_usage": [None, None, None, None],
            }
        )
        session["done"] = bool(done)
        if done:
            session["outcome"] = {
                "result": info["result"].name,
                "winners": [int(w) for w in info.get("winners", [])],
                "rewards": [int(r) for r in rewards],
                "total_steps": env.state.step_count,
            }
            game_log = {
                "schema_version": "1.0",
                "config": session["config"],
                "seats": session["seats"],
                "seed": session["seed"],
                "init_state": session["init_state"],
                "init_digest": session["init_digest"],
                "steps": session["steps"],
                "outcome": session["outcome"],
            }
            game_log["metrics"] = compute_game_metrics(game_log)
            args.log.parent.mkdir(parents=True, exist_ok=True)
            args.log.write_text(json.dumps(game_log, separators=(",", ":")) + "\n", encoding="utf-8")

        args.session.write_text(json.dumps(session), encoding="utf-8")
        if done:
            print("GAME_OVER:", json.dumps(session["outcome"]))
        else:
            print(
                format_obs_ascii(next_obs[0], 0)
                if args.encoding == "ascii"
                else format_obs_json(next_obs[0], 0)
            )
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
