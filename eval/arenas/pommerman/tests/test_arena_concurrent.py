"""Tests for 4-seat concurrent execution, Agy/Claude/LLM seats, retries, timeouts, and trace archiving."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import time
from typing import Any

import pytest

from pommerman_bench.core import Action, PommermanConfig, PommermanEnv
from pommerman_bench.run import main as run_cli_main
from pommerman_bench.runner import replay_game, run_match, run_match_with_traces
from pommerman_bench.seats import (
    AgyProvider,
    AgySeat,
    ClaudeCLIProvider,
    ClaudeSeat,
    LLMProvider,
    LLMResponse,
    LLMSeat,
    Seat,
    SeatAction,
    extract_llm_thought,
    make_seat,
)
from pommerman_bench.traces import load_match_archive, read_agent_trace_jsonl


class _SleepySeat(Seat):
    def __init__(self, name: str, delay_s: float, move: int = 0) -> None:
        self.spec = name
        self.delay_s = delay_s
        self.move = move
        self._is_radio = False

    def reset(self, seat_id: int, config: PommermanConfig, seed: int | None = None) -> None:
        self._is_radio = config.game_type.name == "TeamRadio"

    def act(self, obs: dict[str, Any], timeout_ms: int | None = None) -> SeatAction:
        t0 = time.perf_counter()
        time.sleep(self.delay_s)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return SeatAction(
            action=self.move,
            radio=(1, 2) if self._is_radio else None,
            latency_ms=elapsed_ms,
            thought=f"Slept {self.delay_s:.2f}s then played {self.move}",
            raw_output=json.dumps({"action": self.move}),
        )


def test_four_seats_execute_concurrently_in_parallel() -> None:
    """4 seats with 80ms latency each should run in parallel (~80ms/step, not ~320ms/step)."""
    cfg = PommermanConfig.from_mode("ffa", max_steps=3)
    seats = [_SleepySeat(f"sleepy-{i}", delay_s=0.08, move=0) for i in range(4)]

    t0 = time.perf_counter()
    log = run_match(seats, cfg, seed=1, concurrency=4)
    elapsed_parallel = time.perf_counter() - t0

    assert len(log["steps"]) == 3
    # Serial would be >= 3 * 4 * 0.08 = 0.96s; parallel should be well under 0.65s
    assert elapsed_parallel < 0.65, f"Expected parallel speedup, took {elapsed_parallel:.3f}s"
    replay_game(log, verify_digests=True)


def test_per_seat_hard_timeout_fallback_never_hangs() -> None:
    """A hung seat exceeds seat_timeout_s and cleanly falls back to Stop (0) without blocking."""
    cfg = PommermanConfig.from_mode("team_radio", max_steps=2)
    seats = [
        _SleepySeat("fast-0", delay_s=0.01, move=4),
        _SleepySeat("hung-1", delay_s=5.0, move=5),  # will hit hard timeout
        _SleepySeat("fast-2", delay_s=0.01, move=3),
        _SleepySeat("fast-3", delay_s=0.01, move=0),
    ]

    t0 = time.perf_counter()
    log, traces = run_match_with_traces(
        seats, cfg, seed=3, concurrency=4, seat_timeout_s=0.12
    )
    elapsed = time.perf_counter() - t0

    assert elapsed < 1.5, f"Hung seat stalled the match ({elapsed:.2f}s)"
    assert len(log["steps"]) == 2
    for step in log["steps"]:
        assert step["timed_out"][1] is True
        assert step["actions"][1] == Action.Stop.value
        assert step["radio"][1] == [0, 0]
        assert step["timed_out"][0] is False
    assert traces[1][0]["timed_out"] is True
    assert "hard_timeout" in (traces[1][0]["error"] or "")
    replay_game(log, verify_digests=True)


class _ScriptedLLMProvider(LLMProvider):
    provider_name = "mock"

    def __init__(self, responses: list[str]) -> None:
        super().__init__(model="mock-model")
        self._responses = list(responses)
        self.calls = 0

    def has_credentials(self) -> bool:
        return True

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return LLMResponse(
            text=self._responses[idx],
            prompt_tokens=100,
            completion_tokens=20,
            thinking_tokens=12,
            latency_ms=15.0,
            cost_usd=0.0002,
        )


def test_llm_thought_extraction_and_retry_history() -> None:
    assert extract_llm_thought('<think>Dodge bomb left</think>{"action": 3}') == "Dodge bomb left"
    assert extract_llm_thought('{"thought": "Move up", "action": 1}') == "Move up"

    env = PommermanEnv(mode="team_radio")
    obs = env.reset(seed=2)[0]
    prov = _ScriptedLLMProvider(
        [
            "I am confused with no valid choice at all...",  # triggers retry
            '<think>Step right safely</think>{"action": 4, "radio": [3, 6]}',
        ]
    )
    seat = LLMSeat("mock/m", max_retries=1, provider=prov)
    seat.reset(0, env.config, seed=2)
    sa = seat.act(obs)
    assert prov.calls == 2
    assert sa.action == 4
    assert sa.radio == (3, 6)
    assert sa.thought == "Step right safely"
    assert sa.retries is not None and len(sa.retries) == 1
    assert sa.retries[0]["error"] == "unparseable_output"
    assert sa.prompt is not None and "You are Agent 0" in sa.prompt
    assert sa.raw_output is not None


def test_agy_and_claude_seat_adapters(tmp_path: Path) -> None:
    env = PommermanEnv(mode="ffa")
    obs = env.reset(seed=5)[0]

    # AgySeat with mocked subprocess runner
    agy_cmds: list[list[str]] = []

    def fake_agy_runner(cmd, **kwargs):
        agy_cmds.append(cmd)
        payload = {
            "status": "SUCCESS",
            "response": '<think>Place bomb</think>{"action": 5}',
            "usage": {"input_tokens": 210, "output_tokens": 18, "thinking_tokens": 30},
            "duration_seconds": 0.25,
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    agy_prov = AgyProvider("gemini-2.5-pro", cwd_root=tmp_path / "agy", runner=fake_agy_runner)
    agy_seat = AgySeat("gemini-2.5-pro", provider=agy_prov)
    agy_seat.reset(0, env.config, seed=5)
    sa_agy = agy_seat.act(obs)
    assert agy_seat.spec == "agy:gemini-2.5-pro"
    assert sa_agy.action == 5
    assert sa_agy.thought == "Place bomb"
    assert sa_agy.prompt_tokens == 210
    assert sa_agy.thinking_tokens == 30
    assert "--sandbox" in agy_cmds[0]

    # ClaudeSeat with mocked subprocess runner
    claude_cmds: list[list[str]] = []

    def fake_claude_runner(cmd, **kwargs):
        claude_cmds.append(cmd)
        payload = {
            "subtype": "success",
            "is_error": False,
            "result": '{"thought": "Go down", "action": 2}',
            "usage": {"input_tokens": 150, "output_tokens": 15, "cache_read_input_tokens": 40},
            "duration_api_ms": 180.5,
            "total_cost_usd": 0.0012,
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    cl_prov = ClaudeCLIProvider("claude-sonnet-4-5", runner=fake_claude_runner)
    cl_seat = ClaudeSeat("claude-sonnet-4-5", provider=cl_prov)
    cl_seat.reset(1, env.config, seed=5)
    sa_cl = cl_seat.act(obs)
    assert cl_seat.spec == "claude:claude-sonnet-4-5"
    assert sa_cl.action == 2
    assert sa_cl.thought == "Go down"
    assert sa_cl.cost_usd == pytest.approx(0.0012)
    assert "--no-session-persistence" in claude_cmds[0]

    # Verify make_seat factory supports both prefixes
    assert isinstance(make_seat("agy:gemini-2.5-pro"), AgySeat)
    assert isinstance(make_seat("claude:claude-haiku-4-5"), ClaudeSeat)


def test_trace_dir_saves_whole_game_and_per_agent_traces(tmp_path: Path) -> None:
    """run_cli_main with --trace-dir and --replay creates complete unified archive."""
    archive = tmp_path / "match_ffa"
    rc = run_cli_main(
        [
            "--seats",
            "simple,random,simple,random",
            "--mode",
            "ffa",
            "--seed",
            "11",
            "--max-steps",
            "20",
            "--concurrency",
            "4",
            "--trace-dir",
            str(archive),
            "--replay",
        ]
    )
    assert rc == 0
    assert (archive / "match_trace.json").exists()
    assert (archive / "match.jsonl").exists()
    assert (archive / "replay.html").exists()

    agent_files = sorted((archive / "agents").glob("seat_*.jsonl"))
    assert len(agent_files) == 4

    loaded = load_match_archive(archive)
    game_log = loaded["game_log"]
    assert game_log["manifest"]["replay_verified"] is True
    replay_game(game_log, verify_digests=True)

    for sid in range(4):
        recs = read_agent_trace_jsonl(agent_files[sid])
        assert len(recs) == len(game_log["steps"])
        assert recs[0]["seat_id"] == sid
        assert recs[0]["obs_ascii"] is not None
