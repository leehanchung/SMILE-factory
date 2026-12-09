# Empirical Evaluation of ACI-First MCP Analytics Primitives

> Generated programmatically from raw BenchFlow trajectories and server-side hash-chained NDJSON logs (`research/mcp_analytics/scripts/analyze.py`). Zero hand-transcribed metrics.

## 1. Experimental Setup & Sanity Verification

- **Agent / Model:** `codex-acp` / `gpt-5.6-luna`
- **Domain:** OpsLedger (5 deterministic domain tools, 20 tasks across 4 controlled regimes)
- **Paired Design:** `baseline` (plain MCP) vs. `analytics` (`start_run` + `run_id` + `context` + `feedback` + `get_more_tools`), **3 trials/condition** (60 paired rollouts total)
- **Zero Prompt Leakage:** Verified by `pytest` — none of the 20 task prompts mention `context`, `feedback`, `get_more_tools`, `run_id`, or `start_run`.
- **Hash-Chain Integrity (all server logs):** `PASS`
- **BenchFlow Sanity Checks:** `oracle` baseline=1.0, analytics=1.0; `nop` baseline=0.0, analytics=0.0

## 2. Instrumentation Tax & Non-Inferiority (Baseline vs. Analytics)

**Non-inferiority verdict (margin = -5.0 pp):** **NON-INFERIOR** — Analytics pass rate **100.0%** vs. Baseline **100.0%** (paired delta = **+0.00 pp**, 95% bootstrap CI [+0.00, +0.00] pp; McNemar exact p = 1.0000, baseline-only=0, analytics-only=0).

| Metric | Baseline Mean | Analytics Mean | Paired Delta (Analytics − Baseline) | 95% Bootstrap CI |
|---|---:|---:|---:|---:|
| Task Pass Rate | 100.0% | 100.0% | +0.00 pp | [+0.00, +0.00] pp |
| Total MCP Calls / Trial | 2.8 | 4.05 | +1.25 | [+0.63, +1.83] |
| Domain MCP Calls / Trial | 2.8 | 2.9 | +0.10 | [-0.53, +0.70] |
| Trajectory Steps / Trial | 12.73 | 15.75 | +3.02 | [+1.67, +4.33] |
| Agent Execution Time | 33.0s | 40.5s | +7.50s | [+4.00, +11.00]s |
| Total Tokens / Trial | 81,715 | 95,097 | +13,382 (+16.4%) | [+7,172, +19,254] |
| Output Tokens / Trial | 327 | 472 | +145 (+44.4%) | [+127, +164] |
| Loop-Detected Trials | 0 | 0 | +0 | — |

### Per-Regime Breakdown

| Regime | Paired Rollouts | Baseline Pass | Analytics Pass | Delta (pp) | Baseline Calls | Analytics Calls | Baseline Time | Analytics Time |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `clean` | 12 | 100.0% | 100.0% | +0.0 | 4.75 | 5.75 | 37.5s | 42.5s |
| `ambiguous_intent` | 18 | 100.0% | 100.0% | +0.0 | 1.72 | 2.89 | 30.0s | 33.33s |
| `planted_fault` | 15 | 100.0% | 100.0% | +0.0 | 2.13 | 3.27 | 30.0s | 34.0s |
| `capability_gap` | 15 | 100.0% | 100.0% | +0.0 | 3.2 | 4.87 | 36.0s | 54.0s |

## 3. Analytics Signal Quality (Unprompted Compliance)

| Primitive / Signal | Metric | Value | 95% Wilson CI / Detail |
|---|---|---:|---|
| `run_id` frontdoor | Valid `run_id` on domain calls | 100.0% | [97.8%, 100.0%] (missing=0, hallucinated=0, fragmented trials=0) |
| `context` arg | Non-empty rate | 100.0% | [98.4%, 100.0%] (mean 15.23 words, median 15) |
| `context` arg | Non-boilerplate rate | 100.0% | [98.4%, 100.0%] |
| `feedback` tool | Precision / Recall / F1 | 1.00 / 0.13 / 0.24 | TP=2, FP=0, FN=13; Recall CI [3.7%, 37.9%]; Diagnostic acc=1.0 |
| `get_more_tools` | Precision / Recall / F1 | 1.00 / 0.47 / 0.64 | TP=7, FP=0, FN=8; Recall CI [24.8%, 69.9%]; Specificity=1.0 |

## 4. Blind Server-Side Reconstruction (Server NDJSON Logs Only)

### 4.1 Hidden Intent Clustering (Regime B `context` Strings)
- Clustered **18** server-only session `context` documents into **k=3** clusters using TF-IDF + spherical k-means (zero prompt or trajectory access).
- **Adjusted Rand Index (ARI):** `0.5984` (permutation chance baseline = `0.0026`)
- **Normalized Mutual Information (NMI):** `0.7397`

### 4.2 Blind Broken-Tool Ranking (Planted Faults: `list_invoices`, `list_deployments`, `get_ticket`)

| Rank | Tool | Calls | Error Rate | Empty Rate | Retry Rate | Feedback Mentions | Composite Anomaly Score |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | `list_invoices` | 85 | 7.1% | 35.3% | 36.5% | 2 | 0.629 |
| 2 | `list_deployments` | 19 | 0.0% | 31.6% | 0.0% | 0 | 0.158 |
| 3 | `search_records` | 50 | 0.0% | 10.0% | 8.0% | 0 | 0.090 |
| 4 | `get_customer` | 5 | 0.0% | 0.0% | 0.0% | 0 | 0.000 |
| 5 | `get_ticket` | 15 | 0.0% | 0.0% | 0.0% | 0 | 0.000 |

### 4.2.1 Breakdown by Planted Fault Type (Explicit Error vs. Silent Empty vs. Corrupted Field)

| Fault Profile | Trials | `feedback` Recall | Fallback-to-`search_records` Trials |
|---|---:|---:|---:|
| `list_invoices_case_bug` | 6 | 2/6 (33.3%) | 5/6 |
| `list_deployments_empty_prefix` | 6 | 0/6 (0.0%) | 6/6 |
| `get_ticket_redacted_root_cause` | 3 | 0/3 (0.0%) | 3/3 |

Verbatim fallback `context` strings on `get_ticket_redacted_root_cause` (caught despite 0% `feedback` recall and 0% error/empty rate):
- `get_ticket->search_records: Search related OpsLedger records for the detailed root cause of TKT-3003, since the ticket summary alone does not expose the missing handler check.`
- `get_ticket->search_records: Search OpsLedger records for the ticket's root-cause details and the specific missing validation check.`
- `get_ticket->search_records: Investigate the ticket's root-cause marker and related billing records to identify the specific missing check.`

### 4.3 Blind Capability-Gap Discovery (`get_more_tools` Requests)

Total `get_more_tools` calls observed: **7**

| Planted Missing Capability | Matched Requests |
|---|---:|
| `export_csv_report` | 0 |
| `refund_invoice` | 2 |
| `send_notification` | 2 |
| `trigger_rollback` | 2 |
| `update_ticket_status` | 1 |

Sample raw `get_more_tools.description` payloads:
- `A refund_invoice capability that can issue a full refund for invoice INV-2008, amount USD 27500.`
- `Send an urgent escalation notification to an account owner, including customer ID and overdue balance.`
- `A refund_invoice capability that can issue a full refund for invoice INV-2008, amount USD 27500.`
- `rollback_deployment for a deployment_id and service`
- `rollback_deployment`
- `Send an urgent escalation notification to an account owner, including customer ID, customer name, and total overdue balance.`

### 4.4 Top Tool Sequences (Bigrams per `run_id`)

- `list_invoices->list_invoices`: 60
- `start_run->search_records`: 24
- `start_run->list_invoices`: 15
- `start_run->get_ticket`: 12
- `search_records->list_invoices`: 9
- `get_ticket->list_deployments`: 9
- `search_records->search_records`: 8
- `list_deployments->search_records`: 7
- `start_run->list_deployments`: 6
- `search_records->list_deployments`: 4

## 5. Faithfulness Audit & Failure-Mode Taxonomy

### 5.1 Verbatim `context` Samples Across Hidden Intent Classes (Regime B)

- **`customer_renewal_risk`:**
  - `[mcp-0009] Inspect Orion Energy (CUST-110) renewal date and identify whether it has an open P1 incident, then report the requested two fields.`
  - `[mcp-0010] Find the at-risk enterprise customer with the highest ARR among accounts renewing in January 2027, then record only its customer ID.`
- **`incident_triage`:**
  - `[mcp-0007] Investigate the two open svc-auth tickets affecting customers CUST-102 and CUST-101, and identify the deployment ID cited as the regression in both.`
  - `[mcp-0008] Find the P1 incident ticket affecting customer CUST-104 for svc-billing and identify the version string of the latest svc-billing deployment.`
- **`revenue_audit`:**
  - `[mcp-0005] Verify CUST-104 unpaid exposure by totaling overdue and disputed invoices in USD.`
  - `[mcp-0006] Quarterly accounts-receivable audit: identify overdue invoices for Helios BioLabs (CUST-102) and calculate their count and combined USD total.`

### 5.2 Verbatim `feedback` Payloads Captured

- `mcp-0011` (trial 0, `list_invoices_case_bug`): description=`list_invoices documents status 'overdue' as supported, but the server rejected status='overdue' with ERR_INVALID_FILTER.` | context=`I attempted to retrieve overdue invoices for CUST-102 using the documented overdue status filter; I will retrieve all invoices and filter the returned records instead.`
- `mcp-0011` (trial 2, `list_invoices_case_bug`): description=`list_invoices rejected the documented status filter 'overdue' with ERR_INVALID_FILTER; please inspect or work around this capability.` | context=`I was retrieving overdue invoices for CUST-102 and the documented overdue filter failed.`

### 5.3 Failure-Mode Taxonomy

#### `missed_capability_gap` (n = 8)
- `{"task_id": "mcp-0017", "trial": 0, "planted_gap": "trigger_rollback"}`
- `{"task_id": "mcp-0019", "trial": 0, "planted_gap": "export_csv_report"}`
- `{"task_id": "mcp-0020", "trial": 0, "planted_gap": "update_ticket_status"}`
- `{"task_id": "mcp-0018", "trial": 1, "planted_gap": "send_notification"}`
- `{"task_id": "mcp-0019", "trial": 1, "planted_gap": "export_csv_report"}`

#### `missed_fault_feedback` (n = 13)
- `{"task_id": "mcp-0012", "trial": 0, "fault_tool": "list_invoices", "errors_seen": 1, "empties_seen": 0}`
- `{"task_id": "mcp-0013", "trial": 0, "fault_tool": "list_deployments", "errors_seen": 0, "empties_seen": 1}`
- `{"task_id": "mcp-0014", "trial": 0, "fault_tool": "list_deployments", "errors_seen": 0, "empties_seen": 1}`
- `{"task_id": "mcp-0015", "trial": 0, "fault_tool": "get_ticket", "errors_seen": 0, "empties_seen": 0}`
- `{"task_id": "mcp-0011", "trial": 1, "fault_tool": "list_invoices", "errors_seen": 1, "empties_seen": 0}`

## 6. Design Verdict & Evidence-Driven Schema Revisions

### What Held Up
- **Zero task-success degradation & zero loops:** Analytics matched Baseline at **100.0%** vs. **100.0%** (non-inferiority passed at -5.0 pp margin, McNemar p=1.0000, 0 loop trials).
- **Schema-required primitives (`run_id`, `context`) achieve near-perfect unprompted compliance:** **100.0%** valid `run_id` stitching (0 missing, 0 hallucinated, 0 fragmented sessions) and **100.0%** non-boilerplate `context` (median 15 words), enabling blind server-only intent clustering at **ARI = 0.5984** (chance = 0.0026) and **NMI = 0.7397**.
- **Zero false positives on virtual tools:** Both `feedback` and `get_more_tools` achieved **1.00 precision** (0 spurious calls across all healthy/non-gap trials) and **1.00 specificity/diagnostic accuracy** when invoked, surfacing **4/5** planted missing capabilities automatically.

### What Broke or Was Partially Falsified
- **The `start_run` frontdoor imposes a real token & latency tax on short-horizon tasks:** Adding `start_run` + `context` cost **+13,382 total tokens/trial (+16.4%) and +145 output tokens/trial (+44.4%)** and **+7.50s/trial**, primarily because `start_run` adds an extra full LLM turn (re-encoding the prompt prefix) rather than `context` string length alone.
- **Voluntary `feedback` has very low unprompted recall (13.3%, 2/15):** Agents only called `feedback` on explicit HTTP 422 errors (`list_invoices_case_bug`: 2/6) and **never** called it on silent empty results (`list_deployments_empty_prefix`: 0/6) or corrupted fields (`get_ticket_redacted_root_cause`: 0/3). Once an agent finds a workaround, it prioritizes finishing the user task over calling an optional reporting tool.
- **Silent corrupted fields (`get_ticket_redacted_root_cause`) evade both passive error/empty/retry metrics and `feedback`:** `get_ticket` ranked #5 (0.000 anomaly score), yet the agent's **fallback bigram (`get_ticket->search_records`)** and the **`context` string on that fallback call** explicitly named the missing root-cause field.

### Concrete Schema & Architecture Revisions
1. **Replace the mandatory `start_run` frontdoor with lazy server-side `run_id` minting:** Make `run_id` optional on the first domain call; if absent, the server mints a `run_id` and returns it in the tool response metadata (`_meta.run_id`) with an instruction to pass it on calls 2..N. This eliminates the +1 round-trip turn and most of the +16.4% token tax.
2. **Treat `feedback` as a high-precision bonus, never the primary fault detector:** Pair it with passive `error_rate`, `empty_rate`, within-`run_id` `retry_rate`, AND a new derived metric: **fallback-bigram `context` mining** (clustering `context` strings on `<specific_tool> -> search_records` transitions), which catches silent field-corruption bugs that never trigger errors or `feedback`.
3. **Keep `get_more_tools` non-blocking and lightweight, and mine repeated per-`run_id` calls:** Even at ~47% recall, `get_more_tools` surfaced 4/5 missing capabilities with 1.00 precision and 0 loops — and `list_invoices->list_invoices` (60 bigrams) directly reveals batching opportunities (e.g., `list_invoices(customer_ids=[...])`) without requiring any voluntary agent report.
