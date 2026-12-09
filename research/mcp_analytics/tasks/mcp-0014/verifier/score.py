"""Deterministic verifier for OpsLedger MCP analytics tasks."""
import hashlib
import json
import re
import sys
from pathlib import Path


def normalize(s: str) -> str:
    s = s.strip().lower()
    s = s.replace("$", "").replace(",", " ")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def first_nonempty_line(text: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line:
            return line
    return text.strip()


def final_text_from_trajectory(path: str) -> str:
    try:
        lines = Path(path).read_text(encoding="utf-8").strip().splitlines()
    except OSError:
        return ""
    last = ""
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("type") == "agent_message":
            txt = str(ev.get("text", "")).strip()
            if txt:
                last = txt
    return last


def verify_hash_chain(events_path: Path) -> tuple[bool, int]:
    if not events_path.exists():
        return True, 0
    prev = "0" * 64
    count = 0
    for line in events_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec = json.loads(line)
        claimed = rec.pop("event_hash", None)
        if rec.get("prev_hash") != prev:
            return False, count
        canonical = json.dumps(rec, sort_keys=True, ensure_ascii=True)
        expected = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        if claimed != expected:
            return False, count
        prev = expected
        count += 1
    return True, count


def main() -> None:
    gold = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    answer_path = Path(sys.argv[2])
    traj_path = sys.argv[3] if len(sys.argv) > 3 else ""
    events_path = Path(sys.argv[4]) if len(sys.argv) > 4 else Path("/logs/verifier/mcp_events.ndjson")
    metrics_out = Path(sys.argv[5]) if len(sys.argv) > 5 else Path("/logs/verifier/trial_metrics.json")

    raw = ""
    if answer_path.exists():
        raw = answer_path.read_text(encoding="utf-8").strip()
    if not raw and traj_path:
        raw = final_text_from_trajectory(traj_path)
    pred = first_nonempty_line(raw)
    np = normalize(pred)

    candidates = [gold["gold_answer"], *gold.get("accepted_aliases", [])]
    matched = any(np == normalize(c) for c in candidates if c)
    if not matched and gold.get("task_id") == "mcp-0015":
        matched = normalize(gold["gold_answer"]) in np
    score = 1.0 if matched else 0.0

    chain_ok, event_count = verify_hash_chain(events_path)
    metrics_out.write_text(
        json.dumps(
            {
                "task_id": gold["task_id"],
                "mode": next((json.loads(l).get("mode") for l in events_path.read_text(encoding="utf-8").splitlines() if l.strip()), "unknown") if events_path.exists() else "unknown",
                "regime": gold["regime"],
                "reward": score,
                "pred": pred,
                "gold_answer": gold["gold_answer"],
                "mcp_event_count": event_count,
                "hash_chain_valid": chain_ok,
            },
            indent=2,
        )
    )
    print(f"{score:.4f}")


if __name__ == "__main__":
    main()
