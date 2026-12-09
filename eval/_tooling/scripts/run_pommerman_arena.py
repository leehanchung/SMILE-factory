#!/usr/bin/env python3
"""Host-side multi-agent Pommerman arena launcher (wrapper for `pommerman-arena`).

Usage:
    uv run --project eval/arenas/pommerman python eval/_tooling/scripts/run_pommerman_arena.py \\
      --seats simple,simple,random,random --mode team --seed 0 --out eval/_runs/pommerman_arena

    uv run --project eval/arenas/pommerman python eval/_tooling/scripts/run_pommerman_arena.py \\
      --seats bf:claude/claude-sonnet-4-5,bf:codex/gpt-5.4,bf:pi/vllm/qwen35-2b-base,simple \\
      --mode ffa --seed 7 --max-steps 60 --out eval/_runs/pommerman_arena
"""
from __future__ import annotations

from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ARENA_SRC = HERE.parents[1] / "arenas" / "pommerman" / "src"
if str(ARENA_SRC) not in sys.path:
    sys.path.insert(0, str(ARENA_SRC))

from pommerman_bench.environment.arena import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
