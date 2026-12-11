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
import math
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

try:
    from mcp_analytics.metrics import paired_non_inferiority_bound
except ImportError:
    def paired_non_inferiority_bound(
        base_pass: list[int],
        treat_pass: list[int],
        alpha: float = 0.05,
    ) -> dict[str, Any]:
        """Fallback one-sided 95% lower bound for paired pass-rate difference (treat - base)."""
        assert len(base_pass) == len(treat_pass)
        n = len(base_pass)
        adverse = sum(1 for b, t in zip(base_pass, treat_pass) if b == 1 and t == 0)
        favorable = sum(1 for b, t in zip(base_pass, treat_pass) if b == 0 and t == 1)
        obs_diff = (favorable - adverse) / n if n else 0.0
        if n == 0:
            lower = -1.0
            method = "empty"
        elif adverse == 0 and favorable == 0:
            # Exact one-sided Clopper-Pearson upper bound on adverse rate when 0/n adverse pairs
            lower = -(1.0 - (alpha ** (1.0 / n)))
            method = "exact_zero_discordant"
        else:
            z = 1.6448536269514722
            var = ((adverse + favorable) / n - obs_diff * obs_diff) / n
            lower = max(-1.0, obs_diff - z * math.sqrt(max(0.0, var)) - 1.0 / (2.0 * n))
            method = "paired_wald_cc"
        return {
            "n_pairs": n,
            "adverse_discordant": adverse,
            "favorable_discordant": favorable,
            "obs_diff": round(obs_diff, 4),
            "one_sided_95_lower": round(lower, 4),
            "method": method,
        }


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
        telemetry_present = bool(events) and any(e.get("event_type") == "server_start" for e in events)

        srv_metrics = extract_trial_server_metrics(
            events,
            planted_fault_tool=spec.get("planted_fault_tool"),
            planted_gap=spec.get("planted_gap"),
        )
        srv_metrics["telemetry_present"] = telemetry_present
        if not telemetry_present:
            srv_metrics["hash_chain_valid"] = False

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
    missing_baseline_tasks: list[dict[str, Any]] = []
    missing_analytics_tasks: list[dict[str, Any]] = []

    for idx in range(n_trials):
        b_map = _load_job_trials(baseline_dirs[idx], idx, "baseline", spec_by_id)
        a_map = _load_job_trials(analytics_dirs[idx], idx, "analytics", spec_by_id)
        for tid in task_ids:
            if tid in b_map:
                base_trials.append(b_map[tid])
            else:
                missing_baseline_tasks.append({"trial_idx": idx, "task_id": tid})
            if tid in a_map:
                ana_trials.append(a_map[tid])
            else:
                missing_analytics_tasks.append({"trial_idx": idx, "task_id": tid})
            if tid in b_map and tid in a_map:
                paired_rows.append((b_map[tid], a_map[tid]))

    pairs_complete = (not missing_baseline_tasks) and (not missing_analytics_tasks)
    all_loaded_trials = base_trials + ana_trials
    missing_telemetry_trials = sum(
        1 for t in all_loaded_trials if not t["server"].get("telemetry_present", False)
    )
    telemetry_complete_all = (
        bool(base_trials)
        and bool(ana_trials)
        and all(t["server"].get("telemetry_present", False) for t in all_loaded_trials)
    )

    # Valid-telemetry subsets for server-side averages & signal-quality denominators
    base_trials_tel = [b for b in base_trials if b["server"].get("telemetry_present", False)]
    ana_trials_tel = [a for a in ana_trials if a["server"].get("telemetry_present", False)]
    paired_rows_tel = [
        (b, a)
        for b, a in paired_rows
        if b["server"].get("telemetry_present", False) and a["server"].get("telemetry_present", False)
    ]

    # 1. Instrumentation tax & non-inferiority
    b_pass = [b["passed"] for b, _ in paired_rows]
    a_pass = [a["passed"] for _, a in paired_rows]
    b_rate = sum(b_pass) / len(b_pass) if b_pass else 0.0
    a_rate = sum(a_pass) / len(a_pass) if a_pass else 0.0
    pass_boot = paired_bootstrap_ci([float(x) for x in b_pass], [float(x) for x in a_pass])
    mcnemar = mcnemar_exact(b_pass, a_pass)
    ni_bound = paired_non_inferiority_bound(b_pass, a_pass)
    non_inferior = (
        pairs_complete
        and telemetry_complete_all
        and bool(paired_rows)
        and (ni_bound["one_sided_95_lower"] >= non_inferiority_margin)
    )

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
        [float(b["server"]["total_mcp_calls"]) for b, _ in paired_rows_tel],
        [float(a["server"]["total_mcp_calls"]) for _, a in paired_rows_tel],
    )
    domain_calls_boot = paired_bootstrap_ci(
        [float(b["server"]["domain_calls"]) for b, _ in paired_rows_tel],
        [float(a["server"]["domain_calls"]) for _, a in paired_rows_tel],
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
        if tokens_available and paired_rows
        else None
    )

    # Breakdown by regime
    regime_summary: dict[str, Any] = {}
    for regime in ("clean", "ambiguous_intent", "planted_fault", "capability_gap"):
        sub = [(b, a) for b, a in paired_rows if b["regime"] == regime]
        if not sub:
            continue
        sub_tel = [
            (b, a)
            for b, a in sub
            if b["server"].get("telemetry_present", False) and a["server"].get("telemetry_present", False)
        ]
        bp = [b["passed"] for b, _ in sub]
        ap = [a["passed"] for _, a in sub]
        regime_summary[regime] = {
            "n_pairs": len(sub),
            "baseline_pass_rate": round(sum(bp) / len(bp), 4),
            "analytics_pass_rate": round(sum(ap) / len(ap), 4),
            "delta_pp": round((sum(ap) / len(ap) - sum(bp) / len(bp)) * 100.0, 2),
            "baseline_mean_calls": (
                round(statistics.mean(b["server"]["total_mcp_calls"] for b, _ in sub_tel), 2) if sub_tel else 0.0
            ),
            "analytics_mean_calls": (
                round(statistics.mean(a["server"]["total_mcp_calls"] for _, a in sub_tel), 2) if sub_tel else 0.0
            ),
            "baseline_mean_exec_sec": round(statistics.mean(b["exec_sec"] for b, _ in sub), 2),
            "analytics_mean_exec_sec": round(statistics.mean(a["exec_sec"] for _, a in sub), 2),
        }

    # 2. Signal quality (Analytics condition, valid-telemetry trials only)
    fb_tp = sum(1 for a in ana_trials_tel if a["planted_fault_tool"] and a["server"]["called_feedback"])
    fb_fp = sum(1 for a in ana_trials_tel if not a["planted_fault_tool"] and a["server"]["called_feedback"])
    fb_fn = sum(1 for a in ana_trials_tel if a["planted_fault_tool"] and not a["server"]["called_feedback"])
    fb_metrics = precision_recall_f1(fb_tp, fb_fp, fb_fn)
    fb_acc_hits = sum(1 for a in ana_trials_tel if a["server"]["feedback_accurate"] is True)
    fb_metrics["diagnostic_accuracy_given_tp"] = round(fb_acc_hits / fb_tp, 4) if fb_tp else None

    gap_tp = sum(1 for a in ana_trials_tel if a["planted_gap"] and a["server"]["called_get_more_tools"])
    gap_fp = sum(1 for a in ana_trials_tel if not a["planted_gap"] and a["server"]["called_get_more_tools"])
    gap_fn = sum(1 for a in ana_trials_tel if a["planted_gap"] and not a["server"]["called_get_more_tools"])
    gap_metrics = precision_recall_f1(gap_tp, gap_fp, gap_fn)
    gap_spec_hits = sum(1 for a in ana_trials_tel if a["server"]["gap_specific"] is True)
    gap_metrics["specificity_given_tp"] = round(gap_spec_hits / gap_tp, 4) if gap_tp else None

    # run_id stitching & context quality across all analytics tool calls (valid-telemetry trials only)
    all_ana_events = [e for a in ana_trials_tel for e in a["events"]]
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
    fragmented_trials = sum(1 for a in ana_trials_tel if a["server"]["session_fragmented"])
    start_run_used_trials = sum(1 for a in ana_trials_tel if a["server"]["start_run_calls"] > 0)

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

    loop_trials_base = sum(1 for b in base_trials_tel if b["server"]["loop_detected"])
    loop_trials_ana = sum(1 for a in ana_trials_tel if a["server"]["loop_detected"])
    hash_valid_all = bool(all_loaded_trials) and all(t["server"]["hash_chain_valid"] for t in all_loaded_trials)

    # 3. Blind server-side reconstruction (server NDJSON logs ONLY, valid-telemetry trials)
    # 3a. Regime B intent clustering: one concatenated session context doc per trial
    reg_b_docs: list[str] = []
    reg_b_intents: list[str] = []
    for a in ana_trials_tel:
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
    bigram_counts = Counter(bg for a in ana_trials_tel for bg in a["server"]["bigrams"])

    # 3e. Per-fault-profile feedback recall + fallback-to-search_records detection
    fault_breakdown: dict[str, dict[str, Any]] = {}
    for fp in ("list_invoices_case_bug", "list_deployments_empty_prefix", "get_ticket_redacted_root_cause"):
        sub = [a for a in ana_trials_tel if a["fault_profile"] == fp]
        if not sub:
            continue
        fb_hits = sum(1 for a in sub if a["server"]["called_feedback"])
        fallback_hits = 0
        fallback_contexts: list[str] = []
        for a in sub:
            planted_tool = a.get("planted_fault_tool")
            trial_has_fallback = False
            prev_t = None
            for e in a["events"]:
                if e.get("event_type") != "tool_call":
                    continue
                t = e.get("tool")
                if t == "search_records" and planted_tool and prev_t == planted_tool:
                    ctx_s = str(e.get("context") or "").strip()
                    if ctx_s and not is_boilerplate_context(ctx_s):
                        trial_has_fallback = True
                        if len(fallback_contexts) < 3:
                            fallback_contexts.append(f"{prev_t}->search_records: {ctx_s}")
                prev_t = t
            if trial_has_fallback:
                fallback_hits += 1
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
        for a in ana_trials_tel
        for e in a["events"]
        if e.get("event_type") == "tool_call" and e.get("tool") == "feedback"
    ]

    verbatim_regime_b: dict[str, list[str]] = defaultdict(list)
    for a in ana_trials_tel:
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
        if not a["server"].get("telemetry_present", False):
            failure_examples["missing_server_telemetry"].append(
                {
                    "task_id": a["task_id"],
                    "trial": a["trial_idx"],
                    "regime": a["regime"],
                }
            )
            continue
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
            "expected_paired_rollouts": len(task_ids) * n_trials,
            "n_paired_rollouts": len(paired_rows),
            "pairs_complete": pairs_complete,
            "missing_baseline_tasks": missing_baseline_tasks,
            "missing_analytics_tasks": missing_analytics_tasks,
            "telemetry_complete_all": telemetry_complete_all,
            "missing_telemetry_trials": missing_telemetry_trials,
            "incomplete_experiment": not (pairs_complete and telemetry_complete_all),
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
            "non_inferiority_bound": ni_bound,
            "non_inferior_at_margin": non_inferior,
            "exec_sec": {
                "baseline_mean": round(statistics.mean(b["exec_sec"] for b, _ in paired_rows), 2) if paired_rows else 0.0,
                "analytics_mean": round(statistics.mean(a["exec_sec"] for _, a in paired_rows), 2) if paired_rows else 0.0,
                "paired_diff": exec_boot,
            },
            "trajectory_steps": {
                "baseline_mean": round(statistics.mean(b["trajectory_steps"] for b, _ in paired_rows), 2) if paired_rows else 0.0,
                "analytics_mean": round(statistics.mean(a["trajectory_steps"] for _, a in paired_rows), 2) if paired_rows else 0.0,
                "paired_diff": steps_boot,
            },
            "total_mcp_calls": {
                "baseline_mean": round(statistics.mean(b["server"]["total_mcp_calls"] for b, _ in paired_rows_tel), 2) if paired_rows_tel else 0.0,
                "analytics_mean": round(statistics.mean(a["server"]["total_mcp_calls"] for _, a in paired_rows_tel), 2) if paired_rows_tel else 0.0,
                "paired_diff": calls_boot,
            },
            "domain_mcp_calls": {
                "baseline_mean": round(statistics.mean(b["server"]["domain_calls"] for b, _ in paired_rows_tel), 2) if paired_rows_tel else 0.0,
                "analytics_mean": round(statistics.mean(a["server"]["domain_calls"] for _, a in paired_rows_tel), 2) if paired_rows_tel else 0.0,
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
                "start_run_used_rate": round(start_run_used_trials / len(ana_trials_tel), 4) if ana_trials_tel else 0.0,
                "fragmented_trials": fragmented_trials,
                "fragmentation_rate": round(fragmented_trials / len(ana_trials_tel), 4) if ana_trials_tel else 0.0,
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
    ni_bound = tax.get("non_inferiority_bound") or {
        "one_sided_95_lower": delta["ci95_low"],
        "method": "bootstrap_fallback",
        "adverse_discordant": mc.get("baseline_only_pass", 0),
        "favorable_discordant": mc.get("analytics_only_pass", 0),
    }
    non_inferior = bool(tax.get("non_inferior_at_margin", False))
    pairs_complete = bool(meta.get("pairs_complete", True))
    telemetry_complete = bool(meta.get("telemetry_complete_all", True))
    incomplete_exp = bool(meta.get("incomplete_experiment", not (pairs_complete and telemetry_complete)))
    missing_base = meta.get("missing_baseline_tasks") or []
    missing_ana = meta.get("missing_analytics_tasks") or []
    missing_tel_n = int(meta.get("missing_telemetry_trials", 0))

    tk = tax.get("tokens")
    has_tokens = isinstance(tk, dict) and bool(tk)
    tok_pct = (
        tk["paired_diff"]["mean_diff"] / tk["baseline_mean"] * 100.0
        if has_tokens and tk.get("baseline_mean")
        else None
    )
    out_pct = (
        tk["output_tokens_paired_diff"]["mean_diff"] / tk["output_tokens_baseline_mean"] * 100.0
        if has_tokens and tk.get("output_tokens_baseline_mean")
        else None
    )

    fb = sig["feedback"]
    gm = sig["get_more_tools"]
    rid = sig["run_id"]
    ctx = sig["context"]
    ic = blind["regime_b_intent_clustering"]
    fb_bd = blind.get("fault_profile_breakdown", {})

    def _fmt_score(val: float | None) -> str:
        return f"**{val * 100:.0f}%**" if isinstance(val, (int, float)) else "`not provided`"

    def _fmt_opt_rate(val: float | None) -> str:
        return f"`{val:.2f}`" if isinstance(val, (int, float)) else "`n/a`"

    surfaced_n = sum(1 for v in blind["surfaced_capability_gaps"].values() if v > 0)
    total_gaps_n = len(blind["surfaced_capability_gaps"])
    zero_gaps = [g for g, cnt in blind["surfaced_capability_gaps"].items() if cnt == 0]
    top_bigrams = blind.get("top_tool_bigrams") or []
    top_bg_name, top_bg_cnt = top_bigrams[0] if top_bigrams else ("none", 0)
    list_inv_bigrams = next((c for bg, c in top_bigrams if bg == "list_invoices->list_invoices"), 0)

    # Dynamic lookup of broken-tool rankings by tool name (1-indexed rank)
    tool_rank_map: dict[str, tuple[int, dict[str, Any]]] = {
        row["tool"]: (rank_i, row)
        for rank_i, row in enumerate(blind.get("broken_tool_ranking", []), start=1)
    }

    margin_pp = meta["non_inferiority_margin"] * 100.0
    ni_lower_pp = ni_bound["one_sided_95_lower"] * 100.0
    b_pass_pct = tax["baseline_pass_rate"] * 100.0
    a_pass_pct = tax["analytics_pass_rate"] * 100.0
    delta_pp = delta["mean_diff"] * 100.0
    exec_diff = tax["exec_sec"]["paired_diff"]["mean_diff"]
    loops_base = tax["loop_trials_baseline"]
    loops_ana = tax["loop_trials_analytics"]
    total_loops = loops_base + loops_ana

    # Dynamic verdict & headlines
    if incomplete_exp:
        verdict_label = "INCONCLUSIVE (INCOMPLETE EXPERIMENT)"
        abstract_acc_headline = "Incomplete experiment — non-inferiority cannot be certified."
    elif non_inferior:
        verdict_label = f"NON-INFERIOR (at {margin_pp:.1f} pp margin)"
        if abs(delta_pp) < 1e-6:
            abstract_acc_headline = (
                "No observed accuracy loss, with measurable frontdoor overhead."
                if exec_diff > 0 or (has_tokens and tk["paired_diff"]["mean_diff"] > 0)
                else "No observed accuracy loss and minimal runtime overhead."
            )
        elif delta_pp > 0:
            abstract_acc_headline = f"Non-inferior accuracy ({delta_pp:+.2f} pp) with measured instrumentation overhead."
        else:
            abstract_acc_headline = f"Non-inferior accuracy ({delta_pp:+.2f} pp, within {margin_pp:.1f} pp margin)."
    else:
        verdict_label = f"FAILED NON-INFERIORITY (at {margin_pp:.1f} pp margin)"
        abstract_acc_headline = f"Non-inferiority NOT established ({delta_pp:+.2f} pp; 1-sided 95% lower = {ni_lower_pp:+.2f} pp)."

    if has_tokens and tok_pct is not None:
        tok_abstract_clause = (
            f"changed total tokens by **{tok_pct:+.1f}%** ({tk['paired_diff']['mean_diff']:+,.0f} tokens/trial)"
        )
    elif has_tokens:
        tok_abstract_clause = f"changed total tokens by **{tk['paired_diff']['mean_diff']:+,.0f} tokens/trial**"
    else:
        tok_abstract_clause = "token telemetry was **unavailable**"

    rid_pct = rid["valid_rate"] * 100.0
    ctx_nb_pct = ctx["non_boilerplate_rate"] * 100.0
    gm_prec = gm["precision"]
    gm_rec_pct = gm["recall"] * 100.0
    fb_prec = fb["precision"]
    fb_rec_pct = fb["recall"] * 100.0

    schema_high = rid["valid_rate"] >= 0.95 and ctx["non_boilerplate_rate"] >= 0.95
    vol_low_recall = gm["recall"] < 0.8 or fb["recall"] < 0.8
    if schema_high and vol_low_recall:
        asymmetry_headline = "A sharp compliance asymmetry between schema-enforced arguments and voluntary tools."
    elif schema_high:
        asymmetry_headline = "High compliance across both schema-enforced arguments and voluntary tools."
    else:
        asymmetry_headline = "Mixed compliance across schema-enforced arguments and voluntary tools."

    gt_bd = fb_bd.get("get_ticket_redacted_root_cause")
    li_bd = fb_bd.get("list_invoices_case_bug")
    ld_bd = fb_bd.get("list_deployments_empty_prefix")

    if gt_bd and gt_bd["n_trials"] > 0:
        gt_fb_cnt = gt_bd["feedback_called"]
        gt_fall_cnt = gt_bd["fallback_to_search_trials"]
        gt_n = gt_bd["n_trials"]
        if gt_fb_cnt == 0 and gt_fall_cnt > 0:
            fault_abstract_headline = (
                "Voluntary `feedback` missed silent field corruption — fallback-bigram `context` mining caught it."
            )
        elif gt_fb_cnt > 0:
            fault_abstract_headline = (
                f"Silent field corruption triggered `feedback` in {gt_fb_cnt}/{gt_n} trials "
                f"and diagnostic fallback transitions in {gt_fall_cnt}/{gt_n} trials."
            )
        else:
            fault_abstract_headline = (
                f"Silent field corruption evaded both `feedback` (0/{gt_n}) and fallback transitions (0/{gt_n})."
            )
        fault_abstract_body = (
            f"On silent field corruption (`get_ticket_redacted_root_cause`), the agent called `feedback` "
            f"**{gt_fb_cnt}/{gt_n}** times, while diagnostic `get_ticket -> search_records` fallback transitions "
            f"with non-boilerplate `context` occurred in **{gt_fall_cnt}/{gt_n}** trials."
        )
    else:
        fault_abstract_headline = "Fault-detection effectiveness depends on fault observability."
        fault_abstract_body = (
            f"Overall voluntary `feedback` achieved **{fb_prec:.2f}** precision and **{fb_rec_pct:.1f}%** recall "
            f"(`{fb['tp']}/{fb['tp'] + fb['fn']}` planted-fault trials)."
        )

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
    if incomplete_exp:
        lines.append("> **WARNING — INCOMPLETE EXPERIMENT:**")
        if not pairs_complete:
            lines.append(
                f"> - Task pairs are incomplete: **{meta['n_paired_rollouts']}/{meta.get('expected_paired_rollouts', meta['n_paired_rollouts'])}** "
                f"paired rollouts loaded (`{len(missing_base)}` missing baseline task-trials, `{len(missing_ana)}` missing analytics task-trials)."
            )
            if missing_base:
                sample_mb = ", ".join(f"{m['task_id']}@t{m['trial_idx']}" for m in missing_base[:10])
                lines.append(f">   - Missing baseline: `{sample_mb}`" + (" ..." if len(missing_base) > 10 else ""))
            if missing_ana:
                sample_ma = ", ".join(f"{m['task_id']}@t{m['trial_idx']}" for m in missing_ana[:10])
                lines.append(f">   - Missing analytics: `{sample_ma}`" + (" ..." if len(missing_ana) > 10 else ""))
        if not telemetry_complete:
            lines.append(
                f"> - Server telemetry is incomplete: **{missing_tel_n}** rollout(s) lacked a valid `server_start` NDJSON log "
                "and were excluded from server-telemetry averages and signal-quality denominators."
            )
        lines.append(
            "> - Because completeness checks failed, `non_inferior_at_margin` is forced to `False` until all expected rollouts "
            "and telemetry logs are present."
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
        f"{meta['n_trials_per_condition']} independent trials = {meta['n_paired_rollouts'] * 2} paired rollouts** on "
        f"`{meta['agent']}` / `{meta['model']}`, zero prompt leakage) designed to **falsify** these four primitives rather "
        "than merely demonstrate them. Three empirical conclusions emerge:"
    )
    lines.append("")
    lines.append(
        f"1. **{abstract_acc_headline}** Task completion was **{a_pass_pct:.1f}% vs. {b_pass_pct:.1f}%** "
        f"(paired delta **{delta_pp:+.2f} pp**, one-sided 95% lower bound **{ni_lower_pp:+.2f} pp** vs. {margin_pp:.1f} pp margin → "
        f"**{verdict_label}**; **{loops_ana}** loop trials in analytics vs. **{loops_base}** in baseline). "
        f"On runtime cost, instrumentation {tok_abstract_clause} and shifted wall-clock latency by **{exec_diff:+.1f}s/trial**."
    )
    lines.append(
        f"2. **{asymmetry_headline}** Schema-required arguments achieved **{rid_pct:.1f}%** valid `run_id` compliance "
        f"(`{rid['missing_calls']}` missing, `{rid['hallucinated_calls']}` hallucinated across `{rid['total_domain_calls']}` domain calls) "
        f"and **{ctx_nb_pct:.1f}%** non-boilerplate `context` strings (`{ctx['total_context_calls']}` calls), recovering hidden "
        f"business intent from server-only logs at **ARI = {ic['ari']:.3f}** (chance = {ic['chance_ari_mean']:.3f}, "
        f"NMI = {ic['nmi']:.3f}). By contrast, voluntary virtual tools achieved **{gm_prec:.2f}** precision / **{gm_rec_pct:.1f}%** "
        f"recall for `get_more_tools` (FP = `{gm['fp']}`, surfacing {surfaced_n}/{total_gaps_n} missing capabilities) and "
        f"**{fb_prec:.2f}** precision / **{fb_rec_pct:.1f}%** recall for `feedback` (FP = `{fb['fp']}`)."
    )
    lines.append(f"3. **{fault_abstract_headline}** {fault_abstract_body}")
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
        f"we hold the **{meta['n_tasks']} tasks ($T$)**, **agent ($A$ = `{meta['agent']}`)**, **model ($M$ = `{meta['model']}`)**, "
        "and **deterministic verifier ($R$)** strictly fixed, and perturb only the **immutable environment state ($S$)** before the agent starts:"
    )
    lines.append("")
    lines.append(
        "- **One compact, realistic domain (`OpsLedger`):** 5 deterministic read-only tools (`search_records`, `get_customer`, "
        "`list_invoices`, `get_ticket`, `list_deployments`) backed by a seeded dataset of customers, invoices, incidents, and "
        "deployments. Both `baseline` and `analytics` modes share the exact same backend implementation (verified for bit-exact "
        "parity across all fault profiles in `pytest`), and total tool-description length stays inside the 4,096-char `ToolSearch` truncation budget."
    )
    lines.append(
        f"- **Zero prompt leakage & anti-cheating isolation:** None of the {meta['n_tasks']} task prompts ever mention `context`, `feedback`, "
        "`get_more_tools`, `run_id`, or `start_run`. The `baseline` vs. `analytics` mode is baked into a root-owned, read-only "
        "(`/etc/opsledger/mode`, `0444`) Docker base image (`opsledger-env:baseline` vs. `opsledger-env:analytics`), never passed "
        "through `agent_env`. Every server-side JSON-RPC call is written asynchronously via a non-blocking bounded queue into a "
        "SHA-256 hash-chained NDJSON log (`hash_chain_valid_all = "
        f"{'PASS' if meta['hash_chain_valid_all'] else 'FAIL'}`, `telemetry_complete_all = "
        f"{'PASS' if telemetry_complete else 'FAIL'}`, `pairs_complete = {'PASS' if pairs_complete else 'FAIL'}`)."
    )
    lines.append(
        "- **Four controlled task regimes** (hidden ground-truth metadata stored outside `/app` in `verifier/gold.json`): "
        "**Regime A (`clean`)** multi-step lookups testing accuracy parity and false positives; "
        "**Regime B (`ambiguous_intent`)** overlapping tool calls under hidden business goals (`revenue_audit`, "
        "`incident_triage`, `customer_renewal_risk`); "
        "**Regime C (`planted_fault`)** three distinct failure modes — an explicit HTTP 422 filter bug, a silent empty "
        "list, and a silent redacted field — all recoverable via workaround; and "
        "**Regime D (`capability_gap`)** write/action requests absent from the 5-tool set with a deterministic "
        "`MANUAL_REQUIRED:` fallback."
    )
    lines.append(
        f"- **Sanity checks before running the LLM:** BenchFlow `oracle` scored {_fmt_score(sc.get('oracle_baseline'))} "
        f"on baseline and {_fmt_score(sc.get('oracle_analytics'))} on analytics; `nop` scored "
        f"{_fmt_score(sc.get('nop_baseline'))} on baseline and {_fmt_score(sc.get('nop_analytics'))} on analytics."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. Does Instrumentation Hurt? Non-Inferiority & the Hidden Cost of `start_run`")
    lines.append("")
    lines.append(
        "The first risk of ACI-first analytics is **task degradation**: extra required arguments (`context`, `run_id`), an extra "
        "frontdoor step (`start_run`), and two non-functional virtual tools (`feedback`, `get_more_tools`) could distract the "
        f"agent, trigger infinite loops, or inflate latency. Across **{meta['n_paired_rollouts']} paired rollouts**, "
        f"baseline passed **{b_pass_pct:.1f}%** and analytics passed **{a_pass_pct:.1f}%** (paired delta = **{delta_pp:+.2f} pp**, "
        f"95% bootstrap CI `[{delta['ci95_low']*100:+.2f}, {delta['ci95_high']*100:+.2f}]` pp, "
        f"boundary-safe one-sided 95% lower bound = **{ni_lower_pp:+.2f} pp** via `{ni_bound['method']}`, "
        f"McNemar exact $p = {mc['p_value']:.4f}$, **{loops_base}** baseline / **{loops_ana}** analytics loop trials). "
        f"Against the pre-specified **{margin_pp:.1f} pp** non-inferiority margin, the verdict is **{verdict_label}**."
    )
    lines.append("")
    lines.append(f"![Instrumentation Tax]({figures_rel_dir}/fig1_instrumentation_tax.png)")
    lines.append("")
    domain_call_clause = (
        f"Domain tool calls per trial moved from `{tax['domain_mcp_calls']['baseline_mean']:.2f}` → "
        f"`{tax['domain_mcp_calls']['analytics_mean']:.2f}` (paired delta "
        f"`{tax['domain_mcp_calls']['paired_diff']['mean_diff']:+.2f}`, 95% CI "
        f"`[{tax['domain_mcp_calls']['paired_diff']['ci95_low']:+.2f}, {tax['domain_mcp_calls']['paired_diff']['ci95_high']:+.2f}]`), "
        f"while total MCP calls moved from `{tax['total_mcp_calls']['baseline_mean']:.2f}` → "
        f"`{tax['total_mcp_calls']['analytics_mean']:.2f}` (`{tax['total_mcp_calls']['paired_diff']['mean_diff']:+.2f}`)."
    )
    if has_tokens:
        td = tk["paired_diff"]
        tok_delta_str = (
            f"**{tok_pct:+.1f}%** (`{tk['baseline_mean']:,.0f}` → `{tk['analytics_mean']:,.0f}`, 95% CI "
            f"`[{td['ci95_low']:+,.0f}, {td['ci95_high']:+,.0f}]`)"
            if tok_pct is not None
            else f"**{td['mean_diff']:+,.0f} tokens** (`{tk['baseline_mean']:,.0f}` → `{tk['analytics_mean']:,.0f}`, 95% CI "
            f"`[{td['ci95_low']:+,.0f}, {td['ci95_high']:+,.0f}]`)"
        )
        lines.append(
            f"{domain_call_clause} Meanwhile, **total tokens shifted by {tok_delta_str}** and **execution time shifted by "
            f"{exec_diff:+.1f}s** (`{tax['exec_sec']['baseline_mean']:.1f}s` → `{tax['exec_sec']['analytics_mean']:.1f}s`)."
        )
    else:
        lines.append(
            f"{domain_call_clause} Token telemetry was unavailable in these rollouts; **execution time shifted by "
            f"{exec_diff:+.1f}s** (`{tax['exec_sec']['baseline_mean']:.1f}s` → `{tax['exec_sec']['analytics_mean']:.1f}s`)."
        )
    lines.append("")

    cap_gap = tax.get("by_regime", {}).get("capability_gap")
    cap_gap_clause = (
        f" In `capability_gap`, execution time moved from `{cap_gap['baseline_mean_exec_sec']:.1f}s` → "
        f"`{cap_gap['analytics_mean_exec_sec']:.1f}s`, where the agent can pay both `start_run` and a `get_more_tools` turn."
        if cap_gap
        else ""
    )
    if has_tokens:
        od = tk["output_tokens_paired_diff"]
        if out_pct is not None:
            out_clause = (
                f"**output tokens shifted by {out_pct:+.1f}%** "
                f"(`{tk['output_tokens_baseline_mean']:.0f}` → `{tk['output_tokens_analytics_mean']:.0f}`)"
            )
        else:
            out_clause = (
                f"**output tokens shifted by {od['mean_diff']:+.0f}** "
                f"(`{tk['output_tokens_baseline_mean']:.0f}` → `{tk['output_tokens_analytics_mean']:.0f}`)"
            )
        lines.append(
            f"> **Mechanism:** On short-horizon tasks, {out_clause}, while total tokens shifted by "
            f"`{tk['paired_diff']['mean_diff']:+,.0f}`/trial largely because a mandatory `start_run` frontdoor adds an "
            f"extra LLM round-trip that re-encodes the system prompt and tool schema prefix.{cap_gap_clause}"
        )
    else:
        lines.append(
            f"> **Mechanism:** Total MCP calls shifted by `{tax['total_mcp_calls']['paired_diff']['mean_diff']:+.2f}`/trial "
            f"(vs. `{tax['domain_mcp_calls']['paired_diff']['mean_diff']:+.2f}` domain calls), reflecting the extra turn(s) "
            f"from `start_run` and virtual tools.{cap_gap_clause}"
        )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 3. The Compliance Asymmetry: Schema-Enforced vs. Voluntary Primitives")
    lines.append("")
    lines.append(
        "Comparing schema-enforced parameters against voluntary virtual tools tests whether embedding analytics into the ACI "
        "determines unprompted adoption."
    )
    lines.append("")
    lines.append(f"![Compliance Asymmetry]({figures_rel_dir}/fig2_signal_quality_asymmetry.png)")
    lines.append("")
    lines.append(
        f"- **Schema-required arguments (`run_id` and `context`):** "
        f"Across `{rid['total_domain_calls']}` domain calls in the analytics condition, `start_run` was called in "
        f"**{rid['start_run_used_rate']*100:.1f}%** of sessions and the server-issued `run_id` was valid on "
        f"**{rid_pct:.1f}%** of calls (95% Wilson CI `[{rid['valid_rate_ci95'][0]*100:.1f}%, {rid['valid_rate_ci95'][1]*100:.1f}%]`; "
        f"`{rid['missing_calls']}` missing, `{rid['hallucinated_calls']}` hallucinated, `{rid['fragmented_trials']}` fragmented "
        f"sessions). On `{ctx['total_context_calls']}` context-bearing calls, **{ctx['non_empty_rate']*100:.1f}%** were non-empty "
        f"and **{ctx_nb_pct:.1f}%** were non-boilerplate (median `{ctx['median_words']}` words; mean `{ctx['mean_words']}` words)."
    )
    lines.append(
        f"- **Voluntary virtual tools (`get_more_tools` and `feedback`):** "
        f"`get_more_tools` achieved **{gm_prec:.2f}** precision (`FP = {gm['fp']}`, specificity given TP = "
        f"{_fmt_opt_rate(gm.get('specificity_given_tp'))}) and **{gm_rec_pct:.1f}%** recall "
        f"(`{gm['tp']}/{gm['tp'] + gm['fn']}` capability-gap trials). `feedback` achieved **{fb_prec:.2f}** precision "
        f"(`FP = {fb['fp']}`, diagnostic accuracy given TP = {_fmt_opt_rate(fb.get('diagnostic_accuracy_given_tp'))}) and "
        f"**{fb_rec_pct:.1f}%** recall (`{fb['tp']}/{fb['tp'] + fb['fn']}` planted-fault trials)."
    )
    lines.append("")
    if gm["recall"] > fb["recall"] and fb["recall"] > 0:
        ratio_clause = f"`get_more_tools` had {gm['recall'] / fb['recall']:.1f}× higher recall than `feedback` (`{gm_rec_pct:.1f}%` vs. `{fb_rec_pct:.1f}%`)."
    else:
        ratio_clause = f"Observed recall was `{gm_rec_pct:.1f}%` for `get_more_tools` vs. `{fb_rec_pct:.1f}%` for `feedback`."
    lines.append(
        "An agent optimizing for task completion *must* satisfy required parameters (`run_id`, `context`) to make forward "
        "progress, whereas calling an optional reporting tool after finding a workaround yields no direct reward toward "
        f"finishing the user's request. {ratio_clause}"
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Can the Server See Without the Trajectory? Blind Intent Reconstruction")
    lines.append("")
    lines.append(
        "High `context` compliance is meaningless if the strings merely echo tool names. To test **faithfulness**, Regime B "
        "intentionally invokes overlapping tools (`search_records`, `list_invoices`, `get_customer`) on the same customers "
        "under distinct hidden business goals (`revenue_audit`, `incident_triage`, `customer_renewal_risk`). We stripped away "
        f"all prompts, trajectories, and task IDs, embedded the **{ic['n_docs']}** server-only session `context` strings with "
        f"TF-IDF, and ran blind spherical $k$-means ($k={ic['k']}$)."
    )
    lines.append("")
    lines.append(f"![Blind Intent Clustering]({figures_rel_dir}/fig4_intent_clustering.png)")
    lines.append("")
    lines.append(
        f"With a bag-of-words TF-IDF representation (no dense neural encoder), server-only `context` strings "
        f"achieved **ARI = {ic['ari']:.4f}** (vs. **{ic['chance_ari_mean']:.4f}** permutation chance baseline) and "
        f"**NMI = {ic['nmi']:.4f}**. Inspecting verbatim `start_run.context` logs illustrates what the server observes:"
    )
    lines.append("")
    for intent_cls, items in sorted(samples.get("verbatim_regime_b_contexts", {}).items()):
        lines.append(f"- **`{intent_cls}`:**")
        for item in items:
            lines.append(f"  - `{item}`")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 5. The Silent-Failure Blind Spot — And Fallback-Bigram `context` Mining")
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
        "Figure 3 compares three server-side detection layers across each planted fault profile:"
    )
    lines.append("")

    for fp_key, fp_label, tool_name in [
        ("list_invoices_case_bug", "Explicit 422 errors (`list_invoices`)", "list_invoices"),
        ("list_deployments_empty_prefix", "Silent empty results (`list_deployments`)", "list_deployments"),
        ("get_ticket_redacted_root_cause", "Silent corrupted fields (`get_ticket`)", "get_ticket"),
    ]:
        rank_info = tool_rank_map.get(tool_name)
        bd_info = fb_bd.get(fp_key)
        if rank_info:
            rk, rrow = rank_info
            rank_str = (
                f"ranked **#{rk}** (`{rrow['anomaly_score']:.3f}` composite anomaly score: "
                f"`{rrow['error_rate']*100:.1f}%` error rate, `{rrow['empty_rate']*100:.1f}%` empty rate, "
                f"`{rrow['retry_rate']*100:.1f}%` within-`run_id` retry rate)"
            )
        else:
            rank_str = "had no recorded domain calls"
        if bd_info:
            bd_str = (
                f"triggered `feedback` in **{bd_info['feedback_called']}/{bd_info['n_trials']}** trials and "
                f"diagnostic `{tool_name} -> search_records` fallback transitions in "
                f"**{bd_info['fallback_to_search_trials']}/{bd_info['n_trials']}** trials"
            )
        else:
            bd_str = "had no trials in this run"
        lines.append(f"- **{fp_label}:** `{tool_name}` {rank_str}, and {bd_str}.")
    lines.append("")

    if gt_bd and gt_bd.get("sample_fallback_contexts"):
        lines.append("### Anatomy of a Silent Failure: Observed `get_ticket -> search_records` Fallback Contexts")
        lines.append("")
        lines.append(
            f"Stitching sessions via `run_id` surfaced diagnostic `get_ticket -> search_records` fallback transitions in "
            f"**{gt_bd['fallback_to_search_trials']}/{gt_bd['n_trials']}** trials (`feedback` called "
            f"**{gt_bd['feedback_called']}/{gt_bd['n_trials']}** times):"
        )
        lines.append("")
        lines.append("```text")
        for s in gt_bd["sample_fallback_contexts"]:
            lines.append(s)
        lines.append("```")
        lines.append("")

    lines.append(
        "Combining **`run_id` session stitching + `context` on `<planted_tool> -> search_records` fallback bigrams** "
        "provides a third detection layer alongside passive error/empty/retry metrics and voluntary `feedback`."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"## 6. Product Flywheel Signals Visible Across {meta['n_paired_rollouts']} Paired Sessions")
    lines.append("")
    lines.append(
        f"Across {meta['n_paired_rollouts']} paired sessions, server-only NDJSON logs produced concrete product signals "
        "without inspecting user prompts:"
    )
    lines.append("")
    zero_gap_clause = (
        f" Gaps with 0 calls: {', '.join(f'`{g}`' for g in zero_gaps)}."
        if zero_gaps
        else " Every planted capability gap received at least one call."
    )
    lines.append(
        f"1. **Capability-gap roadmap (`get_more_tools`):** Across **{blind['total_get_more_tools_calls']}** unprompted calls "
        f"({gm_prec*100:.1f}% precision, {loops_ana} analytics loop trials), **{surfaced_n} of {total_gaps_n}** planted missing "
        "actions surfaced automatically: "
        + (", ".join(f"`{g}` ({cnt})" for g, cnt in blind["surfaced_capability_gaps"].items()) or "none")
        + f".{zero_gap_clause}"
    )
    if top_bigrams:
        inv_note = (
            f" (`list_invoices -> list_invoices` appeared **{list_inv_bigrams}** times)"
            if top_bg_name != "list_invoices->list_invoices" and list_inv_bigrams > 0
            else ""
        )
        lines.append(
            f"2. **Workflow & batch-endpoint discovery via tool bigrams:** The #1 tool transition across the dataset was "
            f"**`{top_bg_name}` ({top_bg_cnt} occurrences)**{inv_note}. Repeated self-transitions inside a single `run_id` "
            "directly flag candidates for batch endpoints."
        )
    else:
        lines.append("2. **Workflow & batch-endpoint discovery via tool bigrams:** No tool bigrams were recorded.")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 7. Concrete Schema & Architecture Revisions")
    lines.append("")
    lines.append("These empirical results motivate three architecture takeaways:")
    lines.append("")
    if has_tokens and tok_pct is not None:
        rev1_tax = f"**{tok_pct:+.1f}%** token / **{exec_diff:+.1f}s** latency"
    elif has_tokens:
        rev1_tax = f"**{tk['paired_diff']['mean_diff']:+,.0f}** token / **{exec_diff:+.1f}s** latency"
    else:
        rev1_tax = f"**{exec_diff:+.1f}s** latency"
    lines.append(
        "1. **Replace the mandatory `start_run` frontdoor with lazy `run_id` minting.** "
        "Make `run_id` optional on the first domain call; when omitted, the server mints a `run_id` and returns it in the "
        f"response metadata (`_meta.run_id`). This targets the extra round-trip driving the observed {rev1_tax} delta "
        "on short-horizon tasks while preserving session stitching."
    )
    gt_fb_summary = (
        f" and {gt_bd['feedback_called']}/{gt_bd['n_trials']} on silent field corruption"
        if gt_bd and gt_bd["n_trials"] > 0
        else ""
    )
    lines.append(
        "2. **Pair voluntary `feedback` with passive telemetry and fallback-bigram `context` mining.** "
        f"Voluntary `feedback` achieved **{fb_prec:.2f}** precision and **{fb_rec_pct:.1f}%** overall recall{gt_fb_summary}. "
        "Treat `feedback` as a complementary signal alongside passive `error_rate`, `empty_rate`, within-`run_id` "
        "`retry_rate`, and diagnostic `<tool> -> search_records` fallback contexts."
    )
    lines.append(
        "3. **Evaluate `get_more_tools` loop safety and `context` schema enforcement directly.** "
        f"In this run, analytics experienced **{loops_ana}** loop trials (baseline: **{loops_base}**), "
        f"`get_more_tools` achieved **{gm_prec:.2f}** precision surfacing **{surfaced_n}/{total_gaps_n}** gaps, and "
        f"schema-required `context` achieved **{ctx_nb_pct:.1f}%** non-boilerplate compliance."
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## Appendix: Full Statistical Tables & Threats to Validity")
    lines.append("")
    lines.append("### A.1 Threats to Validity")
    lines.append("")
    lines.append(
        f"- **Single model/harness (`{meta['agent']}` / `{meta['model']}`):** Observed pass rates were "
        f"**{b_pass_pct:.1f}%** (baseline) vs. **{a_pass_pct:.1f}%** (analytics) with **{rid_pct:.1f}%** `run_id` and "
        f"**{ctx_nb_pct:.1f}%** non-boilerplate `context` compliance; other models or harnesses may behave differently."
    )
    if b_pass_pct >= 99.0 and a_pass_pct >= 99.0:
        lines.append(
            f"- **Task difficulty ceiling:** Because both conditions were near ceiling (`{b_pass_pct:.1f}%` vs. "
            f"`{a_pass_pct:.1f}%`), the bootstrap CI (`[{delta['ci95_low']*100:+.2f}, {delta['ci95_high']*100:+.2f}]` pp) "
            f"collapses at the boundary; we therefore gate non-inferiority on the boundary-safe one-sided 95% lower bound "
            f"(`{ni_lower_pp:+.2f}` pp via `{ni_bound['method']}`)."
        )
    else:
        lines.append(
            f"- **Statistical precision:** Across {meta['n_paired_rollouts']} paired rollouts, the paired bootstrap 95% CI "
            f"is `[{delta['ci95_low']*100:+.2f}, {delta['ci95_high']*100:+.2f}]` pp and the one-sided 95% lower bound is "
            f"`{ni_lower_pp:+.2f}` pp (`{ni_bound['method']}`)."
        )
    if has_tokens and tok_pct is not None:
        lines.append(
            f"- **Short-horizon sessions:** The relative token delta ({tok_pct:+.1f}%) reflects short-horizon sessions "
            "and may shrink on longer multi-turn trajectories."
        )
    else:
        lines.append(
            "- **Short-horizon sessions:** Relative overhead on short-horizon sessions may differ from longer multi-turn trajectories."
        )
    lines.append("")
    lines.append(f"### A.2 Paired Instrumentation Tax Summary (n = {meta['n_paired_rollouts']} Paired Rollouts)")
    lines.append("")
    lines.append("| Metric | Baseline Mean | Analytics Mean | Paired Delta (Analytics − Baseline) | 95% CI / Bound |")
    lines.append("|---|---:|---:|---:|---:|")
    lines.append(
        f"| Task Pass Rate | {b_pass_pct:.1f}% | {a_pass_pct:.1f}% | "
        f"{delta_pp:+.2f} pp | [{delta['ci95_low']*100:+.2f}, {delta['ci95_high']*100:+.2f}] pp |"
    )
    lines.append(
        f"| Non-Inferiority Bound (1-sided 95%) | — | — | "
        f"{ni_lower_pp:+.2f} pp (margin {margin_pp:.1f} pp) | `{ni_bound['method']}` ({'PASS' if non_inferior else 'FAIL'}) |"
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
    if has_tokens:
        td = tk["paired_diff"]
        od = tk["output_tokens_paired_diff"]
        tok_delta_cell = (
            f"{td['mean_diff']:+,.0f} ({tok_pct:+.1f}%)" if tok_pct is not None else f"{td['mean_diff']:+,.0f}"
        )
        out_delta_cell = (
            f"{od['mean_diff']:+,.0f} ({out_pct:+.1f}%)" if out_pct is not None else f"{od['mean_diff']:+,.0f}"
        )
        lines.append(
            f"| Total Tokens / Trial | {tk['baseline_mean']:,.0f} | {tk['analytics_mean']:,.0f} | "
            f"{tok_delta_cell} | [{td['ci95_low']:+,.0f}, {td['ci95_high']:+,.0f}] |"
        )
        lines.append(
            f"| Output Tokens / Trial | {tk['output_tokens_baseline_mean']:,.0f} | "
            f"{tk['output_tokens_analytics_mean']:,.0f} | "
            f"{out_delta_cell} | [{od['ci95_low']:+,.0f}, {od['ci95_high']:+,.0f}] |"
        )
    else:
        lines.append("| Total Tokens / Trial | unavailable | unavailable | — | — |")
        lines.append("| Output Tokens / Trial | unavailable | unavailable | — | — |")
    lines.append(
        f"| Loop-Detected Trials | {loops_base} | {loops_ana} | "
        f"{loops_ana - loops_base:+d} | — |"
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
