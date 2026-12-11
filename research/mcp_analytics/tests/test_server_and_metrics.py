"""Unit & integration tests for OpsLedger mock MCP server, portable tasks, and metrics."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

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
    precision_recall_f1,
    verify_hash_chain,
    wilson_ci,
)
from mcp_analytics.server import FAULT_PROFILES, OpsLedgerBackend, build_server, resolve_default_mode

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
