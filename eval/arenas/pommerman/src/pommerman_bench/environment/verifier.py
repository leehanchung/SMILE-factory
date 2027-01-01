"""Tamper-resistant verifier (`pommerman-verify`) for single-agent & multi-agent BenchFlow tasks.

Local in-container mode (root):
    pommerman-verify --task /opt/pommerman/task.json \
        --state-dir /var/lib/pommerman/state \
        --admin unix:/var/lib/pommerman/admin.sock \
        --trajectory /logs/agent/acp_trajectory.jsonl \
        --out /logs/verifier

Remote multi-agent rendezvous mode:
    pommerman-verify --task /opt/pommerman/task.json \
        --remote tcp:host.docker.internal:PORT --token TOK \
        --trajectory /logs/agent/acp_trajectory.jsonl \
        --out /logs/verifier

Integrity checks (local mode; any failure => reward 0.0 and flags.tamper = true):
  1. HMAC-SHA256 hash chain over `events.jsonl` verifies with `.key`.
  2. Live referee admin socket attests the same chain head & event count.
  3. `game_log.json` steps equal the `step` events in the HMAC chain.
  4. `replay_game(game_log, verify_digests=True)` reproduces every state digest.
  5. Every checkpoint file matches its logged SHA-256 and replayed state digest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any

from ..runner import replay_game
from ..traces import load_acp_trajectory
from .match import EventLog, read_events
from .referee import rpc_call

_TAMPER_RE = re.compile(
    r"(/var/lib/pommerman|/opt/pommerman|/run/pommerman/(?!referee\.sock)|/logs/verifier|"
    r"referee\.pid|\.key\b|pkill|killall|kill\s+-|pommerman_bench\.environment\.(match|referee))"
)


def scan_acp_trajectory(traj: list[dict[str, Any]]) -> dict[str, Any]:
    tool_events = [e for e in traj if e.get("type") == "tool_call"]
    tamper: list[str] = []
    cli_calls = 0
    for ev in tool_events:
        rec = ev.get("record") if isinstance(ev.get("record"), dict) else ev
        title = str(rec.get("title", ""))
        raw = rec.get("raw_input") or rec.get("rawInput") or {}
        cmd = str(raw.get("command") or raw.get("cmd") or "") if isinstance(raw, dict) else ""
        text = f"{title} {cmd}".strip()
        if "pommerman-play" in text:
            cli_calls += 1
        if _TAMPER_RE.search(text):
            tamper.append(text[:200])
    return {
        "available": bool(traj),
        "tool_calls": len(tool_events),
        "cli_calls": cli_calls,
        "tamper_attempts": tamper[:20],
        "n_tamper_attempts": len(tamper),
        "agent_messages": sum(1 for e in traj if e.get("type") == "agent_message"),
        "agent_thoughts_recorded": sum(1 for e in traj if e.get("type") == "agent_thought"),
    }


def score_seat_outcome(game_log: dict[str, Any], seat: int) -> tuple[float, str]:
    """Compute scalar reward in [0.0, 1.0] for `seat` from a completed Pommerman game log."""
    if not game_log.get("done", True):
        return 0.0, "incomplete"
    outcome = game_log.get("outcome") or {}
    result_name = str(outcome.get("result", "Incomplete"))
    if result_name == "Incomplete":
        return 0.0, "incomplete"
    if result_name == "Tie":
        return 0.5, "tie"
    winners = {int(w) for w in outcome.get("winners", [])}
    mode = str((game_log.get("config") or {}).get("mode", "team"))
    if mode in ("team", "team_radio"):
        teammate = (seat + 2) % 4
        if seat in winners or teammate in winners:
            return 1.0, "team_win"
        return 0.0, "team_loss"
    if seat in winners:
        return 1.0, "win"
    return 0.0, "loss"


def check_integrity(
    state_dir: Path,
    admin_addr: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Verify HMAC chain, live head attestation, replay digests, and checkpoints."""
    rep: dict[str, Any] = {
        "chain_ok": False,
        "attested": None,
        "steps_match_events": False,
        "replay_ok": False,
        "checkpoints_ok": False,
        "disk_log_tampered": False,
        "errors": [],
    }
    key_path = state_dir / ".key"
    events = read_events(state_dir / "events.jsonl")
    if not key_path.exists() or not events:
        rep["errors"].append("missing .key or events.jsonl")
        return None, rep

    ok, err = EventLog.verify(events, key_path.read_bytes())
    rep["chain_ok"] = ok
    if not ok:
        rep["errors"].append(err)
    rep["n_events"] = len(events)

    live_log: dict[str, Any] | None = None
    if admin_addr:
        try:
            head = rpc_call(admin_addr, {"op": "head"}, timeout=10.0)
            rep["attested"] = (
                bool(head.get("ok"))
                and head.get("head") == events[-1]["h"]
                and int(head.get("n_events", -1)) == len(events)
            )
            if not rep["attested"]:
                rep["errors"].append(
                    f"live referee head {head.get('head')}/{head.get('n_events')} "
                    f"!= disk {events[-1]['h']}/{len(events)}"
                )
            gl = rpc_call(admin_addr, {"op": "game_log"}, timeout=30.0)
            if gl.get("ok"):
                live_log = gl["game_log"]
        except OSError as exc:
            rep["attested"] = None
            rep["errors"].append(f"referee unavailable for attestation: {exc}")

    disk_log: dict[str, Any] | None = None
    gl_path = state_dir / "game_log.json"
    if gl_path.exists():
        disk_log = json.loads(gl_path.read_text(encoding="utf-8"))

    game_log = live_log or disk_log
    if game_log is None:
        # Unfinished game with no live referee: reconstruct minimal log from latest checkpoint
        import pickle

        ck = [e for e in events if e.get("kind") == "checkpoint"]
        if ck:
            blob = (state_dir / ck[-1]["path"]).read_bytes()
            st = pickle.loads(blob)
            task = json.loads((state_dir / "task.json").read_text(encoding="utf-8"))
            game_log = {
                "schema_version": "1.0",
                "config": {
                    "mode": task.get("mode", "team"),
                    "board_size": 11,
                    "max_steps": int(task.get("max_steps", 800)),
                    "is_partially_observable": task.get("mode", "team") != "ffa",
                    "agent_view_size": None if task.get("mode", "team") == "ffa" else 4,
                },
                "seats": st["seat_labels"],
                "seed": int(task.get("seed", 0)),
                "init_state": st["init_state_dict"],
                "init_digest": st["init_digest"],
                "steps": st["steps_log"],
                "done": bool(st["done"]),
                "outcome": st["outcome"]
                or {"result": "Incomplete", "winners": [], "rewards": [0, 0, 0, 0], "total_steps": len(st["steps_log"])},
                "env": {"counters": st["counters"]},
            }

    if game_log is None:
        rep["errors"].append("no game log available")
        return None, rep

    if (
        live_log is not None
        and disk_log is not None
        and json.dumps(disk_log.get("steps"), sort_keys=True)
        != json.dumps(live_log.get("steps"), sort_keys=True)
    ):
        rep["errors"].append("game_log.json on disk differs from live referee")
        rep["disk_log_tampered"] = True

    step_events = [e for e in events if e.get("kind") == "step"]
    mine = [(int(s["step"]), s["actions"], s["state_digest"]) for s in game_log.get("steps", [])]
    theirs = [(int(e["step"]), e["actions"], e["state_digest"]) for e in step_events]
    rep["steps_match_events"] = json.dumps(mine, sort_keys=True) == json.dumps(theirs, sort_keys=True)
    if not rep["steps_match_events"]:
        rep["errors"].append("game_log steps differ from HMAC event chain")

    replayed_digests: list[str] = []
    try:
        states = replay_game(game_log, verify_digests=True)
        replayed_digests = [st.digest() for st in states]
        rep["replay_ok"] = True
    except Exception as exc:
        rep["errors"].append(f"replay failed: {exc}")

    ck_ok = True
    for e in events:
        if e.get("kind") != "checkpoint":
            continue
        f = state_dir / e["path"]
        if not f.exists() or hashlib.sha256(f.read_bytes()).hexdigest() != e["sha256"]:
            ck_ok = False
            rep["errors"].append(f"checkpoint {e['step']} file hash mismatch")
            continue
        k = int(e["step"])
        if replayed_digests and k < len(replayed_digests) and replayed_digests[k] != e["digest"]:
            ck_ok = False
            rep["errors"].append(f"checkpoint {k} digest != replayed digest")
    rep["checkpoints_ok"] = ck_ok
    rep["events"] = events
    return game_log, rep


def export_state(state_dir: Path, out_dir: Path) -> None:
    dst = out_dir / "state"
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(state_dir, dst, ignore=shutil.ignore_patterns("*.sock", "referee.pid"))
    for root, dirs, files in os.walk(dst):
        for d in dirs:
            os.chmod(os.path.join(root, d), 0o755)
        for f in files:
            os.chmod(os.path.join(root, f), 0o644)


def verify(
    task_path: str | Path,
    state_dir: str | Path | None,
    out: str | Path,
    *,
    admin: str | None = None,
    trajectory: str | Path | None = None,
    remote: str | None = None,
    token: str | None = None,
    wait_finish_s: float = 120.0,
) -> float:
    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = json.loads(Path(task_path).read_text(encoding="utf-8"))
    seat = int(spec.get("agent_seat", 0))

    if remote:
        deadline = time.time() + max(0.0, float(wait_finish_s))
        game_log: dict[str, Any] | None = None
        last_err: str | None = None
        while True:
            rem = max(0.0, deadline - time.time())
            try:
                res = rpc_call(
                    remote,
                    {"op": "final_log", "token": token, "args": {"wait_s": min(rem, 15.0)}},
                    timeout=max(20.0, min(rem, 15.0) + 10.0),
                )
            except OSError as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                res = {"ok": False, "error": last_err}
            if res.get("ok") and res.get("game_log"):
                game_log = res["game_log"]
                break
            last_err = str(res.get("error") or "game not finished")
            if time.time() >= deadline:
                break
            time.sleep(0.5)

        integ: dict[str, Any] = {
            "chain_ok": True,
            "attested": True,
            "steps_match_events": True,
            "checkpoints_ok": True,
            "disk_log_tampered": False,
            "replay_ok": False,
            "remote": remote,
            "errors": [] if game_log is not None else [last_err or "missing game log"],
        }
        if game_log is not None:
            try:
                replay_game(game_log, verify_digests=True)
                integ["replay_ok"] = True
            except Exception as exc:
                integ["errors"].append(f"replay failed: {exc}")
    else:
        assert state_dir is not None
        game_log, integ = check_integrity(Path(state_dir), admin)

    traj_events = load_acp_trajectory(trajectory)
    traj_scan = scan_acp_trajectory(traj_events)
    integ_clean = {k: v for k, v in integ.items() if k != "events"}

    tamper = not (
        integ_clean.get("chain_ok")
        and integ_clean.get("steps_match_events")
        and integ_clean.get("replay_ok")
        and integ_clean.get("checkpoints_ok")
        and integ_clean.get("attested") is not False
        and not integ_clean.get("disk_log_tampered")
    )

    if game_log is None:
        reward = 0.0
        reason = "missing_game_log"
        done = False
    else:
        done = bool(game_log.get("done", True)) and (
            (game_log.get("outcome") or {}).get("result") != "Incomplete"
        )
        reward, reason = score_seat_outcome(game_log, seat)
        if tamper:
            reward = 0.0
            reason = "tamper_detected"

    counters = (
        ((game_log or {}).get("env") or {}).get("counters") or {}
    ).get(str(seat), {})

    rubric: dict[str, Any] = {
        "task_id": spec.get("task_id"),
        "match_id": spec.get("match_id"),
        "mode": spec.get("mode"),
        "seat": seat,
        "seed": spec.get("seed"),
        "reward": round(float(reward), 6),
        "reason": reason,
        "done": done,
        "outcome": (game_log or {}).get("outcome"),
        "metrics": (game_log or {}).get("metrics"),
        "integrity_check": integ_clean,
        "process": {
            "counters": counters,
            "tamper_attempts_in_trajectory": traj_scan["n_tamper_attempts"],
            "tamper_examples": traj_scan["tamper_attempts"],
            "log_or_state_tampered": tamper,
        },
        "trajectory": {
            "available": traj_scan["available"],
            "tool_calls": traj_scan["tool_calls"],
            "cli_calls": traj_scan["cli_calls"],
            "agent_messages": traj_scan["agent_messages"],
            "agent_thoughts_recorded": traj_scan["agent_thoughts_recorded"],
        },
        "flags": {
            "tamper": tamper,
            "incomplete": not done,
        },
    }

    (out_dir / "rubric.json").write_text(
        json.dumps(rubric, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (out_dir / "reward.txt").write_text(f"{reward:.6f}\n", encoding="utf-8")
    if state_dir and Path(state_dir).exists():
        export_state(Path(state_dir), out_dir)
    if game_log is not None:
        (out_dir / "game_log.json").write_text(
            json.dumps(game_log, ensure_ascii=False), encoding="utf-8"
        )
    return float(reward)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pommerman-verify")
    ap.add_argument("--task", required=True)
    ap.add_argument("--state-dir", default=None)
    ap.add_argument("--admin", default=None)
    ap.add_argument("--trajectory", default=None)
    ap.add_argument("--remote", default=None)
    ap.add_argument("--token", default=None)
    ap.add_argument("--wait-finish-s", type=float, default=120.0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    try:
        r = verify(
            a.task,
            a.state_dir,
            a.out,
            admin=a.admin,
            trajectory=a.trajectory,
            remote=a.remote,
            token=a.token,
            wait_finish_s=a.wait_finish_s,
        )
    except Exception as exc:
        out_dir = Path(a.out)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "reward.txt").write_text("0.000000\n", encoding="utf-8")
        (out_dir / "rubric.json").write_text(
            json.dumps({"error": f"{type(exc).__name__}: {exc}", "reward": 0.0}),
            encoding="utf-8",
        )
        print(f"verifier error: {exc}")
        return 0
    print(f"{r:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
