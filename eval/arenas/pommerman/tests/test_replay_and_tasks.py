"""Tests for self-contained HTML5 experience replay viewer and BenchFlow task generation."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

from pommerman_bench.core import PommermanConfig
from pommerman_bench.replay import (
    build_replay_payload,
    main as replay_cli_main,
    render_replay_html,
)
from pommerman_bench.runner import run_match_with_traces
from pommerman_bench.seats import make_seat
from pommerman_bench.traces import save_match_archive


def test_replay_html_is_standalone_and_embeds_full_match_and_traces(tmp_path: Path) -> None:
    """Replay HTML has zero external CDN dependencies and embeds frames, danger, fog, radio, and traces."""
    cfg = PommermanConfig.from_mode("team_radio", max_steps=15)
    seats = [make_seat(s) for s in ("simple", "random", "simple", "random")]
    try:
        game_log, agent_traces = run_match_with_traces(seats, cfg, seed=13, concurrency=4)
    finally:
        for s in seats:
            s.close()

    # Inject a sample thought & BenchFlow ACP event to confirm end-to-end embedding
    agent_traces[0][0]["thought"] = "Move away from corner wood block"
    agent_traces[0][0]["raw_output"] = '{"action": 4, "radio": [1, 2]}'
    acp = {
        0: [
            {"type": "agent_thought", "text": "Checking danger cells before placing bomb"},
            {"type": "tool_call", "kind": "execute", "title": "pommerman-play obs", "status": "completed"},
        ]
    }

    payload = build_replay_payload(
        game_log,
        agent_traces=agent_traces,
        benchflow_acp=acp,
        match_id="test_radio_13",
        verify_digests=True,
    )
    assert payload["digest_verified"] is True
    assert payload["config"]["mode"] == "team_radio"
    assert len(payload["frames"]) == len(game_log["steps"]) + 1
    assert payload["frames"][0]["board"] and len(payload["frames"][0]["board"]) == 11
    assert "0" in payload["agent_traces"]
    assert "0" in payload["benchflow_acp"]

    html = render_replay_html(
        game_log,
        agent_traces=agent_traces,
        benchflow_acp=acp,
        match_id="test_radio_13",
        verify_digests=True,
    )
    assert "<!doctype html>" in html.lower()
    assert "<canvas id=\"boardCanvas\"" in html
    assert "God View" in html
    assert "Danger Blast" in html
    assert "Move away from corner wood block" in html
    assert "Checking danger cells before placing bomb" in html
    # Zero external CDN scripts or stylesheets
    assert not re.search(r'<script[^>]+src=["\']https?://', html, re.I)
    assert not re.search(r'<link[^>]+href=["\']https?://', html, re.I)

    # Extract embedded JSON blob and confirm valid JSON
    m = re.search(r'<script id="replay-data" type="application/json">(.*?)</script>', html, re.S)
    assert m is not None
    embedded = json.loads(m.group(1).replace("<\\/", "</"))
    assert embedded["match_id"] == "test_radio_13"
    assert len(embedded["frames"]) == len(payload["frames"])

    # CLI test on saved archive
    archive = tmp_path / "arch"
    save_match_archive(archive, game_log, agent_traces=agent_traces, render_replay=False)
    out_html = tmp_path / "cli_replay.html"
    assert replay_cli_main([str(archive), "--out", str(out_html)]) == 0
    assert out_html.exists() and out_html.stat().st_size > 4000


def test_gen_pommerman_tasks_generates_trackc_single_and_multi(tmp_path: Path) -> None:
    """Generator builds Track C, Track A demo, single-agent referee, and 4-seat rendezvous tasks."""
    scripts_dir = Path(__file__).resolve().parents[3] / "_tooling" / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import gen_pommerman_tasks

    created_all = gen_pommerman_tasks.generate_all(out_root=tmp_path, only="all")
    names = {p.name for p in created_all}
    assert {
        "pommerman-trackc-random",
        "pommerman-trackc-simple",
        "pommerman-trackc-simple-coop",
        "pommerman-tracka-demo",
        "pommerman-arena-single-ffa",
        "pommerman-arena-single-team",
        "pommerman-arena-single-team-radio",
    }.issubset(names)

    # Check single-agent referee task structure
    single_ffa = tmp_path / "benchmarks" / "pommerman" / "tasks" / "pommerman-arena-single-ffa"
    task_md = (single_ffa / "task.md").read_text(encoding="utf-8")
    assert 'schema_version: "1.3"' in task_md
    assert "pommerman-referee spawn" in task_md
    assert "user: root" in task_md
    assert (single_ffa / "environment" / "task.json").exists()
    assert (single_ffa / "verifier" / "test.sh").exists()
    assert (single_ffa / "solution" / "solve.sh").exists()

    # Check multi-agent 4-seat rendezvous task generation
    rc = gen_pommerman_tasks.main(
        [
            "--out",
            str(tmp_path),
            "--only",
            "arena-multi",
            "--match-id",
            "m4",
            "--mode",
            "team_radio",
            "--seed",
            "9",
            "--addr",
            "tcp:host.docker.internal:19999",
        ]
    )
    assert rc == 0
    tokens = set()
    for sid in range(4):
        tdir = tmp_path / "benchmarks" / "pommerman" / "tasks" / f"pommerman-arena-multi-m4-seat-{sid}"
        assert tdir.is_dir()
        df = (tdir / "environment" / "Dockerfile").read_text(encoding="utf-8")
        assert 'POMMERMAN_ADDR="tcp:host.docker.internal:19999"' in df
        spec = json.loads((tdir / "environment" / "task.json").read_text(encoding="utf-8"))
        assert spec["agent_seat"] == sid
        tokens.add(spec["token"])
    assert len(tokens) == 4  # each seat gets a unique token
