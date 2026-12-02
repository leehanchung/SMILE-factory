"""Match runner, concurrent 4-seat execution, and deterministic replay verifier.

Logs are complete enough to replay any game step-by-step from `init_state` +
`steps[i]["actions"]` (+ radio) without re-running agents, verifying each step's
canonical `state_digest`.
"""
from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
import json
from pathlib import Path
import time
from typing import Any, Sequence

from .core import Action, GameState, GameType, PommermanConfig, PommermanEnv
from .metrics import compute_game_metrics, project_danger_cells
from .seats.llm_seat import LLMSeat
from .seats.protocol import Seat, SeatAction
from .traces import build_agent_trace_record, save_match_archive


def _seat_hard_timeout_s(
    seat: Seat,
    *,
    timeout_ms: int,
    seat_timeout_s: float | None,
) -> float:
    """Compute a safe outer wall-clock ceiling so a stuck seat never hangs a match."""
    if seat_timeout_s is not None:
        return max(0.05, float(seat_timeout_s))
    if isinstance(seat, LLMSeat):
        return max(1.0, float(seat.timeout_s) * (1 + seat.max_retries) + 2.0)
    # Local / CodeSeat have their own internal timeout_ms enforcement; add grace for IPC/startup
    return max(2.0, (timeout_ms / 1000.0) + 2.0)


def _call_seat_safe(
    seat: Seat,
    obs: dict[str, Any],
    *,
    timeout_ms: int,
    is_radio: bool,
) -> SeatAction:
    t0 = time.perf_counter()
    try:
        return seat.act(obs, timeout_ms=timeout_ms)
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return SeatAction(
            action=Action.Stop.value,
            radio=(0, 0) if is_radio else None,
            latency_ms=elapsed_ms,
            timed_out=isinstance(exc, TimeoutError),
            error=f"{type(exc).__name__}: {exc}",
        )


def _query_seats_step(
    seats: Sequence[Seat],
    alive_mask: Sequence[bool],
    obs: Sequence[dict[str, Any]],
    *,
    timeout_ms: int,
    is_radio: bool,
    concurrency: int,
    seat_timeout_s: float | None,
) -> list[SeatAction]:
    """Query all alive seats for one step (concurrently when concurrency > 1)."""
    n = len(seats)
    results: list[SeatAction | None] = [None] * n
    alive_ids = [sid for sid in range(n) if alive_mask[sid]]

    for sid in range(n):
        if not alive_mask[sid]:
            results[sid] = SeatAction(
                action=Action.Stop.value,
                radio=(0, 0) if is_radio else None,
            )

    if not alive_ids:
        return [r for r in results if r is not None]

    workers = max(1, min(int(concurrency), len(alive_ids)))
    if workers == 1 and seat_timeout_s is None:
        for sid in alive_ids:
            results[sid] = _call_seat_safe(
                seats[sid], obs[sid], timeout_ms=timeout_ms, is_radio=is_radio
            )
        return [r for r in results if r is not None]

    # Run alive seats concurrently in threads and enforce hard per-seat deadlines
    pool = ThreadPoolExecutor(max_workers=workers)
    had_hang = False
    try:
        submitted: dict[int, tuple[Future[SeatAction], float, float]] = {}
        t_start = time.perf_counter()
        for sid in alive_ids:
            budget_s = _seat_hard_timeout_s(
                seats[sid], timeout_ms=timeout_ms, seat_timeout_s=seat_timeout_s
            )
            fut = pool.submit(
                _call_seat_safe,
                seats[sid],
                obs[sid],
                timeout_ms=timeout_ms,
                is_radio=is_radio,
            )
            submitted[sid] = (fut, t_start, budget_s)

        for sid, (fut, t0, budget_s) in submitted.items():
            remaining = max(0.0, (t0 + budget_s) - time.perf_counter())
            try:
                results[sid] = fut.result(timeout=remaining)
            except FutureTimeout:
                had_hang = True
                fut.cancel()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                results[sid] = SeatAction(
                    action=Action.Stop.value,
                    radio=(0, 0) if is_radio else None,
                    latency_ms=elapsed_ms,
                    timed_out=True,
                    error=f"hard_timeout>{budget_s:.2f}s",
                )
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                results[sid] = SeatAction(
                    action=Action.Stop.value,
                    radio=(0, 0) if is_radio else None,
                    latency_ms=elapsed_ms,
                    timed_out=False,
                    error=f"{type(exc).__name__}: {exc}",
                )
    finally:
        pool.shutdown(wait=not had_hang, cancel_futures=had_hang)

    return [r for r in results if r is not None]


def run_match_with_traces(
    seats: Sequence[Seat],
    config: PommermanConfig,
    seed: int = 0,
    timeout_ms: int = 100,
    init_state: GameState | dict[str, Any] | None = None,
    *,
    concurrency: int = 4,
    seat_timeout_s: float | None = None,
    trace_dir: str | Path | None = None,
    match_id: str | None = None,
    render_replay: bool = False,
) -> tuple[dict[str, Any], dict[int, list[dict[str, Any]]]]:
    """Run one complete Pommerman episode, returning (game_log, per_seat_agent_traces)."""
    if len(seats) != 4:
        raise ValueError(f"Expected 4 seats, got {len(seats)}")

    env = PommermanEnv(config=config)
    obs = env.reset(seed=seed, init_state=init_state)
    init_state_dict = env.state.to_dict()
    init_digest = env.state_digest()

    for sid, seat in enumerate(seats):
        seat.reset(seat_id=sid, config=config, seed=seed)

    is_radio = config.game_type == GameType.TeamRadio
    steps_log: list[dict[str, Any]] = []
    agent_traces: dict[int, list[dict[str, Any]]] = {sid: [] for sid in range(4)}
    done = False
    info: dict[str, Any] = {}
    rewards: list[int] = [0, 0, 0, 0]

    while not done:
        pre_step = env.state.step_count
        danger_map = project_danger_cells(
            env.state.board, env.state.bombs, env.state.flames
        )
        alive_mask = [bool(agent.is_alive) for agent in env.state.agents]
        danger_flags: list[bool | None] = []
        for agent in env.state.agents:
            if agent.is_alive:
                r, c = agent.position
                danger_flags.append(bool(danger_map[r, c]))
            else:
                danger_flags.append(None)

        seat_actions = _query_seats_step(
            seats,
            alive_mask,
            obs,
            timeout_ms=timeout_ms,
            is_radio=is_radio,
            concurrency=concurrency,
            seat_timeout_s=seat_timeout_s,
        )

        env_actions: list[int | list[int]] = []
        raw_moves: list[int] = []
        radio_msgs: list[list[int] | None] = []
        latencies_ms: list[float] = []
        timed_out_flags: list[bool] = []
        llm_usage: list[dict[str, Any] | None] = []

        for sid, sa in enumerate(seat_actions):
            env_action = sa.to_env_action(is_radio=is_radio)
            env_actions.append(env_action)
            raw_moves.append(env_action[0] if isinstance(env_action, list) else env_action)
            radio_msgs.append(
                list(env_action[1:3]) if isinstance(env_action, list) else None
            )
            latencies_ms.append(round(sa.latency_ms, 3))
            timed_out_flags.append(bool(sa.timed_out))
            if sa.prompt_tokens or sa.completion_tokens or sa.cost_usd or sa.thinking_tokens:
                llm_usage.append(
                    {
                        "prompt_tokens": sa.prompt_tokens,
                        "completion_tokens": sa.completion_tokens,
                        "thinking_tokens": sa.thinking_tokens,
                        "cost_usd": round(sa.cost_usd, 8),
                    }
                )
            else:
                llm_usage.append(None)

            agent_traces[sid].append(
                build_agent_trace_record(
                    step=pre_step,
                    seat_id=sid,
                    spec=seats[sid].spec,
                    alive=alive_mask[sid],
                    obs=obs[sid] if alive_mask[sid] else None,
                    seat_action=sa,
                    is_radio=is_radio,
                    danger=danger_flags[sid],
                )
            )

        obs, rewards, done, info = env.step(env_actions)
        step_entry: dict[str, Any] = {
            "step": env.state.step_count,
            "actions": raw_moves,
            "radio": radio_msgs if is_radio else None,
            "state_digest": env.state_digest(),
            "latencies_ms": latencies_ms,
            "timed_out": timed_out_flags,
            "danger_flags": danger_flags,
            "deaths": list(env.last_step_events),
            "llm_usage": llm_usage,
        }
        steps_log.append(step_entry)

    mode_str = {
        GameType.FFA: "ffa",
        GameType.Team: "team",
        GameType.TeamRadio: "team_radio",
        GameType.OneVsOne: "one_vs_one",
    }[config.game_type]

    game_log: dict[str, Any] = {
        "schema_version": "1.0",
        "config": {
            "mode": mode_str,
            "board_size": config.board_size,
            "max_steps": config.max_steps,
            "is_partially_observable": config.is_partially_observable,
            "agent_view_size": config.agent_view_size,
            "radio_vocab_size": config.radio_vocab_size,
            "radio_num_words": config.radio_num_words,
            "max_blast_strength": config.effective_max_blast_strength,
            "timeout_ms": timeout_ms,
        },
        "seats": [s.spec for s in seats],
        "seed": seed,
        "init_state": init_state_dict,
        "init_digest": init_digest,
        "steps": steps_log,
        "outcome": {
            "result": info["result"].name,
            "winners": [int(w) for w in info.get("winners", [])],
            "rewards": [int(r) for r in rewards],
            "total_steps": env.state.step_count,
        },
    }
    game_log["metrics"] = compute_game_metrics(game_log)

    if trace_dir is not None:
        save_match_archive(
            trace_dir,
            game_log,
            agent_traces=agent_traces,
            match_id=match_id,
            render_replay=render_replay,
            verify_digests=True,
        )

    return game_log, agent_traces


def run_match(
    seats: Sequence[Seat],
    config: PommermanConfig,
    seed: int = 0,
    timeout_ms: int = 100,
    init_state: GameState | dict[str, Any] | None = None,
    *,
    concurrency: int = 4,
    seat_timeout_s: float | None = None,
    trace_dir: str | Path | None = None,
    match_id: str | None = None,
    render_replay: bool = False,
) -> dict[str, Any]:
    """Run one complete Pommerman episode and return a replayable game log dict."""
    game_log, _ = run_match_with_traces(
        seats=seats,
        config=config,
        seed=seed,
        timeout_ms=timeout_ms,
        init_state=init_state,
        concurrency=concurrency,
        seat_timeout_s=seat_timeout_s,
        trace_dir=trace_dir,
        match_id=match_id,
        render_replay=render_replay,
    )
    return game_log


def replay_game(
    game_log: dict[str, Any],
    *,
    verify_digests: bool = True,
) -> list[GameState]:
    """Deterministically replay a logged game step-by-step without re-running agents."""
    cfg_d = game_log["config"]
    config = PommermanConfig.from_mode(
        cfg_d["mode"],
        board_size=cfg_d.get("board_size", 11),
        max_steps=cfg_d.get("max_steps", 800),
        is_partially_observable=cfg_d.get("is_partially_observable", True),
        agent_view_size=cfg_d.get("agent_view_size", 4),
        radio_vocab_size=cfg_d.get("radio_vocab_size", 8),
        radio_num_words=cfg_d.get("radio_num_words", 2),
        max_blast_strength=cfg_d.get("max_blast_strength"),
    )
    env = PommermanEnv(config=config)
    env.reset(init_state=game_log["init_state"])
    if verify_digests and "init_digest" in game_log:
        actual = env.state_digest()
        if actual != game_log["init_digest"]:
            raise ValueError(
                f"Initial state digest mismatch: {actual} != {game_log['init_digest']}"
            )

    states = [env.get_state()]
    is_radio = config.game_type == GameType.TeamRadio
    for step_entry in game_log["steps"]:
        moves = step_entry["actions"]
        radio = step_entry.get("radio")
        if is_radio:
            actions = [
                [int(moves[i]), int(radio[i][0]), int(radio[i][1])]
                if radio and radio[i] is not None
                else [int(moves[i]), 0, 0]
                for i in range(len(moves))
            ]
        else:
            actions = [int(m) for m in moves]
        _, _, _, _ = env.step(actions)
        if verify_digests and "state_digest" in step_entry:
            actual = env.state_digest()
            if actual != step_entry["state_digest"]:
                raise ValueError(
                    f"Digest mismatch at step {step_entry['step']}: "
                    f"{actual} != {step_entry['state_digest']}"
                )
        states.append(env.get_state())
    return states


def write_jsonl(path: str | Path, logs: Sequence[dict[str, Any]]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        for log in logs:
            f.write(json.dumps(log, separators=(",", ":")) + "\n")
    return p


def read_jsonl(path: str | Path) -> list[dict[str, Any]]:
    logs: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                logs.append(json.loads(line))
    return logs
