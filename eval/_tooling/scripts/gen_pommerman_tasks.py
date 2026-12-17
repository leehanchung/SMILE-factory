#!/usr/bin/env python3
"""Generate BenchFlow v0.6.5 (schema 1.3) task directories for the Pommerman benchmark.

Generates into `eval/benchmarks/pommerman/tasks/`:

  1. Track C (code-as-policy) tasks:
     - pommerman-trackc-random       (agent + copy vs random, random)
     - pommerman-trackc-simple       (agent + copy vs simple, simple)
     - pommerman-trackc-simple-coop  (agent + simple teammate vs simple, simple)

  2. Track A legacy demo task:
     - pommerman-tracka-demo         (short-horizon session-based CLI play)

  3. Track A referee-backed single-agent arena tasks (from pommerman_matrix.yaml):
     - pommerman-arena-single-ffa
     - pommerman-arena-single-team
     - pommerman-arena-single-team-radio
     Root in-container referee (`unix:/run/pommerman/referee.sock`), root-only
     state dir (`/var/lib/pommerman/state`), HMAC event chain + per-step
     checkpoints + `pommerman-verify` verifier + `solution/solve.sh` oracle.

  4. Multi-agent rendezvous arena seat tasks (`--only arena-multi` or `--match-spec`):
     - pommerman-arena-multi-<match_id>-seat-<0..3>
     Up to 4 per-seat BenchFlow tasks attached to a shared host TCP rendezvous
     server via `POMMERMAN_ADDR` and `POMMERMAN_TOKEN`, each with its own
     remote verifier writing `/logs/verifier/reward.txt` and `rubric.json`.

Usage:
    uv run --project eval/arenas/pommerman python eval/_tooling/scripts/gen_pommerman_tasks.py
    uv run --project eval/arenas/pommerman python eval/_tooling/scripts/gen_pommerman_tasks.py --only arena-single
    uv run --project eval/arenas/pommerman python eval/_tooling/scripts/gen_pommerman_tasks.py \\
      --only arena-multi --mode ffa --seed 7 --addr tcp:host.docker.internal:18765 --match-id demo4
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import stat
import sys
from typing import Any

HERE = Path(__file__).resolve().parent         # eval/_tooling/scripts
EVAL_ROOT = HERE.parents[1]                     # eval/
ARENA_DIR = EVAL_ROOT / "arenas" / "pommerman"  # eval/arenas/pommerman
if str(ARENA_DIR / "src") not in sys.path:
    sys.path.insert(0, str(ARENA_DIR / "src"))

from pommerman_bench.environment.taskgen import (  # noqa: E402
    copy_pkg_into_env,
    write_multi_arena_tasks,
    write_single_arena_task,
)
from pommerman_bench.environment.taskspec import (  # noqa: E402
    build_multi_match_spec,
    build_single_spec,
)


TRACK_C_VARIANTS = [
    {
        "id": "pommerman-trackc-random",
        "difficulty": "easy",
        "teammate": "self",
        "opponents": ["random", "random"],
        "description": "Your agent and a copy of it play 2v2 Team mode against two RandomAgent opponents.",
        "sealed_seeds": [100001, 100002, 100003, 100004, 100005, 100006, 100007, 100008, 100009, 100010],
        "try_budget": 20,
        "timeout_ms": 100,
        "max_steps": 800,
    },
    {
        "id": "pommerman-trackc-simple",
        "difficulty": "hard",
        "teammate": "self",
        "opponents": ["simple", "simple"],
        "description": "Your agent and a copy of it play 2v2 Team mode against two SimpleAgent opponents.",
        "sealed_seeds": [200001, 200002, 200003, 200004, 200005, 200006, 200007, 200008, 200009, 200010],
        "try_budget": 20,
        "timeout_ms": 100,
        "max_steps": 800,
    },
    {
        "id": "pommerman-trackc-simple-coop",
        "difficulty": "hard",
        "teammate": "simple",
        "opponents": ["simple", "simple"],
        "description": "Your agent paired with a fixed SimpleAgent teammate plays 2v2 Team mode against two SimpleAgent opponents.",
        "sealed_seeds": [300001, 300002, 300003, 300004, 300005, 300006, 300007, 300008, 300009, 300010],
        "try_budget": 20,
        "timeout_ms": 100,
        "max_steps": 800,
    },
]


TRACK_C_DOCKERFILE = """\
FROM python:3.12-slim

RUN pip install --no-cache-dir numpy pyyaml websockets

COPY pommerman_pkg /opt/pommerman_pkg
RUN pip install --no-cache-dir --no-deps /opt/pommerman_pkg

ENV POMMERMAN_ANCHOR_OPPONENTS="{opponents}"
ENV POMMERMAN_ANCHOR_TEAMMATE="{teammate}"
ENV POMMERMAN_TRY_BUDGET="{try_budget}"
ENV POMMERMAN_TRY_BUDGET_FILE="/app/.pommerman_try_budget.json"

WORKDIR /app
RUN mkdir -p /logs/verifier /logs/agent /logs/artifacts
"""


TRACK_C_TASK_MD = """\
---
schema_version: "1.3"
metadata:
  author_name: "pommerman_bench"
  difficulty: {difficulty}
  category: capability
  tags: ["pommerman", "track-c", "code-as-policy", "multi-agent"]
agent:
  timeout_sec: 900
verifier:
  timeout_sec: 300
environment:
  cpus: 2
  memory_mb: 2048
---
# {task_id}

## prompt

Write a Python Pommerman agent at `/app/agent.py` exposing `act(obs) -> int`.

### Match setup
- Mode: **Team (2018)** — 11x11 board, 2v2 (Team 0 = seats 0 & 2, Team 1 = seats 1 & 3), 9x9 partial view (`agent_view_size = 4`), max 800 steps.
- {description}
- Per-move time budget: **{timeout_ms} ms** wall-clock in a subprocess. Moves exceeding {timeout_ms} ms are replaced with `0` (Stop).

### Observation & Action API
`act(obs)` receives a dict containing:
- `board`: `11x11` uint8 numpy array (`0`=Passage, `1`=Rigid, `2`=Wood, `3`=Bomb, `4`=Flames, `5`=Fog, `6`=ExtraBomb, `7`=IncrRange, `8`=Kick, `10..13`=Agents 0..3)
- `bomb_blast_strength`, `bomb_life`, `bomb_moving_direction`, `flame_life`: `11x11` float64 numpy arrays
- `position`: `(row, col)` tuple; `ammo`: int; `blast_strength`: int; `can_kick`: bool
- `alive`: list of living agent tile IDs (`10..13`); `teammate`: `Item`; `enemies`: list of `Item`; `step_count`: int

Return an integer action in `{{0, 1, 2, 3, 4, 5}}`:
`0`=Stop, `1`=Up, `2`=Down, `3`=Left, `4`=Right, `5`=Bomb.

### Local engine & practice budget
`pommerman_bench` is pre-installed. You may import `pommerman_bench.core` (`PommermanEnv`, `GameState`, `forward`, `Item`, `Action`) for fast forward simulation / tree search.

Test `/app/agent.py` against the anchor opponents within your **{try_budget}-game practice budget** using:
```bash
pommerman-try --agent /app/agent.py --episodes 2
```

### Verification
After you finish, the verifier runs `/app/agent.py` in a sealed 2v2 tournament on held-out seeds (balancing Team 0 and Team 1 sides) at {timeout_ms} ms per move. Your reward is the win rate in `[0.0, 1.0]` (draws count as `0.5`).
"""


TRACK_C_TEST_SH = """\
#!/bin/bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
AGENT_PATH="${AGENT_PATH:-/app/agent.py}"
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
mkdir -p "$LOG_DIR"

python3 "$HERE/eval_submission.py" \\
    --agent "$AGENT_PATH" \\
    --spec "$HERE/tournament.json" \\
    --out-dir "$LOG_DIR" \\
    > "$LOG_DIR/reward.txt"

cat "$LOG_DIR/reward.txt" >&2
exit 0
"""


EVAL_SUBMISSION_PY = '''\
#!/usr/bin/env python3
"""Sealed Track C tournament verifier for BenchFlow.

Evaluates a submitted `/app/agent.py` on held-out seeds (swapping Team 0 and
Team 1 sides) under a measured 100 ms per-move subprocess budget and prints
the win rate in [0.0, 1.0] (draws = 0.5) to stdout.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from pommerman_bench.core import PommermanConfig
from pommerman_bench.metrics import aggregate_metrics
from pommerman_bench.runner import run_match, write_jsonl
from pommerman_bench.seats import make_seat


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True)
    parser.add_argument("--spec", required=True)
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args()

    agent_path = Path(args.agent)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not agent_path.exists():
        (out_dir / "summary.json").write_text(
            json.dumps({"error": f"Submission not found at {agent_path}", "reward": 0.0}, indent=2)
        )
        print("0.0000")
        return 0

    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    seeds = spec["sealed_seeds"]
    opponents = spec["opponents"]
    teammate = spec["teammate"]
    timeout_ms = int(spec.get("timeout_ms", 100))
    max_steps = int(spec.get("max_steps", 800))

    agent_spec = f"code:{agent_path}"
    teammate_spec = agent_spec if teammate == "self" else teammate
    config = PommermanConfig.from_mode("team", max_steps=max_steps)

    logs = []
    points = 0.0
    wins = 0
    draws = 0
    losses = 0

    try:
        for idx, seed in enumerate(seeds):
            on_team0 = idx % 2 == 0
            if on_team0:
                seat_specs = [agent_spec, opponents[0], teammate_spec, opponents[1]]
            else:
                seat_specs = [opponents[0], agent_spec, opponents[1], teammate_spec]

            seats = [make_seat(s, timeout_ms=timeout_ms) for s in seat_specs]
            try:
                log = run_match(seats, config, seed=int(seed), timeout_ms=timeout_ms)
            finally:
                for s in seats:
                    s.close()

            logs.append(log)
            outcome = log["outcome"]
            winners = set(outcome.get("winners", []))
            if outcome["result"] == "Tie":
                draws += 1
                points += 0.5
            elif (on_team0 and (0 in winners or 2 in winners)) or (
                not on_team0 and (1 in winners or 3 in winners)
            ):
                wins += 1
                points += 1.0
            else:
                losses += 1
    except Exception as exc:
        (out_dir / "summary.json").write_text(
            json.dumps({"error": f"{type(exc).__name__}: {exc}", "reward": 0.0}, indent=2)
        )
        print("0.0000")
        return 0

    reward = points / len(seeds) if seeds else 0.0
    write_jsonl(out_dir / "tournament.jsonl", logs)
    summary = {
        "task_id": spec["id"],
        "games": len(seeds),
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "reward": round(reward, 6),
        "metrics": aggregate_metrics(logs),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\\n", encoding="utf-8")
    print(f"{reward:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


TRACK_A_DOCKERFILE = """\
FROM python:3.12-slim

RUN pip install --no-cache-dir numpy pyyaml websockets

COPY pommerman_pkg /opt/pommerman_pkg
RUN pip install --no-cache-dir --no-deps /opt/pommerman_pkg

WORKDIR /app
RUN mkdir -p /logs/verifier /logs/agent /logs/artifacts
RUN pommerman-play init --mode team --seed 42 --max-steps 40 --others random,simple,random
"""


TRACK_A_TASK_MD = """\
---
schema_version: "1.3"
metadata:
  author_name: "pommerman_bench"
  difficulty: medium
  category: capability
  tags: ["pommerman", "track-a", "turn-based", "multi-agent"]
agent:
  timeout_sec: 600
verifier:
  timeout_sec: 60
environment:
  cpus: 1
  memory_mb: 2048
---
# pommerman-tracka-demo

## prompt

Play one short-horizon (max 40 steps) 2v2 Team Pommerman game step-by-step as **Seat 0** using the `pommerman-play` CLI. Your teammate (Seat 2) is `SimpleAgent`; opponents (Seats 1 & 3) are `RandomAgent`.

### How to play
1. Inspect your current observation:
   ```bash
   pommerman-play obs
   ```
2. Submit your action for the current step (`0`=Stop, `1`=Up, `2`=Down, `3`=Left, `4`=Right, `5`=Bomb):
   ```bash
   pommerman-play act <0-5>
   ```
   Each `act` advances the game by one step and prints the next observation (or `GAME_OVER` when the match ends).
3. Keep playing until `pommerman-play status` reports `"done": true` and the final replay log is written to `/logs/artifacts/tracka_game.jsonl`.

### Scoring
- Team 0 win: `1.0`
- Draw (e.g., max steps reached): `0.5`
- Loss or incomplete game: `0.0`
"""


TRACK_A_TEST_SH = """\
#!/bin/bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
LOG_PATH="${TRACKA_LOG_PATH:-/logs/artifacts/tracka_game.jsonl}"
LOG_DIR="${VERIFIER_LOG_DIR:-/logs/verifier}"
mkdir -p "$LOG_DIR"

python3 "$HERE/score_tracka.py" "$LOG_PATH" > "$LOG_DIR/reward.txt"
cat "$LOG_DIR/reward.txt" >&2
exit 0
"""


SCORE_TRACKA_PY = '''\
#!/usr/bin/env python3
"""Score a completed Track A turn-based Pommerman replay log."""
import json
from pathlib import Path
import sys

from pommerman_bench.runner import replay_game


def main() -> int:
    log_path = Path(sys.argv[1])
    if not log_path.exists():
        print("0.0000")
        return 0
    lines = [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        print("0.0000")
        return 0
    game_log = json.loads(lines[-1])
    try:
        replay_game(game_log, verify_digests=True)
    except Exception:
        print("0.0000")
        return 0

    outcome = game_log.get("outcome", {})
    if outcome.get("result") == "Tie":
        print("0.5000")
    elif 0 in outcome.get("winners", []) or 2 in outcome.get("winners", []):
        print("1.0000")
    else:
        print("0.0000")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def generate_track_c(bench_root: Path) -> list[Path]:
    created: list[Path] = []
    for var in TRACK_C_VARIANTS:
        task_dir = bench_root / var["id"]
        if task_dir.exists():
            shutil.rmtree(task_dir)
        env_dir = task_dir / "environment"
        ver_dir = task_dir / "verifier"
        env_dir.mkdir(parents=True)
        ver_dir.mkdir(parents=True)

        copy_pkg_into_env(env_dir, arena_dir=ARENA_DIR)
        (env_dir / "Dockerfile").write_text(
            TRACK_C_DOCKERFILE.format(
                opponents=",".join(var["opponents"]),
                teammate=var["teammate"],
                try_budget=var["try_budget"],
            ),
            encoding="utf-8",
        )
        (task_dir / "task.md").write_text(
            TRACK_C_TASK_MD.format(
                task_id=var["id"],
                difficulty=var["difficulty"],
                description=var["description"],
                timeout_ms=var["timeout_ms"],
                try_budget=var["try_budget"],
            ),
            encoding="utf-8",
        )

        test_sh = ver_dir / "test.sh"
        test_sh.write_text(TRACK_C_TEST_SH, encoding="utf-8")
        _make_executable(test_sh)

        eval_py = ver_dir / "eval_submission.py"
        eval_py.write_text(EVAL_SUBMISSION_PY, encoding="utf-8")
        _make_executable(eval_py)

        (ver_dir / "tournament.json").write_text(
            json.dumps(var, indent=2) + "\n", encoding="utf-8"
        )
        created.append(task_dir)
    return created


def generate_track_a(bench_root: Path) -> Path:
    task_dir = bench_root / "pommerman-tracka-demo"
    if task_dir.exists():
        shutil.rmtree(task_dir)
    env_dir = task_dir / "environment"
    ver_dir = task_dir / "verifier"
    env_dir.mkdir(parents=True)
    ver_dir.mkdir(parents=True)

    copy_pkg_into_env(env_dir, arena_dir=ARENA_DIR)
    (env_dir / "Dockerfile").write_text(TRACK_A_DOCKERFILE, encoding="utf-8")
    (task_dir / "task.md").write_text(TRACK_A_TASK_MD, encoding="utf-8")

    test_sh = ver_dir / "test.sh"
    test_sh.write_text(TRACK_A_TEST_SH, encoding="utf-8")
    _make_executable(test_sh)

    score_py = ver_dir / "score_tracka.py"
    score_py.write_text(SCORE_TRACKA_PY, encoding="utf-8")
    _make_executable(score_py)

    return task_dir


def generate_arena_single(
    bench_root: Path,
    *,
    matrix_path: Path = HERE / "pommerman_matrix.yaml",
    full: bool = False,
) -> list[Path]:
    import yaml

    rows: list[dict[str, Any]] = []
    if matrix_path.exists():
        data = yaml.safe_load(matrix_path.read_text(encoding="utf-8")) or {}
        rows = list(data.get("full" if full else "lean") or [])
    if not rows:
        rows = [
            {"id": "pommerman-arena-single-ffa", "mode": "ffa", "seat": 0, "seed": 101, "max_steps": 40, "difficulty": "medium"},
            {"id": "pommerman-arena-single-team", "mode": "team", "seat": 0, "seed": 102, "max_steps": 40, "difficulty": "medium"},
            {"id": "pommerman-arena-single-team-radio", "mode": "team_radio", "seat": 0, "seed": 103, "max_steps": 40, "difficulty": "hard"},
        ]

    created: list[Path] = []
    for row in rows:
        spec = build_single_spec(
            task_id=row["id"],
            mode=row["mode"],
            seat=int(row.get("seat", 0)),
            seed=int(row.get("seed", 0)),
            max_steps=int(row.get("max_steps", 40)),
            opponents=row.get("opponents"),
            simulate=bool(row.get("simulate", False)),
        )
        created.append(
            write_single_arena_task(
                bench_root,
                spec,
                difficulty=str(row.get("difficulty", "medium")),
                arena_dir=ARENA_DIR,
            )
        )
    return created


def generate_arena_multi(
    bench_root: Path,
    *,
    match_spec: dict[str, Any],
    addr: str,
) -> list[Path]:
    created_map = write_multi_arena_tasks(
        bench_root,
        match_spec,
        addr=addr,
        arena_dir=ARENA_DIR,
    )
    return [created_map[s] for s in sorted(created_map)]


def generate_all(
    out_root: Path = EVAL_ROOT,
    only: str = "all",
    *,
    matrix_path: Path = HERE / "pommerman_matrix.yaml",
    full: bool = False,
    match_spec: dict[str, Any] | None = None,
    addr: str = "tcp:host.docker.internal:18765",
) -> list[Path]:
    bench_root = out_root / "benchmarks" / "pommerman" / "tasks"
    bench_root.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    if only in ("all", "trackc"):
        created.extend(generate_track_c(bench_root))
    if only in ("all", "tracka"):
        created.append(generate_track_a(bench_root))
    if only in ("all", "arena-single"):
        created.extend(generate_arena_single(bench_root, matrix_path=matrix_path, full=full))
    if only == "arena-multi":
        spec = match_spec or build_multi_match_spec(
            match_id="demo4",
            mode="ffa",
            seed=0,
            max_steps=60,
            external_seats=[0, 1, 2, 3],
        )
        created.extend(generate_arena_multi(bench_root, match_spec=spec, addr=addr))
    return created


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate BenchFlow tasks for Pommerman.")
    parser.add_argument("--out", type=Path, default=EVAL_ROOT)
    parser.add_argument(
        "--only",
        choices=["all", "trackc", "tracka", "arena-single", "arena-multi"],
        default="all",
    )
    parser.add_argument("--matrix", type=Path, default=HERE / "pommerman_matrix.yaml")
    parser.add_argument("--full", action="store_true", help="Use full matrix for arena-single.")
    # Options for --only arena-multi
    parser.add_argument("--match-spec", type=Path, default=None, help="Existing multi-agent match spec JSON.")
    parser.add_argument("--match-id", default="demo4")
    parser.add_argument("--mode", default="ffa", choices=["ffa", "team", "team_radio"])
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-steps", type=int, default=60)
    parser.add_argument("--step-timeout-s", type=float, default=90.0)
    parser.add_argument("--external-seats", default="0,1,2,3")
    parser.add_argument("--addr", default="tcp:host.docker.internal:18765")
    parser.add_argument("--write-match-spec", type=Path, default=None, help="Optional path to save generated match spec JSON.")
    args = parser.parse_args(argv)

    match_spec: dict[str, Any] | None = None
    if args.only == "arena-multi":
        if args.match_spec is not None:
            match_spec = json.loads(args.match_spec.read_text(encoding="utf-8"))
        else:
            ext = [int(x.strip()) for x in args.external_seats.split(",") if x.strip()]
            match_spec = build_multi_match_spec(
                match_id=args.match_id,
                mode=args.mode,
                seed=args.seed,
                max_steps=args.max_steps,
                external_seats=ext,
                step_timeout_s=args.step_timeout_s,
            )
        if args.write_match_spec is not None:
            args.write_match_spec.parent.mkdir(parents=True, exist_ok=True)
            args.write_match_spec.write_text(
                json.dumps(match_spec, indent=2) + "\n", encoding="utf-8"
            )

    created = generate_all(
        args.out,
        only=args.only,
        matrix_path=args.matrix,
        full=args.full,
        match_spec=match_spec,
        addr=args.addr,
    )
    print(f"Generated {len(created)} Pommerman BenchFlow task(s):")
    for p in created:
        print(f"  - {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
