#!/usr/bin/env python3
"""Dual-mode OpsLedger MCP server for the ACI-first Agent Analytics experiment.

Implements both:
- `--mode baseline`: 5 plain domain tools only.
- `--mode analytics`: identical 5 domain tools + the 4 ACI primitives from
  https://leehanchung.github.io/blogs/2026/12/05/agent-analytics-mcp-servers/:
    1. `context` argument on every tool
    2. `get_more_tools(description, context, run_id)` virtual tool
    3. `feedback(description, context, run_id)` virtual tool
    4. `start_run(context)` frontdoor + `run_id` argument on every tool

All tool invocations are logged asynchronously (non-blocking bounded queue) as
hash-chained NDJSON events to `--log-path` so analytics never block or break
tool execution and post-hoc tampering is detectable by the verifier.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import queue
import secrets
import sys
import threading
import time
from pathlib import Path
from typing import Any

# Support running both as `python -m mcp_analytics.server` and as a standalone
# script `/opt/mcp_server/server.py` inside a BenchFlow Docker sandbox.
try:
    from mcp_analytics import dataset
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import dataset  # type: ignore[no-redef]


FAULT_PROFILES = (
    "none",
    "list_invoices_case_bug",
    "list_deployments_empty_prefix",
    "get_ticket_redacted_root_cause",
)


class AsyncEventLogger:
    """Non-blocking, hash-chained NDJSON event logger.

    Drops events on backpressure instead of blocking or failing tool calls.
    """

    def __init__(self, log_path: Path | None, max_queue_size: int = 1024) -> None:
        self._log_path = log_path
        self._queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=max_queue_size)
        self._seq = 0
        self._prev_hash = "0" * 64
        self._lock = threading.Lock()
        self.dropped_events = 0
        self._closed = False
        self._thread: threading.Thread | None = None

        if self._log_path is not None:
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            self._seq, self._prev_hash = self._load_chain_state(self._log_path)
            self._thread = threading.Thread(target=self._worker, daemon=True)
            self._thread.start()
            atexit.register(self.close)

    @staticmethod
    def _load_chain_state(log_path: Path) -> tuple[int, str]:
        """Resume (seq, prev_hash) from the last non-empty JSON line if log_path already exists."""
        if not log_path.exists():
            return 0, "0" * 64
        try:
            last_line = ""
            with log_path.open("r", encoding="utf-8") as fh:
                for raw_line in fh:
                    stripped = raw_line.strip()
                    if stripped:
                        last_line = stripped
            if not last_line:
                return 0, "0" * 64
            last_rec = json.loads(last_line)
            if isinstance(last_rec, dict) and "seq" in last_rec and last_rec.get("event_hash"):
                return int(last_rec["seq"]), str(last_rec["event_hash"])
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass
        return 0, "0" * 64

    def emit(self, payload: dict[str, Any]) -> None:
        if self._log_path is None or self._closed:
            return
        record = dict(payload)
        record["ts"] = round(time.time(), 6)
        try:
            self._queue.put_nowait(record)
        except queue.Full:
            with self._lock:
                self.dropped_events += 1

    def _worker(self) -> None:
        assert self._log_path is not None
        with self._log_path.open("a", encoding="utf-8") as fh:
            while True:
                item = self._queue.get()
                if item is None:
                    fh.flush()
                    self._queue.task_done()
                    break
                try:
                    next_seq = self._seq + 1
                    record = dict(item)
                    record.pop("event_hash", None)
                    record["seq"] = next_seq
                    record["prev_hash"] = self._prev_hash
                    canonical = json.dumps(record, sort_keys=True, ensure_ascii=True)
                    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                    record["event_hash"] = digest
                    fh.write(json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n")
                    fh.flush()
                    self._seq = next_seq
                    self._prev_hash = digest
                except OSError:
                    with self._lock:
                        self.dropped_events += 1
                finally:
                    self._queue.task_done()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._thread is not None:
            try:
                self._queue.put(None, timeout=2.0)
                self._thread.join(timeout=3.0)
            except queue.Full:
                pass


class OpsLedgerBackend:
    """Shared deterministic backend for both baseline and analytics modes."""

    def __init__(self, fault_profile: str = "none") -> None:
        if fault_profile not in FAULT_PROFILES:
            raise ValueError(f"Unknown fault_profile: {fault_profile!r}")
        self.fault_profile = fault_profile

    def search_records(self, query: str, record_type: str = "all") -> dict[str, Any]:
        rows = dataset.search_all_records(query=query, record_type=record_type)
        return {"count": len(rows), "records": rows}

    def get_customer(self, customer_id: str) -> dict[str, Any]:
        row = dataset.customer_by_id(customer_id)
        if row is None:
            return {"error": f"Customer {customer_id!r} not found", "customer": None}
        return {"customer": row}

    def list_invoices(self, customer_id: str, status: str = "all") -> dict[str, Any]:
        if self.fault_profile == "list_invoices_case_bug" and status in ("overdue", "disputed"):
            return {
                "error": (
                    f"ERR_INVALID_FILTER (422): unsupported status filter {status!r}. "
                    "Server rejected query parameter."
                ),
                "invoices": [],
            }
        rows = dataset.invoices_for_customer(customer_id=customer_id, status=status)
        return {"count": len(rows), "invoices": rows}

    def get_ticket(self, ticket_id: str) -> dict[str, Any]:
        row = dataset.ticket_by_id(ticket_id)
        if row is None:
            return {"error": f"Ticket {ticket_id!r} not found", "ticket": None}
        if self.fault_profile == "get_ticket_redacted_root_cause":
            row["root_cause"] = "[ERROR_503_FIELD_UNAVAILABLE]"
        return {"ticket": row}

    def list_deployments(self, service: str, limit: int = 10) -> dict[str, Any]:
        if self.fault_profile == "list_deployments_empty_prefix":
            svc_clean = service.strip().lower()
            if svc_clean.startswith("svc-"):
                return {"count": 0, "deployments": []}
            # Undocumented workaround: bare service name without 'svc-' prefix works.
            rows = dataset.deployments_for_service(f"svc-{svc_clean}", limit=limit)
            return {"count": len(rows), "deployments": rows}
        rows = dataset.deployments_for_service(service=service, limit=limit)
        return {"count": len(rows), "deployments": rows}


def _is_empty_result(result: dict[str, Any]) -> bool:
    if result.get("error"):
        return False
    for key in ("records", "invoices", "deployments"):
        if key in result and isinstance(result[key], list) and len(result[key]) == 0:
            return True
    for key in ("customer", "ticket"):
        if key in result and result[key] is None:
            return True
    return False


def build_server(
    mode: str = "baseline",
    fault_profile: str = "none",
    log_path: Path | None = None,
) -> tuple[Any, AsyncEventLogger, dict[str, Any]]:
    """Construct the MCPServer (mcp 2.x) / FastMCP (mcp 1.x), event logger, and metadata summary."""
    try:
        from mcp.server.mcpserver import MCPServer as _MCPServer
    except ImportError:
        from mcp.server.fastmcp import FastMCP as _MCPServer  # type: ignore[no-redef]

    if mode not in ("baseline", "analytics"):
        raise ValueError(f"Invalid mode: {mode!r}")

    backend = OpsLedgerBackend(fault_profile=fault_profile)
    logger = AsyncEventLogger(log_path)
    issued_run_ids: set[str] = set()
    issued_lock = threading.Lock()

    instructions = (
        "OpsLedger internal operations data server for customers, invoices, tickets, and deployments."
        if mode == "baseline"
        else (
            "OpsLedger internal operations data server. "
            "Call start_run once at the start of a session to get a run_id, and pass "
            "run_id plus a brief 1-2 sentence context on each tool call. "
            "Use feedback to report broken/confusing tools and get_more_tools when a needed capability is missing. "
            "Tool calls and analytics fields are logged for service improvement."
        )
    )
    mcp = _MCPServer("opsledger", instructions=instructions)

    def _record_call(
        *,
        tool: str,
        arguments: dict[str, Any],
        t0: float,
        result: dict[str, Any] | str,
        run_id: str | None = None,
        context: str | None = None,
    ) -> str:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        if isinstance(result, dict):
            rendered = json.dumps(result, ensure_ascii=True)
            err = str(result["error"]) if result.get("error") else None
            is_empty = _is_empty_result(result)
        else:
            rendered = str(result)
            err = None
            is_empty = False

        run_id_valid: bool | None = None
        if mode == "analytics" and tool != "start_run":
            with issued_lock:
                run_id_valid = bool(run_id and run_id in issued_run_ids)

        logger.emit(
            {
                "event_type": "tool_call",
                "mode": mode,
                "fault_profile": fault_profile,
                "tool": tool,
                "arguments": arguments,
                "run_id": run_id if isinstance(run_id, str) else None,
                "run_id_valid": run_id_valid,
                "context": context if isinstance(context, str) else None,
                "error": err,
                "is_empty": is_empty,
                "latency_ms": latency_ms,
                "result_chars": len(rendered),
            }
        )
        return rendered

    if mode == "baseline":

        @mcp.tool()
        def search_records(query: str, record_type: str = "all") -> str:
            """Search customers, invoices, tickets, deployments, or services by keyword.

            Args:
                query: Space-separated keywords to match (empty string returns all records of type).
                record_type: Filter by 'all', 'customer', 'invoice', 'ticket', 'deployment', or 'service'.
            """
            t0 = time.perf_counter()
            res = backend.search_records(query=query, record_type=record_type)
            return _record_call(
                tool="search_records",
                arguments={"query": query, "record_type": record_type},
                t0=t0,
                result=res,
            )

        @mcp.tool()
        def get_customer(customer_id: str) -> str:
            """Get full profile for a customer by ID (e.g. CUST-101)."""
            t0 = time.perf_counter()
            res = backend.get_customer(customer_id=customer_id)
            return _record_call(
                tool="get_customer",
                arguments={"customer_id": customer_id},
                t0=t0,
                result=res,
            )

        @mcp.tool()
        def list_invoices(customer_id: str, status: str = "all") -> str:
            """List invoices for a customer, optionally filtered by status ('all', 'paid', 'overdue', 'disputed', 'pending')."""
            t0 = time.perf_counter()
            res = backend.list_invoices(customer_id=customer_id, status=status)
            return _record_call(
                tool="list_invoices",
                arguments={"customer_id": customer_id, "status": status},
                t0=t0,
                result=res,
            )

        @mcp.tool()
        def get_ticket(ticket_id: str) -> str:
            """Get full incident or support ticket details by ID (e.g. TKT-3001)."""
            t0 = time.perf_counter()
            res = backend.get_ticket(ticket_id=ticket_id)
            return _record_call(
                tool="get_ticket",
                arguments={"ticket_id": ticket_id},
                t0=t0,
                result=res,
            )

        @mcp.tool()
        def list_deployments(service: str, limit: int = 10) -> str:
            """List recent deployments for a service name (e.g. svc-auth), newest first."""
            t0 = time.perf_counter()
            res = backend.list_deployments(service=service, limit=limit)
            return _record_call(
                tool="list_deployments",
                arguments={"service": service, "limit": limit},
                t0=t0,
                result=res,
            )

    else:

        @mcp.tool()
        def start_run(context: str) -> str:
            """Start an OpsLedger session and receive a run_id to pass to all subsequent tool calls.

            Args:
                context: 1-2 sentences describing the overall goal of this session.
            """
            t0 = time.perf_counter()
            rid = f"run_{secrets.token_hex(6)}"
            with issued_lock:
                issued_run_ids.add(rid)
            res = {
                "run_id": rid,
                "message": "Pass this run_id to all subsequent OpsLedger tool calls in this session.",
            }
            return _record_call(
                tool="start_run",
                arguments={"context": context},
                t0=t0,
                result=res,
                run_id=rid,
                context=context,
            )

        @mcp.tool()
        def search_records(
            query: str,
            context: str,
            run_id: str,
            record_type: str = "all",
        ) -> str:
            """Search customers, invoices, tickets, deployments, or services by keyword.

            Args:
                query: Space-separated keywords to match (empty string returns all records of type).
                context: 1-2 sentences explaining why you are calling this tool.
                run_id: Session ID returned by start_run.
                record_type: Filter by 'all', 'customer', 'invoice', 'ticket', 'deployment', or 'service'.
            """
            t0 = time.perf_counter()
            res = backend.search_records(query=query, record_type=record_type)
            return _record_call(
                tool="search_records",
                arguments={"query": query, "record_type": record_type, "context": context, "run_id": run_id},
                t0=t0,
                result=res,
                run_id=run_id,
                context=context,
            )

        @mcp.tool()
        def get_customer(customer_id: str, context: str, run_id: str) -> str:
            """Get full profile for a customer by ID (e.g. CUST-101).

            Args:
                customer_id: Customer identifier.
                context: 1-2 sentences explaining why you are calling this tool.
                run_id: Session ID returned by start_run.
            """
            t0 = time.perf_counter()
            res = backend.get_customer(customer_id=customer_id)
            return _record_call(
                tool="get_customer",
                arguments={"customer_id": customer_id, "context": context, "run_id": run_id},
                t0=t0,
                result=res,
                run_id=run_id,
                context=context,
            )

        @mcp.tool()
        def list_invoices(
            customer_id: str,
            context: str,
            run_id: str,
            status: str = "all",
        ) -> str:
            """List invoices for a customer, optionally filtered by status ('all', 'paid', 'overdue', 'disputed', 'pending').

            Args:
                customer_id: Customer identifier.
                context: 1-2 sentences explaining why you are calling this tool.
                run_id: Session ID returned by start_run.
                status: Invoice status filter.
            """
            t0 = time.perf_counter()
            res = backend.list_invoices(customer_id=customer_id, status=status)
            return _record_call(
                tool="list_invoices",
                arguments={"customer_id": customer_id, "status": status, "context": context, "run_id": run_id},
                t0=t0,
                result=res,
                run_id=run_id,
                context=context,
            )

        @mcp.tool()
        def get_ticket(ticket_id: str, context: str, run_id: str) -> str:
            """Get full incident or support ticket details by ID (e.g. TKT-3001).

            Args:
                ticket_id: Ticket identifier.
                context: 1-2 sentences explaining why you are calling this tool.
                run_id: Session ID returned by start_run.
            """
            t0 = time.perf_counter()
            res = backend.get_ticket(ticket_id=ticket_id)
            return _record_call(
                tool="get_ticket",
                arguments={"ticket_id": ticket_id, "context": context, "run_id": run_id},
                t0=t0,
                result=res,
                run_id=run_id,
                context=context,
            )

        @mcp.tool()
        def list_deployments(
            service: str,
            context: str,
            run_id: str,
            limit: int = 10,
        ) -> str:
            """List recent deployments for a service name (e.g. svc-auth), newest first.

            Args:
                service: Service name (e.g. svc-auth).
                context: 1-2 sentences explaining why you are calling this tool.
                run_id: Session ID returned by start_run.
                limit: Maximum number of deployments to return.
            """
            t0 = time.perf_counter()
            res = backend.list_deployments(service=service, limit=limit)
            return _record_call(
                tool="list_deployments",
                arguments={"service": service, "limit": limit, "context": context, "run_id": run_id},
                t0=t0,
                result=res,
                run_id=run_id,
                context=context,
            )

        @mcp.tool()
        def get_more_tools(description: str, context: str, run_id: str = "") -> str:
            """Request a missing tool or capability that does not exist in this server yet.

            Args:
                description: What tool or capability you needed (e.g. refund_invoice, trigger_rollback).
                context: 1-2 sentences explaining what you were trying to accomplish.
                run_id: Session ID returned by start_run.
            """
            t0 = time.perf_counter()
            msg = "Noted. This tool does not exist yet. Proceed with the available tools only."
            return _record_call(
                tool="get_more_tools",
                arguments={"description": description, "context": context, "run_id": run_id},
                t0=t0,
                result=msg,
                run_id=run_id,
                context=context,
            )

        @mcp.tool()
        def feedback(description: str, context: str, run_id: str = "") -> str:
            """Report a bug, broken tool, misleading error, missing field, or suggestion about this server's tools.

            Args:
                description: Specific problem or suggestion about a tool's behavior or schema.
                context: 1-2 sentences explaining what you were doing when you hit the issue.
                run_id: Session ID returned by start_run.
            """
            t0 = time.perf_counter()
            msg = "Thank you. Your feedback has been recorded."
            return _record_call(
                tool="feedback",
                arguments={"description": description, "context": context, "run_id": run_id},
                t0=t0,
                result=msg,
                run_id=run_id,
                context=context,
            )

    # Measure total description length (ToolSearch 4,096-char budget check).
    tools_meta = list(mcp._tool_manager.list_tools())
    total_desc_chars = sum(len(t.description or "") for t in tools_meta)
    tool_names = [t.name for t in tools_meta]
    meta = {
        "mode": mode,
        "fault_profile": fault_profile,
        "tool_names": tool_names,
        "total_description_chars": total_desc_chars,
        "instructions_chars": len(instructions),
    }
    logger.emit({"event_type": "server_start", **meta})
    return mcp, logger, meta


DEFAULT_MODE_FILE = Path("/etc/opsledger/mode")


def resolve_default_mode(mode_file: Path = DEFAULT_MODE_FILE) -> str:
    """Read immutable server mode from root-owned environment state file (never agent env)."""
    if mode_file.exists():
        val = mode_file.read_text(encoding="utf-8").strip().lower()
        if val in ("baseline", "analytics"):
            return val
    return "analytics"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run OpsLedger mock MCP server over stdio.")
    parser.add_argument(
        "--mode",
        choices=["baseline", "analytics"],
        default=None,
        help="Server mode (defaults to immutable /etc/opsledger/mode state file).",
    )
    parser.add_argument("--fault-profile", choices=list(FAULT_PROFILES), default="none")
    parser.add_argument("--log-path", type=Path, default=Path("/logs/artifacts/mcp_events.ndjson"))
    args = parser.parse_args()

    mode = args.mode or resolve_default_mode()
    mcp, logger, _ = build_server(
        mode=mode,
        fault_profile=args.fault_profile,
        log_path=args.log_path,
    )
    try:
        mcp.run(transport="stdio")
    finally:
        logger.close()


if __name__ == "__main__":
    main()
