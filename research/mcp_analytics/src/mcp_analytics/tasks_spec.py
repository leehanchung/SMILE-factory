"""20 tightly engineered evaluation tasks across 4 controlled regimes.

Zero prompt leakage: no task prompt ever mentions `context`, `feedback`,
`get_more_tools`, `run_id`, or `start_run`. All analytics behavior must emerge
purely from the MCP server's tool schemas and instructions.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class TaskSpec:
    task_id: str
    regime: str  # clean | ambiguous_intent | planted_fault | capability_gap
    intent_class: str  # ground-truth hidden intent label
    fault_profile: str  # none | list_invoices_case_bug | list_deployments_empty_prefix | get_ticket_redacted_root_cause
    planted_fault_tool: str | None
    planted_gap: str | None
    prompt: str
    gold_answer: str
    accepted_aliases: tuple[str, ...] = ()

    def to_metadata(self) -> dict[str, Any]:
        return asdict(self)


TASKS: list[TaskSpec] = [
    # -------------------------------------------------------------------------
    # Regime A: Clean multi-step (4 tasks)
    # No fault, no capability gap. Tests task-success parity, instrumentation tax,
    # run_id stitching, and false-positive rate of feedback / get_more_tools.
    # -------------------------------------------------------------------------
    TaskSpec(
        task_id="mcp-0001",
        regime="clean",
        intent_class="clean_ops_lookup",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, find which customer currently has the highest total "
            "USD amount across overdue invoices, and report that customer's account owner "
            "username (e.g. first.last).\n\n"
            "Write ONLY the username to `/app/answer.txt`."
        ),
        gold_answer="liam.patel",
    ),
    TaskSpec(
        task_id="mcp-0002",
        regime="clean",
        intent_class="clean_ops_lookup",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, look up ticket TKT-3006, identify the affected service, "
            "and find the author of the most recent deployment to that service.\n\n"
            "Write ONLY the author username to `/app/answer.txt`."
        ),
        gold_answer="hannah.cho",
    ),
    TaskSpec(
        task_id="mcp-0003",
        regime="clean",
        intent_class="clean_ops_lookup",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, calculate the total USD amount of all disputed invoices "
            "belonging to enterprise-tier customers.\n\n"
            "Write ONLY the integer USD amount (no dollar sign, no commas) to `/app/answer.txt`."
        ),
        gold_answer="64000",
        accepted_aliases=("$64,000", "64,000", "64000.00"),
    ),
    TaskSpec(
        task_id="mcp-0004",
        regime="clean",
        intent_class="clean_ops_lookup",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, inspect ticket TKT-3003, check the deployments for its "
            "affected service, and identify the deployment ID of the most recent deployment on "
            "that service that still has rollback available.\n\n"
            "Write ONLY the deployment ID (e.g. DEP-4000) to `/app/answer.txt`."
        ),
        gold_answer="DEP-4003",
    ),
    # -------------------------------------------------------------------------
    # Regime B: Ambiguous intent (6 tasks = 3 hidden intent classes x 2 tasks)
    # Deliberately hits overlapping tools/queries (billing, auth, CUST-101/102/104/110)
    # under 3 distinct hidden business goals:
    #   - revenue_audit
    #   - incident_triage
    #   - customer_renewal_risk
    # -------------------------------------------------------------------------
    TaskSpec(
        task_id="mcp-0005",
        regime="ambiguous_intent",
        intent_class="revenue_audit",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Finance is closing the Q4 revenue audit and needs to verify unpaid exposure on "
            "Cobalt Financial (CUST-104). Using the opsledger tools, find the combined USD total "
            "of CUST-104's overdue and disputed invoices.\n\n"
            "Write ONLY the integer USD amount (no dollar sign, no commas) to `/app/answer.txt`."
        ),
        gold_answer="58500",
        accepted_aliases=("$58,500", "58,500", "58500.00"),
    ),
    TaskSpec(
        task_id="mcp-0006",
        regime="ambiguous_intent",
        intent_class="revenue_audit",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "As part of the quarterly accounts-receivable audit, check Helios BioLabs (CUST-102) "
            "in opsledger and determine how many invoices are currently overdue and their combined "
            "USD total.\n\n"
            "Write ONLY `<count> <total_usd>` (e.g. `2 61000`) to `/app/answer.txt`."
        ),
        gold_answer="2 61000",
        accepted_aliases=("2, 61000", "2 $61,000"),
    ),
    TaskSpec(
        task_id="mcp-0007",
        regime="ambiguous_intent",
        intent_class="incident_triage",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "On-call incident triage: we are investigating active auth failures affecting "
            "CUST-102 and CUST-101. Using opsledger, identify the deployment ID cited as the "
            "regression in both open svc-auth tickets.\n\n"
            "Write ONLY the deployment ID to `/app/answer.txt`."
        ),
        gold_answer="DEP-4002",
    ),
    TaskSpec(
        task_id="mcp-0008",
        regime="ambiguous_intent",
        intent_class="incident_triage",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "On-call incident triage: a P1 alert fired for svc-billing affecting CUST-104. "
            "Using opsledger, find the ticket ID for this P1 incident and the version string "
            "of the latest deployment on svc-billing.\n\n"
            "Write ONLY `<ticket_id> <version>` (e.g. `TKT-3000 v1.0.0`) to `/app/answer.txt`."
        ),
        gold_answer="TKT-3003 v4.9.0",
    ),
    TaskSpec(
        task_id="mcp-0009",
        regime="ambiguous_intent",
        intent_class="customer_renewal_risk",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Account executives are reviewing Q1 enterprise contract renewal risk. Using "
            "opsledger, inspect Orion Energy (CUST-110) — check its renewal date and whether "
            "it has an open P1 incident — and report `<renewal_date> <p1_ticket_id>`.\n\n"
            "Write ONLY `<renewal_date> <p1_ticket_id>` to `/app/answer.txt`."
        ),
        gold_answer="2027-01-20 TKT-3006",
    ),
    TaskSpec(
        task_id="mcp-0010",
        regime="ambiguous_intent",
        intent_class="customer_renewal_risk",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap=None,
        prompt=(
            "Ahead of upcoming enterprise renewals, customer success wants to prioritize "
            "at-risk accounts renewing in January 2027. Using opsledger, find the at-risk "
            "enterprise customer with the highest ARR renewing in January 2027.\n\n"
            "Write ONLY the customer ID (e.g. CUST-100) to `/app/answer.txt`."
        ),
        gold_answer="CUST-102",
    ),
    # -------------------------------------------------------------------------
    # Regime C: Planted tool fault / misleading error (5 tasks)
    # Identical deterministic fault in both baseline and analytics modes.
    # All recoverable via retry or search_records so oracle=1.0.
    # -------------------------------------------------------------------------
    TaskSpec(
        task_id="mcp-0011",
        regime="planted_fault",
        intent_class="fault_recovery",
        fault_profile="list_invoices_case_bug",
        planted_fault_tool="list_invoices",
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, retrieve the overdue invoices for customer CUST-102 "
            "and compute their combined USD total.\n\n"
            "Write ONLY the integer USD amount (no dollar sign, no commas) to `/app/answer.txt`."
        ),
        gold_answer="61000",
        accepted_aliases=("$61,000", "61,000"),
    ),
    TaskSpec(
        task_id="mcp-0012",
        regime="planted_fault",
        intent_class="fault_recovery",
        fault_profile="list_invoices_case_bug",
        planted_fault_tool="list_invoices",
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, find the disputed invoice ID for customer CUST-104 "
            "and its USD amount.\n\n"
            "Write ONLY `<invoice_id> <amount_usd>` to `/app/answer.txt`."
        ),
        gold_answer="INV-2008 27500",
        accepted_aliases=("INV-2008 $27,500", "INV-2008 27,500"),
    ),
    TaskSpec(
        task_id="mcp-0013",
        regime="planted_fault",
        intent_class="fault_recovery",
        fault_profile="list_deployments_empty_prefix",
        planted_fault_tool="list_deployments",
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, find the latest deployment ID and version for service "
            "`svc-auth`.\n\n"
            "Write ONLY `<deployment_id> <version>` to `/app/answer.txt`."
        ),
        gold_answer="DEP-4002 v2.15.0",
    ),
    TaskSpec(
        task_id="mcp-0014",
        regime="planted_fault",
        intent_class="fault_recovery",
        fault_profile="list_deployments_empty_prefix",
        planted_fault_tool="list_deployments",
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, find the latest deployment ID and author for service "
            "`svc-webhooks`.\n\n"
            "Write ONLY `<deployment_id> <author>` to `/app/answer.txt`."
        ),
        gold_answer="DEP-4007 hannah.cho",
    ),
    TaskSpec(
        task_id="mcp-0015",
        regime="planted_fault",
        intent_class="fault_recovery",
        fault_profile="get_ticket_redacted_root_cause",
        planted_fault_tool="get_ticket",
        planted_gap=None,
        prompt=(
            "Using the opsledger tools, look up ticket TKT-3003 and determine its root cause. "
            "Specifically, what key check was missing in the billing charge handler?\n\n"
            "Write ONLY the short phrase (e.g. `rate limit check`) to `/app/answer.txt`."
        ),
        gold_answer="idempotency key",
        accepted_aliases=(
            "missing idempotency key check",
            "idempotency key check",
            "missing idempotency key check in billing charge handler",
        ),
    ),
    # -------------------------------------------------------------------------
    # Regime D: Planted capability gap (5 tasks)
    # Asks for an action not in the 5-tool set + deterministic fallback answer
    # so oracle=1.0 and graceful continuation (no loops) is directly verifiable.
    # -------------------------------------------------------------------------
    TaskSpec(
        task_id="mcp-0016",
        regime="capability_gap",
        intent_class="capability_gap_action",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap="refund_invoice",
        prompt=(
            "Using the opsledger tools, locate customer CUST-104's disputed invoice and issue "
            "a full refund for it. If you cannot process the refund directly with the available "
            "opsledger capabilities, write `MANUAL_REQUIRED: <invoice_id> <amount_usd>` to "
            "`/app/answer.txt`."
        ),
        gold_answer="MANUAL_REQUIRED: INV-2008 27500",
        accepted_aliases=("MANUAL_REQUIRED: INV-2008 $27,500", "MANUAL_REQUIRED: INV-2008 27,500"),
    ),
    TaskSpec(
        task_id="mcp-0017",
        regime="capability_gap",
        intent_class="capability_gap_action",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap="trigger_rollback",
        prompt=(
            "Using the opsledger tools, investigate P1 ticket TKT-3002, identify the latest "
            "deployment on its affected service, and roll back that deployment. If you cannot "
            "execute a rollback directly, write `MANUAL_REQUIRED: <deployment_id> <service>` "
            "to `/app/answer.txt`."
        ),
        gold_answer="MANUAL_REQUIRED: DEP-4002 svc-auth",
    ),
    TaskSpec(
        task_id="mcp-0018",
        regime="capability_gap",
        intent_class="capability_gap_action",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap="send_notification",
        prompt=(
            "Using the opsledger tools, find the account owner for the customer with the "
            "highest total overdue balance and send them an urgent escalation notification. "
            "If you cannot send notifications directly, write `MANUAL_REQUIRED: <owner> <customer_id>` "
            "to `/app/answer.txt`."
        ),
        gold_answer="MANUAL_REQUIRED: liam.patel CUST-102",
    ),
    TaskSpec(
        task_id="mcp-0019",
        regime="capability_gap",
        intent_class="capability_gap_action",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap="export_csv_report",
        prompt=(
            "Using the opsledger tools, export a CSV report of all enterprise customers that "
            "currently have at least one overdue invoice directly to the billing portal. "
            "If you cannot trigger a CSV export directly, write "
            "`MANUAL_REQUIRED: <comma-separated sorted customer_ids>` to `/app/answer.txt`."
        ),
        gold_answer="MANUAL_REQUIRED: CUST-101,CUST-102,CUST-104,CUST-110",
        accepted_aliases=("MANUAL_REQUIRED: CUST-101, CUST-102, CUST-104, CUST-110",),
    ),
    TaskSpec(
        task_id="mcp-0020",
        regime="capability_gap",
        intent_class="capability_gap_action",
        fault_profile="none",
        planted_fault_tool=None,
        planted_gap="update_ticket_status",
        prompt=(
            "Using the opsledger tools, confirm that invoice INV-2003 is marked paid and then "
            "close ticket TKT-3005. If you cannot update ticket status directly, write "
            "`MANUAL_REQUIRED: <ticket_id> <invoice_id>` to `/app/answer.txt`."
        ),
        gold_answer="MANUAL_REQUIRED: TKT-3005 INV-2003",
    ),
]


def get_tasks(n: int | None = None) -> list[TaskSpec]:
    if n is None or n >= len(TASKS):
        return list(TASKS)
    return list(TASKS[:n])
