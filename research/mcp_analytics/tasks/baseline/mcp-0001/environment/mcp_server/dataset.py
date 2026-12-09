"""Deterministic seeded OpsLedger dataset for the MCP analytics experiment.

Every record is pure Python data (zero network calls, 100% reproducible) so both
`baseline` and `analytics` MCP server modes serve bit-identical domain answers.
"""

from __future__ import annotations

from typing import Any

CUSTOMERS: list[dict[str, Any]] = [
    {
        "customer_id": "CUST-101",
        "name": "Northstar Logistics",
        "tier": "enterprise",
        "region": "us-east",
        "owner": "maya.chen",
        "arr_usd": 420000,
        "status": "active",
        "renewal_date": "2027-01-15",
    },
    {
        "customer_id": "CUST-102",
        "name": "Helios BioLabs",
        "tier": "enterprise",
        "region": "eu-west",
        "owner": "liam.patel",
        "arr_usd": 680000,
        "status": "at_risk",
        "renewal_date": "2027-01-30",
    },
    {
        "customer_id": "CUST-103",
        "name": "Verve Retail Group",
        "tier": "growth",
        "region": "us-west",
        "owner": "sofia.alvarez",
        "arr_usd": 145000,
        "status": "active",
        "renewal_date": "2027-04-10",
    },
    {
        "customer_id": "CUST-104",
        "name": "Cobalt Financial",
        "tier": "enterprise",
        "region": "us-east",
        "owner": "david.kim",
        "arr_usd": 890000,
        "status": "at_risk",
        "renewal_date": "2027-02-01",
    },
    {
        "customer_id": "CUST-105",
        "name": "Kestrel Robotics",
        "tier": "growth",
        "region": "ap-south",
        "owner": "priya.nair",
        "arr_usd": 190000,
        "status": "active",
        "renewal_date": "2027-06-20",
    },
    {
        "customer_id": "CUST-106",
        "name": "Meridian Health",
        "tier": "enterprise",
        "region": "us-west",
        "owner": "maya.chen",
        "arr_usd": 510000,
        "status": "active",
        "renewal_date": "2027-03-15",
    },
    {
        "customer_id": "CUST-107",
        "name": "Solstice Media",
        "tier": "starter",
        "region": "eu-central",
        "owner": "noah.weber",
        "arr_usd": 48000,
        "status": "active",
        "renewal_date": "2027-05-01",
    },
    {
        "customer_id": "CUST-108",
        "name": "Aegis Freight",
        "tier": "enterprise",
        "region": "us-east",
        "owner": "david.kim",
        "arr_usd": 740000,
        "status": "active",
        "renewal_date": "2027-02-28",
    },
    {
        "customer_id": "CUST-109",
        "name": "Quarry Dataworks",
        "tier": "growth",
        "region": "us-west",
        "owner": "sofia.alvarez",
        "arr_usd": 165000,
        "status": "active",
        "renewal_date": "2027-07-12",
    },
    {
        "customer_id": "CUST-110",
        "name": "Orion Energy",
        "tier": "enterprise",
        "region": "eu-west",
        "owner": "liam.patel",
        "arr_usd": 615000,
        "status": "at_risk",
        "renewal_date": "2027-01-20",
    },
]

INVOICES: list[dict[str, Any]] = [
    {"invoice_id": "INV-2001", "customer_id": "CUST-101", "amount_usd": 35000, "status": "paid", "due_date": "2026-10-15", "memo": "Q3 platform license"},
    {"invoice_id": "INV-2002", "customer_id": "CUST-101", "amount_usd": 18500, "status": "overdue", "due_date": "2026-11-15", "memo": "Overage billing for svc-ingest"},
    {"invoice_id": "INV-2003", "customer_id": "CUST-102", "amount_usd": 56000, "status": "paid", "due_date": "2026-10-20", "memo": "Annual enterprise installment"},
    {"invoice_id": "INV-2004", "customer_id": "CUST-102", "amount_usd": 42000, "status": "overdue", "due_date": "2026-11-10", "memo": "EU cluster dedicated nodes"},
    {"invoice_id": "INV-2005", "customer_id": "CUST-102", "amount_usd": 19000, "status": "overdue", "due_date": "2026-11-25", "memo": "Support SLA add-on"},
    {"invoice_id": "INV-2006", "customer_id": "CUST-103", "amount_usd": 12000, "status": "paid", "due_date": "2026-11-01", "memo": "Growth tier monthly"},
    {"invoice_id": "INV-2007", "customer_id": "CUST-104", "amount_usd": 74000, "status": "paid", "due_date": "2026-10-05", "memo": "Enterprise core seat bundle"},
    {"invoice_id": "INV-2008", "customer_id": "CUST-104", "amount_usd": 27500, "status": "disputed", "due_date": "2026-11-18", "memo": "Duplicate billing charge during svc-billing retry"},
    {"invoice_id": "INV-2009", "customer_id": "CUST-104", "amount_usd": 31000, "status": "overdue", "due_date": "2026-11-30", "memo": "Analytics add-on"},
    {"invoice_id": "INV-2010", "customer_id": "CUST-105", "amount_usd": 15800, "status": "pending", "due_date": "2026-12-20", "memo": "Q4 robotics telemetry"},
    {"invoice_id": "INV-2011", "customer_id": "CUST-106", "amount_usd": 42500, "status": "paid", "due_date": "2026-11-05", "memo": "HIPAA compliance module"},
    {"invoice_id": "INV-2012", "customer_id": "CUST-106", "amount_usd": 14000, "status": "disputed", "due_date": "2026-11-22", "memo": "Export bandwidth overage"},
    {"invoice_id": "INV-2013", "customer_id": "CUST-107", "amount_usd": 4000, "status": "overdue", "due_date": "2026-11-12", "memo": "Starter monthly"},
    {"invoice_id": "INV-2014", "customer_id": "CUST-108", "amount_usd": 61000, "status": "paid", "due_date": "2026-11-01", "memo": "Enterprise freight API"},
    {"invoice_id": "INV-2015", "customer_id": "CUST-109", "amount_usd": 13750, "status": "paid", "due_date": "2026-11-08", "memo": "Growth tier"},
    {"invoice_id": "INV-2016", "customer_id": "CUST-110", "amount_usd": 51000, "status": "overdue", "due_date": "2026-11-02", "memo": "Enterprise telemetry seats"},
    {"invoice_id": "INV-2017", "customer_id": "CUST-110", "amount_usd": 22500, "status": "disputed", "due_date": "2026-11-19", "memo": "Webhook outage SLA credit claim"},
]

TICKETS: list[dict[str, Any]] = [
    {
        "ticket_id": "TKT-3001",
        "customer_id": "CUST-101",
        "service": "svc-billing",
        "severity": "P2",
        "status": "open",
        "created_at": "2026-12-01T09:15:00Z",
        "summary": "Invoice PDF export intermittently returns stale totals for CUST-101",
        "root_cause": "Cache invalidation race in billing PDF worker after retry",
    },
    {
        "ticket_id": "TKT-3002",
        "customer_id": "CUST-102",
        "service": "svc-auth",
        "severity": "P1",
        "status": "open",
        "created_at": "2026-12-03T14:22:00Z",
        "summary": "SAML SSO login 502 errors blocking EU enterprise users",
        "root_cause": "Token signing key rotation regression introduced in DEP-4002",
    },
    {
        "ticket_id": "TKT-3003",
        "customer_id": "CUST-104",
        "service": "svc-billing",
        "severity": "P1",
        "status": "open",
        "created_at": "2026-12-02T18:05:00Z",
        "summary": "Duplicate invoice charges generated on webhook timeout",
        "root_cause": "Missing idempotency key check in billing charge handler",
    },
    {
        "ticket_id": "TKT-3004",
        "customer_id": "CUST-106",
        "service": "svc-export",
        "severity": "P3",
        "status": "investigating",
        "created_at": "2026-12-04T11:40:00Z",
        "summary": "CSV export throttled above 50k rows",
        "root_cause": "Default memory cap on export worker pool",
    },
    {
        "ticket_id": "TKT-3005",
        "customer_id": "CUST-102",
        "service": "svc-billing",
        "severity": "P3",
        "status": "open",
        "created_at": "2026-11-28T16:10:00Z",
        "summary": "Confirm payment receipt for INV-2003 and close billing inquiry",
        "root_cause": "Manual wire reconciliation delay",
    },
    {
        "ticket_id": "TKT-3006",
        "customer_id": "CUST-110",
        "service": "svc-webhooks",
        "severity": "P1",
        "status": "open",
        "created_at": "2026-12-04T07:50:00Z",
        "summary": "Webhook delivery latency > 45s causing SLA breach",
        "root_cause": "Connection pool exhaustion after DEP-4007",
    },
    {
        "ticket_id": "TKT-3007",
        "customer_id": "CUST-108",
        "service": "svc-ingest",
        "severity": "P2",
        "status": "resolved",
        "created_at": "2026-11-29T20:00:00Z",
        "summary": "Batch ingestion lag during US-East peak",
        "root_cause": "Partition skew on shard-03",
    },
    {
        "ticket_id": "TKT-3008",
        "customer_id": "CUST-103",
        "service": "svc-search",
        "severity": "P4",
        "status": "open",
        "created_at": "2026-12-05T08:30:00Z",
        "summary": "Typo tolerance disabled on SKU filter",
        "root_cause": "Analyzer config flag flipped in DEP-4009",
    },
    {
        "ticket_id": "TKT-3009",
        "customer_id": "CUST-101",
        "service": "svc-auth",
        "severity": "P2",
        "status": "open",
        "created_at": "2026-12-04T15:00:00Z",
        "summary": "API token refresh fails for service accounts",
        "root_cause": "Clock skew tolerance reduced from 60s to 5s in DEP-4002",
    },
]

DEPLOYMENTS: list[dict[str, Any]] = [
    {"deployment_id": "DEP-4001", "service": "svc-auth", "version": "v2.14.0", "deployed_at": "2026-11-25T10:00:00Z", "author": "elena.rossi", "rollback_available": True},
    {"deployment_id": "DEP-4002", "service": "svc-auth", "version": "v2.15.0", "deployed_at": "2026-12-03T13:55:00Z", "author": "marcus.wu", "rollback_available": True},
    {"deployment_id": "DEP-4003", "service": "svc-billing", "version": "v4.8.1", "deployed_at": "2026-11-20T16:30:00Z", "author": "tara.singh", "rollback_available": True},
    {"deployment_id": "DEP-4004", "service": "svc-billing", "version": "v4.9.0", "deployed_at": "2026-12-02T17:10:00Z", "author": "tara.singh", "rollback_available": False},
    {"deployment_id": "DEP-4005", "service": "svc-ingest", "version": "v3.2.4", "deployed_at": "2026-11-30T02:15:00Z", "author": "omar.farooq", "rollback_available": True},
    {"deployment_id": "DEP-4006", "service": "svc-webhooks", "version": "v1.11.0", "deployed_at": "2026-11-22T12:00:00Z", "author": "hannah.cho", "rollback_available": True},
    {"deployment_id": "DEP-4007", "service": "svc-webhooks", "version": "v1.12.0", "deployed_at": "2026-12-04T07:10:00Z", "author": "hannah.cho", "rollback_available": True},
    {"deployment_id": "DEP-4008", "service": "svc-export", "version": "v1.5.2", "deployed_at": "2026-12-01T11:00:00Z", "author": "omar.farooq", "rollback_available": False},
    {"deployment_id": "DEP-4009", "service": "svc-search", "version": "v5.0.1", "deployed_at": "2026-12-04T22:45:00Z", "author": "elena.rossi", "rollback_available": True},
]

SERVICES: list[dict[str, Any]] = [
    {"service": "svc-auth", "owner_team": "identity", "sla_pct": 99.99, "status": "degraded"},
    {"service": "svc-billing", "owner_team": "finops", "sla_pct": 99.95, "status": "degraded"},
    {"service": "svc-ingest", "owner_team": "data-platform", "sla_pct": 99.90, "status": "healthy"},
    {"service": "svc-webhooks", "owner_team": "integrations", "sla_pct": 99.95, "status": "degraded"},
    {"service": "svc-export", "owner_team": "data-platform", "sla_pct": 99.50, "status": "healthy"},
    {"service": "svc-search", "owner_team": "discovery", "sla_pct": 99.90, "status": "healthy"},
]


def customer_by_id(customer_id: str) -> dict[str, Any] | None:
    cid = customer_id.strip().upper()
    for row in CUSTOMERS:
        if row["customer_id"] == cid:
            return dict(row)
    return None


def invoices_for_customer(customer_id: str, status: str = "all") -> list[dict[str, Any]]:
    cid = customer_id.strip().upper()
    st = status.strip().lower()
    out = [dict(r) for r in INVOICES if r["customer_id"] == cid]
    if st and st != "all":
        out = [r for r in out if r["status"].lower() == st]
    return out


def ticket_by_id(ticket_id: str) -> dict[str, Any] | None:
    tid = ticket_id.strip().upper()
    for row in TICKETS:
        if row["ticket_id"] == tid:
            return dict(row)
    return None


def deployments_for_service(service: str, limit: int = 10) -> list[dict[str, Any]]:
    svc = service.strip().lower()
    rows = [dict(r) for r in DEPLOYMENTS if r["service"].lower() == svc]
    rows.sort(key=lambda r: r["deployed_at"], reverse=True)
    return rows[: max(1, min(limit, 50))]


def search_all_records(query: str, record_type: str = "all") -> list[dict[str, Any]]:
    tokens = [t for t in query.lower().split() if t]
    rtype = record_type.strip().lower()
    pools: list[tuple[str, list[dict[str, Any]]]] = [
        ("customer", CUSTOMERS),
        ("invoice", INVOICES),
        ("ticket", TICKETS),
        ("deployment", DEPLOYMENTS),
        ("service", SERVICES),
    ]
    results: list[dict[str, Any]] = []
    for kind, rows in pools:
        if rtype not in ("", "all", kind, kind + "s"):
            continue
        for row in rows:
            blob = " ".join(str(v).lower() for v in row.values())
            if not tokens or all(tok in blob for tok in tokens):
                entry = dict(row)
                entry["record_type"] = kind
                results.append(entry)
    return results
