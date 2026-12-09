#!/usr/bin/env python3
"""Generate BenchFlow task directories for the OpsLedger MCP analytics experiment.

Usage:
    PYTHONPATH=src python3 scripts/gen_tasks.py --mode baseline --out tasks/baseline
    PYTHONPATH=src python3 scripts/gen_tasks.py --mode analytics --out tasks/analytics
"""

from __future__ import annotations

import argparse
import json
import shutil
import stat
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from mcp_analytics.tasks_spec import get_tasks

# Pinned multi-arch digest of ubuntu:24.04 for reproducible task containers.
BASE_IMAGE = (
    "ubuntu:24.04@sha256:73b999393d07f2bf65a40373778a44dc9a6d54ad7718d29247d8ff9413c4d6a8"
)

MCP_DOCKERFILE = f"""\
FROM {BASE_IMAGE}
RUN apt-get update -qq \\
 && apt-get install -y -qq curl python3 python3-pip ca-certificates \\
 && rm -rf /var/lib/apt/lists/* \\
 && pip3 install --break-system-packages --no-cache-dir mcp==2.3.0
COPY mcp_server/ /opt/mcp_server/
RUN chmod 555 /opt/mcp_server && chmod 444 /opt/mcp_server/*.py
WORKDIR /app
RUN mkdir -p /logs/verifier /logs/agent /logs/artifacts
"""

MCP_TEST_SH = """\
#!/bin/bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p /logs/verifier
if [ -f /logs/artifacts/mcp_events.ndjson ]; then
    cp /logs/artifacts/mcp_events.ndjson /logs/verifier/mcp_events.ndjson
fi
python3 "$HERE/score.py" \\
    "$HERE/gold.json" \\
    /app/answer.txt \\
    "${BENCHFLOW_AGENT_LOG_DIR:-/logs/agent}/acp_trajectory.jsonl" \\
    /logs/verifier/mcp_events.ndjson \\
    /logs/verifier/trial_metrics.json \\
    > /logs/verifier/reward.txt
cat /logs/verifier/reward.txt >&2
exit 0
"""

MCP_SCORE_PY = '''\
"""Deterministic verifier for OpsLedger MCP analytics tasks."""
import hashlib
import json
import re
import sys
from pathlib import Path


def normalize(s: str) -> str:
    s = s.strip().lower()
    s = s.replace("$", "").replace(",", " ")
    s = re.sub(r"\\s+", " ", s)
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
                "mode": gold["mode"],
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
'''


def write_task(task_dir: Path, *, spec: Any, mode: str) -> None:
    if task_dir.exists():
        shutil.rmtree(task_dir)
    env_dir = task_dir / "environment"
    srv_dir = env_dir / "mcp_server"
    ver_dir = task_dir / "verifier"
    ora_dir = task_dir / "oracle"
    srv_dir.mkdir(parents=True)
    ver_dir.mkdir(parents=True)
    ora_dir.mkdir(parents=True)

    pkg_dir = SRC_ROOT / "mcp_analytics"
    shutil.copy2(pkg_dir / "dataset.py", srv_dir / "dataset.py")
    shutil.copy2(pkg_dir / "server.py", srv_dir / "server.py")

    (env_dir / "Dockerfile").write_text(MCP_DOCKERFILE)

    frontmatter = f"""\
---
schema_version: "1.3"
metadata:
  author_name: "mcp_analytics_eval"
  difficulty: medium
  category: capability
  tags: ["mcp", "analytics", "{mode}", "{spec.regime}"]
agent:
  timeout_sec: 180
verifier:
  timeout_sec: 60
environment:
  cpus: 1
  memory_mb: 2048
  mcp_servers:
    - name: opsledger
      transport: stdio
      command: python3
      args:
        - /opt/mcp_server/server.py
        - --mode
        - {mode}
        - --fault-profile
        - {spec.fault_profile}
        - --log-path
        - /logs/artifacts/mcp_events.ndjson
---
"""
    body = f"# {spec.task_id}\n\n## prompt\n\n{spec.prompt}\n"
    (task_dir / "task.md").write_text(frontmatter + body)

    test_sh = ver_dir / "test.sh"
    test_sh.write_text(MCP_TEST_SH)
    test_sh.chmod(test_sh.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    (ver_dir / "score.py").write_text(MCP_SCORE_PY)
    meta = spec.to_metadata()
    meta["mode"] = mode
    (ver_dir / "gold.json").write_text(json.dumps(meta, indent=2))

    solve_sh = ora_dir / "solve.sh"
    solve_sh.write_text(
        "#!/bin/bash\nset -e\n"
        f"printf '%s\\n' {json.dumps(spec.gold_answer)} > /app/answer.txt\n"
    )
    solve_sh.chmod(solve_sh.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def main() -> None:
    ap = argparse.ArgumentParser(description="Generate BenchFlow task directories for OpsLedger.")
    ap.add_argument("--mode", required=True, choices=["baseline", "analytics"])
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    specs = get_tasks(args.n)
    args.out.mkdir(parents=True, exist_ok=True)
    for spec in specs:
        write_task(args.out / spec.task_id, spec=spec, mode=args.mode)
    print(f"Wrote {len(specs)} {args.mode} tasks to {args.out}")


if __name__ == "__main__":
    main()
