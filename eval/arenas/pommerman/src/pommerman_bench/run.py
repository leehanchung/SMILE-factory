"""Match runner CLI: python3 -m pommerman_bench.run --seats ... --mode team --seed 0 --episodes N --out ..."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

from .core import PommermanConfig
from .metrics import aggregate_metrics
from .runner import run_match_with_traces, write_jsonl
from .seats import LLMSeat, load_match_config, make_seat
from .traces import save_match_archive


def _format_summary(agg: dict[str, Any], mode: str) -> str:
    lines = [
        f"Mode: {mode} | Episodes: {agg['episodes']} | Mean steps: {agg.get('mean_steps', 0.0):.1f}",
        "Seat Metrics:",
    ]
    for s in agg["per_seat"]:
        lines.append(
            f"  Seat {s['seat_id']} ({s['spec']}): "
            f"W={s['wins']} D={s['draws']} L={s['losses']} rate={s['win_rate']:.2f} | "
            f"self_kill={s['self_kill_rate']:.2f} ({s['self_kills']}/{s['deaths']}) | "
            f"danger={s['danger_cell_occupancy']:.3f} | timeouts={s['timeouts']}"
            + (
                f" | tokens={s['prompt_tokens']}+{s['completion_tokens']} cost=${s['cost_usd']:.5f}"
                if (s["prompt_tokens"] or s["completion_tokens"])
                else ""
            )
        )
    if agg["teams"]:
        lines.append("Team Metrics:")
        for tname, t in agg["teams"].items():
            lines.append(
                f"  {tname} seats={t['seats']}: W={t['wins']} D={t['draws']} L={t['losses']} "
                f"rate={t['win_rate']:.2f} | self_kill={t['self_kill_rate']:.2f} | "
                f"danger={t['danger_cell_occupancy']:.3f}"
            )
    overall = agg["overall"]
    lines.append(
        f"Overall: deaths={overall['deaths']} self_kill_rate={overall['self_kill_rate']:.2f} "
        f"danger_cell_occupancy={overall['danger_cell_occupancy']:.3f}"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Pommerman matches and log JSONL replays.")
    parser.add_argument("--config", help="Optional YAML/JSON match config file")
    parser.add_argument(
        "--seats",
        help=(
            "Comma-separated 4 seat specs "
            "(e.g. simple,simple,random,random or llm:openai/gpt-4o-mini,agy:gemini-2.5-pro,claude:claude-sonnet-4-5,simple)"
        ),
    )
    parser.add_argument("--mode", default=None, choices=["ffa", "team", "team_radio"])
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--episodes", type=int, default=None)
    parser.add_argument("--max-steps", type=int, default=None)
    parser.add_argument("--timeout-ms", type=int, default=None)
    parser.add_argument(
        "--llm-timeout-s",
        type=float,
        default=None,
        help="Per-turn timeout in seconds for llm:/agy:/claude: seats (default: 60.0).",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="Max seats queried concurrently per turn (default: 4).",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=None,
        help="Max retries for LLM seats on parse/transient failure (default: 0).",
    )
    parser.add_argument("--obs-encoding", choices=["ascii", "json"], default=None)
    parser.add_argument("--out", help="Output JSONL path")
    parser.add_argument(
        "--trace-dir",
        help="Directory to write full match archive(s) (match_trace.json, agents/seat_*.jsonl, optional replay.html).",
    )
    parser.add_argument(
        "--replay",
        action="store_true",
        help="Render standalone interactive replay.html for each match.",
    )
    parser.add_argument(
        "--skip-if-no-key",
        action="store_true",
        help="Exit 0 cleanly with a notice if an LLM/CLI seat lacks credentials.",
    )
    args = parser.parse_args(argv)

    cfg_file: dict[str, Any] = load_match_config(args.config) if args.config else {}

    seats_raw = args.seats or cfg_file.get("seats")
    if isinstance(seats_raw, str):
        seat_specs = [s.strip() for s in seats_raw.split(",") if s.strip()]
    elif isinstance(seats_raw, list):
        seat_specs = [str(s).strip() for s in seats_raw]
    else:
        seat_specs = ["simple", "simple", "random", "random"]

    if len(seat_specs) != 4:
        parser.error(f"Expected 4 seats, got {len(seat_specs)}: {seat_specs}")

    mode = args.mode or cfg_file.get("mode", "team")
    seed = args.seed if args.seed is not None else int(cfg_file.get("seed", 0))
    episodes = args.episodes if args.episodes is not None else int(cfg_file.get("episodes", 1))
    max_steps = args.max_steps if args.max_steps is not None else cfg_file.get("max_steps")
    timeout_ms = (
        args.timeout_ms if args.timeout_ms is not None else int(cfg_file.get("timeout_ms", 100))
    )
    llm_timeout_s = (
        args.llm_timeout_s
        if args.llm_timeout_s is not None
        else float(cfg_file.get("llm_timeout_s", 60.0))
    )
    concurrency = (
        args.concurrency if args.concurrency is not None else int(cfg_file.get("concurrency", 4))
    )
    max_retries = (
        args.max_retries if args.max_retries is not None else int(cfg_file.get("max_retries", 0))
    )
    obs_encoding = args.obs_encoding or cfg_file.get("obs_encoding", "ascii")
    out_path = args.out or cfg_file.get("out")
    trace_dir = args.trace_dir or cfg_file.get("trace_dir")
    render_replay = bool(args.replay or cfg_file.get("replay", False))

    overrides: dict[str, Any] = {}
    if max_steps is not None:
        overrides["max_steps"] = int(max_steps)
    env_cfg = PommermanConfig.from_mode(mode, **overrides)

    seats = [
        make_seat(
            spec,
            timeout_ms=timeout_ms,
            obs_encoding=obs_encoding,
            llm_timeout_s=llm_timeout_s,
            max_retries=max_retries,
        )
        for spec in seat_specs
    ]

    for seat in seats:
        if isinstance(seat, LLMSeat) and not seat.has_credentials():
            msg = f"SKIP: {seat.spec} has no credentials/CLI available in environment."
            for s in seats:
                s.close()
            if args.skip_if_no_key:
                print(msg)
                return 0
            print(msg, file=sys.stderr)
            return 2

    logs = []
    all_traces = []
    try:
        for ep in range(episodes):
            ep_seed = seed + ep
            ep_dir: Path | None = None
            ep_match_id = f"{mode}_seed{ep_seed}"
            if trace_dir:
                base = Path(trace_dir)
                ep_dir = base if episodes == 1 else base / f"match_{ep:03d}_{ep_match_id}"
            game_log, agent_traces = run_match_with_traces(
                seats=seats,
                config=env_cfg,
                seed=ep_seed,
                timeout_ms=timeout_ms,
                concurrency=concurrency,
                trace_dir=ep_dir,
                match_id=ep_match_id,
                render_replay=render_replay,
            )
            logs.append(game_log)
            all_traces.append(agent_traces)
            if ep_dir:
                print(f"Saved match archive to {ep_dir}")
    finally:
        for seat in seats:
            seat.close()

    if out_path:
        write_jsonl(out_path, logs)
        print(f"Wrote {len(logs)} game(s) to {out_path}")
        if render_replay and not trace_dir and logs:
            from .replay import write_replay_html

            out_p = Path(out_path)
            replay_p = out_p.with_suffix(".html")
            write_replay_html(
                logs[0],
                replay_p,
                agent_traces=all_traces[0] if all_traces else None,
                match_id=out_p.stem,
            )
            print(f"Wrote replay viewer to {replay_p}")

    agg = aggregate_metrics(logs)
    print(_format_summary(agg, mode))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
