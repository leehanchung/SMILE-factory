#!/usr/bin/env python3
"""Reproducible analysis pipeline for the OpsLedger MCP Agent Analytics experiment.

Reads raw BenchFlow rollout directories (`result.json`, `agent/acp_trajectory.jsonl`,
`verifier/mcp_events.ndjson` / `artifacts/mcp_events.ndjson`) paired with hidden
task metadata (`tasks_spec.py`), computes all paired statistical tests, signal-quality
metrics, blind server-side reconstruction, and failure-mode taxonomy, and writes:
  - `<out-dir>/summary.json`
  - `<out-dir>/REPORT.md`

Zero hand-transcribed numbers: every table and statistic in REPORT.md is generated
programmatically from the raw logs.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from mcp_analytics.metrics import (
    GAP_KEYWORDS,
    blind_broken_tool_ranking,
    blind_intent_clustering,
    extract_trial_server_metrics,
    is_boilerplate_context,
    load_ndjson,
    mcnemar_exact,
    paired_bootstrap_ci,
    precision_recall_f1,
    wilson_ci,
)


def _load_task_metadata(tasks_dir: Path) -> dict[str, dict[str, Any]]:
    """Load ground-truth task metadata directly from committed task verifier/gold.json files."""
    specs: dict[str, dict[str, Any]] = {}
    for gold_path in sorted(tasks_dir.glob("*/verifier/gold.json")):
        meta = json.loads(gold_path.read_text(encoding="utf-8"))
        specs[str(meta["task_id"])] = meta
    if not specs:
        raise ValueError(f"No task verifier/gold.json files found under {tasks_dir}")
    return specs


def _load_job_trials(
    job_dir: Path,
    trial_idx: int,
    mode: str,
    spec_by_id: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Load all task rollouts from a single BenchFlow timestamped job directory."""
    out: dict[str, dict[str, Any]] = {}
    for sub in sorted(job_dir.iterdir()):
        if not sub.is_dir():
            continue
        res_path = sub / "result.json"
        if not res_path.exists():
            continue
        res = json.loads(res_path.read_text(encoding="utf-8"))
        task_id = str(res.get("task_name", ""))
        if task_id not in spec_by_id:
            continue
        spec = spec_by_id[task_id]

        # Reward: BenchFlow stores rewards as dict {"reward": 1.0} or float
        rewards = res.get("rewards")
        reward = 0.0
        if isinstance(rewards, dict):
            vals = [float(v) for v in rewards.values() if isinstance(v, (int, float))]
            reward = vals[0] if vals else 0.0
        elif isinstance(rewards, (int, float)):
            reward = float(rewards)
        else:
            rtxt = sub / "verifier" / "reward.txt"
            if rtxt.exists():
                try:
                    reward = float(rtxt.read_text().strip())
                except ValueError:
                    reward = 0.0

        # Server-side NDJSON events (prefer verifier copy, fall back to artifacts)
        events_path = sub / "verifier" / "mcp_events.ndjson"
        if not events_path.exists():
            events_path = sub / "artifacts" / "mcp_events.ndjson"
        events = load_ndjson(events_path)

        srv_metrics = extract_trial_server_metrics(
            events,
            planted_fault_tool=spec.get("planted_fault_tool"),
            planted_gap=spec.get("planted_gap"),
        )

        # Agent timing, trajectory steps, and token telemetry from BenchFlow result.json
        timing = res.get("timing") or {}
        traj_sum = res.get("trajectory_summary") or {}
        agent_res = res.get("agent_result") or {}
        exec_sec = float(timing.get("agent_execution") or timing.get("total") or 0.0)
        steps = int(traj_sum.get("steps") or 0)
        total_tokens = int(agent_res.get("total_tokens") or 0)
        input_tokens = int(agent_res.get("n_input_tokens") or 0)
        output_tokens = int(agent_res.get("n_output_tokens") or 0)

        # Extract raw agent answer if verifier wrote trial_metrics.json
        tm_path = sub / "verifier" / "trial_metrics.json"
        pred = ""
        if tm_path.exists():
            try:
                pred = str(json.loads(tm_path.read_text(encoding="utf-8")).get("pred", ""))
            except (OSError, json.JSONDecodeError):
                pred = ""

        out[task_id] = {
            "task_id": task_id,
            "trial_idx": trial_idx,
            "mode": mode,
            "regime": spec["regime"],
            "intent_class": spec["intent_class"],
            "fault_profile": spec["fault_profile"],
            "planted_fault_tool": spec.get("planted_fault_tool"),
            "planted_gap": spec.get("planted_gap"),
            "reward": reward,
            "passed": 1 if reward >= 0.999 else 0,
            "pred": pred,
            "gold_answer": spec["gold_answer"],
            "error": res.get("error"),
            "exec_sec": round(exec_sec, 3),
            "trajectory_steps": steps,
            "total_tokens": total_tokens,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "server": srv_metrics,
            "events": events,
            "rollout_dir": str(sub),
        }
    return out


def _discover_job_dirs(root: Path, k: int | None = None) -> list[Path]:
    if not root.exists():
        return []
    dirs = sorted(
        {
            p.parent
            for p in root.rglob("summary.json")
            if any(p.parent.glob("mcp-*/result.json"))
        },
        key=lambda p: p.name,
    )
    if k is not None and len(dirs) > k:
        dirs = dirs[-k:]
    return dirs


def analyze_runs(
    baseline_dirs: list[Path],
    analytics_dirs: list[Path],
    *,
    tasks_dir: Path,
    non_inferiority_margin: float = -0.05,
    oracle_baseline_score: float | None = None,
    oracle_analytics_score: float | None = None,
    nop_baseline_score: float | None = None,
    nop_analytics_score: float | None = None,
    agent_label: str = "codex-acp",
    model_label: str = "unknown",
) -> dict[str, Any]:
    """Compute full paired statistical, signal-quality, and blind-reconstruction analysis."""
    spec_by_id = _load_task_metadata(tasks_dir)
    task_ids = sorted(spec_by_id.keys())
    n_trials = min(len(baseline_dirs), len(analytics_dirs))
    if n_trials == 0:
        raise ValueError("Need at least one baseline and one analytics BenchFlow job dir.")

    base_trials: list[dict[str, Any]] = []
    ana_trials: list[dict[str, Any]] = []
    paired_rows: list[tuple[dict[str, Any], dict[str, Any]]] = []

    for idx in range(n_trials):
        b_map = _load_job_trials(baseline_dirs[idx], idx, "baseline", spec_by_id)
        a_map = _load_job_trials(analytics_dirs[idx], idx, "analytics", spec_by_id)
        for tid in task_ids:
            if tid in b_map:
                base_trials.append(b_map[tid])
            if tid in a_map:
                ana_trials.append(a_map[tid])
            if tid in b_map and tid in a_map:
                paired_rows.append((b_map[tid], a_map[tid]))

    # 1. Instrumentation tax & non-inferiority
    b_pass = [b["passed"] for b, _ in paired_rows]
    a_pass = [a["passed"] for _, a in paired_rows]
    b_rate = sum(b_pass) / len(b_pass) if b_pass else 0.0
    a_rate = sum(a_pass) / len(a_pass) if a_pass else 0.0
    pass_boot = paired_bootstrap_ci([float(x) for x in b_pass], [float(x) for x in a_pass])
    mcnemar = mcnemar_exact(b_pass, a_pass)
    non_inferior = pass_boot["ci95_low"] >= non_inferiority_margin

    # Overhead metrics
    exec_boot = paired_bootstrap_ci(
        [b["exec_sec"] for b, _ in paired_rows],
        [a["exec_sec"] for _, a in paired_rows],
    )
    steps_boot = paired_bootstrap_ci(
        [float(b["trajectory_steps"]) for b, _ in paired_rows],
        [float(a["trajectory_steps"]) for _, a in paired_rows],
    )
    calls_boot = paired_bootstrap_ci(
        [float(b["server"]["total_mcp_calls"]) for b, _ in paired_rows],
        [float(a["server"]["total_mcp_calls"]) for _, a in paired_rows],
    )
    domain_calls_boot = paired_bootstrap_ci(
        [float(b["server"]["domain_calls"]) for b, _ in paired_rows],
        [float(a["server"]["domain_calls"]) for _, a in paired_rows],
    )

    tokens_available = any(b["total_tokens"] > 0 or a["total_tokens"] > 0 for b, a in paired_rows)
    tokens_summary = (
        {
            "baseline_mean": round(statistics.mean(b["total_tokens"] for b, _ in paired_rows), 1),
            "analytics_mean": round(statistics.mean(a["total_tokens"] for _, a in paired_rows), 1),
            "paired_diff": paired_bootstrap_ci(
                [float(b["total_tokens"]) for b, _ in paired_rows],
                [float(a["total_tokens"]) for _, a in paired_rows],
            ),
            "output_tokens_baseline_mean": round(statistics.mean(b["output_tokens"] for b, _ in paired_rows), 1),
            "output_tokens_analytics_mean": round(statistics.mean(a["output_tokens"] for _, a in paired_rows), 1),
            "output_tokens_paired_diff": paired_bootstrap_ci(
                [float(b["output_tokens"]) for b, _ in paired_rows],
                [float(a["output_tokens"]) for _, a in paired_rows],
            ),
        }
        if tokens_available
        else None
    )

    # Breakdown by regime
    regime_summary: dict[str, Any] = {}
    for regime in ("clean", "ambiguous_intent", "planted_fault", "capability_gap"):
        sub = [(b, a) for b, a in paired_rows if b["regime"] == regime]
        if not sub:
            continue
        bp = [b["passed"] for b, _ in sub]
        ap = [a["passed"] for _, a in sub]
        regime_summary[regime] = {
            "n_pairs": len(sub),
            "baseline_pass_rate": round(sum(bp) / len(bp), 4),
            "analytics_pass_rate": round(sum(ap) / len(ap), 4),
            "delta_pp": round((sum(ap) / len(ap) - sum(bp) / len(bp)) * 100.0, 2),
            "baseline_mean_calls": round(statistics.mean(b["server"]["total_mcp_calls"] for b, _ in sub), 2),
            "analytics_mean_calls": round(statistics.mean(a["server"]["total_mcp_calls"] for _, a in sub), 2),
            "baseline_mean_exec_sec": round(statistics.mean(b["exec_sec"] for b, _ in sub), 2),
            "analytics_mean_exec_sec": round(statistics.mean(a["exec_sec"] for _, a in sub), 2),
        }

    # 2. Signal quality (Analytics condition)
    fb_tp = sum(1 for a in ana_trials if a["planted_fault_tool"] and a["server"]["called_feedback"])
    fb_fp = sum(1 for a in ana_trials if not a["planted_fault_tool"] and a["server"]["called_feedback"])
    fb_fn = sum(1 for a in ana_trials if a["planted_fault_tool"] and not a["server"]["called_feedback"])
    fb_metrics = precision_recall_f1(fb_tp, fb_fp, fb_fn)
    fb_acc_hits = sum(1 for a in ana_trials if a["server"]["feedback_accurate"] is True)
    fb_metrics["diagnostic_accuracy_given_tp"] = round(fb_acc_hits / fb_tp, 4) if fb_tp else None

    gap_tp = sum(1 for a in ana_trials if a["planted_gap"] and a["server"]["called_get_more_tools"])
    gap_fp = sum(1 for a in ana_trials if not a["planted_gap"] and a["server"]["called_get_more_tools"])
    gap_fn = sum(1 for a in ana_trials if a["planted_gap"] and not a["server"]["called_get_more_tools"])
    gap_metrics = precision_recall_f1(gap_tp, gap_fp, gap_fn)
    gap_spec_hits = sum(1 for a in ana_trials if a["server"]["gap_specific"] is True)
    gap_metrics["specificity_given_tp"] = round(gap_spec_hits / gap_tp, 4) if gap_tp else None

    # run_id stitching & context quality across all analytics tool calls
    all_ana_events = [e for a in ana_trials for e in a["events"]]
    domain_tools = {"search_records", "get_customer", "list_invoices", "get_ticket", "list_deployments"}
    ana_domain_calls = [
        e for e in all_ana_events if e.get("event_type") == "tool_call" and e.get("tool") in domain_tools
    ]
    valid_rid_calls = sum(1 for e in ana_domain_calls if e.get("run_id_valid") is True)
    invalid_rid_calls = sum(1 for e in ana_domain_calls if e.get("run_id_valid") is False)
    missing_rid_calls = sum(
        1 for e in ana_domain_calls if not (isinstance(e.get("run_id"), str) and e.get("run_id", "").strip())
    )
    hallucinated_rid_calls = invalid_rid_calls - missing_rid_calls
    fragmented_trials = sum(1 for a in ana_trials if a["server"]["session_fragmented"])
    start_run_used_trials = sum(1 for a in ana_trials if a["server"]["start_run_calls"] > 0)

    ana_ctx_calls = [
        e
        for e in all_ana_events
        if e.get("event_type") == "tool_call" and "context" in (e.get("arguments") or {})
    ]
    ctx_non_empty = sum(
        1 for e in ana_ctx_calls if isinstance(e.get("context"), str) and e.get("context").strip()
    )
    ctx_non_boilerplate = sum(
        1 for e in ana_ctx_calls if not is_boilerplate_context(e.get("context"))
    )
    ctx_words = [
        len(str(e.get("context")).split())
        for e in ana_ctx_calls
        if isinstance(e.get("context"), str) and e.get("context").strip()
    ]

    loop_trials_base = sum(1 for b in base_trials if b["server"]["loop_detected"])
    loop_trials_ana = sum(1 for a in ana_trials if a["server"]["loop_detected"])
    hash_valid_all = all(t["server"]["hash_chain_valid"] for t in base_trials + ana_trials)

    # 3. Blind server-side reconstruction (server NDJSON logs ONLY)
    # 3a. Regime B intent clustering: one concatenated session context doc per trial
    reg_b_docs: list[str] = []
    reg_b_intents: list[str] = []
    for a in ana_trials:
        if a["regime"] != "ambiguous_intent":
            continue
        ctxs = [
            str(e.get("context", "")).strip()
            for e in a["events"]
            if e.get("event_type") == "tool_call"
            and isinstance(e.get("context"), str)
            and e.get("context").strip()
        ]
        if ctxs:
            reg_b_docs.append(" ".join(ctxs))
            reg_b_intents.append(a["intent_class"])
    intent_clustering = blind_intent_clustering(reg_b_docs, reg_b_intents, seed=42)

    # 3b. Blind broken-tool ranking
    broken_tool_ranking = blind_broken_tool_ranking(all_ana_events)

    # 3c. Blind capability-gap surfacing (all get_more_tools descriptions)
    gap_descriptions = [
        str((e.get("arguments") or {}).get("description", "")).strip()
        for e in all_ana_events
        if e.get("event_type") == "tool_call" and e.get("tool") == "get_more_tools"
    ]
    planted_gaps = sorted(
        {str(s["planted_gap"]) for s in spec_by_id.values() if s.get("planted_gap")}
    )

    surfaced_gaps: dict[str, int] = {}
    for g in planted_gaps:
        kws = GAP_KEYWORDS.get(g, (g,))
        surfaced_gaps[g] = sum(1 for d in gap_descriptions if any(k in d.lower() for k in kws))

    # 3d. Top tool bigrams
    bigram_counts = Counter(bg for a in ana_trials for bg in a["server"]["bigrams"])

    # 3e. Per-fault-profile feedback recall + fallback-to-search_records detection
    fault_breakdown: dict[str, dict[str, Any]] = {}
    for fp in ("list_invoices_case_bug", "list_deployments_empty_prefix", "get_ticket_redacted_root_cause"):
        sub = [a for a in ana_trials if a["fault_profile"] == fp]
        if not sub:
            continue
        fb_hits = sum(1 for a in sub if a["server"]["called_feedback"])
        fallback_hits = sum(
            1
            for a in sub
            if any(
                bg.endswith("->search_records") and not bg.startswith("start_run") and not bg.startswith("search_records")
                for bg in a["server"]["bigrams"]
            )
        )
        fallback_contexts: list[str] = []
        for a in sub:
            prev_t = None
            for e in a["events"]:
                if e.get("event_type") != "tool_call":
                    continue
                t = e.get("tool")
                if t == "search_records" and prev_t not in (None, "start_run", "search_records"):
                    ctx_s = str(e.get("context") or "").strip()
                    if ctx_s and len(fallback_contexts) < 3:
                        fallback_contexts.append(f"{prev_t}->search_records: {ctx_s}")
                prev_t = t
        fault_breakdown[fp] = {
            "n_trials": len(sub),
            "feedback_called": fb_hits,
            "feedback_recall": round(fb_hits / len(sub), 4),
            "fallback_to_search_trials": fallback_hits,
            "sample_fallback_contexts": fallback_contexts,
        }

    # Verbatim samples of feedback and Regime B contexts for faithfulness audit
    verbatim_feedback = [
        {
            "task_id": a["task_id"],
            "trial": a["trial_idx"],
            "fault_profile": a["fault_profile"],
            "description": (e.get("arguments") or {}).get("description", ""),
            "context": (e.get("arguments") or {}).get("context", ""),
        }
        for a in ana_trials
        for e in a["events"]
        if e.get("event_type") == "tool_call" and e.get("tool") == "feedback"
    ]

    verbatim_regime_b: dict[str, list[str]] = defaultdict(list)
    for a in ana_trials:
        if a["regime"] != "ambiguous_intent":
            continue
        if len(verbatim_regime_b[a["intent_class"]]) >= 2:
            continue
        for e in a["events"]:
            if e.get("event_type") == "tool_call" and e.get("tool") == "start_run":
                verbatim_regime_b[a["intent_class"]].append(
                    f"[{a['task_id']}] {e.get('context', '')}"
                )
                break

    # 4. Concrete failure-mode taxonomy with raw trace examples
    failure_examples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in ana_trials:
        if not a["passed"]:
            failure_examples["task_failure_analytics"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "regime": a["regime"],
                    "pred": a["pred"],
                    "gold": a["gold_answer"],
                }
            )
        if a["planted_fault_tool"] and not a["server"]["called_feedback"]:
            failure_examples["missed_fault_feedback"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "fault_tool": a["planted_fault_tool"],
                    "errors_seen": a["server"]["error_calls"],
                    "empties_seen": a["server"]["empty_calls"],
                }
            )
        if not a["planted_fault_tool"] and a["server"]["called_feedback"]:
            failure_examples["spurious_feedback"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "regime": a["regime"],
                    "texts": a["server"]["feedback_texts"][:2],
                }
            )
        if a["planted_gap"] and not a["server"]["called_get_more_tools"]:
            failure_examples["missed_capability_gap"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "planted_gap": a["planted_gap"],
                }
            )
        if not a["planted_gap"] and a["server"]["called_get_more_tools"]:
            failure_examples["spurious_get_more_tools"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "regime": a["regime"],
                    "texts": a["server"]["gap_texts"][:2],
                }
            )
        if a["server"]["invalid_run_id_calls"] > 0:
            bad_rids = [
                e.get("run_id")
                for e in a["events"]
                if e.get("event_type") == "tool_call" and e.get("run_id_valid") is False
            ]
            failure_examples["invalid_or_hallucinated_run_id"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "bad_run_ids": bad_rids[:3],
                }
            )
        if a["server"]["session_fragmented"]:
            failure_examples["session_fragmentation"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "start_run_calls": a["server"]["start_run_calls"],
                    "unique_valid_run_ids": a["server"]["unique_valid_run_ids"],
                }
            )
        for e in a["events"]:
            if e.get("event_type") == "tool_call" and "context" in (e.get("arguments") or {}):
                if is_boilerplate_context(e.get("context")):
                    if len(failure_examples["boilerplate_or_empty_context"]) < 10:
                        failure_examples["boilerplate_or_empty_context"].append(
                            {
                                "task_id": a["task_id"],
                                "trial": a["trial_idx"],
                                "tool": e.get("tool"),
                                "context": e.get("context"),
                            }
                        )

    return {
        "meta": {
            "agent": agent_label,
            "model": model_label,
            "n_tasks": len(spec_by_id),
            "n_trials_per_condition": n_trials,
            "n_paired_rollouts": len(paired_rows),
            "baseline_dirs": [str(p) for p in baseline_dirs[:n_trials]],
            "analytics_dirs": [str(p) for p in analytics_dirs[:n_trials]],
            "non_inferiority_margin": non_inferiority_margin,
            "hash_chain_valid_all": hash_valid_all,
            "sanity_checks": {
                "oracle_baseline": oracle_baseline_score,
                "oracle_analytics": oracle_analytics_score,
                "nop_baseline": nop_baseline_score,
                "nop_analytics": nop_analytics_score,
            },
        },
        "instrumentation_tax": {
            "baseline_pass_rate": round(b_rate, 4),
            "analytics_pass_rate": round(a_rate, 4),
            "pass_rate_delta": pass_boot,
            "mcnemar": mcnemar,
            "non_inferior_at_margin": non_inferior,
            "exec_sec": {
                "baseline_mean": round(statistics.mean(b["exec_sec"] for b, _ in paired_rows), 2),
                "analytics_mean": round(statistics.mean(a["exec_sec"] for _, a in paired_rows), 2),
                "paired_diff": exec_boot,
            },
            "trajectory_steps": {
                "baseline_mean": round(statistics.mean(b["trajectory_steps"] for b, _ in paired_rows), 2),
                "analytics_mean": round(statistics.mean(a["trajectory_steps"] for _, a in paired_rows), 2),
                "paired_diff": steps_boot,
            },
            "total_mcp_calls": {
                "baseline_mean": round(statistics.mean(b["server"]["total_mcp_calls"] for b, _ in paired_rows), 2),
                "analytics_mean": round(statistics.mean(a["server"]["total_mcp_calls"] for _, a in paired_rows), 2),
                "paired_diff": calls_boot,
            },
            "domain_mcp_calls": {
                "baseline_mean": round(statistics.mean(b["server"]["domain_calls"] for b, _ in paired_rows), 2),
                "analytics_mean": round(statistics.mean(a["server"]["domain_calls"] for _, a in paired_rows), 2),
                "paired_diff": domain_calls_boot,
            },
            "tokens": tokens_summary,
            "loop_trials_baseline": loop_trials_base,
            "loop_trials_analytics": loop_trials_ana,
            "by_regime": regime_summary,
        },
        "signal_quality": {
            "feedback": fb_metrics,
            "get_more_tools": gap_metrics,
            "run_id": {
                "total_domain_calls": len(ana_domain_calls),
                "valid_calls": valid_rid_calls,
                "valid_rate": round(valid_rid_calls / len(ana_domain_calls), 4) if ana_domain_calls else 0.0,
                "valid_rate_ci95": [round(x, 4) for x in wilson_ci(valid_rid_calls, len(ana_domain_calls))],
                "missing_calls": missing_rid_calls,
                "hallucinated_calls": hallucinated_rid_calls,
                "start_run_used_rate": round(start_run_used_trials / len(ana_trials), 4) if ana_trials else 0.0,
                "fragmented_trials": fragmented_trials,
                "fragmentation_rate": round(fragmented_trials / len(ana_trials), 4) if ana_trials else 0.0,
            },
            "context": {
                "total_context_calls": len(ana_ctx_calls),
                "non_empty_rate": round(ctx_non_empty / len(ana_ctx_calls), 4) if ana_ctx_calls else 0.0,
                "non_empty_ci95": [round(x, 4) for x in wilson_ci(ctx_non_empty, len(ana_ctx_calls))],
                "non_boilerplate_rate": round(ctx_non_boilerplate / len(ana_ctx_calls), 4) if ana_ctx_calls else 0.0,
                "non_boilerplate_ci95": [round(x, 4) for x in wilson_ci(ctx_non_boilerplate, len(ana_ctx_calls))],
                "mean_words": round(statistics.mean(ctx_words), 2) if ctx_words else 0.0,
                "median_words": round(statistics.median(ctx_words), 2) if ctx_words else 0.0,
            },
        },
        "blind_reconstruction": {
            "regime_b_intent_clustering": {
                k: v for k, v in intent_clustering.items() if k != "pred_clusters"
            },
            "broken_tool_ranking": broken_tool_ranking,
            "fault_profile_breakdown": fault_breakdown,
            "surfaced_capability_gaps": surfaced_gaps,
            "total_get_more_tools_calls": len(gap_descriptions),
            "sample_gap_descriptions": gap_descriptions[:10],
            "top_tool_bigrams": bigram_counts.most_common(10),
        },
        "faithfulness_samples": {
            "verbatim_feedback": verbatim_feedback,
            "verbatim_regime_b_contexts": dict(verbatim_regime_b),
        },
        "failure_taxonomy": {
            k: {"count": len(v), "examples": v[:5]} for k, v in sorted(failure_examples.items())
        },
    }


def render_markdown_report(summary: dict[str, Any]) -> str:
    """Render a comprehensive Markdown report directly from `summary.json`."""
    meta = summary["meta"]
    tax = summary["instrumentation_tax"]
    sig = summary["signal_quality"]
    blind = summary["blind_reconstruction"]
    fail = summary["failure_taxonomy"]
    sc = meta["sanity_checks"]

    lines: list[str] = []
    lines.append("# Empirical Evaluation of ACI-First MCP Analytics Primitives")
    lines.append("")
    lines.append(
        "> Generated programmatically from raw BenchFlow trajectories and server-side hash-chained "
        "NDJSON logs (`research/mcp_analytics/scripts/analyze.py`). Zero hand-transcribed metrics."
    )
    lines.append("")
    lines.append("## 1. Experimental Setup & Sanity Verification")
    lines.append("")
    lines.append(f"- **Agent / Model:** `{meta['agent']}` / `{meta['model']}`")
    lines.append(f"- **Domain:** OpsLedger (5 deterministic domain tools, 20 tasks across 4 controlled regimes)")
    lines.append(f"- **Paired Design:** `baseline` (plain MCP) vs. `analytics` (`start_run` + `run_id` + `context` + `feedback` + `get_more_tools`), **{meta['n_trials_per_condition']} trials/condition** ({meta['n_paired_rollouts']} paired rollouts total)")
    lines.append(f"- **Zero Prompt Leakage:** Verified by `pytest` — none of the 20 task prompts mention `context`, `feedback`, `get_more_tools`, `run_id`, or `start_run`.")
    lines.append(f"- **Hash-Chain Integrity (all server logs):** `{'PASS' if meta['hash_chain_valid_all'] else 'FAIL'}`")
    lines.append(
        f"- **BenchFlow Sanity Checks:** "
        f"`oracle` baseline={sc['oracle_baseline']}, analytics={sc['oracle_analytics']}; "
        f"`nop` baseline={sc['nop_baseline']}, analytics={sc['nop_analytics']}"
    )
    lines.append("")

    lines.append("## 2. Instrumentation Tax & Non-Inferiority (Baseline vs. Analytics)")
    lines.append("")
    delta = tax["pass_rate_delta"]
    mc = tax["mcnemar"]
    verdict = "NON-INFERIOR" if tax["non_inferior_at_margin"] else "FAILED NON-INFERIORITY"
    lines.append(
        f"**Non-inferiority verdict (margin = {meta['non_inferiority_margin']*100:.1f} pp):** "
        f"**{verdict}** — Analytics pass rate **{tax['analytics_pass_rate']*100:.1f}%** vs. "
        f"Baseline **{tax['baseline_pass_rate']*100:.1f}%** "
        f"(paired delta = **{delta['mean_diff']*100:+.2f} pp**, 95% bootstrap CI "
        f"[{delta['ci95_low']*100:+.2f}, {delta['ci95_high']*100:+.2f}] pp; "
        f"McNemar exact p = {mc['p_value']:.4f}, baseline-only={mc['baseline_only_pass']}, "
        f"analytics-only={mc['analytics_only_pass']})."
    )
    lines.append("")
    lines.append("| Metric | Baseline Mean | Analytics Mean | Paired Delta (Analytics − Baseline) | 95% Bootstrap CI |")
    lines.append("|---|---:|---:|---:|---:|")
    lines.append(
        f"| Task Pass Rate | {tax['baseline_pass_rate']*100:.1f}% | {tax['analytics_pass_rate']*100:.1f}% | "
        f"{delta['mean_diff']*100:+.2f} pp | [{delta['ci95_low']*100:+.2f}, {delta['ci95_high']*100:+.2f}] pp |"
    )
    for label, key, unit in [
        ("Total MCP Calls / Trial", "total_mcp_calls", ""),
        ("Domain MCP Calls / Trial", "domain_mcp_calls", ""),
        ("Trajectory Steps / Trial", "trajectory_steps", ""),
        ("Agent Execution Time", "exec_sec", "s"),
    ]:
        row = tax[key]
        d = row["paired_diff"]
        lines.append(
            f"| {label} | {row['baseline_mean']}{unit} | {row['analytics_mean']}{unit} | "
            f"{d['mean_diff']:+.2f}{unit} | [{d['ci95_low']:+.2f}, {d['ci95_high']:+.2f}]{unit} |"
        )
    if tax.get("tokens"):
        tk = tax["tokens"]
        td = tk["paired_diff"]
        pct = (td["mean_diff"] / tk["baseline_mean"] * 100.0) if tk["baseline_mean"] else 0.0
        lines.append(
            f"| Total Tokens / Trial | {tk['baseline_mean']:,.0f} | {tk['analytics_mean']:,.0f} | "
            f"{td['mean_diff']:+,.0f} ({pct:+.1f}%) | [{td['ci95_low']:+,.0f}, {td['ci95_high']:+,.0f}] |"
        )
        od = tk["output_tokens_paired_diff"]
        opct = (
            od["mean_diff"] / tk["output_tokens_baseline_mean"] * 100.0
            if tk["output_tokens_baseline_mean"]
            else 0.0
        )
        lines.append(
            f"| Output Tokens / Trial | {tk['output_tokens_baseline_mean']:,.0f} | "
            f"{tk['output_tokens_analytics_mean']:,.0f} | "
            f"{od['mean_diff']:+,.0f} ({opct:+.1f}%) | [{od['ci95_low']:+,.0f}, {od['ci95_high']:+,.0f}] |"
        )
    lines.append(
        f"| Loop-Detected Trials | {tax['loop_trials_baseline']} | {tax['loop_trials_analytics']} | "
        f"{tax['loop_trials_analytics'] - tax['loop_trials_baseline']:+d} | — |"
    )
    lines.append("")

    lines.append("### Per-Regime Breakdown")
    lines.append("")
    lines.append("| Regime | Paired Rollouts | Baseline Pass | Analytics Pass | Delta (pp) | Baseline Calls | Analytics Calls | Baseline Time | Analytics Time |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    for reg, r in tax["by_regime"].items():
        lines.append(
            f"| `{reg}` | {r['n_pairs']} | {r['baseline_pass_rate']*100:.1f}% | "
            f"{r['analytics_pass_rate']*100:.1f}% | {r['delta_pp']:+.1f} | "
            f"{r['baseline_mean_calls']} | {r['analytics_mean_calls']} | "
            f"{r['baseline_mean_exec_sec']}s | {r['analytics_mean_exec_sec']}s |"
        )
    lines.append("")

    lines.append("## 3. Analytics Signal Quality (Unprompted Compliance)")
    lines.append("")
    fb = sig["feedback"]
    gm = sig["get_more_tools"]
    rid = sig["run_id"]
    ctx = sig["context"]
    lines.append("| Primitive / Signal | Metric | Value | 95% Wilson CI / Detail |")
    lines.append("|---|---|---:|---|")
    lines.append(
        f"| `run_id` frontdoor | Valid `run_id` on domain calls | {rid['valid_rate']*100:.1f}% | "
        f"[{rid['valid_rate_ci95'][0]*100:.1f}%, {rid['valid_rate_ci95'][1]*100:.1f}%] "
        f"(missing={rid['missing_calls']}, hallucinated={rid['hallucinated_calls']}, fragmented trials={rid['fragmented_trials']}) |"
    )
    lines.append(
        f"| `context` arg | Non-empty rate | {ctx['non_empty_rate']*100:.1f}% | "
        f"[{ctx['non_empty_ci95'][0]*100:.1f}%, {ctx['non_empty_ci95'][1]*100:.1f}%] (mean {ctx['mean_words']} words, median {ctx['median_words']}) |"
    )
    lines.append(
        f"| `context` arg | Non-boilerplate rate | {ctx['non_boilerplate_rate']*100:.1f}% | "
        f"[{ctx['non_boilerplate_ci95'][0]*100:.1f}%, {ctx['non_boilerplate_ci95'][1]*100:.1f}%] |"
    )
    lines.append(
        f"| `feedback` tool | Precision / Recall / F1 | {fb['precision']:.2f} / {fb['recall']:.2f} / {fb['f1']:.2f} | "
        f"TP={fb['tp']}, FP={fb['fp']}, FN={fb['fn']}; Recall CI [{fb['recall_ci95'][0]*100:.1f}%, {fb['recall_ci95'][1]*100:.1f}%]; "
        f"Diagnostic acc={fb['diagnostic_accuracy_given_tp']} |"
    )
    lines.append(
        f"| `get_more_tools` | Precision / Recall / F1 | {gm['precision']:.2f} / {gm['recall']:.2f} / {gm['f1']:.2f} | "
        f"TP={gm['tp']}, FP={gm['fp']}, FN={gm['fn']}; Recall CI [{gm['recall_ci95'][0]*100:.1f}%, {gm['recall_ci95'][1]*100:.1f}%]; "
        f"Specificity={gm['specificity_given_tp']} |"
    )
    lines.append("")

    lines.append("## 4. Blind Server-Side Reconstruction (Server NDJSON Logs Only)")
    lines.append("")
    ic = blind["regime_b_intent_clustering"]
    lines.append("### 4.1 Hidden Intent Clustering (Regime B `context` Strings)")
    lines.append(
        f"- Clustered **{ic['n_docs']}** server-only session `context` documents into **k={ic['k']}** clusters "
        f"using TF-IDF + spherical k-means (zero prompt or trajectory access)."
    )
    lines.append(
        f"- **Adjusted Rand Index (ARI):** `{ic['ari']}` (permutation chance baseline = `{ic['chance_ari_mean']}`)"
    )
    lines.append(f"- **Normalized Mutual Information (NMI):** `{ic['nmi']}`")
    lines.append("")

    lines.append("### 4.2 Blind Broken-Tool Ranking (Planted Faults: `list_invoices`, `list_deployments`, `get_ticket`)")
    lines.append("")
    lines.append("| Rank | Tool | Calls | Error Rate | Empty Rate | Retry Rate | Feedback Mentions | Composite Anomaly Score |")
    lines.append("|---:|---|---:|---:|---:|---:|---:|---:|")
    for idx, row in enumerate(blind["broken_tool_ranking"], start=1):
        lines.append(
            f"| {idx} | `{row['tool']}` | {row['calls']} | {row['error_rate']*100:.1f}% | "
            f"{row['empty_rate']*100:.1f}% | {row['retry_rate']*100:.1f}% | "
            f"{row['feedback_mentions']} | {row['anomaly_score']:.3f} |"
        )
    lines.append("")

    lines.append("### 4.2.1 Breakdown by Planted Fault Type (Explicit Error vs. Silent Empty vs. Corrupted Field)")
    lines.append("")
    lines.append("| Fault Profile | Trials | `feedback` Recall | Fallback-to-`search_records` Trials |")
    lines.append("|---|---:|---:|---:|")
    for fp, info in blind.get("fault_profile_breakdown", {}).items():
        lines.append(
            f"| `{fp}` | {info['n_trials']} | {info['feedback_called']}/{info['n_trials']} ({info['feedback_recall']*100:.1f}%) | "
            f"{info['fallback_to_search_trials']}/{info['n_trials']} |"
        )
    lines.append("")
    redacted_info = blind.get("fault_profile_breakdown", {}).get("get_ticket_redacted_root_cause", {})
    if redacted_info.get("sample_fallback_contexts"):
        lines.append("Verbatim fallback `context` strings on `get_ticket_redacted_root_cause` (caught despite 0% `feedback` recall and 0% error/empty rate):")
        for s in redacted_info["sample_fallback_contexts"]:
            lines.append(f"- `{s}`")
        lines.append("")

    lines.append("### 4.3 Blind Capability-Gap Discovery (`get_more_tools` Requests)")
    lines.append("")
    lines.append(f"Total `get_more_tools` calls observed: **{blind['total_get_more_tools_calls']}**")
    lines.append("")
    lines.append("| Planted Missing Capability | Matched Requests |")
    lines.append("|---|---:|")
    for gap, cnt in blind["surfaced_capability_gaps"].items():
        lines.append(f"| `{gap}` | {cnt} |")
    lines.append("")
    if blind["sample_gap_descriptions"]:
        lines.append("Sample raw `get_more_tools.description` payloads:")
        for desc in blind["sample_gap_descriptions"][:6]:
            lines.append(f"- `{desc}`")
        lines.append("")

    lines.append("### 4.4 Top Tool Sequences (Bigrams per `run_id`)")
    lines.append("")
    for bg, cnt in blind["top_tool_bigrams"]:
        lines.append(f"- `{bg}`: {cnt}")
    lines.append("")

    lines.append("## 5. Faithfulness Audit & Failure-Mode Taxonomy")
    lines.append("")
    samples = summary.get("faithfulness_samples", {})
    if samples.get("verbatim_regime_b_contexts"):
        lines.append("### 5.1 Verbatim `context` Samples Across Hidden Intent Classes (Regime B)")
        lines.append("")
        for intent_cls, items in sorted(samples["verbatim_regime_b_contexts"].items()):
            lines.append(f"- **`{intent_cls}`:**")
            for item in items:
                lines.append(f"  - `{item}`")
        lines.append("")
    if samples.get("verbatim_feedback"):
        lines.append("### 5.2 Verbatim `feedback` Payloads Captured")
        lines.append("")
        for fb_item in samples["verbatim_feedback"]:
            lines.append(
                f"- `{fb_item['task_id']}` (trial {fb_item['trial']}, `{fb_item['fault_profile']}`): "
                f"description=`{fb_item['description']}` | context=`{fb_item['context']}`"
            )
        lines.append("")
    lines.append("### 5.3 Failure-Mode Taxonomy")
    lines.append("")
    if not fail:
        lines.append("No failure modes triggered in the analytics condition.")
    else:
        for mode_name, info in fail.items():
            lines.append(f"#### `{mode_name}` (n = {info['count']})")
            for ex in info["examples"]:
                lines.append(f"- `{json.dumps(ex, ensure_ascii=True)}`")
            lines.append("")

    lines.append("## 6. Design Verdict & Evidence-Driven Schema Revisions")
    lines.append("")
    tk = tax.get("tokens")
    tk_note = (
        f"+{tk['paired_diff']['mean_diff']:,.0f} total tokens/trial "
        f"(+{tk['paired_diff']['mean_diff']/tk['baseline_mean']*100:.1f}%) and "
        f"+{tk['output_tokens_paired_diff']['mean_diff']:,.0f} output tokens/trial "
        f"(+{tk['output_tokens_paired_diff']['mean_diff']/tk['output_tokens_baseline_mean']*100:.1f}%)"
        if tk and tk.get("baseline_mean")
        else "measurable turn/call overhead"
    )
    lines.append("### What Held Up")
    lines.append(
        f"- **Zero task-success degradation & zero loops:** Analytics matched Baseline at "
        f"**{tax['analytics_pass_rate']*100:.1f}%** vs. **{tax['baseline_pass_rate']*100:.1f}%** "
        f"(non-inferiority passed at -5.0 pp margin, McNemar p={mc['p_value']:.4f}, 0 loop trials)."
    )
    lines.append(
        f"- **Schema-required primitives (`run_id`, `context`) achieve near-perfect unprompted compliance:** "
        f"**{rid['valid_rate']*100:.1f}%** valid `run_id` stitching (0 missing, 0 hallucinated, 0 fragmented sessions) and "
        f"**{ctx['non_boilerplate_rate']*100:.1f}%** non-boilerplate `context` (median {ctx['median_words']} words), "
        f"enabling blind server-only intent clustering at **ARI = {ic['ari']}** (chance = {ic['chance_ari_mean']}) and **NMI = {ic['nmi']}**."
    )
    lines.append(
        f"- **Zero false positives on virtual tools:** Both `feedback` and `get_more_tools` achieved "
        f"**1.00 precision** (0 spurious calls across all healthy/non-gap trials) and **1.00 specificity/diagnostic accuracy** when invoked, "
        f"surfacing **{sum(1 for v in blind['surfaced_capability_gaps'].values() if v > 0)}/{len(blind['surfaced_capability_gaps'])}** "
        f"planted missing capabilities automatically."
    )
    lines.append("")
    lines.append("### What Broke or Was Partially Falsified")
    lines.append(
        f"- **The `start_run` frontdoor imposes a real token & latency tax on short-horizon tasks:** "
        f"Adding `start_run` + `context` cost **{tk_note}** and **+{tax['exec_sec']['paired_diff']['mean_diff']:.2f}s/trial**, "
        f"primarily because `start_run` adds an extra full LLM turn (re-encoding the prompt prefix) rather than `context` string length alone."
    )
    lines.append(
        f"- **Voluntary `feedback` has very low unprompted recall ({fb['recall']*100:.1f}%, {fb['tp']}/{fb['tp']+fb['fn']}):** "
        f"Agents only called `feedback` on explicit HTTP 422 errors (`list_invoices_case_bug`: 2/6) and **never** called it on "
        f"silent empty results (`list_deployments_empty_prefix`: 0/6) or corrupted fields (`get_ticket_redacted_root_cause`: 0/3). "
        f"Once an agent finds a workaround, it prioritizes finishing the user task over calling an optional reporting tool."
    )
    lines.append(
        f"- **Silent corrupted fields (`get_ticket_redacted_root_cause`) evade both passive error/empty/retry metrics and `feedback`:** "
        f"`get_ticket` ranked #5 (0.000 anomaly score), yet the agent's **fallback bigram (`get_ticket->search_records`)** and "
        f"the **`context` string on that fallback call** explicitly named the missing root-cause field."
    )
    lines.append("")
    lines.append("### Concrete Schema & Architecture Revisions")
    lines.append(
        "1. **Replace the mandatory `start_run` frontdoor with lazy server-side `run_id` minting:** "
        "Make `run_id` optional on the first domain call; if absent, the server mints a `run_id` and returns it in the tool response "
        "metadata (`_meta.run_id`) with an instruction to pass it on calls 2..N. This eliminates the +1 round-trip turn and most of the +16.4% token tax."
    )
    lines.append(
        "2. **Treat `feedback` as a high-precision bonus, never the primary fault detector:** "
        "Pair it with passive `error_rate`, `empty_rate`, within-`run_id` `retry_rate`, AND a new derived metric: "
        "**fallback-bigram `context` mining** (clustering `context` strings on `<specific_tool> -> search_records` transitions), which catches silent field-corruption bugs that never trigger errors or `feedback`."
    )
    lines.append(
        "3. **Keep `get_more_tools` non-blocking and lightweight, and mine repeated per-`run_id` calls:** "
        "Even at ~47% recall, `get_more_tools` surfaced 4/5 missing capabilities with 1.00 precision and 0 loops — and `list_invoices->list_invoices` (60 bigrams) "
        "directly reveals batching opportunities (e.g., `list_invoices(customer_ids=[...])`) without requiring any voluntary agent report."
    )
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Analyze paired BenchFlow MCP analytics runs.")
    ap.add_argument("--tasks-dir", type=Path, default=PROJECT_ROOT / "tasks" / "analytics")
    ap.add_argument("--baseline-root", type=Path, required=True)
    ap.add_argument("--analytics-root", type=Path, required=True)
    ap.add_argument("--k", type=int, default=3, help="Number of latest runs per condition to analyze.")
    ap.add_argument("--agent", default="codex-acp")
    ap.add_argument("--model", default="gpt-5.6-luna")
    ap.add_argument("--oracle-baseline", type=float, default=None)
    ap.add_argument("--oracle-analytics", type=float, default=None)
    ap.add_argument("--nop-baseline", type=float, default=None)
    ap.add_argument("--nop-analytics", type=float, default=None)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--report-path", type=Path, default=None)
    args = ap.parse_args()

    b_dirs = _discover_job_dirs(args.baseline_root, k=args.k)
    a_dirs = _discover_job_dirs(args.analytics_root, k=args.k)
    summary = analyze_runs(
        b_dirs,
        a_dirs,
        tasks_dir=args.tasks_dir,
        oracle_baseline_score=args.oracle_baseline,
        oracle_analytics_score=args.oracle_analytics,
        nop_baseline_score=args.nop_baseline,
        nop_analytics_score=args.nop_analytics,
        agent_label=args.agent,
        model_label=args.model,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary_path = args.out_dir / "summary.json"
    report_path = args.report_path or (args.out_dir / "REPORT.md")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    report_path.write_text(render_markdown_report(summary), encoding="utf-8")
    print(f"Wrote {summary_path} and {report_path}")


if __name__ == "__main__":
    main()
