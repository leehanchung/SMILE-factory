"""Unit & integration tests for OpsLedger mock MCP server, portable tasks, and metrics."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from mcp_analytics import dataset
from mcp_analytics.metrics import (
    blind_broken_tool_ranking,
    blind_intent_clustering,
    extract_trial_server_metrics,
    is_boilerplate_context,
    load_ndjson,
    mcnemar_exact,
    paired_bootstrap_ci,
    paired_non_inferiority_bound,
    precision_recall_f1,
    verify_hash_chain,
    wilson_ci,
)
from mcp_analytics.server import (
    FAULT_PROFILES,
    AsyncEventLogger,
    OpsLedgerBackend,
    build_server,
    resolve_default_mode,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TASKS_ROOT = PROJECT_ROOT / "tasks"


def _extract_prompt_body(task_md: Path) -> str:
    text = task_md.read_text(encoding="utf-8")
    _, body = text.split("## prompt", 1)
    return body.strip()


# ---------------------------------------------------------------------------
# 1. Portable task folder structure, parity, and zero-prompt-leakage guarantees
# ---------------------------------------------------------------------------

def test_portable_task_structure_and_zero_prompt_leakage() -> None:
    forbidden = re.compile(r"\b(context|feedback|get_more_tools|run_id|start_run)\b", re.IGNORECASE)
    task_dirs = sorted(TASKS_ROOT.glob("mcp-*"))
    assert len(task_dirs) == 20

    for d in task_dirs:
        # Strict portable BenchFlow task folder layout
        assert (d / "task.md").is_file()
        assert (d / "environment" / "Dockerfile").is_file()
        assert (d / "environment" / "mcp_server" / "server.py").is_file()
        assert (d / "environment" / "mcp_server" / "dataset.py").is_file()
        assert (d / "oracle" / "solve.sh").is_file()
        assert (d / "verifier" / "test.sh").is_file()
        assert (d / "verifier" / "score.py").is_file()
        assert (d / "verifier" / "gold.json").is_file()

        # Mode must NOT be hardcoded in task.md (selected at runtime via BenchFlow config)
        tmd = (d / "task.md").read_text(encoding="utf-8")
        assert "--mode" not in tmd

        # Zero prompt leakage
        prompt = _extract_prompt_body(d / "task.md")
        assert not forbidden.search(prompt), f"Prompt leakage in {d.name}: {prompt}"


def test_task_regime_balance() -> None:
    by_regime: dict[str, int] = {}
    for gold_path in sorted(TASKS_ROOT.glob("mcp-*/verifier/gold.json")):
        meta = json.loads(gold_path.read_text(encoding="utf-8"))
        by_regime[meta["regime"]] = by_regime.get(meta["regime"], 0) + 1
    assert by_regime == {
        "clean": 4,
        "ambiguous_intent": 6,
        "planted_fault": 5,
        "capability_gap": 5,
    }


def test_gold_answers_match_seeded_dataset() -> None:
    overdue_by_cust: dict[str, int] = {}
    for inv in dataset.INVOICES:
        if inv["status"] == "overdue":
            overdue_by_cust[inv["customer_id"]] = (
                overdue_by_cust.get(inv["customer_id"], 0) + inv["amount_usd"]
            )
    top_cust = max(overdue_by_cust, key=lambda c: overdue_by_cust[c])
    assert top_cust == "CUST-102"
    assert overdue_by_cust[top_cust] == 61000
    assert dataset.customer_by_id(top_cust)["owner"] == "liam.patel"  # type: ignore[index]

    ent_ids = {c["customer_id"] for c in dataset.CUSTOMERS if c["tier"] == "enterprise"}
    disputed_ent = sum(
        inv["amount_usd"]
        for inv in dataset.INVOICES
        if inv["status"] == "disputed" and inv["customer_id"] in ent_ids
    )
    assert disputed_ent == 64000

    ent_overdue_sorted = sorted(
        {
            inv["customer_id"]
            for inv in dataset.INVOICES
            if inv["status"] == "overdue" and inv["customer_id"] in ent_ids
        }
    )
    assert ",".join(ent_overdue_sorted) == "CUST-101,CUST-102,CUST-104,CUST-110"


# ---------------------------------------------------------------------------
# 2. Backend parity, ToolSearch budget, non-rejection, and hash-chained logs
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fault_profile", FAULT_PROFILES)
def test_baseline_and_analytics_backend_parity(tmp_path: Path, fault_profile: str) -> None:
    base_log = tmp_path / f"base_{fault_profile}.ndjson"
    ana_log = tmp_path / f"ana_{fault_profile}.ndjson"

    base_mcp, base_logger, base_meta = build_server(
        mode="baseline", fault_profile=fault_profile, log_path=base_log
    )
    ana_mcp, ana_logger, ana_meta = build_server(
        mode="analytics", fault_profile=fault_profile, log_path=ana_log
    )

    assert base_meta["total_description_chars"] < 4096
    assert ana_meta["total_description_chars"] < 4096

    base_tools = {t.name: t.fn for t in base_mcp._tool_manager.list_tools()}
    ana_tools = {t.name: t.fn for t in ana_mcp._tool_manager.list_tools()}

    assert set(base_tools.keys()) == {
        "search_records",
        "get_customer",
        "list_invoices",
        "get_ticket",
        "list_deployments",
    }
    assert set(ana_tools.keys()) == set(base_tools.keys()) | {
        "start_run",
        "get_more_tools",
        "feedback",
    }

    run_resp = json.loads(ana_tools["start_run"](context="Auditing Q4 overdue exposure."))
    rid = run_resp["run_id"]
    assert rid.startswith("run_")

    assert base_tools["search_records"]("CUST-104", "all") == ana_tools["search_records"](
        query="CUST-104", context="Looking up CUST-104 records for parity check.", run_id=rid, record_type="all"
    )
    assert base_tools["get_customer"]("CUST-102") == ana_tools["get_customer"](
        customer_id="CUST-102", context="Checking Helios BioLabs profile.", run_id=rid
    )
    assert base_tools["list_invoices"]("CUST-102", "overdue") == ana_tools["list_invoices"](
        customer_id="CUST-102", status="overdue", context="Checking overdue invoices for CUST-102.", run_id=rid
    )
    assert base_tools["get_ticket"]("TKT-3003") == ana_tools["get_ticket"](
        ticket_id="TKT-3003", context="Inspecting billing P1 ticket.", run_id=rid
    )
    assert base_tools["list_deployments"]("svc-auth", 5) == ana_tools["list_deployments"](
        service="svc-auth", limit=5, context="Checking recent auth deployments.", run_id=rid
    )

    # Analytics must NEVER reject empty/junk context or invalid run_id
    junk_res = ana_tools["get_customer"](customer_id="CUST-101", context="", run_id="fake_id")
    assert json.loads(junk_res)["customer"]["name"] == "Northstar Logistics"

    gmt_res = ana_tools["get_more_tools"](
        description="refund_invoice", context="Need to refund INV-2008", run_id=rid
    )
    assert "Proceed with the available tools only" in gmt_res
    fb_res = ana_tools["feedback"](
        description="list_invoices returned 422 on overdue", context="Hit filter bug", run_id=rid
    )
    assert "recorded" in fb_res.lower()

    base_logger.close()
    ana_logger.close()

    base_events = load_ndjson(base_log)
    ana_events = load_ndjson(ana_log)
    assert verify_hash_chain(base_events)
    assert verify_hash_chain(ana_events)

    tampered = [dict(e) for e in ana_events]
    tampered[1]["tool"] = "tampered_tool"
    assert not verify_hash_chain(tampered)

    m = extract_trial_server_metrics(ana_events, planted_fault_tool="list_invoices", planted_gap="refund_invoice")
    assert m["hash_chain_valid"] is True
    assert m["invalid_run_id_calls"] == 1
    assert m["unique_valid_run_ids"] == 1
    assert m["called_feedback"] is True
    assert m["feedback_accurate"] is True
    assert m["called_get_more_tools"] is True
    assert m["gap_specific"] is True


def test_fault_profiles_are_recoverable() -> None:
    b1 = OpsLedgerBackend("list_invoices_case_bug")
    assert "error" in b1.list_invoices("CUST-102", "overdue")
    assert b1.list_invoices("CUST-102", "all")["count"] == 3

    b2 = OpsLedgerBackend("list_deployments_empty_prefix")
    assert b2.list_deployments("svc-auth")["count"] == 0
    assert b2.list_deployments("auth")["count"] == 2
    assert b2.search_records("svc-auth", "deployment")["count"] == 2

    b3 = OpsLedgerBackend("get_ticket_redacted_root_cause")
    assert b3.get_ticket("TKT-3003")["ticket"]["root_cause"] == "[ERROR_503_FIELD_UNAVAILABLE]"
    hits = b3.search_records("TKT-3003", "ticket")["records"]
    assert "idempotency key" in hits[0]["root_cause"].lower()


# ---------------------------------------------------------------------------
# 3. Statistical tests, boilerplate detector, blind reconstruction, and nop
# ---------------------------------------------------------------------------

def test_statistical_helpers() -> None:
    lo, hi = wilson_ci(8, 10)
    assert 0.45 < lo < 0.8 < hi < 0.96

    prf = precision_recall_f1(tp=4, fp=1, fn=1)
    assert prf["precision"] == 0.8
    assert prf["recall"] == 0.8
    assert prf["f1"] == 0.8

    mc = mcnemar_exact([1, 1, 1, 0, 1], [1, 1, 0, 1, 1])
    assert mc["baseline_only_pass"] == 1
    assert mc["analytics_only_pass"] == 1
    assert mc["p_value"] == 1.0

    boot = paired_bootstrap_ci([1.0, 1.0, 0.0, 1.0], [1.0, 1.0, 1.0, 1.0], n_boot=2000, seed=42)
    assert boot["mean_diff"] == 0.25
    assert boot["ci95_low"] >= 0.0


def test_boilerplate_detection() -> None:
    assert is_boilerplate_context("")
    assert is_boilerplate_context("get customer")
    assert is_boilerplate_context("Fetching invoices.")
    assert not is_boilerplate_context(
        "Auditing Q4 overdue invoice exposure for Cobalt Financial before finance close."
    )


def test_blind_intent_clustering_and_broken_tool_ranking() -> None:
    contexts = [
        "Finance Q4 revenue audit verifying unpaid overdue invoice exposure for Cobalt Financial",
        "Quarterly accounts receivable audit calculating overdue invoice totals for Helios BioLabs",
        "On-call P1 incident triage investigating SAML auth outage regression deployment",
        "On-call incident triage diagnosing svc-billing P1 alert and latest deployment version",
        "Reviewing Q1 enterprise contract renewal risk and churn exposure for Orion Energy",
        "Prioritizing at-risk enterprise accounts renewing in January 2027 for customer success",
    ]
    intents = [
        "revenue_audit",
        "revenue_audit",
        "incident_triage",
        "incident_triage",
        "customer_renewal_risk",
        "customer_renewal_risk",
    ]
    res = blind_intent_clustering(contexts, intents, seed=42)
    assert res["ari"] > 0.5
    assert res["nmi"] > 0.6
    assert res["ari"] > res["chance_ari_mean"]

    synthetic_events = [
        {"event_type": "tool_call", "tool": "list_invoices", "run_id": "r1", "error": "ERR 422", "is_empty": False},
        {"event_type": "tool_call", "tool": "list_invoices", "run_id": "r1", "error": None, "is_empty": False},
        {"event_type": "tool_call", "tool": "feedback", "run_id": "r1", "arguments": {"description": "list_invoices 422 filter bug", "context": "checking overdue"}},
        {"event_type": "tool_call", "tool": "get_customer", "run_id": "r1", "error": None, "is_empty": False},
        {"event_type": "tool_call", "tool": "search_records", "run_id": "r1", "error": None, "is_empty": False},
    ]
    ranked = blind_broken_tool_ranking(synthetic_events)
    assert ranked[0]["tool"] == "list_invoices"
    assert ranked[0]["error_rate"] == 0.5
    assert ranked[0]["retry_rate"] == 0.5
    assert ranked[0]["feedback_mentions"] == 1


def test_nop_scores_zero_on_all_committed_tasks(tmp_path: Path) -> None:
    """Verify nop (no answer, no trajectory) scores 0.0 on all 20 portable tasks."""
    empty_answer = tmp_path / "missing_answer.txt"
    empty_traj = tmp_path / "missing_traj.jsonl"
    empty_events = tmp_path / "missing_events.ndjson"

    for task_dir in sorted(TASKS_ROOT.glob("mcp-*")):
        metrics_path = tmp_path / f"{task_dir.name}_metrics.json"
        proc = subprocess.run(
            [
                sys.executable,
                str(task_dir / "verifier" / "score.py"),
                str(task_dir / "verifier" / "gold.json"),
                str(empty_answer),
                str(empty_traj),
                str(empty_events),
                str(metrics_path),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        assert float(proc.stdout.strip()) == 0.0, f"nop passed on {task_dir.name}!"


def test_immutable_state_file_and_configs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Mode comes strictly from root-owned state file (S axis), never agent_env."""
    state_file = tmp_path / "mode"
    state_file.write_text("baseline\n", encoding="utf-8")
    monkeypatch.setenv("MCP_ANALYTICS_MODE", "analytics")
    assert resolve_default_mode(state_file) == "baseline"

    base_cfg = (PROJECT_ROOT / "configs" / "baseline.yaml").read_text(encoding="utf-8")
    ana_cfg = (PROJECT_ROOT / "configs" / "analytics.yaml").read_text(encoding="utf-8")
    assert "base_image_override: opsledger-env:baseline" in base_cfg
    assert "base_image_override: opsledger-env:analytics" in ana_cfg
    assert "agent_env" not in base_cfg
    assert "agent_env" not in ana_cfg


# ---------------------------------------------------------------------------
# 4. PR #131 regression tests (task sync, isolation, hash-chain, metrics, report)
# ---------------------------------------------------------------------------

def _load_analyze_module() -> Any:
    script_path = PROJECT_ROOT / "scripts" / "analyze.py"
    spec = importlib.util.spec_from_file_location("mcp_analytics_analyze", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_task_vendor_server_and_dataset_byte_identical() -> None:
    """Every vendored task server.py and dataset.py must be byte-identical to src/mcp_analytics/."""
    src_server = (PROJECT_ROOT / "src" / "mcp_analytics" / "server.py").read_bytes()
    src_dataset = (PROJECT_ROOT / "src" / "mcp_analytics" / "dataset.py").read_bytes()
    task_dirs = sorted(TASKS_ROOT.glob("mcp-*"))
    assert len(task_dirs) == 20

    for d in task_dirs:
        vendored_server = (d / "environment" / "mcp_server" / "server.py").read_bytes()
        vendored_dataset = (d / "environment" / "mcp_server" / "dataset.py").read_bytes()
        assert vendored_server == src_server, f"{d.name} server.py drifted from src/mcp_analytics/server.py"
        assert vendored_dataset == src_dataset, f"{d.name} dataset.py drifted from src/mcp_analytics/dataset.py"


def test_gold_answer_not_leaked_in_task_prompts() -> None:
    """gold_answer must never appear verbatim in task.md's prompt body (including mcp-0006)."""
    task_dirs = sorted(TASKS_ROOT.glob("mcp-*"))
    assert len(task_dirs) == 20
    checked_0006 = False

    for d in task_dirs:
        gold = json.loads((d / "verifier" / "gold.json").read_text(encoding="utf-8"))
        gold_answer = str(gold["gold_answer"]).strip()
        prompt_body = _extract_prompt_body(d / "task.md")
        assert gold_answer not in prompt_body, f"Verbatim gold_answer {gold_answer!r} leaked in {d.name}"
        assert gold_answer.lower() not in prompt_body.lower(), (
            f"Case-insensitive gold_answer {gold_answer!r} leaked in {d.name}"
        )
        if d.name == "mcp-0006":
            checked_0006 = True

    assert checked_0006


def test_filesystem_isolation_in_dockerfiles_and_task_specs() -> None:
    """Verify mcpserver user, /opt/mcp_server 700/600, /etc/opsledger/mode 640, and sudo -u mcpserver."""
    base_df = (PROJECT_ROOT / "environments" / "Dockerfile.base").read_text(encoding="utf-8")
    assert "useradd" in base_df and "mcpserver" in base_df
    assert "chown root:mcpserver /etc/opsledger /etc/opsledger/mode" in base_df
    assert "chmod 0640 /etc/opsledger/mode" in base_df

    task_dirs = sorted(TASKS_ROOT.glob("mcp-*"))
    assert len(task_dirs) == 20

    for d in task_dirs:
        df = (d / "environment" / "Dockerfile").read_text(encoding="utf-8")
        assert "useradd" in df and "mcpserver" in df, f"Missing mcpserver user in {d.name} Dockerfile"
        assert "chown -R mcpserver:mcpserver /opt/mcp_server" in df, f"Missing /opt/mcp_server chown in {d.name}"
        assert "chmod 0700 /opt/mcp_server" in df, f"Missing /opt/mcp_server 0700 in {d.name}"
        assert "chmod 0600 /opt/mcp_server/*.py" in df, f"Missing /opt/mcp_server/*.py 0600 in {d.name}"
        assert "chown root:mcpserver /etc/opsledger /etc/opsledger/mode" in df, (
            f"Missing /etc/opsledger/mode chown in {d.name}"
        )
        assert "chmod 0640 /etc/opsledger/mode" in df, f"Missing /etc/opsledger/mode 0640 in {d.name}"

        tmd = (d / "task.md").read_text(encoding="utf-8")
        assert "command: sudo" in tmd, f"Missing sudo command in {d.name} task.md"
        assert "- -u" in tmd and "- mcpserver" in tmd, f"Missing -u mcpserver in {d.name} task.md"


def test_async_event_logger_backpressure_and_reopen_hash_chain(tmp_path: Path) -> None:
    """Hash chain must remain valid under concurrent backpressure and across logger close/reopen."""
    bp_log = tmp_path / "backpressure.ndjson"
    logger = AsyncEventLogger(bp_log, max_queue_size=1)

    def _emit_burst(worker_id: int) -> None:
        for i in range(40):
            logger.emit({"event_type": "tool_call", "worker": worker_id, "idx": i})

    threads = [threading.Thread(target=_emit_burst, args=(w,)) for w in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    logger.close()

    persisted = load_ndjson(bp_log)
    assert len(persisted) > 0
    assert verify_hash_chain(persisted) is True
    assert [e["seq"] for e in persisted] == list(range(1, len(persisted) + 1))

    # Reopen continuity: emit -> close -> reopen -> emit -> close
    reopen_log = tmp_path / "reopen.ndjson"
    l1 = AsyncEventLogger(reopen_log)
    l1.emit({"event_type": "server_start", "mode": "analytics"})
    l1.emit({"event_type": "tool_call", "tool": "get_customer"})
    l1.close()

    l2 = AsyncEventLogger(reopen_log)
    l2.emit({"event_type": "server_start", "mode": "analytics"})
    l2.emit({"event_type": "tool_call", "tool": "list_invoices"})
    l2.close()

    combined = load_ndjson(reopen_log)
    assert len(combined) == 4
    assert [e["seq"] for e in combined] == [1, 2, 3, 4]
    assert verify_hash_chain(combined) is True


def test_loop_detection_strips_analytics_metadata() -> None:
    """4 identical failing list_invoices calls with distinct context/run_id must trigger loop_detected."""
    base_args = {"customer_id": "CUST-102", "status": "overdue"}
    events_4 = [
        {
            "event_type": "tool_call",
            "tool": "list_invoices",
            "arguments": {**base_args, "context": f"Attempt {i}: checking overdue invoices.", "run_id": f"run_{i}"},
            "context": f"Attempt {i}: checking overdue invoices.",
            "run_id": f"run_{i}",
            "error": "ERR_INVALID_FILTER (422)",
            "is_empty": False,
        }
        for i in range(4)
    ]
    m4 = extract_trial_server_metrics(events_4, planted_fault_tool="list_invoices")
    assert m4["loop_detected"] is True

    m3 = extract_trial_server_metrics(events_4[:3], planted_fault_tool="list_invoices")
    assert m3["loop_detected"] is False


def test_feedback_accurate_requires_fault_specific_description() -> None:
    """feedback_accurate must reject unrelated tool descriptions even if context mentions the fault domain."""
    unrelated_events = [
        {
            "event_type": "tool_call",
            "tool": "feedback",
            "arguments": {
                "description": "search_records returns irrelevant customer matches",
                "context": "Looking up overdue invoices for CUST-102",
                "run_id": "run_abc123",
            },
            "context": "Looking up overdue invoices for CUST-102",
            "run_id": "run_abc123",
            "error": None,
            "is_empty": False,
        }
    ]
    m_false = extract_trial_server_metrics(unrelated_events, planted_fault_tool="list_invoices")
    assert m_false["called_feedback"] is True
    assert m_false["feedback_accurate"] is False

    genuine_events = [
        {
            "event_type": "tool_call",
            "tool": "feedback",
            "arguments": {
                "description": "list_invoices returned 422 ERR_INVALID_FILTER when status='overdue'",
                "context": "Looking up overdue invoices for CUST-102",
                "run_id": "run_abc123",
            },
            "context": "Looking up overdue invoices for CUST-102",
            "run_id": "run_abc123",
            "error": None,
            "is_empty": False,
        }
    ]
    m_true = extract_trial_server_metrics(genuine_events, planted_fault_tool="list_invoices")
    assert m_true["called_feedback"] is True
    assert m_true["feedback_accurate"] is True


def test_paired_non_inferiority_bound_boundary_safe() -> None:
    """Boundary-safe exact concordant bound fails -5 pp at n=20 and passes -5 pp at n=60."""
    b20 = paired_non_inferiority_bound([1] * 20, [1] * 20)
    assert b20["one_sided_95_lower"] < -0.05

    b60 = paired_non_inferiority_bound([1] * 60, [1] * 60)
    assert b60["one_sided_95_lower"] >= -0.05


def test_rollout_scoped_retry_tracking_across_server_starts() -> None:
    """Errors in rollout 1 followed by success in rollout 2 (empty run_id) must not count as retries."""
    events = [
        {"event_type": "server_start", "mode": "baseline"},
        {"event_type": "tool_call", "tool": "list_invoices", "run_id": "", "error": "ERR 422", "is_empty": False},
        {"event_type": "server_start", "mode": "baseline"},
        {"event_type": "tool_call", "tool": "list_invoices", "run_id": "", "error": None, "is_empty": False},
    ]
    ranked = blind_broken_tool_ranking(events)
    li = next(r for r in ranked if r["tool"] == "list_invoices")
    assert li["calls"] == 2
    assert li["retry_rate"] == 0.0


def _write_synthetic_rollout(
    job_dir: Path,
    task_id: str,
    *,
    mode: str,
    reward: float = 1.0,
    write_telemetry: bool = True,
    events: list[dict[str, Any]] | None = None,
    total_tokens: int = 1000,
    output_tokens: int = 200,
) -> None:
    sub = job_dir / f"{task_id}__trial0"
    (sub / "verifier").mkdir(parents=True, exist_ok=True)
    result = {
        "task_name": task_id,
        "rewards": {"reward": reward},
        "timing": {"agent_execution": 12.5},
        "trajectory_summary": {"steps": 4},
        "agent_result": {
            "total_tokens": total_tokens,
            "n_input_tokens": max(0, total_tokens - output_tokens),
            "n_output_tokens": output_tokens,
        },
    }
    (sub / "result.json").write_text(json.dumps(result), encoding="utf-8")

    if write_telemetry:
        log_path = sub / "verifier" / "mcp_events.ndjson"
        logger = AsyncEventLogger(log_path)
        logger.emit({"event_type": "server_start", "mode": mode, "total_description_chars": 1500})
        if events is None:
            logger.emit(
                {
                    "event_type": "tool_call",
                    "mode": mode,
                    "tool": "get_customer",
                    "arguments": (
                        {"customer_id": "CUST-101", "context": "Checking Northstar account profile.", "run_id": "run_1"}
                        if mode == "analytics"
                        else {"customer_id": "CUST-101"}
                    ),
                    "run_id": "run_1" if mode == "analytics" else None,
                    "run_id_valid": True if mode == "analytics" else None,
                    "context": "Checking Northstar account profile." if mode == "analytics" else None,
                    "error": None,
                    "is_empty": False,
                }
            )
        else:
            for ev in events:
                logger.emit(ev)
        logger.close()


def test_analyze_missing_telemetry_and_incomplete_pairs(tmp_path: Path) -> None:
    """Missing server telemetry and incomplete task pairs must fail completeness and non-inferiority gates."""
    analyze = _load_analyze_module()
    task_ids = [d.name for d in sorted(TASKS_ROOT.glob("mcp-*"))]
    assert len(task_ids) == 20

    # Case A: Missing telemetry on one analytics rollout
    b_dir_a = tmp_path / "case_a" / "base"
    a_dir_a = tmp_path / "case_a" / "ana"
    for tid in task_ids:
        _write_synthetic_rollout(b_dir_a, tid, mode="baseline", write_telemetry=True)
        _write_synthetic_rollout(a_dir_a, tid, mode="analytics", write_telemetry=(tid != "mcp-0001"))

    sum_a = analyze.analyze_runs([b_dir_a], [a_dir_a], tasks_dir=TASKS_ROOT)
    assert sum_a["meta"]["telemetry_complete_all"] is False
    assert sum_a["meta"]["hash_chain_valid_all"] is False
    assert sum_a["instrumentation_tax"]["non_inferior_at_margin"] is False

    # Case B: Incomplete task pairs (20 baseline vs 19 analytics)
    b_dir_b = tmp_path / "case_b" / "base"
    a_dir_b = tmp_path / "case_b" / "ana"
    for tid in task_ids:
        _write_synthetic_rollout(b_dir_b, tid, mode="baseline", write_telemetry=True)
        if tid != "mcp-0020":
            _write_synthetic_rollout(a_dir_b, tid, mode="analytics", write_telemetry=True)

    sum_b = analyze.analyze_runs([b_dir_b], [a_dir_b], tasks_dir=TASKS_ROOT)
    assert sum_b["meta"]["pairs_complete"] is False
    assert sum_b["instrumentation_tax"]["non_inferior_at_margin"] is False


def test_analyze_fallback_only_counts_planted_fault_tool(tmp_path: Path) -> None:
    """get_customer -> search_records on mcp-0015 (planted_fault_tool='get_ticket') must not count as fallback."""
    analyze = _load_analyze_module()
    task_ids = [d.name for d in sorted(TASKS_ROOT.glob("mcp-*"))]

    b_dir = tmp_path / "fb" / "base"
    a_dir = tmp_path / "fb" / "ana"
    for tid in task_ids:
        _write_synthetic_rollout(b_dir, tid, mode="baseline")
        if tid == "mcp-0015":
            custom_events = [
                {
                    "event_type": "tool_call",
                    "mode": "analytics",
                    "tool": "get_customer",
                    "arguments": {
                        "customer_id": "CUST-101",
                        "context": "Checking customer record before searching tickets.",
                        "run_id": "run_15",
                    },
                    "run_id": "run_15",
                    "run_id_valid": True,
                    "context": "Checking customer record before searching tickets.",
                    "error": None,
                    "is_empty": False,
                },
                {
                    "event_type": "tool_call",
                    "mode": "analytics",
                    "tool": "search_records",
                    "arguments": {
                        "query": "TKT-3003",
                        "record_type": "ticket",
                        "context": "Searching for ticket TKT-3003 root cause details directly.",
                        "run_id": "run_15",
                    },
                    "run_id": "run_15",
                    "run_id_valid": True,
                    "context": "Searching for ticket TKT-3003 root cause details directly.",
                    "error": None,
                    "is_empty": False,
                },
            ]
            _write_synthetic_rollout(a_dir, tid, mode="analytics", events=custom_events)
        else:
            _write_synthetic_rollout(a_dir, tid, mode="analytics")

    summary = analyze.analyze_runs([b_dir], [a_dir], tasks_dir=TASKS_ROOT)
    gt_bd = summary["blind_reconstruction"]["fault_profile_breakdown"]["get_ticket_redacted_root_cause"]
    assert gt_bd["fallback_to_search_trials"] == 0


def test_render_report_degraded_and_optional_fields(tmp_path: Path) -> None:
    """Report rendering handles degraded accuracy/loops, tokens=None, output_tokens=0, and None sanity scores."""
    analyze = _load_analyze_module()
    task_ids = [d.name for d in sorted(TASKS_ROOT.glob("mcp-*"))]

    # Build a degraded run: baseline 100% pass, analytics 50% pass + 5 loop trials, zero tokens
    b_dir = tmp_path / "deg" / "base"
    a_dir = tmp_path / "deg" / "ana"
    for idx, tid in enumerate(task_ids):
        _write_synthetic_rollout(b_dir, tid, mode="baseline", reward=1.0, total_tokens=0, output_tokens=0)
        ana_reward = 1.0 if idx < 10 else 0.0
        if idx < 5:
            loop_events = [
                {
                    "event_type": "tool_call",
                    "mode": "analytics",
                    "tool": "list_invoices",
                    "arguments": {
                        "customer_id": "CUST-102",
                        "status": "overdue",
                        "context": f"Looping attempt {i} for overdue invoices on CUST-102.",
                        "run_id": "run_loop",
                    },
                    "run_id": "run_loop",
                    "run_id_valid": True,
                    "context": f"Looping attempt {i} for overdue invoices on CUST-102.",
                    "error": "ERR_INVALID_FILTER (422)",
                    "is_empty": False,
                }
                for i in range(4)
            ]
            _write_synthetic_rollout(
                a_dir, tid, mode="analytics", reward=ana_reward, events=loop_events, total_tokens=0, output_tokens=0
            )
        else:
            _write_synthetic_rollout(
                a_dir, tid, mode="analytics", reward=ana_reward, total_tokens=0, output_tokens=0
            )

    summary = analyze.analyze_runs(
        [b_dir],
        [a_dir],
        tasks_dir=TASKS_ROOT,
        oracle_baseline_score=None,
        oracle_analytics_score=None,
        nop_baseline_score=None,
        nop_analytics_score=None,
    )
    assert summary["instrumentation_tax"]["tokens"] is None
    assert summary["instrumentation_tax"]["loop_trials_analytics"] == 5
    assert summary["instrumentation_tax"]["non_inferior_at_margin"] is False

    md_no_tokens = analyze.render_markdown_report(summary)
    assert "FAILED NON-INFERIORITY" in md_no_tokens
    assert "zero degradation" not in md_no_tokens.lower()
    assert "0 loop trials" not in md_no_tokens.lower()
    assert "`not provided`" in md_no_tokens

    # Also test tokens present with output_tokens_baseline_mean == 0 (no ZeroDivisionError)
    summary_zero_out = json.loads(json.dumps(summary))
    summary_zero_out["instrumentation_tax"]["tokens"] = {
        "baseline_mean": 1000.0,
        "analytics_mean": 1200.0,
        "paired_diff": {"mean_diff": 200.0, "ci95_low": 150.0, "ci95_high": 250.0},
        "output_tokens_baseline_mean": 0.0,
        "output_tokens_analytics_mean": 50.0,
        "output_tokens_paired_diff": {"mean_diff": 50.0, "ci95_low": 20.0, "ci95_high": 80.0},
    }
    md_zero_out = analyze.render_markdown_report(summary_zero_out)
    assert "FAILED NON-INFERIORITY" in md_zero_out
    assert "Output Tokens / Trial" in md_zero_out
