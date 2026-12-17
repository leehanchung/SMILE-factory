"""Tests for tamper-resistant referee, 4-seat concurrent rendezvous, timeouts, verifier, and BenchFlow arena orchestrator."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import time

import pytest

from pommerman_bench.core import Action
from pommerman_bench.environment import (
    EventLog,
    PommermanMatch,
    read_events,
    rpc_call,
    start_server,
)
from pommerman_bench.environment.arena import (
    parse_benchflow_seat,
    run_benchflow_arena,
    run_rendezvous_arena,
)
from pommerman_bench.environment.client import PommermanRefereeClient, autoplay_referee
from pommerman_bench.environment.taskspec import build_multi_match_spec, build_single_spec
from pommerman_bench.environment.verifier import check_integrity, verify
from pommerman_bench.runner import replay_game


def test_single_agent_referee_checkpoints_resume_and_tamper_detection(tmp_path: Path) -> None:
    """In-process single-agent referee: play, resume from checkpoint, verify integrity, catch tamper."""
    state_dir = tmp_path / "state"
    task_path = tmp_path / "task.json"
    spec = build_single_spec(
        task_id="test-single-team",
        mode="team",
        seat=0,
        seed=17,
        max_steps=12,
        opponents=["random", "simple", "random"],
        simulate=True,
    )
    task_path.write_text(json.dumps(spec), encoding="utf-8")

    match = PommermanMatch(spec, state_dir, resume=False)
    srv = start_server("mem:single_ref", match, admin=False, tick_interval_s=None)
    admin_srv = start_server("mem:single_admin", match, admin=True, tick_interval_s=None)
    client = PommermanRefereeClient(addr=srv.bound_addr, token=spec["tokens"]["0"])

    try:
        # Bad token denied
        bad = rpc_call(srv.bound_addr, {"op": "observe", "token": "wrong-token"})
        assert bad["ok"] is False

        hello = client.hello()
        assert hello["ok"] is True and hello["seat"] == 0

        # Simulate lookahead works without advancing step
        sim = client.simulate(4)
        assert sim["ok"] is True and sim["simulated"] is True
        assert match.env.state.step_count == 0

        # Play 3 steps then simulate a referee restart/resume from verified checkpoints
        for _ in range(3):
            r = client.act(0, thought="stay put")
            assert r["ok"] is True
            if r["referee"]["game_over"]:
                break
        step_before_restart = match.env.state.step_count
    finally:
        srv.close()
        admin_srv.close()
        match.close()

    # Resume from state_dir
    resumed = PommermanMatch(spec, state_dir, resume=True)
    assert resumed.env.state.step_count == step_before_restart
    srv2 = start_server("mem:single_ref2", resumed, admin=False, tick_interval_s=None)
    admin2 = start_server("mem:single_admin2", resumed, admin=True, tick_interval_s=None)

    try:
        auto = autoplay_referee("simple", addr=srv2.bound_addr, token=spec["tokens"]["0"])
        assert auto["ok"] is True
        assert resumed.done is True

        # Verify clean state passes all 5 integrity checks
        out_clean = tmp_path / "verify_clean"
        reward = verify(
            task_path,
            state_dir,
            out_clean,
            admin=admin2.bound_addr,
        )
        assert reward in (0.0, 0.5, 1.0)
        rubric = json.loads((out_clean / "rubric.json").read_text(encoding="utf-8"))
        assert rubric["flags"]["tamper"] is False
        assert rubric["integrity_check"]["chain_ok"] is True
        assert rubric["integrity_check"]["attested"] is True
        assert rubric["integrity_check"]["replay_ok"] is True
        assert rubric["integrity_check"]["checkpoints_ok"] is True
        assert (out_clean / "state" / "events.jsonl").exists()

        # Tamper with game_log.json on disk -> verifier must detect and zero reward
        gl_p = state_dir / "game_log.json"
        tampered = json.loads(gl_p.read_text(encoding="utf-8"))
        tampered["outcome"]["winners"] = [0, 2]
        tampered["outcome"]["result"] = "Win"
        if tampered["steps"]:
            tampered["steps"][0]["actions"] = [5, 5, 5, 5]
        gl_p.write_text(json.dumps(tampered), encoding="utf-8")

        out_tamper = tmp_path / "verify_tamper"
        reward_t = verify(task_path, state_dir, out_tamper, admin=admin2.bound_addr)
        assert reward_t == 0.0
        rubric_t = json.loads((out_tamper / "rubric.json").read_text(encoding="utf-8"))
        assert rubric_t["flags"]["tamper"] is True
        assert rubric_t["integrity_check"]["disk_log_tampered"] is True
    finally:
        srv2.close()
        admin2.close()
        resumed.close()


def test_four_seat_concurrent_rendezvous_in_process_ffa_and_team_radio(tmp_path: Path) -> None:
    """4 concurrent external clients play full FFA and TeamRadio matches over rendezvous."""
    for mode in ("ffa", "team_radio"):
        res = run_rendezvous_arena(
            seat_specs=["simple", "random", "simple", "random"],
            mode=mode,
            seed=21,
            max_steps=18,
            out_dir=tmp_path / mode,
            match_id=f"r4_{mode}",
            external_seats=[0, 1, 2, 3],
            step_timeout_s=10.0,
            transport="mem",
            render_replay=True,
        )
        assert res["integrity"]["chain_ok"] is True
        assert res["integrity"]["replay_ok"] is True
        assert res["integrity"]["checkpoints_ok"] is True
        assert res["integrity"]["attested"] is True
        archive = Path(res["archive_dir"])
        assert (archive / "match_trace.json").exists()
        assert (archive / "replay.html").exists()
        assert len(list((archive / "agents").glob("seat_*.jsonl"))) == 4
        replay_game(res["game_log"], verify_digests=True)


def test_rendezvous_timeout_applies_stop_for_absent_seat(tmp_path: Path) -> None:
    """If seat 3 never connects/acts, referee applies Stop (0) after step_timeout_s so match completes."""
    state_dir = tmp_path / "timeout_state"
    spec = build_multi_match_spec(
        match_id="timeout_test",
        mode="ffa",
        seed=9,
        max_steps=4,
        external_seats=[0, 1, 2, 3],
        step_timeout_s=0.12,
    )
    match = PommermanMatch(spec, state_dir, resume=False)
    srv = start_server("mem:timeout_ref", match, admin=False, tick_interval_s=0.04)
    admin_srv = start_server("mem:timeout_admin", match, admin=True, tick_interval_s=None)

    try:
        # Only seats 0, 1, 2 play; seat 3 is completely absent
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [
                pool.submit(
                    autoplay_referee,
                    "random",
                    addr=srv.bound_addr,
                    token=match.tokens[str(sid)],
                    wait_s=2.0,
                )
                for sid in (0, 1, 2)
            ]
            results = [f.result(timeout=15.0) for f in futs]
        assert all(r["ok"] for r in results)
        assert match.done is True
        assert match.counters["3"]["timeouts"] >= 1
        gl, integ = check_integrity(state_dir, admin_srv.bound_addr)
        assert gl is not None and integ["replay_ok"] is True and integ["chain_ok"] is True
        # Remote verifier check for seat 0
        seat0_task = tmp_path / "seat0_task.json"
        seat0_task.write_text(
            json.dumps({"task_id": "t0", "match_id": "timeout_test", "mode": "ffa", "agent_seat": 0, "seed": 9}),
            encoding="utf-8",
        )
        r0 = verify(
            seat0_task,
            None,
            tmp_path / "v0",
            remote=srv.bound_addr,
            token=match.tokens["0"],
            wait_finish_s=5.0,
        )
        assert r0 in (0.0, 0.5, 1.0)
        assert (tmp_path / "v0" / "reward.txt").exists()
    finally:
        srv.close()
        admin_srv.close()
        match.close()


def test_benchflow_arena_orchestrator_end_to_end_with_mock_containers(tmp_path: Path) -> None:
    """Full 4-seat BenchFlow arena orchestration: spawns 4 concurrent tasks, collects ACP trajectories, renders replay."""
    assert parse_benchflow_seat("bf:claude/claude-sonnet-4-5") == ("claude", "claude-sonnet-4-5")
    assert parse_benchflow_seat("bf:pi/vllm/qwen35-2b-base") == ("pi", "vllm/qwen35-2b-base")
    assert parse_benchflow_seat("simple") is None

    def fake_benchflow_launch(
        *, seat: int, task_dir: Path, task_id: str, agent: str, model: str, jobs_dir: Path, sandbox: str, extra_args
    ):
        seat_spec = json.loads((task_dir / "environment" / "task.json").read_text(encoding="utf-8"))
        addr = seat_spec["rendezvous_addr"]
        token = seat_spec["token"]

        # Play the seat concurrently against the live referee
        res = autoplay_referee(
            "simple" if seat % 2 == 0 else "random",
            addr=addr,
            token=token,
            seed=seat,
            wait_s=5.0,
        )
        assert res["ok"] is True

        # Produce realistic BenchFlow rollout artifacts under jobs_dir
        rollout = jobs_dir / "run_0" / f"{task_id}__abc"
        (rollout / "trajectory").mkdir(parents=True, exist_ok=True)
        (rollout / "verifier").mkdir(parents=True, exist_ok=True)
        acp_events = [
            {"type": "agent_thought", "text": f"Seat {seat} ({agent}/{model}) planning move"},
            {
                "type": "tool_call",
                "kind": "execute",
                "title": "pommerman-play act 0",
                "status": "completed",
                "content": [{"type": "text", "text": "step complete"}],
            },
            {"type": "agent_message", "text": f"Match complete for seat {seat}."},
        ]
        (rollout / "trajectory" / "acp_trajectory.jsonl").write_text(
            "\n".join(json.dumps(e) for e in acp_events) + "\n", encoding="utf-8"
        )
        (rollout / "trajectory" / "llm_trajectory.jsonl").write_text(
            json.dumps({"seat": seat, "model": model}) + "\n", encoding="utf-8"
        )
        (rollout / "result.json").write_text(
            json.dumps({"agent": agent, "model": model, "seat": seat}), encoding="utf-8"
        )
        # Run remote verifier just like the container's verifier/test.sh does
        verify(
            task_dir / "environment" / "task.json",
            None,
            rollout / "verifier",
            remote=addr,
            token=token,
            trajectory=rollout / "trajectory" / "acp_trajectory.jsonl",
            wait_finish_s=10.0,
        )
        return {"returncode": 0, "seat": seat}

    out = run_benchflow_arena(
        seat_specs=[
            "bf:claude/claude-sonnet-4-5",
            "bf:codex/gpt-5.4",
            "bf:pi/vllm/qwen35-2b-base",
            "bf:oracle/simple",
        ],
        mode="team",
        seed=5,
        max_steps=12,
        out_dir=tmp_path / "bf_arena",
        match_id="bf4_test",
        step_timeout_s=15.0,
        transport="mem",
        render_replay=True,
        launch_fn=fake_benchflow_launch,
    )

    archive = Path(out["archive_dir"])
    assert out["integrity"]["chain_ok"] is True
    assert out["integrity"]["replay_ok"] is True
    assert (archive / "match_trace.json").exists()
    assert (archive / "match.jsonl").exists()
    assert (archive / "replay.html").exists()
    assert len(list((archive / "agents").glob("seat_*.jsonl"))) == 4
    for sid in range(4):
        assert (archive / "benchflow" / f"seat_{sid}" / "trajectory" / "acp_trajectory.jsonl").exists()
        assert (archive / "benchflow" / f"seat_{sid}" / "trajectory" / "llm_trajectory.jsonl").exists()
        assert (archive / "benchflow" / f"seat_{sid}" / "result.json").exists()
        assert (archive / "benchflow" / f"seat_{sid}" / "verifier" / "rubric.json").exists()

    html = (archive / "replay.html").read_text(encoding="utf-8")
    assert "Seat 0 (claude/claude-sonnet-4-5) planning move" in html
    replay_game(out["game_log"], verify_digests=True)


def test_real_tcp_loopback_four_seat_rendezvous(tmp_path: Path) -> None:
    """Real TCP loopback 4-seat rendezvous test (skips only if sandbox blocks TCP)."""
    try:
        res = run_rendezvous_arena(
            seat_specs=["simple", "random", "simple", "random"],
            mode="ffa",
            seed=3,
            max_steps=8,
            out_dir=tmp_path / "tcp_arena",
            match_id="tcp4",
            external_seats=[0, 1, 2, 3],
            step_timeout_s=10.0,
            transport="tcp",
            render_replay=True,
        )
    except PermissionError:
        pytest.skip("Sandbox blocks loopback TCP bind/connect")

    assert res["integrity"]["chain_ok"] is True
    assert res["integrity"]["replay_ok"] is True
    replay_game(res["game_log"], verify_digests=True)
