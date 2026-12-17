"""Tests for `codex_seat` and balanced 4-way FFA `tournament` runner."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import subprocess

from pommerman_bench.core import PommermanConfig, PommermanEnv
from pommerman_bench.seats import CodexCLIProvider, CodexSeat, make_seat
from pommerman_bench.tournament import run_ffa_tournament, schedule_ffa_matches


def test_codex_seat_parses_jsonl_and_builds_command():
    seen_cmd: list[str] = []

    def fake_runner(cmd, **kwargs):
        seen_cmd[:] = list(cmd)
        stdout = "\n".join(
            [
                json.dumps({"type": "thread.started", "thread_id": "t-1"}),
                json.dumps({"type": "turn.started"}),
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"id": "i0", "type": "reasoning", "text": "Move right to dodge."},
                    }
                ),
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"id": "i1", "type": "agent_message", "text": '{"action": 4}'},
                    }
                ),
                json.dumps(
                    {
                        "type": "turn.completed",
                        "usage": {
                            "input_tokens": 1200,
                            "cached_input_tokens": 300,
                            "output_tokens": 12,
                            "reasoning_output_tokens": 25,
                        },
                    }
                ),
            ]
        )
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

    prov = CodexCLIProvider("gpt-6.2-astra@low", runner=fake_runner)
    seat = CodexSeat("gpt-6.2-astra@low", provider=prov)
    cfg = PommermanConfig.from_mode("ffa", max_steps=10)
    env = PommermanEnv(config=cfg)
    obs = env.reset(seed=0)[0]
    seat.reset(seat_id=0, config=cfg, seed=0)

    sa = seat.act(obs)
    assert sa.action == 4
    assert sa.thought == "Move right to dodge."
    assert sa.prompt_tokens == 1200
    assert sa.cache_read_tokens == 300
    assert sa.completion_tokens == 12
    assert sa.thinking_tokens == 25
    assert "-m" in seen_cmd and "gpt-6.2-astra" in seen_cmd
    assert "model_reasoning_effort=low" in seen_cmd
    assert "--ephemeral" in seen_cmd
    assert "--ignore-user-config" in seen_cmd

    built = make_seat("codex:gpt-6.2-sol@low")
    assert isinstance(built, CodexSeat)
    assert built.spec == "codex:gpt-6.2-sol@low"


def test_schedule_7_model_bibd_is_perfectly_balanced():
    roster = [f"m{i}" for i in range(7)]
    sched = schedule_ffa_matches(roster, seed=42)
    assert len(sched) == 7

    games_per = Counter()
    seats_per = {a: Counter() for a in roster}
    pairs = Counter()
    for lineup in sched:
        assert len(set(lineup)) == 4
        for s, a in enumerate(lineup):
            games_per[a] += 1
            seats_per[a][s] += 1
        for i in range(4):
            for j in range(i + 1, 4):
                a, b = sorted((lineup[i], lineup[j]))
                pairs[(a, b)] += 1

    assert all(games_per[a] == 4 for a in roster)
    assert all(seats_per[a][s] == 1 for a in roster for s in range(4))
    assert len(pairs) == 21
    assert all(v == 2 for v in pairs.values())


def test_run_ffa_tournament_end_to_end(tmp_path: Path):
    roster = ["simple", "random", "stop", "simple"]
    # Use 4 distinct names? Test 5-agent schedule with anchors + repeats
    # Actually use 4 distinct anchors/specs: wait, roster expects distinct specs
    summary = run_ffa_tournament(
        agents=["simple", "random", "stop", "simple"],
        out_dir=tmp_path / "t1",
        num_matches=2,
        seed=5,
        max_steps=15,
    )
    assert summary["num_matches"] == 2
    assert (tmp_path / "t1" / "leaderboard.json").exists()
    assert (tmp_path / "t1" / "leaderboard.md").exists()
    assert (tmp_path / "t1" / "index.html").exists()
    assert (tmp_path / "t1" / "match_m00_seed5" / "replay.html").exists()
    assert (tmp_path / "t1" / "match_m00_seed5" / "match_trace.json").exists()
    assert len(list((tmp_path / "t1" / "match_m00_seed5" / "agents").glob("seat_*.jsonl"))) == 4
