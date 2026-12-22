"""Host-side multi-agent Pommerman arena orchestrator (`pommerman-arena`).

Supports running 1 to 4 concurrent models/agents competing simultaneously in
FFA, Team (2v2), or TeamRadio (2v2 + comms) modes via three backends:

  1. `direct`: runs 4 seats in parallel threads (`simple`, `random`, `stop`,
     `code:<path.py>`, `llm:<provider>/<model>`, `agy:<model>`, `claude:<model>`),
     saving the whole-game trace, per-seat JSONL traces, and `replay.html`.
  2. `rendezvous`: starts an authoritative referee server (`tcp:127.0.0.1:0` or
     in-process `mem:<id>`) and runs 1..4 concurrent external client workers
     over the referee RPC protocol with HMAC-chained event log + checkpoints.
  3. `benchflow`: starts a host-side TCP rendezvous server (`tcp:0.0.0.0:<port>`),
     generates per-seat BenchFlow tasks (`seat-0..seat-3`) pointing at
     `tcp:<host-addr>:<port>`, spawns concurrent `bench eval run` processes
     (one per external seat, each with its own `--agent` and `--model`),
     collects all per-seat BenchFlow trajectories + referee logs, verifies
     integrity & digests, and renders `replay.html` automatically.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Callable, Sequence
import uuid

from ..core import PommermanConfig
from ..core.round_rules import DEFAULT_ROUND_STEPS
from ..runner import run_match_with_traces
from ..seats import LLMSeat, make_seat
from ..seats.protocol import deserialize_obs
from ..traces import save_match_archive
from .client import PommermanRefereeClient
from .match import PommermanMatch
from .referee import start_server
from .taskgen import write_multi_arena_tasks
from .taskspec import build_multi_match_spec
from .verifier import check_integrity


def parse_benchflow_seat(spec: str) -> tuple[str, str] | None:
    """Parse `bf:<agent>/<model>` (or `benchflow:<agent>/<model>`) -> (agent, model).

    Examples:
      bf:claude/claude-sonnet-4-5      -> ("claude", "claude-sonnet-4-5")
      bf:codex/gpt-5.4                 -> ("codex", "gpt-5.4")
      bf:pi/vllm/qwen35-2b-base        -> ("pi", "vllm/qwen35-2b-base")
      bf:oracle                        -> ("oracle", "oracle")
    """
    s = spec.strip()
    if s.startswith("bf:"):
        rest = s[3:]
    elif s.startswith("benchflow:"):
        rest = s[len("benchflow:") :]
    else:
        return None
    if "/" not in rest:
        return rest, rest
    agent, model = rest.split("/", 1)
    return agent, model


def _drive_seat_over_rpc(
    *,
    seat_spec: str,
    seat_id: int,
    addr: str,
    token: str,
    config: PommermanConfig,
    seed: int,
    timeout_ms: int,
    llm_timeout_s: float,
    obs_encoding: str,
    max_retries: int,
) -> dict[str, Any]:
    """Run one external Seat object concurrently against a rendezvous referee server."""
    seat = make_seat(
        seat_spec,
        timeout_ms=timeout_ms,
        obs_encoding=obs_encoding,
        llm_timeout_s=llm_timeout_s,
        max_retries=max_retries,
    )
    seat.reset(seat_id=seat_id, config=config, seed=seed)
    client = PommermanRefereeClient(addr=addr, token=token, client_name=f"seat:{seat_spec}")
    acts = 0
    try:
        while True:
            res = client.observe(wait_s=5.0)
            if not res.get("ok"):
                time.sleep(0.05)
                continue
            ref = res.get("referee") or {}
            if ref.get("game_over"):
                return {"ok": True, "seat_id": seat_id, "acts": acts, "outcome": ref.get("outcome")}
            if not ref.get("alive"):
                fl = client.final_log(wait_s=5.0)
                if fl.get("ok"):
                    return {
                        "ok": True,
                        "seat_id": seat_id,
                        "acts": acts,
                        "outcome": fl["game_log"]["outcome"],
                    }
                time.sleep(0.05)
                continue
            if not ref.get("your_turn"):
                time.sleep(0.02)
                continue

            obs = deserialize_obs(res["obs"])
            sa = seat.act(obs, timeout_ms=timeout_ms)
            radio = list(sa.radio) if sa.radio is not None else None
            act_res = client.act(
                sa.action,
                radio=radio,
                thought=sa.thought,
                raw_output=sa.raw_output,
                wait_s=5.0,
            )
            if act_res.get("ok"):
                acts += 1
                a_ref = act_res.get("referee") or {}
                if a_ref.get("game_over"):
                    return {
                        "ok": True,
                        "seat_id": seat_id,
                        "acts": acts,
                        "outcome": a_ref.get("outcome"),
                    }
    finally:
        seat.close()


def run_direct_arena(
    *,
    seat_specs: Sequence[str],
    mode: str = "ffa",
    seed: int = 0,
    max_steps: int = 800,
    rules: str = "classic",
    out_dir: str | Path,
    match_id: str | None = None,
    concurrency: int = 4,
    timeout_ms: int = 100,
    llm_timeout_s: float = 60.0,
    obs_encoding: str = "ascii",
    max_retries: int = 1,
    render_replay: bool = True,
) -> dict[str, Any]:
    """Run a 4-seat concurrent direct arena match and save a full unified archive."""
    if len(seat_specs) != 4:
        raise ValueError(f"Expected 4 seats, got {len(seat_specs)}")
    mid = match_id or f"{mode}_seed{seed}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    archive_dir = Path(out_dir) / f"match_{mid}"
    env_cfg = PommermanConfig.from_mode(mode, max_steps=max_steps, rules=rules)

    seats = [
        make_seat(
            spec,
            timeout_ms=timeout_ms,
            obs_encoding=obs_encoding,
            llm_timeout_s=llm_timeout_s,
            max_retries=max_retries,
        )
        for spec in seat_specs
    ]
    try:
        game_log, agent_traces = run_match_with_traces(
            seats=seats,
            config=env_cfg,
            seed=seed,
            timeout_ms=timeout_ms,
            concurrency=concurrency,
            trace_dir=archive_dir,
            match_id=mid,
            render_replay=render_replay,
        )
    finally:
        for s in seats:
            s.close()

    return {
        "match_id": mid,
        "archive_dir": str(archive_dir),
        "outcome": game_log["outcome"],
        "metrics": game_log["metrics"],
        "game_log": game_log,
        "agent_traces": agent_traces,
    }


def run_rendezvous_arena(
    *,
    seat_specs: Sequence[str],
    mode: str = "ffa",
    seed: int = 0,
    max_steps: int = 60,
    rules: str = "classic",
    out_dir: str | Path,
    match_id: str | None = None,
    external_seats: Sequence[int] | None = None,
    step_timeout_s: float = 30.0,
    transport: str = "tcp",
    host: str = "127.0.0.1",
    port: int = 0,
    timeout_ms: int = 500,
    llm_timeout_s: float = 60.0,
    obs_encoding: str = "ascii",
    max_retries: int = 1,
    render_replay: bool = True,
) -> dict[str, Any]:
    """Run 1..4 concurrent external clients over the authoritative referee server.

    Supports `transport="tcp"` (real TCP rendezvous) or `transport="mem"` (in-process
    sandbox-safe transport with identical JSON wire protocol).
    """
    if len(seat_specs) != 4:
        raise ValueError(f"Expected 4 seats, got {len(seat_specs)}")
    mid = match_id or f"{mode}_seed{seed}_{uuid.uuid4().hex[:8]}"
    archive_dir = Path(out_dir) / f"match_{mid}"
    state_dir = archive_dir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    ext = sorted(int(s) for s in (external_seats if external_seats is not None else [0, 1, 2, 3]))
    server_seats = ["external" if i in ext else seat_specs[i] for i in range(4)]
    match_spec = build_multi_match_spec(
        match_id=mid,
        mode=mode,
        seed=seed,
        max_steps=max_steps,
        seats=server_seats,
        external_seats=ext,
        seat_labels=list(seat_specs),
        step_timeout_s=step_timeout_s,
    )
    match_spec.setdefault("engine_overrides", {})["rules"] = rules
    (state_dir / "task.json").write_text(json.dumps(match_spec, indent=2), encoding="utf-8")

    match = PommermanMatch(match_spec, state_dir, resume=False)
    listen_addr = f"mem:{mid}_ref" if transport == "mem" else f"tcp:{host}:{port}"
    admin_addr = f"mem:{mid}_admin" if transport == "mem" else f"tcp:127.0.0.1:0"

    srv = start_server(listen_addr, match, admin=False, tick_interval_s=0.1)
    admin_srv = start_server(admin_addr, match, admin=True, tick_interval_s=None)
    env_cfg = PommermanConfig.from_mode(mode, max_steps=max_steps, rules=rules)

    try:
        with ThreadPoolExecutor(max_workers=max(1, len(ext))) as pool:
            futs = {
                sid: pool.submit(
                    _drive_seat_over_rpc,
                    seat_spec=seat_specs[sid],
                    seat_id=sid,
                    addr=srv.bound_addr,
                    token=match.tokens[str(sid)],
                    config=env_cfg,
                    seed=seed,
                    timeout_ms=timeout_ms,
                    llm_timeout_s=llm_timeout_s,
                    obs_encoding=obs_encoding,
                    max_retries=max_retries,
                )
                for sid in ext
            }
            worker_results = {sid: fut.result() for sid, fut in futs.items()}

        game_log, integ = check_integrity(state_dir, admin_srv.bound_addr)
        if game_log is None or not (
            integ["chain_ok"]
            and integ["steps_match_events"]
            and integ["replay_ok"]
            and integ["checkpoints_ok"]
            and integ["attested"] is not False
        ):
            raise RuntimeError(f"Referee integrity verification failed: {integ}")

        manifest = save_match_archive(
            archive_dir,
            game_log,
            agent_traces=match.agent_traces,
            referee_state_dir=state_dir,
            match_id=mid,
            render_replay=render_replay,
            verify_digests=True,
        )
    finally:
        srv.close()
        admin_srv.close()
        match.close()

    return {
        "match_id": mid,
        "archive_dir": str(archive_dir),
        "manifest": manifest,
        "integrity": {k: v for k, v in integ.items() if k != "events"},
        "workers": worker_results,
        "outcome": game_log["outcome"],
        "metrics": game_log["metrics"],
        "game_log": game_log,
    }


def _find_rollout_dir(jobs_dir: Path, task_id: str) -> Path | None:
    if not jobs_dir.exists():
        return None
    matches = sorted(
        (p for p in jobs_dir.rglob(f"{task_id}*") if p.is_dir() and (p / "result.json").exists()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if matches:
        return matches[0]
    # Fallback: any dir containing verifier/rubric.json or trajectory/acp_trajectory.jsonl
    for p in sorted(jobs_dir.rglob("result.json")):
        return p.parent
    for p in sorted(jobs_dir.rglob("acp_trajectory.jsonl")):
        return p.parent.parent
    return None


def _default_benchflow_launch(
    *,
    seat: int,
    task_dir: Path,
    task_id: str,
    agent: str,
    model: str,
    jobs_dir: Path,
    sandbox: str,
    extra_args: Sequence[str],
) -> subprocess.CompletedProcess[str]:
    cmd = [
        "bench",
        "eval",
        "run",
        "--tasks-dir",
        str(task_dir.parent),
        "--include",
        task_id,
        "--agent",
        agent,
        "--sandbox",
        sandbox,
        "--concurrency",
        "1",
        "--jobs-dir",
        str(jobs_dir),
    ]
    if agent != "oracle" and model:
        cmd += ["--model", model]
    cmd += list(extra_args)
    return subprocess.run(cmd, capture_output=True, text=True, check=False)


def run_benchflow_arena(
    *,
    seat_specs: Sequence[str],
    mode: str = "ffa",
    seed: int = 0,
    max_steps: int = 60,
    rules: str = "classic",
    out_dir: str | Path,
    match_id: str | None = None,
    step_timeout_s: float = 90.0,
    listen_host: str = "0.0.0.0",
    port: int = 0,
    container_host: str = "host.docker.internal",
    sandbox: str = "docker",
    extra_bf_args: Sequence[str] = (),
    transport: str = "tcp",
    render_replay: bool = True,
    launch_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Orchestrate 1..4 concurrent BenchFlow agent containers over a host rendezvous server."""
    if len(seat_specs) != 4:
        raise ValueError(f"Expected 4 seats, got {len(seat_specs)}")

    bf_seats: dict[int, tuple[str, str]] = {}
    server_seats: list[str] = []
    for sid, spec in enumerate(seat_specs):
        parsed = parse_benchflow_seat(spec)
        if parsed is not None:
            bf_seats[sid] = parsed
            server_seats.append("external")
        else:
            server_seats.append(spec)

    if not bf_seats:
        raise ValueError(
            "BenchFlow arena requires at least one `bf:<agent>/<model>` seat "
            f"(got {list(seat_specs)})."
        )

    mid = match_id or f"{mode}_seed{seed}_{uuid.uuid4().hex[:8]}"
    archive_dir = Path(out_dir) / f"match_{mid}"
    state_dir = archive_dir / "state"
    tasks_root = archive_dir / "tasks"
    jobs_root = archive_dir / "jobs"
    state_dir.mkdir(parents=True, exist_ok=True)

    match_spec = build_multi_match_spec(
        match_id=mid,
        mode=mode,
        seed=seed,
        max_steps=max_steps,
        seats=server_seats,
        external_seats=sorted(bf_seats.keys()),
        seat_labels=list(seat_specs),
        step_timeout_s=step_timeout_s,
    )
    match_spec.setdefault("engine_overrides", {})["rules"] = rules
    (state_dir / "task.json").write_text(json.dumps(match_spec, indent=2), encoding="utf-8")

    match = PommermanMatch(match_spec, state_dir, resume=False)
    listen_addr = f"mem:{mid}_bf" if transport == "mem" else f"tcp:{listen_host}:{port}"
    admin_addr = f"mem:{mid}_bf_admin" if transport == "mem" else "tcp:127.0.0.1:0"

    srv = start_server(listen_addr, match, admin=False, tick_interval_s=0.25)
    admin_srv = start_server(admin_addr, match, admin=True, tick_interval_s=None)
    container_addr = (
        srv.bound_addr
        if transport == "mem"
        else f"tcp:{container_host}:{srv.bound_port}"
    )

    task_dirs = write_multi_arena_tasks(tasks_root, match_spec, addr=container_addr)
    launcher = launch_fn or _default_benchflow_launch

    seat_procs: dict[int, Any] = {}
    benchflow_dirs: dict[int, Path] = {}
    try:
        with ThreadPoolExecutor(max_workers=len(bf_seats)) as pool:
            futs = {}
            for sid, (agent, model) in sorted(bf_seats.items()):
                tdir = task_dirs[sid]
                jdir = jobs_root / f"seat_{sid}"
                jdir.mkdir(parents=True, exist_ok=True)
                futs[sid] = pool.submit(
                    launcher,
                    seat=sid,
                    task_dir=tdir,
                    task_id=tdir.name,
                    agent=agent,
                    model=model,
                    jobs_dir=jdir,
                    sandbox=sandbox,
                    extra_args=extra_bf_args,
                )
            for sid, fut in futs.items():
                seat_procs[sid] = fut.result()
                rdir = _find_rollout_dir(jobs_root / f"seat_{sid}", task_dirs[sid].name)
                if rdir is not None:
                    benchflow_dirs[sid] = rdir

        # If match did not finish yet (e.g. all seats exited early), tick out remaining timeout
        deadline = time.time() + max(2.0, step_timeout_s * 2)
        while not match.done and time.time() < deadline:
            if not match.tick():
                time.sleep(0.1)

        game_log, integ = check_integrity(state_dir, admin_srv.bound_addr)
        if game_log is None:
            raise RuntimeError(f"Match produced no game log: {integ}")

        manifest = save_match_archive(
            archive_dir,
            game_log,
            agent_traces=match.agent_traces,
            benchflow_dirs=benchflow_dirs or None,
            referee_state_dir=state_dir,
            match_id=mid,
            render_replay=render_replay,
            verify_digests=bool(integ.get("replay_ok")),
        )
    finally:
        srv.close()
        admin_srv.close()
        match.close()

    return {
        "match_id": mid,
        "archive_dir": str(archive_dir),
        "manifest": manifest,
        "integrity": {k: v for k, v in integ.items() if k != "events"},
        "task_dirs": {str(k): str(v) for k, v in task_dirs.items()},
        "benchflow_dirs": {str(k): str(v) for k, v in benchflow_dirs.items()},
        "outcome": game_log["outcome"],
        "metrics": game_log["metrics"],
        "game_log": game_log,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pommerman-arena",
        description="Run a 1-4 model concurrent Pommerman arena match with full traces & replay.",
    )
    ap.add_argument(
        "--seats",
        default="simple,simple,random,random",
        help=(
            "Comma-separated 4 seats. Direct/rendezvous: simple, random, stop, code:<py>, "
            "llm:<provider>/<model>, agy:<model>, claude:<model>. "
            "BenchFlow: bf:<agent>/<model> (e.g. bf:claude/claude-sonnet-4-5,bf:codex/gpt-5.4,bf:pi/vllm/qwen,simple)."
        ),
    )
    ap.add_argument("--mode", default="ffa", choices=["ffa", "team", "team_radio"])
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument(
        "--rules",
        choices=["arcade", "classic"],
        default="arcade",
        help="arcade = 2:00 round clock + Hurry Up! arena collapse at 0:30 left (default); "
        "classic = upstream Pommerman rules.",
    )
    ap.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help=f"Round length in steps (default: {DEFAULT_ROUND_STEPS} for arcade = 2:00; 200 for classic).",
    )
    ap.add_argument("--match-id", default=None)
    ap.add_argument("--out", default=".scratch/arena", help="Output parent directory for match_<id>/")
    ap.add_argument(
        "--backend",
        choices=["auto", "direct", "rendezvous", "benchflow"],
        default="auto",
        help="Execution backend (auto selects benchflow if any seat starts with bf:, else direct).",
    )
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--timeout-ms", type=int, default=200)
    ap.add_argument("--llm-timeout-s", type=float, default=60.0)
    ap.add_argument("--step-timeout-s", type=float, default=90.0)
    ap.add_argument("--obs-encoding", choices=["ascii", "json"], default="ascii")
    ap.add_argument("--max-retries", type=int, default=1)
    ap.add_argument("--port", type=int, default=0, help="Host TCP rendezvous port (0 = ephemeral).")
    ap.add_argument("--host-addr", default="host.docker.internal", help="Host address reachable from containers.")
    ap.add_argument("--sandbox", default="docker")
    ap.add_argument("--no-replay", action="store_true", help="Skip generating replay.html.")
    ap.add_argument(
        "--skip-if-no-key",
        action="store_true",
        help="Exit 0 cleanly if a direct LLM/CLI seat lacks credentials.",
    )
    args = ap.parse_args(argv)
    if args.max_steps is None:
        args.max_steps = DEFAULT_ROUND_STEPS if args.rules == "arcade" else 200

    seat_specs = [s.strip() for s in args.seats.split(",") if s.strip()]
    if len(seat_specs) != 4:
        ap.error(f"Expected 4 seats, got {len(seat_specs)}: {seat_specs}")

    backend = args.backend
    if backend == "auto":
        backend = "benchflow" if any(parse_benchflow_seat(s) for s in seat_specs) else "direct"

    if backend == "direct":
        # Pre-check credentials for LLM/CLI seats
        for spec in seat_specs:
            s = make_seat(spec, timeout_ms=args.timeout_ms, llm_timeout_s=args.llm_timeout_s)
            try:
                if isinstance(s, LLMSeat) and not s.has_credentials():
                    msg = f"SKIP: {s.spec} has no credentials/CLI available in environment."
                    if args.skip_if_no_key:
                        print(msg)
                        return 0
                    print(msg, file=sys.stderr)
                    return 2
            finally:
                s.close()

        res = run_direct_arena(
            seat_specs=seat_specs,
            mode=args.mode,
            seed=args.seed,
            max_steps=args.max_steps,
            rules=args.rules,
            out_dir=args.out,
            match_id=args.match_id,
            concurrency=args.concurrency,
            timeout_ms=args.timeout_ms,
            llm_timeout_s=args.llm_timeout_s,
            obs_encoding=args.obs_encoding,
            max_retries=args.max_retries,
            render_replay=not args.no_replay,
        )
    elif backend == "rendezvous":
        res = run_rendezvous_arena(
            seat_specs=seat_specs,
            mode=args.mode,
            seed=args.seed,
            max_steps=args.max_steps,
            rules=args.rules,
            out_dir=args.out,
            match_id=args.match_id,
            step_timeout_s=args.step_timeout_s,
            port=args.port,
            timeout_ms=args.timeout_ms,
            llm_timeout_s=args.llm_timeout_s,
            obs_encoding=args.obs_encoding,
            max_retries=args.max_retries,
            render_replay=not args.no_replay,
        )
    else:
        res = run_benchflow_arena(
            seat_specs=seat_specs,
            mode=args.mode,
            seed=args.seed,
            max_steps=args.max_steps,
            rules=args.rules,
            out_dir=args.out,
            match_id=args.match_id,
            step_timeout_s=args.step_timeout_s,
            port=args.port,
            container_host=args.host_addr,
            sandbox=args.sandbox,
            render_replay=not args.no_replay,
        )

    print(
        json.dumps(
            {
                "match_id": res["match_id"],
                "archive_dir": res["archive_dir"],
                "outcome": res["outcome"],
                "replay_html": str(Path(res["archive_dir"]) / "replay.html")
                if not args.no_replay
                else None,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
