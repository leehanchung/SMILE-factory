"""Unified trace persistence, per-agent JSONL logging, and match archive management.

Match archive layout (`<out>/match_<id>/`):
    match_trace.json               authoritative whole-gameplay trace + metrics + manifest
    match.jsonl                    single-line JSONL compatible with runner.read_jsonl / ladder
    agents/seat_0_<name>.jsonl     per-turn trace for seat 0 (obs, prompt, thought, raw, action, ...)
    agents/seat_1_<name>.jsonl     ...
    agents/seat_2_<name>.jsonl     ...
    agents/seat_3_<name>.jsonl     ...
    benchflow/seat_<id>/           raw BenchFlow trajectories (acp_trajectory, llm_trajectory, result)
    state/                         optional referee state (events.jsonl, ckpt/, task.json)
    replay.html                    self-contained interactive HTML5 experience replay viewer
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shutil
from typing import Any, Mapping, Sequence

from .core.constants import Action
from .seats.llm_seat import format_obs_ascii
from .seats.protocol import SeatAction

ACTION_NAMES: dict[int, str] = {a.value: a.name for a in Action}


def sanitize_seat_name(spec: str) -> str:
    """Turn a seat spec like `llm:openai/gpt-4o-mini` into a safe filename slug."""
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "_", spec.strip()).strip("_")
    return slug[:64] or "seat"


def seat_trace_filename(seat_id: int, spec: str) -> str:
    return f"seat_{int(seat_id)}_{sanitize_seat_name(spec)}.jsonl"


def compact_obs_summary(obs: dict[str, Any]) -> dict[str, Any]:
    """Extract a compact, JSON-serializable structured summary of a seat's observation."""
    pos = obs.get("position", (0, 0))
    teammate = obs.get("teammate")
    tm_val = teammate.value if hasattr(teammate, "value") else int(teammate or 0)
    enemies = [e.value if hasattr(e, "value") else int(e) for e in obs.get("enemies", [])]
    summary: dict[str, Any] = {
        "step_count": int(obs.get("step_count", 0)),
        "position": [int(pos[0]), int(pos[1])],
        "ammo": int(obs.get("ammo", 0)),
        "blast_strength": int(obs.get("blast_strength", 2)),
        "can_kick": bool(obs.get("can_kick", False)),
        "alive": [int(x) for x in obs.get("alive", [])],
        "teammate": tm_val,
        "enemies": enemies,
    }
    if "message" in obs and obs["message"] is not None:
        summary["message"] = [int(m) for m in obs["message"]]
    return summary


def build_agent_trace_record(
    *,
    step: int,
    seat_id: int,
    spec: str,
    alive: bool,
    obs: dict[str, Any] | None,
    seat_action: SeatAction,
    is_radio: bool = False,
    danger: bool | None = None,
) -> dict[str, Any]:
    """Create one structured per-turn trace record for an individual seat."""
    env_act = seat_action.to_env_action(is_radio=is_radio)
    move = env_act[0] if isinstance(env_act, list) else int(env_act)
    radio = list(env_act[1:3]) if isinstance(env_act, list) else None

    obs_ascii: str | None = None
    obs_struct: dict[str, Any] | None = None
    if obs is not None:
        obs_struct = compact_obs_summary(obs)
        try:
            obs_ascii = format_obs_ascii(obs, seat_id)
        except Exception:
            obs_ascii = None

    return {
        "schema": "pommerman-agent-trace/1",
        "step": int(step),
        "seat_id": int(seat_id),
        "spec": spec,
        "alive": bool(alive),
        "danger": danger,
        "obs_ascii": obs_ascii,
        "obs": obs_struct,
        "system_prompt": seat_action.system_prompt,
        "prompt": seat_action.prompt,
        "raw_output": seat_action.raw_output,
        "thought": seat_action.thought,
        "action": int(move),
        "action_name": ACTION_NAMES.get(int(move), str(move)),
        "radio": radio,
        "retries": seat_action.retries,
        "error": seat_action.error,
        "latency_ms": round(float(seat_action.latency_ms), 3),
        "timed_out": bool(seat_action.timed_out),
        "prompt_tokens": int(seat_action.prompt_tokens),
        "completion_tokens": int(seat_action.completion_tokens),
        "thinking_tokens": int(seat_action.thinking_tokens),
        "cache_read_tokens": int(seat_action.cache_read_tokens),
        "cost_usd": round(float(seat_action.cost_usd), 8),
        "meta": seat_action.meta,
    }


def write_agent_trace_jsonl(path: str | Path, records: Sequence[dict[str, Any]]) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
    return p


def read_agent_trace_jsonl(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def load_acp_trajectory(path: str | Path | None) -> list[dict[str, Any]]:
    """Load BenchFlow `acp_trajectory.jsonl` events safely."""
    if not path:
        return []
    p = Path(path)
    if not p.exists():
        return []
    out: list[dict[str, Any]] = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except json.JSONDecodeError:
            continue
    return out


def ingest_benchflow_rollout(
    rollout_dir: str | Path,
    dst_dir: str | Path,
) -> dict[str, Any]:
    """Copy raw BenchFlow rollout trajectories + metadata into an archive seat directory."""
    src = Path(rollout_dir)
    dst = Path(dst_dir)
    dst.mkdir(parents=True, exist_ok=True)
    copied: dict[str, str] = {}

    candidates = [
        ("acp_trajectory", src / "trajectory" / "acp_trajectory.jsonl", dst / "trajectory" / "acp_trajectory.jsonl"),
        ("acp_trajectory_agent", src / "agent" / "acp_trajectory.jsonl", dst / "trajectory" / "acp_trajectory.jsonl"),
        ("llm_trajectory", src / "trajectory" / "llm_trajectory.jsonl", dst / "trajectory" / "llm_trajectory.jsonl"),
        ("result", src / "result.json", dst / "result.json"),
        ("rubric", src / "verifier" / "rubric.json", dst / "verifier" / "rubric.json"),
        ("reward", src / "verifier" / "reward.txt", dst / "verifier" / "reward.txt"),
    ]
    for label, s_path, d_path in candidates:
        if s_path.exists() and not d_path.exists():
            d_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s_path, d_path)
            copied[label] = str(d_path)

    acp_path = dst / "trajectory" / "acp_trajectory.jsonl"
    result_path = dst / "result.json"
    rubric_path = dst / "verifier" / "rubric.json"
    return {
        "copied": copied,
        "acp_events": load_acp_trajectory(acp_path),
        "result": json.loads(result_path.read_text(encoding="utf-8")) if result_path.exists() else None,
        "rubric": json.loads(rubric_path.read_text(encoding="utf-8")) if rubric_path.exists() else None,
    }


def save_match_archive(
    archive_dir: str | Path,
    game_log: dict[str, Any],
    *,
    agent_traces: Mapping[int, Sequence[dict[str, Any]]] | None = None,
    benchflow_dirs: Mapping[int, str | Path] | None = None,
    referee_state_dir: str | Path | None = None,
    match_id: str | None = None,
    render_replay: bool = True,
    verify_digests: bool = True,
) -> dict[str, Any]:
    """Write a complete, unified match archive directory and optionally render `replay.html`.

    Returns a manifest dict describing all saved paths.
    """
    from .runner import replay_game

    ad = Path(archive_dir)
    ad.mkdir(parents=True, exist_ok=True)

    replay_verified = False
    if verify_digests:
        replay_game(game_log, verify_digests=True)
        replay_verified = True

    seats = list(game_log.get("seats", []))
    agents_dir = ad / "agents"
    agents_dir.mkdir(parents=True, exist_ok=True)

    agent_trace_files: dict[str, str] = {}
    resolved_traces: dict[int, list[dict[str, Any]]] = {}
    if agent_traces:
        for sid, recs in sorted(agent_traces.items()):
            spec = seats[sid] if 0 <= sid < len(seats) else f"seat_{sid}"
            fname = seat_trace_filename(sid, spec)
            fpath = write_agent_trace_jsonl(agents_dir / fname, recs)
            agent_trace_files[str(sid)] = f"agents/{fname}"
            resolved_traces[int(sid)] = list(recs)

    benchflow_summary: dict[str, Any] = {}
    benchflow_acp: dict[int, list[dict[str, Any]]] = {}
    if benchflow_dirs:
        bf_root = ad / "benchflow"
        for sid, rdir in sorted(benchflow_dirs.items()):
            info = ingest_benchflow_rollout(rdir, bf_root / f"seat_{sid}")
            benchflow_summary[str(sid)] = {
                "dir": f"benchflow/seat_{sid}",
                "acp_event_count": len(info["acp_events"]),
                "has_result": info["result"] is not None,
                "has_rubric": info["rubric"] is not None,
            }
            if info["acp_events"]:
                benchflow_acp[int(sid)] = info["acp_events"]

    state_copied = False
    if referee_state_dir is not None and Path(referee_state_dir).exists():
        dst_state = ad / "state"
        if Path(referee_state_dir).resolve() != dst_state.resolve():
            if dst_state.exists():
                shutil.rmtree(dst_state)
            shutil.copytree(
                referee_state_dir,
                dst_state,
                ignore=shutil.ignore_patterns("*.sock", "referee.pid"),
            )
        state_copied = True

    manifest: dict[str, Any] = {
        "schema": "pommerman-archive/1",
        "match_id": match_id or ad.name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "replay_verified": replay_verified,
        "mode": game_log.get("config", {}).get("mode"),
        "seed": game_log.get("seed"),
        "seats": seats,
        "outcome": game_log.get("outcome"),
        "files": {
            "match_trace": "match_trace.json",
            "match_jsonl": "match.jsonl",
            "agents": agent_trace_files,
            "benchflow": benchflow_summary,
            "state": "state" if state_copied else None,
            "replay_html": "replay.html" if render_replay else None,
        },
    }

    enriched_log = dict(game_log)
    enriched_log["manifest"] = manifest

    (ad / "match_trace.json").write_text(
        json.dumps(enriched_log, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (ad / "match.jsonl").write_text(
        json.dumps(game_log, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )

    if render_replay:
        from .replay import write_replay_html

        write_replay_html(
            game_log,
            ad / "replay.html",
            agent_traces=resolved_traces or None,
            benchflow_acp=benchflow_acp or None,
            match_id=manifest["match_id"],
            verify_digests=False,  # already verified above when verify_digests=True
        )

    return manifest


def load_match_archive(
    path: str | Path,
    *,
    episode: int = 0,
) -> dict[str, Any]:
    """Load a game_log plus any accompanying per-agent traces and BenchFlow trajectories.

    Accepts:
      - A match archive directory containing `match_trace.json` or `match.jsonl`
      - A BenchFlow rollout directory containing `verifier/state/game_log.json` or `verifier/game_log.json`
      - A `match_trace.json` / `game_log.json` file
      - A `.jsonl` file produced by `pommerman-run` (selects `--episode N`)
    """
    p = Path(path)
    game_log: dict[str, Any] | None = None
    agent_traces: dict[int, list[dict[str, Any]]] = {}
    benchflow_acp: dict[int, list[dict[str, Any]]] = {}
    match_id = p.stem

    if p.is_dir():
        match_id = p.name
        for candidate in (
            p / "match_trace.json",
            p / "game_log.json",
            p / "verifier" / "state" / "game_log.json",
            p / "verifier" / "game_log.json",
            p / "state" / "game_log.json",
        ):
            if candidate.exists():
                game_log = json.loads(candidate.read_text(encoding="utf-8"))
                break
        if game_log is None:
            for candidate in (p / "match.jsonl", p / "tournament.jsonl"):
                if candidate.exists():
                    lines = [
                        ln.strip()
                        for ln in candidate.read_text(encoding="utf-8").splitlines()
                        if ln.strip()
                    ]
                    if lines:
                        idx = max(0, min(episode, len(lines) - 1))
                        game_log = json.loads(lines[idx])
                        break

        # Discover per-agent JSONL trace files
        for agents_dir in (p / "agents", p / "state" / "agents", p / "verifier" / "state" / "agents"):
            if agents_dir.is_dir():
                for f in sorted(agents_dir.glob("seat_*.jsonl")):
                    m = re.match(r"seat_(\d+)", f.name)
                    if m:
                        sid = int(m.group(1))
                        if sid not in agent_traces:
                            agent_traces[sid] = read_agent_trace_jsonl(f)

        # Discover BenchFlow trajectories (multi-seat archive or single rollout)
        bf_root = p / "benchflow"
        if bf_root.is_dir():
            for sdir in sorted(bf_root.glob("seat_*")):
                m = re.match(r"seat_(\d+)", sdir.name)
                if m:
                    sid = int(m.group(1))
                    ev = load_acp_trajectory(sdir / "trajectory" / "acp_trajectory.jsonl")
                    if ev:
                        benchflow_acp[sid] = ev
        else:
            # Single-agent BenchFlow rollout dir
            single_acp = load_acp_trajectory(p / "trajectory" / "acp_trajectory.jsonl") or load_acp_trajectory(
                p / "agent" / "acp_trajectory.jsonl"
            )
            if single_acp:
                seat_id = 0
                task_p = p / "verifier" / "state" / "task.json"
                if task_p.exists():
                    task_d = json.loads(task_p.read_text(encoding="utf-8"))
                    seat_id = int(task_d.get("agent_seat", 0))
                benchflow_acp[seat_id] = single_acp
    else:
        if p.suffix.lower() == ".jsonl":
            lines = [
                ln.strip()
                for ln in p.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
            if not lines:
                raise ValueError(f"No game records found in {p}")
            idx = max(0, min(episode, len(lines) - 1))
            game_log = json.loads(lines[idx])
            match_id = f"{p.stem}_ep{idx}"
        else:
            game_log = json.loads(p.read_text(encoding="utf-8"))
            # Check sibling agents/ directory if loading match_trace.json directly
            if (p.parent / "agents").is_dir():
                for f in sorted((p.parent / "agents").glob("seat_*.jsonl")):
                    m = re.match(r"seat_(\d+)", f.name)
                    if m:
                        agent_traces[int(m.group(1))] = read_agent_trace_jsonl(f)
            if (p.parent / "benchflow").is_dir():
                for sdir in sorted((p.parent / "benchflow").glob("seat_*")):
                    m = re.match(r"seat_(\d+)", sdir.name)
                    if m:
                        ev = load_acp_trajectory(sdir / "trajectory" / "acp_trajectory.jsonl")
                        if ev:
                            benchflow_acp[int(m.group(1))] = ev

    if game_log is None:
        raise FileNotFoundError(f"Could not find Pommerman game log under {p}")

    # Also pick up embedded agent_traces if present
    if not agent_traces and isinstance(game_log.get("agent_traces"), dict):
        for k, v in game_log["agent_traces"].items():
            if isinstance(v, list):
                agent_traces[int(k)] = v

    return {
        "match_id": (game_log.get("manifest") or {}).get("match_id") or match_id,
        "game_log": game_log,
        "agent_traces": agent_traces,
        "benchflow_acp": benchflow_acp,
    }
