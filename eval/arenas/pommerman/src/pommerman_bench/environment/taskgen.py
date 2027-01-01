"""Reusable BenchFlow schema 1.3 task writers for Pommerman arena tasks (single & multi-seat)."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import stat
from typing import Any

from .taskspec import build_seat_task_spec, render_instruction

SINGLE_STATE_DIR = "/var/lib/pommerman/state"
SINGLE_ADMIN_ADDR = "unix:/var/lib/pommerman/admin.sock"
SINGLE_SOCK_ADDR = "unix:/run/pommerman/referee.sock"

SINGLE_DOCKERFILE = """\
FROM python:3.12-slim

RUN pip install --no-cache-dir numpy pyyaml websockets

COPY pommerman_pkg /opt/pommerman_pkg
RUN pip install --no-cache-dir --no-deps /opt/pommerman_pkg

# Referee state and task spec are root-only; the agent runs as a non-root sandbox user.
RUN mkdir -p /var/lib/pommerman /opt/pommerman /run/pommerman /logs/verifier /logs/agent /logs/artifacts \\
 && chmod 700 /var/lib/pommerman /opt/pommerman && chmod 755 /run/pommerman
COPY task.json /opt/pommerman/task.json
RUN chmod 600 /opt/pommerman/task.json
WORKDIR /app
"""

SINGLE_TASK_MD = """\
---
schema_version: "1.3"
metadata:
  author_name: "pommerman_bench"
  difficulty: {difficulty}
  category: multi-agent
  tags: ["pommerman", "arena", "single-agent", "{mode}"]
  mode: "{mode}"
  seat: {seat}
  seed: {seed}
agent:
  timeout_sec: {agent_timeout}
verifier:
  timeout_sec: 180
  user: root
environment:
  cpus: 1
  memory_mb: 2048
  setup_commands:
    - command: "{setup_cmd}"
      user: root
      timeout_sec: 120
---
# {task_id}

## prompt

{instruction}
"""

SINGLE_TEST_SH = f"""\
#!/bin/bash
set -u
OUT="${{VERIFIER_LOG_DIR:-/logs/verifier}}"
mkdir -p "$OUT"
pommerman-verify --task /opt/pommerman/task.json \\
  --state-dir {SINGLE_STATE_DIR} --admin {SINGLE_ADMIN_ADDR} \\
  --trajectory "${{BENCHFLOW_AGENT_LOG_DIR:-/logs/agent}}/acp_trajectory.jsonl" \\
  --out "$OUT" > "$OUT/verify-stdout.txt" 2>&1
cat "$OUT/reward.txt" 2>/dev/null || echo "0.000000" > "$OUT/reward.txt"
exit 0
"""

MULTI_DOCKERFILE = """\
FROM python:3.12-slim

RUN pip install --no-cache-dir numpy pyyaml websockets

COPY pommerman_pkg /opt/pommerman_pkg
RUN pip install --no-cache-dir --no-deps /opt/pommerman_pkg

RUN mkdir -p /opt/pommerman /logs/verifier /logs/agent /logs/artifacts \\
 && chmod 700 /opt/pommerman
COPY task.json /opt/pommerman/task.json
RUN chmod 600 /opt/pommerman/task.json

ENV POMMERMAN_ADDR="{addr}"
ENV POMMERMAN_TOKEN="{token}"
WORKDIR /app
"""

MULTI_TASK_MD = """\
---
schema_version: "1.3"
metadata:
  author_name: "pommerman_bench"
  difficulty: {difficulty}
  category: multi-agent
  tags: ["pommerman", "arena", "multi-agent", "rendezvous", "{mode}"]
  match_id: "{match_id}"
  mode: "{mode}"
  seat: {seat}
  seed: {seed}
agent:
  timeout_sec: {agent_timeout}
verifier:
  timeout_sec: 240
  user: root
environment:
  cpus: 1
  memory_mb: 2048
---
# {task_id}

## prompt

{instruction}
"""

MULTI_TEST_SH = """\
#!/bin/bash
set -u
OUT="${VERIFIER_LOG_DIR:-/logs/verifier}"
mkdir -p "$OUT"
pommerman-verify --task /opt/pommerman/task.json \\
  --remote "$POMMERMAN_ADDR" --token "$POMMERMAN_TOKEN" \\
  --trajectory "${BENCHFLOW_AGENT_LOG_DIR:-/logs/agent}/acp_trajectory.jsonl" \\
  --wait-finish-s 180 \\
  --out "$OUT" > "$OUT/verify-stdout.txt" 2>&1
cat "$OUT/reward.txt" 2>/dev/null || echo "0.000000" > "$OUT/reward.txt"
exit 0
"""

SOLVE_SIMPLE = """\
#!/bin/bash
# Oracle anchor: SimpleAgent plays this seat through the referee CLI.
pommerman-play autoplay --policy simple
"""


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def find_arena_root() -> Path:
    """Locate `eval/arenas/pommerman` from this installed/editable package."""
    return Path(__file__).resolve().parents[3]


def copy_pkg_into_env(env_dir: Path, arena_dir: Path | None = None) -> None:
    src_root = arena_dir or find_arena_root()
    dst = env_dir / "pommerman_pkg"
    dst.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_root / "pyproject.toml", dst / "pyproject.toml")
    readme_src = src_root / "README.md"
    if readme_src.exists():
        shutil.copy2(readme_src, dst / "README.md")
    else:
        (dst / "README.md").write_text("# pommerman-bench\n", encoding="utf-8")
    shutil.copytree(
        src_root / "src",
        dst / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )


def write_single_arena_task(
    tasks_root: Path,
    spec: dict[str, Any],
    *,
    difficulty: str = "medium",
    arena_dir: Path | None = None,
    solve_sh: str = SOLVE_SIMPLE,
) -> Path:
    """Write one single-agent in-container referee BenchFlow task directory."""
    task_dir = tasks_root / spec["task_id"]
    if task_dir.exists():
        shutil.rmtree(task_dir)
    env_dir = task_dir / "environment"
    ver_dir = task_dir / "verifier"
    sol_dir = task_dir / "solution"
    for d in (env_dir, ver_dir, sol_dir):
        d.mkdir(parents=True)

    copy_pkg_into_env(env_dir, arena_dir=arena_dir)
    (env_dir / "Dockerfile").write_text(SINGLE_DOCKERFILE, encoding="utf-8")
    (env_dir / "task.json").write_text(
        json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )

    setup_cmd = (
        f"pommerman-referee spawn --task /opt/pommerman/task.json "
        f"--state-dir {SINGLE_STATE_DIR} --listen {SINGLE_SOCK_ADDR} "
        f"--admin {SINGLE_ADMIN_ADDR} --token-file /app/.pommerman_token"
    )
    agent_timeout = int((spec.get("config") or {}).get("agent_timeout_s", 600))
    (task_dir / "task.md").write_text(
        SINGLE_TASK_MD.format(
            task_id=spec["task_id"],
            difficulty=difficulty,
            mode=spec["mode"],
            seat=spec["agent_seat"],
            seed=spec["seed"],
            agent_timeout=agent_timeout,
            setup_cmd=setup_cmd,
            instruction=render_instruction(spec, is_multi=False),
        ),
        encoding="utf-8",
    )

    test_sh = ver_dir / "test.sh"
    test_sh.write_text(SINGLE_TEST_SH, encoding="utf-8")
    _make_executable(test_sh)

    solve_path = sol_dir / "solve.sh"
    solve_path.write_text(solve_sh, encoding="utf-8")
    _make_executable(solve_path)
    return task_dir


def write_multi_arena_tasks(
    tasks_root: Path,
    match_spec: dict[str, Any],
    *,
    addr: str,
    difficulty: str = "hard",
    arena_dir: Path | None = None,
    solve_sh: str = SOLVE_SIMPLE,
) -> dict[int, Path]:
    """Write up to 4 per-seat BenchFlow tasks attached to a shared host rendezvous server."""
    tasks_root.mkdir(parents=True, exist_ok=True)
    created: dict[int, Path] = {}
    for seat in match_spec["external_seats"]:
        seat_spec = build_seat_task_spec(match_spec, int(seat), addr=addr)
        task_dir = tasks_root / seat_spec["task_id"]
        if task_dir.exists():
            shutil.rmtree(task_dir)
        env_dir = task_dir / "environment"
        ver_dir = task_dir / "verifier"
        sol_dir = task_dir / "solution"
        for d in (env_dir, ver_dir, sol_dir):
            d.mkdir(parents=True)

        copy_pkg_into_env(env_dir, arena_dir=arena_dir)
        (env_dir / "Dockerfile").write_text(
            MULTI_DOCKERFILE.format(addr=addr, token=seat_spec["token"]),
            encoding="utf-8",
        )
        (env_dir / "task.json").write_text(
            json.dumps(seat_spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )

        agent_timeout = int((seat_spec.get("config") or {}).get("agent_timeout_s", 900))
        (task_dir / "task.md").write_text(
            MULTI_TASK_MD.format(
                task_id=seat_spec["task_id"],
                match_id=seat_spec["match_id"],
                difficulty=difficulty,
                mode=seat_spec["mode"],
                seat=seat_spec["agent_seat"],
                seed=seat_spec["seed"],
                agent_timeout=agent_timeout,
                instruction=render_instruction(seat_spec, is_multi=True),
            ),
            encoding="utf-8",
        )

        test_sh = ver_dir / "test.sh"
        test_sh.write_text(MULTI_TEST_SH, encoding="utf-8")
        _make_executable(test_sh)

        solve_path = sol_dir / "solve.sh"
        solve_path.write_text(solve_sh, encoding="utf-8")
        _make_executable(solve_path)
        created[int(seat)] = task_dir
    return created
