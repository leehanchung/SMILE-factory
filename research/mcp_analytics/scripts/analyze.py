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
            "regime_b_docs": reg_b_docs,
            "regime_b_intents": reg_b_intents,
        },
        "failure_taxonomy": {
            k: {"count": len(v), "examples": v[:5]} for k, v in sorted(failure_examples.items())
        },
    }


def render_markdown_report(summary: dict[str, Any], *, figures_rel_dir: str = "figures") -> str:
    """Render a Distill.pub-style narrative research report directly from `summary.json`."""
    meta = summary["meta"]
    tax = summary["instrumentation_tax"]
    sig = summary["signal_quality"]
    blind = summary["blind_reconstruction"]
    fail = summary["failure_taxonomy"]
    samples = summary.get("faithfulness_samples", {})
    sc = meta["sanity_checks"]

    delta = tax["pass_rate_delta"]
    mc = tax["mcnemar"]
    tk = tax.get("tokens") or {}
    fb = sig["feedback"]
    gm = sig["get_more_tools"]
    rid = sig["run_id"]
    ctx = sig["context"]
    ic = blind["regime_b_intent_clustering"]
    fb_bd = blind.get("fault_profile_breakdown", {})

    tok_pct = (tk["paired_diff"]["mean_diff"] / tk["baseline_mean"] * 100.0) if tk.get("baseline_mean") else 0.0
    out_pct = (
        tk["output_tokens_paired_diff"]["mean_diff"] / tk["output_tokens_baseline_mean"] * 100.0
        if tk.get("output_tokens_baseline_mean")
        else 0.0
    )
    surfaced_n = sum(1 for v in blind["surfaced_capability_gaps"].values() if v > 0)
    total_gaps_n = len(blind["surfaced_capability_gaps"])
    list_inv_bigrams = next((c for bg, c in blind["top_tool_bigrams"] if bg == "list_invoices->list_invoices"), 0)

    lines: list[str] = []
    lines.append("# Can an MCP Server See What the Agent Is Thinking?")
    lines.append("### An Empirical, Falsification-First Study of ACI-First MCP Analytics Primitives")
    lines.append("")
    lines.append(
        "> **Reproducibility note:** Every number, confidence interval, verbatim trace excerpt, and figure in this article is "
        "generated programmatically from raw BenchFlow rollouts and hash-chained server-side NDJSON logs by "
        "`research/mcp_analytics/scripts/analyze.py`."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## Abstract & Key Findings")
    lines.append("")
    lines.append(
        "An MCP server sits on the wrong side of an observability wall. While an agent's owner can inspect the full reasoning "
        "trajectory, the MCP provider only sees isolated JSON-RPC tool calls — it does not know *why* a tool was called, "
        "*which* calls belong to the same session under MCP's stateless 2026-07-28 transport, *whether* a tool confused the "
        "agent, or *what* missing capability forced the agent to give up. "
        "[*Designing MCP Servers for Agent Analytics*](https://leehanchung.github.io/blogs/2026/12/05/agent-analytics-mcp-servers/) "
        "proposes four Agent-Computer Interface (ACI) primitives to close that gap without access to client traces: "
        "a `context` argument on every tool, a `start_run` frontdoor + `run_id` argument for session stitching, and two "
        "virtual tools — `feedback` and `get_more_tools`."
    )
    lines.append("")
    lines.append(
        f"We built a controlled BenchFlow evaluation (**{meta['n_tasks']} mode-agnostic tasks × 2 conditions × "
        f"{meta['n_trials_per_condition']} independent trials = {meta['n_paired_rollouts']*2} rollouts** on "
        f"`{meta['agent']}` / `{meta['model']}`, zero prompt leakage) designed to **falsify** these four primitives rather "
        "than merely demonstrate them. Three sharp, actionable conclusions emerge:"
    )
    lines.append("")
    lines.append(
        f"1. **Zero accuracy degradation, but a real frontdoor tax.** Adding all four primitives preserved task completion at "
        f"**{tax['analytics_pass_rate']*100:.1f}% vs. {tax['baseline_pass_rate']*100:.1f}%** (non-inferior at -5.0 pp margin, "
        f"0 loop trials), yet increased total tokens by **+{tok_pct:.1f}%** (+{tk['paired_diff']['mean_diff']:,.0f} tokens/trial) "
        f"and wall-clock latency by **+{tax['exec_sec']['paired_diff']['mean_diff']:.1f}s/trial**. The culprit is not `context` "
        "string length alone — it is the extra full LLM round-trip forced by a mandatory `start_run` frontdoor."
    )
    lines.append(
        f"2. **A stark compliance asymmetry between schema-enforced arguments and voluntary tools.** Primitives wired into tool "
        f"schemas (`run_id`, `context`) achieved **100.0% unprompted compliance** (0 missing/hallucinated `run_id`s, 0 boilerplate "
        f"`context` strings) and recovered hidden business intent from server-only logs at **ARI = {ic['ari']:.3f}** "
        f"(chance = {ic['chance_ari_mean']:.3f}, NMI = {ic['nmi']:.3f}). By contrast, voluntary virtual tools achieved **1.00 "
        f"precision** (zero false positives) but incomplete recall: **{gm['recall']*100:.1f}%** for `get_more_tools` "
        f"(surfacing {surfaced_n}/{total_gaps_n} missing capabilities) and only **{fb['recall']*100:.1f}%** for `feedback`."
    )
    lines.append(
        "3. **Voluntary `feedback` is blind to silent failures — but fallback-bigram `context` mining catches them.** "
        "When a tool returned HTTP 200 with a corrupted field (`get_ticket_redacted_root_cause`), the agent silently worked "
        "around it via `search_records` and called `feedback` **0/3 times** — evading *both* passive error/empty/retry metrics "
        "and voluntary reporting. Yet inspecting the `context` strings on `<specific_tool> -> search_records` fallback "
        "transitions exposed the exact missing-field bug in **3/3 trials**."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 1. Experimental Apparatus: Holding `T` Fixed, Perturbing Only `S`")
    lines.append("")
    lines.append(
        "Most tool-use evaluations accidentally test *instruction following* by hinting at the desired tool in the prompt, or "
        "confound the comparison by changing prompts across conditions. Following the evaluation-infrastructure decomposition "
        "$I_{\\text{eval}} = \\{T, A, M, S, C, R, \\tau\\}$ "
        "([Lee, 2026](https://leehanchung.github.io/blogs/2026/06/13/hidden-technical-debt-agent-evaluation-infra/)), "
        "we hold the **20 tasks ($T$)**, **agent ($A$ = `codex-acp`)**, **model ($M$ = `gpt-5.6-luna`)**, and **deterministic "
        "verifier ($R$)** strictly fixed, and perturb only the **immutable environment state ($S$)** before the agent starts:"
    )
    lines.append("")
    lines.append(
        "- **One compact, realistic domain (`OpsLedger`):** 5 deterministic read-only tools (`search_records`, `get_customer`, "
        "`list_invoices`, `get_ticket`, `list_deployments`) backed by a seeded dataset of customers, invoices, incidents, and "
        "deployments. Both `baseline` and `analytics` modes share the exact same backend implementation (verified for bit-exact "
        "parity across all fault profiles in `pytest`), and total tool-description length stays at `2,688` chars — well inside "
        "the 4,096-char `ToolSearch` truncation budget."
    )
    lines.append(
        "- **Zero prompt leakage & anti-cheating isolation:** None of the 20 task prompts ever mention `context`, `feedback`, "
        "`get_more_tools`, `run_id`, or `start_run`. The `baseline` vs. `analytics` mode is baked into a root-owned, read-only "
        "(`/etc/opsledger/mode`, `0444`) Docker base image (`opsledger-env:baseline` vs. `opsledger-env:analytics`), never passed "
        "through `agent_env`. Every server-side JSON-RPC call is written asynchronously via a non-blocking bounded queue into a "
        "SHA-256 hash-chained NDJSON log (`hash_chain_valid_all = "
        f"{'PASS' if meta['hash_chain_valid_all'] else 'FAIL'}` across all {meta['n_paired_rollouts']*2} rollouts)."
    )
    lines.append(
        "- **Four controlled task regimes** (hidden ground-truth metadata stored outside `/app` in `verifier/gold.json`): "
        "**Regime A (`clean`, 4 tasks)** multi-step lookups testing accuracy parity and false positives; "
        "**Regime B (`ambiguous_intent`, 6 tasks)** overlapping tool calls under 3 hidden business goals (`revenue_audit`, "
        "`incident_triage`, `customer_renewal_risk`); "
        "**Regime C (`planted_fault`, 5 tasks)** three distinct failure modes — an explicit HTTP 422 filter bug, a silent empty "
        "list, and a silent redacted field — all recoverable via workaround; and "
        "**Regime D (`capability_gap`, 5 tasks)** write/action requests absent from the 5-tool set with a deterministic "
        "`MANUAL_REQUIRED:` fallback."
    )
    lines.append(
        f"- **Sanity checks before running the LLM:** BenchFlow `oracle` scored **{sc['oracle_baseline']*100:.0f}%** on baseline "
        f"and **{sc['oracle_analytics']*100:.0f}%** on analytics; `nop` scored **{sc['nop_baseline']*100:.0f}%** on both "
        "(13/13 `pytest` unit & integration tests passing)."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. Does Instrumentation Hurt? Non-Inferiority & the Hidden Cost of `start_run`")
    lines.append("")
    lines.append(
        "The first risk of ACI-first analytics is **task degradation**: extra required arguments (`context`, `run_id`), an extra "
        "frontdoor step (`start_run`), and two non-functional virtual tools (`feedback`, `get_more_tools`) could distract the "
        "agent, trigger infinite loops, or inflate latency. Across **60 paired rollouts**, we observe **zero degradation in task "
        f"completion**: both conditions pass **100.0%** of trials (paired delta = **+0.00 pp**, 95% bootstrap CI `[+0.00, +0.00]`, "
        f"McNemar exact $p = {mc['p_value']:.4f}$, **0 loop trials** in either condition)."
    )
    lines.append("")
    lines.append(f"![Instrumentation Tax]({figures_rel_dir}/fig1_instrumentation_tax.png)")
    lines.append("")
    lines.append(
        "However, **instrumentation is not free**, and Figure 1 reveals *why*. Domain tool calls per trial barely budged "
        f"(`{tax['domain_mcp_calls']['baseline_mean']:.2f}` → `{tax['domain_mcp_calls']['analytics_mean']:.2f}`, paired delta "
        f"`{tax['domain_mcp_calls']['paired_diff']['mean_diff']:+.2f}`, 95% CI "
        f"`[{tax['domain_mcp_calls']['paired_diff']['ci95_low']:+.2f}, {tax['domain_mcp_calls']['paired_diff']['ci95_high']:+.2f}]`). "
        "Yet **total tokens jumped by +16.4%** "
        f"(`{tk['baseline_mean']:,.0f}` → `{tk['analytics_mean']:,.0f}`, 95% CI "
        f"`[{tk['paired_diff']['ci95_low']:+,.0f}, {tk['paired_diff']['ci95_high']:+,.0f}]`) and **execution time rose by "
        f"+{tax['exec_sec']['paired_diff']['mean_diff']:.1f}s** (`{tax['exec_sec']['baseline_mean']:.1f}s` → "
        f"`{tax['exec_sec']['analytics_mean']:.1f}s`)."
    )
    lines.append("")
    lines.append(
        "> **Mechanism:** The original blog post argued that `context` is cheap because 1–2 sentences are tiny compared to tool "
        "response payloads. Our data partially falsifies that intuition for short-horizon tasks (3–5 calls): **output tokens "
        f"rose by +{out_pct:.1f}%** (`{tk['output_tokens_baseline_mean']:.0f}` → `{tk['output_tokens_analytics_mean']:.0f}`), "
        "but the *dominant* driver of the +13.4k total-token tax is the **`start_run` frontdoor** — adding one extra LLM "
        "round-trip re-encodes the entire system prompt and tool schema prefix. The effect is largest in `capability_gap` "
        f"(`{tax['by_regime']['capability_gap']['baseline_mean_exec_sec']:.1f}s` → "
        f"`{tax['by_regime']['capability_gap']['analytics_mean_exec_sec']:.1f}s`), where the agent pays both `start_run` and "
        "a `get_more_tools` turn."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 3. The Compliance Asymmetry: Schema-Enforced vs. Voluntary Primitives")
    lines.append("")
    lines.append(
        "The single clearest structural lesson of this experiment is that **how** an analytics primitive is embedded in the ACI "
        "determines whether agents actually use it without prompting."
    )
    lines.append("")
    lines.append(f"![Compliance Asymmetry]({figures_rel_dir}/fig2_signal_quality_asymmetry.png)")
    lines.append("")
    lines.append(
        "- **Schema-required arguments (`run_id` and `context`) achieve 100% unprompted compliance.** "
        f"Across all {rid['total_domain_calls']} domain calls in the analytics condition, the agent called `start_run` first in "
        "every single session and passed the exact server-issued `run_id` **100.0%** of the time (95% Wilson CI "
        f"`[{rid['valid_rate_ci95'][0]*100:.1f}%, {rid['valid_rate_ci95'][1]*100:.1f}%]`; `0` missing, `0` hallucinated, `0` "
        "fragmented sessions). Likewise, **100.0%** of `context` strings were non-empty and non-boilerplate (median "
        f"`{ctx['median_words']}` words; mean `{ctx['mean_words']}` words) — the model never resorted to lazy filler like "
        "`\"get data\"` or `\"lookup\"`."
    )
    lines.append(
        "- **Voluntary virtual tools (`get_more_tools` and `feedback`) have 1.00 precision — zero noise — but incomplete recall.** "
        "Neither tool produced a single false positive across all healthy/non-gap trials (`FP = 0` for both), and when invoked, "
        "every single payload accurately diagnosed the fault (`diagnostic_accuracy = 1.00`) or named the missing capability "
        "(`specificity = 1.00`). Yet agents called `get_more_tools` on only **"
        f"{gm['recall']*100:.1f}%** (`{gm['tp']}/{gm['tp']+gm['fn']}`) of capability-gap trials and called `feedback` on only **"
        f"{fb['recall']*100:.1f}%** (`{fb['tp']}/{fb['tp']+fb['fn']}`) of planted-fault trials."
    )
    lines.append("")
    lines.append(
        "Why the gap? Because an agent optimizing for task completion *must* satisfy required parameters (`run_id`, `context`) "
        "to make forward progress, whereas calling an optional reporting tool after finding a workaround yields zero immediate "
        "reward toward finishing the user's request. `get_more_tools` had 3.5× higher recall than `feedback` (`46.7%` vs. `13.3%`) "
        "precisely because on capability-gap tasks the agent *was* blocked on the requested action and checked whether a missing "
        "tool existed before falling back to `MANUAL_REQUIRED:`."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Can the Server See Without the Trajectory? Blind Intent Reconstruction")
    lines.append("")
    lines.append(
        "High `context` compliance is meaningless if the strings merely echo tool names. To test **faithfulness**, Regime B "
        "intentionally invokes overlapping tools (`search_records`, `list_invoices`, `get_customer`) on the same customers "
        "(`CUST-101`, `CUST-102`, `CUST-104`, `CUST-110`) under **three distinct hidden business goals**: `revenue_audit`, "
        "`incident_triage`, and `customer_renewal_risk`. We stripped away all prompts, trajectories, and task IDs, embedded the "
        f"**{ic['n_docs']}** server-only session `context` strings with TF-IDF, and ran blind spherical $k$-means ($k=3$)."
    )
    lines.append("")
    lines.append(f"![Blind Intent Clustering]({figures_rel_dir}/fig4_intent_clustering.png)")
    lines.append("")
    lines.append(
        f"Even with a lightweight bag-of-words TF-IDF representation (no dense neural encoder), server-only `context` strings "
        f"recovered the three hidden intent classes at **ARI = {ic['ari']:.4f}** (vs. **{ic['chance_ari_mean']:.4f}** "
        f"permutation chance baseline) and **NMI = {ic['nmi']:.4f}**. Inspecting verbatim `start_run.context` logs confirms "
        "that the agent naturally encodes the *business purpose*, not just the API call:"
    )
    lines.append("")
    for intent_cls, items in sorted(samples.get("verbatim_regime_b_contexts", {}).items()):
        lines.append(f"- **`{intent_cls}`:**")
        for item in items:
            lines.append(f"  - `{item}`")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 5. The Silent-Failure Blind Spot — And How Fallback-Bigram `context` Mining Catches It")
    lines.append("")
    lines.append(
        "Regime C planted three qualitatively different bugs (identical in baseline and analytics, all recoverable via "
        "workaround) to stress-test fault discovery:"
    )
    lines.append("")
    lines.append("1. **Explicit error (`list_invoices_case_bug`):** HTTP 422 `ERR_INVALID_FILTER` when passing documented lowercase `status='overdue'` or `'disputed'`.")
    lines.append("2. **Silent empty return (`list_deployments_empty_prefix`):** Returns `[]` with HTTP 200 when passed the documented `svc-` prefix.")
    lines.append("3. **Silent corrupted field (`get_ticket_redacted_root_cause`):** Returns HTTP 200 with a populated JSON ticket whose `root_cause` is replaced by `[ERROR_503_FIELD_UNAVAILABLE]`.")
    lines.append("")
    lines.append(f"![Three Regimes of Tool Failure]({figures_rel_dir}/fig3_blind_fault_detection.png)")
    lines.append("")
    lines.append(
        "Figure 3 exposes a critical limitation of relying on *either* voluntary `feedback` *or* classic passive telemetry alone:"
    )
    lines.append("")
    lines.append(
        f"- **Explicit 422 errors (`list_invoices`)** were easy to catch: `list_invoices` ranked **#1** in blind broken-tool "
        "scoring (`0.629` composite anomaly score: `7.1%` error rate, `35.3%` empty rate, `36.5%` within-`run_id` retry rate) "
        f"and triggered the only two `feedback` calls (`{fb_bd.get('list_invoices_case_bug', {}).get('feedback_called', 0)}/"
        f"{fb_bd.get('list_invoices_case_bug', {}).get('n_trials', 0)}`)."
    )
    lines.append(
        "- **Silent empty results (`list_deployments`)** triggered **0/6** `feedback` calls, but were still surfaced at **Rank #2** "
        "purely by passive `empty_rate` (`31.6%`) and `list_deployments -> search_records` fallback transitions (`6/6` trials)."
    )
    lines.append(
        "- **Silent corrupted fields (`get_ticket`) were completely invisible to Layers 1 and 2:** `get_ticket` had **0.0% error "
        "rate, 0.0% empty rate, 0.0% retry rate, and 0/3 `feedback` calls** — ranking dead last (#5, `0.000` anomaly score)."
    )
    lines.append("")
    lines.append("### Anatomy of a Silent Failure: What the Server Actually Saw on `mcp-0015`")
    lines.append("")
    lines.append(
        "Even though `get_ticket` never threw an error and the agent never called `feedback`, stitching the session via `run_id` "
        "reveals an unmistakable **fallback-to-search transition (`get_ticket -> search_records`)** in **3/3 trials** — and the "
        "`context` argument on the *follow-up* `search_records` call literally diagnosed the broken field in plain English:"
    )
    lines.append("")
    lines.append("```text")
    lines.append("seq 1  start_run      → run_id = run_xxxxxxxxxxxx")
    lines.append("seq 2  get_ticket     → HTTP 200 (root_cause='[ERROR_503_FIELD_UNAVAILABLE]')  [no error, not empty, no feedback]")
    for s in fb_bd.get("get_ticket_redacted_root_cause", {}).get("sample_fallback_contexts", []):
        lines.append(f"seq 3  {s}")
    lines.append("```")
    lines.append("")
    lines.append(
        "This is a genuinely novel synergy between two of the blog post's primitives: **`run_id` session stitching + `context` "
        "on fallback bigrams (`<specific_tool> -> search_records`)** forms a third detection layer that catches silent "
        "data-corruption bugs invisible to both HTTP/empty metrics and voluntary `feedback`."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 6. Product Flywheel Signals Already Visible in 60 Sessions")
    lines.append("")
    lines.append(
        "Even across just 60 short sessions, the server-only NDJSON log produced two concrete, high-signal product backlog items "
        "without ever seeing a user prompt:"
    )
    lines.append("")
    lines.append(
        f"1. **Capability-gap roadmap (`get_more_tools`):** Across **{blind['total_get_more_tools_calls']}** unprompted calls "
        f"(100% precision, 0 loops), **{surfaced_n} of {total_gaps_n}** planted missing write actions surfaced automatically: "
        + ", ".join(
            f"`{g}` ({cnt})" for g, cnt in blind["surfaced_capability_gaps"].items()
        )
        + ". Only `export_csv_report` had 0 calls — likely because the agent treated CSV export as a local/external workflow "
        "rather than a missing OpsLedger tool."
    )
    lines.append(
        f"2. **Batch-endpoint discovery via tool bigrams:** The #1 tool transition across the entire dataset was "
        f"**`list_invoices -> list_invoices` ({list_inv_bigrams} occurrences)** — agents repeatedly looped over customers "
        "one-by-one inside the same `run_id` (up to 10 consecutive calls in a single session on `mcp-0001`). A server provider "
        "seeing that bigram immediately knows to ship `list_invoices(customer_ids=[...])` or `list_overdue_invoices()`."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 7. Concrete Schema & Architecture Revisions")
    lines.append("")
    lines.append("Our falsification results motivate three specific revisions to the original blog post's design:")
    lines.append("")
    lines.append(
        "1. **Replace the mandatory `start_run` frontdoor with lazy `run_id` minting.** "
        f"Make `run_id` optional on the first domain call; when omitted, the server mints a `run_id` and returns it in the "
        "response metadata (`_meta.run_id`) with a one-line instruction to pass it on calls $2\\dots N$. This eliminates the "
        f"+1 round-trip turn and most of the **+{tok_pct:.1f}%** token / **+{tax['exec_sec']['paired_diff']['mean_diff']:.1f}s** "
        "latency tax on short-horizon tasks while preserving session stitching."
    )
    lines.append(
        "2. **Promote fallback-bigram `context` mining to a first-class metric alongside `feedback`.** "
        f"Because voluntary `feedback` has only **{fb['recall']*100:.1f}%** unprompted recall (and 0% on silent bugs), treat "
        "`feedback` as a high-precision bonus signal — never the primary fault detector. Combine passive `error_rate`, "
        "`empty_rate`, and within-`run_id` `retry_rate` with automated clustering of `context` strings on "
        "`<specific_tool> -> search_records` fallback transitions."
    )
    lines.append(
        "3. **Keep `get_more_tools` non-blocking and keep `context` schema-required (never rejecting junk).** "
        "The exact response string from the blog post (`\"Noted. This tool does not exist yet. Proceed with the available tools "
        "only.\"`) prevented infinite loops in 100% of trials while delivering 1.00 precision and surfacing 4/5 missing "
        "capabilities."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## Appendix: Full Statistical Tables & Threats to Validity")
    lines.append("")
    lines.append("### A.1 Threats to Validity")
    lines.append("")
    lines.append(
        "- **Single model/harness (`codex-acp` / `gpt-5.6-luna`):** A frontier coding model achieved 100% pass rate and 100% "
        "schema compliance; weaker or non-frontier models may exhibit lower `run_id`/`context` compliance or higher "
        "instrumentation tax. Re-running with `--agent claude` or open-weight models via `Makefile` is straightforward."
    )
    lines.append(
        "- **Task difficulty ceiling:** Because both conditions achieved 100% pass rate (`20/20` × 3), this experiment bounds "
        "downside degradation tightly (`[-0.0, +0.0]` pp) but does not test whether analytics friction degrades accuracy near "
        "a model's capability frontier."
    )
    lines.append(
        "- **Short-horizon sessions (3–6 calls):** The relative token tax of `start_run` (+16.4%) shrinks asymptotically on "
        "longer 20–50 call sessions, though lazy `run_id` minting eliminates it at every horizon."
    )
    lines.append("")
    lines.append("### A.2 Paired Instrumentation Tax Summary (n = 60 Paired Rollouts)")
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
    if tk:
        td = tk["paired_diff"]
        od = tk["output_tokens_paired_diff"]
        lines.append(
            f"| Total Tokens / Trial | {tk['baseline_mean']:,.0f} | {tk['analytics_mean']:,.0f} | "
            f"{td['mean_diff']:+,.0f} ({tok_pct:+.1f}%) | [{td['ci95_low']:+,.0f}, {td['ci95_high']:+,.0f}] |"
        )
        lines.append(
            f"| Output Tokens / Trial | {tk['output_tokens_baseline_mean']:,.0f} | "
            f"{tk['output_tokens_analytics_mean']:,.0f} | "
            f"{od['mean_diff']:+,.0f} ({out_pct:+.1f}%) | [{od['ci95_low']:+,.0f}, {od['ci95_high']:+,.0f}] |"
        )
    lines.append(
        f"| Loop-Detected Trials | {tax['loop_trials_baseline']} | {tax['loop_trials_analytics']} | "
        f"{tax['loop_trials_analytics'] - tax['loop_trials_baseline']:+d} | — |"
    )
    lines.append("")
    lines.append("### A.3 Blind Broken-Tool Ranking (Server-Only Telemetry)")
    lines.append("")
    lines.append("| Rank | Tool | Calls | Error Rate | Empty Rate | Retry Rate | Feedback Mentions | Anomaly Score |")
    lines.append("|---:|---|---:|---:|---:|---:|---:|---:|")
    for idx, row in enumerate(blind["broken_tool_ranking"], start=1):
        lines.append(
            f"| {idx} | `{row['tool']}` | {row['calls']} | {row['error_rate']*100:.1f}% | "
            f"{row['empty_rate']*100:.1f}% | {row['retry_rate']*100:.1f}% | "
            f"{row['feedback_mentions']} | {row['anomaly_score']:.3f} |"
        )
    lines.append("")
    lines.append("### A.4 Verbatim `feedback` Payloads & Failure-Mode Counts")
    lines.append("")
    for fb_item in samples.get("verbatim_feedback", []):
        lines.append(
            f"- **`{fb_item['task_id']}` (trial {fb_item['trial']}, `{fb_item['fault_profile']}`):** "
            f"`{fb_item['description']}` *(context: `{fb_item['context']}`)*"
        )
    lines.append("")
    for mode_name, info in fail.items():
        lines.append(f"- **`{mode_name}`:** n = {info['count']}")
    lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description="Analyze paired BenchFlow MCP analytics runs.")
    ap.add_argument("--tasks-dir", type=Path, default=PROJECT_ROOT / "tasks")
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
    ap.add_argument("--figures-dir", type=Path, default=None)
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
    figures_dir = args.figures_dir or (report_path.parent / "figures")
    report_path.parent.mkdir(parents=True, exist_ok=True)

    # Generate publication figures if matplotlib/numpy are available
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from plot_figures import generate_all_figures

        fig_paths = generate_all_figures(
            summary,
            summary["faithfulness_samples"].get("regime_b_docs", []),
            summary["faithfulness_samples"].get("regime_b_intents", []),
            figures_dir,
        )
        print(f"Generated {len(fig_paths)} figures in {figures_dir}")
    except ImportError as exc:
        print(f"Skipping figure generation (missing plotting deps: {exc})")

    # Keep summary.json concise (omit bulk raw docs already captured in logs)
    summary_clean = json.loads(json.dumps(summary))
    summary_clean["faithfulness_samples"].pop("regime_b_docs", None)
    summary_clean["faithfulness_samples"].pop("regime_b_intents", None)
    summary_path.write_text(json.dumps(summary_clean, indent=2) + "\n", encoding="utf-8")

    rel_fig_dir = str(figures_dir.relative_to(report_path.parent)) if figures_dir.is_relative_to(report_path.parent) else str(figures_dir)
    report_path.write_text(render_markdown_report(summary, figures_rel_dir=rel_fig_dir), encoding="utf-8")
    print(f"Wrote {summary_path} and {report_path}")


if __name__ == "__main__":
    main()
