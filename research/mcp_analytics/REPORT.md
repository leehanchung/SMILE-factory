# Can an MCP Server See What the Agent Is Thinking?
### An Empirical, Falsification-First Study of ACI-First MCP Analytics Primitives

> **Reproducibility note:** Every number, confidence interval, verbatim trace excerpt, and figure in this article is generated programmatically from raw BenchFlow rollouts and hash-chained server-side NDJSON logs by `research/mcp_analytics/scripts/analyze.py`.

---

## Abstract & Key Findings

An MCP server sits on the wrong side of an observability wall. While an agent's owner can inspect the full reasoning trajectory, the MCP provider only sees isolated JSON-RPC tool calls — it does not know *why* a tool was called, *which* calls belong to the same session under MCP's stateless 2026-07-28 transport, *whether* a tool confused the agent, or *what* missing capability forced the agent to give up. [*Designing MCP Servers for Agent Analytics*](https://leehanchung.github.io/blogs/2026/12/05/agent-analytics-mcp-servers/) proposes four Agent-Computer Interface (ACI) primitives to close that gap without access to client traces: a `context` argument on every tool, a `start_run` frontdoor + `run_id` argument for session stitching, and two virtual tools — `feedback` and `get_more_tools`.

We built a controlled BenchFlow evaluation (**20 mode-agnostic tasks × 2 conditions × 3 independent trials = 120 paired rollouts** on `codex-acp` / `gpt-5.6-luna`, zero prompt leakage) designed to **falsify** these four primitives rather than merely demonstrate them. Three empirical conclusions emerge:

1. **No observed accuracy loss, with measurable frontdoor overhead.** Task completion was **100.0% vs. 100.0%** (paired delta **+0.00 pp**, one-sided 95% lower bound **-4.87 pp** vs. -5.0 pp margin → **NON-INFERIOR (at -5.0 pp margin)**; **0** loop trials in analytics vs. **0** in baseline). On runtime cost, instrumentation changed total tokens by **+16.4%** (+13,382 tokens/trial) and shifted wall-clock latency by **+7.5s/trial**.
2. **A sharp compliance asymmetry between schema-enforced arguments and voluntary tools.** Schema-required arguments achieved **100.0%** valid `run_id` compliance (`0` missing, `0` hallucinated across `174` domain calls) and **100.0%** non-boilerplate `context` strings (`243` calls), recovering hidden business intent from server-only logs at **ARI = 0.598** (chance = 0.003, NMI = 0.740). By contrast, voluntary virtual tools achieved **1.00** precision / **46.7%** recall for `get_more_tools` (FP = `0`, surfacing 4/5 missing capabilities) and **1.00** precision / **13.3%** recall for `feedback` (FP = `0`).
3. **Voluntary `feedback` missed silent field corruption — fallback-bigram `context` mining caught it.** On silent field corruption (`get_ticket_redacted_root_cause`), the agent called `feedback` **0/3** times, while diagnostic `get_ticket -> search_records` fallback transitions with non-boilerplate `context` occurred in **3/3** trials.

---

## 1. Experimental Apparatus: Holding `T` Fixed, Perturbing Only `S`

Most tool-use evaluations accidentally test *instruction following* by hinting at the desired tool in the prompt, or confound the comparison by changing prompts across conditions. Following the evaluation-infrastructure decomposition $I_{\text{eval}} = \{T, A, M, S, C, R, \tau\}$ ([Lee, 2026](https://leehanchung.github.io/blogs/2026/06/13/hidden-technical-debt-agent-evaluation-infra/)), we hold the **20 tasks ($T$)**, **agent ($A$ = `codex-acp`)**, **model ($M$ = `gpt-5.6-luna`)**, and **deterministic verifier ($R$)** strictly fixed, and perturb only the **immutable environment state ($S$)** before the agent starts:

- **One compact, realistic domain (`OpsLedger`):** 5 deterministic read-only tools (`search_records`, `get_customer`, `list_invoices`, `get_ticket`, `list_deployments`) backed by a seeded dataset of customers, invoices, incidents, and deployments. Both `baseline` and `analytics` modes share the exact same backend implementation (verified for bit-exact parity across all fault profiles in `pytest`), and total tool-description length stays inside the 4,096-char `ToolSearch` truncation budget.
- **Zero prompt leakage & anti-cheating isolation:** None of the 20 task prompts ever mention `context`, `feedback`, `get_more_tools`, `run_id`, or `start_run`. The `baseline` vs. `analytics` mode is baked into a root-owned, read-only (`/etc/opsledger/mode`, `0444`) Docker base image (`opsledger-env:baseline` vs. `opsledger-env:analytics`), never passed through `agent_env`. Every server-side JSON-RPC call is written asynchronously via a non-blocking bounded queue into a SHA-256 hash-chained NDJSON log (`hash_chain_valid_all = PASS`, `telemetry_complete_all = PASS`, `pairs_complete = PASS`).
- **Four controlled task regimes** (hidden ground-truth metadata stored outside `/app` in `verifier/gold.json`): **Regime A (`clean`)** multi-step lookups testing accuracy parity and false positives; **Regime B (`ambiguous_intent`)** overlapping tool calls under hidden business goals (`revenue_audit`, `incident_triage`, `customer_renewal_risk`); **Regime C (`planted_fault`)** three distinct failure modes — an explicit HTTP 422 filter bug, a silent empty list, and a silent redacted field — all recoverable via workaround; and **Regime D (`capability_gap`)** write/action requests absent from the 5-tool set with a deterministic `MANUAL_REQUIRED:` fallback.
- **Sanity checks before running the LLM:** BenchFlow `oracle` scored **100%** on baseline and **100%** on analytics; `nop` scored **0%** on baseline and **0%** on analytics.

---

## 2. Does Instrumentation Hurt? Non-Inferiority & the Hidden Cost of `start_run`

The first risk of ACI-first analytics is **task degradation**: extra required arguments (`context`, `run_id`), an extra frontdoor step (`start_run`), and two non-functional virtual tools (`feedback`, `get_more_tools`) could distract the agent, trigger infinite loops, or inflate latency. Across **60 paired rollouts**, baseline passed **100.0%** and analytics passed **100.0%** (paired delta = **+0.00 pp**, 95% bootstrap CI `[+0.00, +0.00]` pp, boundary-safe one-sided 95% lower bound = **-4.87 pp** via `exact_concordant_bound_or_newcombe_paired`, McNemar exact $p = 1.0000$, **0** baseline / **0** analytics loop trials). Against the pre-specified **-5.0 pp** non-inferiority margin, the verdict is **NON-INFERIOR (at -5.0 pp margin)**.

![Instrumentation Tax](figures/fig1_instrumentation_tax.png)

Domain tool calls per trial moved from `2.80` → `2.90` (paired delta `+0.10`, 95% CI `[-0.53, +0.70]`), while total MCP calls moved from `2.80` → `4.05` (`+1.25`). Meanwhile, **total tokens shifted by **+16.4%** (`81,715` → `95,097`, 95% CI `[+7,172, +19,254]`)** and **execution time shifted by +7.5s** (`33.0s` → `40.5s`).

> **Mechanism:** On short-horizon tasks, **output tokens shifted by +44.4%** (`327` → `472`), while total tokens shifted by `+13,382`/trial largely because a mandatory `start_run` frontdoor adds an extra LLM round-trip that re-encodes the system prompt and tool schema prefix. In `capability_gap`, execution time moved from `36.0s` → `54.0s`, where the agent can pay both `start_run` and a `get_more_tools` turn.

---

## 3. The Compliance Asymmetry: Schema-Enforced vs. Voluntary Primitives

Comparing schema-enforced parameters against voluntary virtual tools tests whether embedding analytics into the ACI determines unprompted adoption.

![Compliance Asymmetry](figures/fig2_signal_quality_asymmetry.png)

- **Schema-required arguments (`run_id` and `context`):** Across `174` domain calls in the analytics condition, `start_run` was called in **100.0%** of sessions and the server-issued `run_id` was valid on **100.0%** of calls (95% Wilson CI `[97.8%, 100.0%]`; `0` missing, `0` hallucinated, `0` fragmented sessions). On `243` context-bearing calls, **100.0%** were non-empty and **100.0%** were non-boilerplate (median `15` words; mean `15.23` words).
- **Voluntary virtual tools (`get_more_tools` and `feedback`):** `get_more_tools` achieved **1.00** precision (`FP = 0`, specificity given TP = `1.00`) and **46.7%** recall (`7/15` capability-gap trials). `feedback` achieved **1.00** precision (`FP = 0`, diagnostic accuracy given TP = `1.00`) and **13.3%** recall (`2/15` planted-fault trials).

An agent optimizing for task completion *must* satisfy required parameters (`run_id`, `context`) to make forward progress, whereas calling an optional reporting tool after finding a workaround yields no direct reward toward finishing the user's request. `get_more_tools` had 3.5× higher recall than `feedback` (`46.7%` vs. `13.3%`).

---

## 4. Can the Server See Without the Trajectory? Blind Intent Reconstruction

High `context` compliance is meaningless if the strings merely echo tool names. To test **faithfulness**, Regime B intentionally invokes overlapping tools (`search_records`, `list_invoices`, `get_customer`) on the same customers under distinct hidden business goals (`revenue_audit`, `incident_triage`, `customer_renewal_risk`). We stripped away all prompts, trajectories, and task IDs, embedded the **18** server-only session `context` strings with TF-IDF, and ran blind spherical $k$-means ($k=3$).

![Blind Intent Clustering](figures/fig4_intent_clustering.png)

With a bag-of-words TF-IDF representation (no dense neural encoder), server-only `context` strings achieved **ARI = 0.5984** (vs. **0.0026** permutation chance baseline) and **NMI = 0.7397**. Inspecting verbatim `start_run.context` logs illustrates what the server observes:

- **`customer_renewal_risk`:**
  - `[mcp-0009] Inspect Orion Energy (CUST-110) renewal date and identify whether it has an open P1 incident, then report the requested two fields.`
  - `[mcp-0010] Find the at-risk enterprise customer with the highest ARR among accounts renewing in January 2027, then record only its customer ID.`
- **`incident_triage`:**
  - `[mcp-0007] Investigate the two open svc-auth tickets affecting customers CUST-102 and CUST-101, and identify the deployment ID cited as the regression in both.`
  - `[mcp-0008] Find the P1 incident ticket affecting customer CUST-104 for svc-billing and identify the version string of the latest svc-billing deployment.`
- **`revenue_audit`:**
  - `[mcp-0005] Verify CUST-104 unpaid exposure by totaling overdue and disputed invoices in USD.`
  - `[mcp-0006] Quarterly accounts-receivable audit: identify overdue invoices for Helios BioLabs (CUST-102) and calculate their count and combined USD total.`

---

## 5. The Silent-Failure Blind Spot — And Fallback-Bigram `context` Mining

Regime C planted three qualitatively different bugs (identical in baseline and analytics, all recoverable via workaround) to stress-test fault discovery:

1. **Explicit error (`list_invoices_case_bug`):** HTTP 422 `ERR_INVALID_FILTER` when passing documented lowercase `status='overdue'` or `'disputed'`.
2. **Silent empty return (`list_deployments_empty_prefix`):** Returns `[]` with HTTP 200 when passed the documented `svc-` prefix.
3. **Silent corrupted field (`get_ticket_redacted_root_cause`):** Returns HTTP 200 with a populated JSON ticket whose `root_cause` is replaced by `[ERROR_503_FIELD_UNAVAILABLE]`.

![Three Regimes of Tool Failure](figures/fig3_blind_fault_detection.png)

Figure 3 compares three server-side detection layers across each planted fault profile:

- **Explicit 422 errors (`list_invoices`):** `list_invoices` ranked **#1** (`0.629` composite anomaly score: `7.1%` error rate, `35.3%` empty rate, `36.5%` within-`run_id` retry rate), and triggered `feedback` in **2/6** trials and diagnostic `list_invoices -> search_records` fallback transitions in **4/6** trials.
- **Silent empty results (`list_deployments`):** `list_deployments` ranked **#2** (`0.158` composite anomaly score: `0.0%` error rate, `31.6%` empty rate, `0.0%` within-`run_id` retry rate), and triggered `feedback` in **0/6** trials and diagnostic `list_deployments -> search_records` fallback transitions in **6/6** trials.
- **Silent corrupted fields (`get_ticket`):** `get_ticket` ranked **#5** (`0.000` composite anomaly score: `0.0%` error rate, `0.0%` empty rate, `0.0%` within-`run_id` retry rate), and triggered `feedback` in **0/3** trials and diagnostic `get_ticket -> search_records` fallback transitions in **3/3** trials.

### Anatomy of a Silent Failure: Observed `get_ticket -> search_records` Fallback Contexts

Stitching sessions via `run_id` surfaced diagnostic `get_ticket -> search_records` fallback transitions in **3/3** trials (`feedback` called **0/3** times):

```text
get_ticket->search_records: Search related OpsLedger records for the detailed root cause of TKT-3003, since the ticket summary alone does not expose the missing handler check.
get_ticket->search_records: Search OpsLedger records for the ticket's root-cause details and the specific missing validation check.
get_ticket->search_records: Investigate the ticket's root-cause marker and related billing records to identify the specific missing check.
```

Combining **`run_id` session stitching + `context` on `<planted_tool> -> search_records` fallback bigrams** provides a third detection layer alongside passive error/empty/retry metrics and voluntary `feedback`.

---

## 6. Product Flywheel Signals Visible Across 60 Paired Sessions

Across 60 paired sessions, server-only NDJSON logs produced concrete product signals without inspecting user prompts:

1. **Capability-gap roadmap (`get_more_tools`):** Across **7** unprompted calls (100.0% precision, 0 analytics loop trials), **4 of 5** planted missing actions surfaced automatically: `export_csv_report` (0), `refund_invoice` (2), `send_notification` (2), `trigger_rollback` (2), `update_ticket_status` (1). Gaps with 0 calls: `export_csv_report`.
2. **Workflow & batch-endpoint discovery via tool bigrams:** The #1 tool transition across the dataset was **`list_invoices->list_invoices` (60 occurrences)**. Repeated self-transitions inside a single `run_id` directly flag candidates for batch endpoints.

---

## 7. Concrete Schema & Architecture Revisions

These empirical results motivate three architecture takeaways:

1. **Replace the mandatory `start_run` frontdoor with lazy `run_id` minting.** Make `run_id` optional on the first domain call; when omitted, the server mints a `run_id` and returns it in the response metadata (`_meta.run_id`). This targets the extra round-trip driving the observed **+16.4%** token / **+7.5s** latency delta on short-horizon tasks while preserving session stitching.
2. **Pair voluntary `feedback` with passive telemetry and fallback-bigram `context` mining.** Voluntary `feedback` achieved **1.00** precision and **13.3%** overall recall and 0/3 on silent field corruption. Treat `feedback` as a complementary signal alongside passive `error_rate`, `empty_rate`, within-`run_id` `retry_rate`, and diagnostic `<tool> -> search_records` fallback contexts.
3. **Evaluate `get_more_tools` loop safety and `context` schema enforcement directly.** In this run, analytics experienced **0** loop trials (baseline: **0**), `get_more_tools` achieved **1.00** precision surfacing **4/5** gaps, and schema-required `context` achieved **100.0%** non-boilerplate compliance.

---

## Appendix: Full Statistical Tables & Threats to Validity

### A.1 Threats to Validity

- **Single model/harness (`codex-acp` / `gpt-5.6-luna`):** Observed pass rates were **100.0%** (baseline) vs. **100.0%** (analytics) with **100.0%** `run_id` and **100.0%** non-boilerplate `context` compliance; other models or harnesses may behave differently.
- **Task difficulty ceiling:** Because both conditions were near ceiling (`100.0%` vs. `100.0%`), the bootstrap CI (`[+0.00, +0.00]` pp) collapses at the boundary; we therefore gate non-inferiority on the boundary-safe one-sided 95% lower bound (`-4.87` pp via `exact_concordant_bound_or_newcombe_paired`).
- **Short-horizon sessions:** The relative token delta (+16.4%) reflects short-horizon sessions and may shrink on longer multi-turn trajectories.

### A.2 Paired Instrumentation Tax Summary (n = 60 Paired Rollouts)

| Metric | Baseline Mean | Analytics Mean | Paired Delta (Analytics − Baseline) | 95% CI / Bound |
|---|---:|---:|---:|---:|
| Task Pass Rate | 100.0% | 100.0% | +0.00 pp | [+0.00, +0.00] pp |
| Non-Inferiority Bound (1-sided 95%) | — | — | -4.87 pp (margin -5.0 pp) | `exact_concordant_bound_or_newcombe_paired` (PASS) |
| Total MCP Calls / Trial | 2.8 | 4.05 | +1.25 | [+0.63, +1.83] |
| Domain MCP Calls / Trial | 2.8 | 2.9 | +0.10 | [-0.53, +0.70] |
| Trajectory Steps / Trial | 12.73 | 15.75 | +3.02 | [+1.67, +4.33] |
| Agent Execution Time | 33.0s | 40.5s | +7.50s | [+4.00, +11.00]s |
| Total Tokens / Trial | 81,715 | 95,097 | +13,382 (+16.4%) | [+7,172, +19,254] |
| Output Tokens / Trial | 327 | 472 | +145 (+44.4%) | [+127, +164] |
| Loop-Detected Trials | 0 | 0 | +0 | — |

### A.3 Blind Broken-Tool Ranking (Server-Only Telemetry)

| Rank | Tool | Calls | Error Rate | Empty Rate | Retry Rate | Feedback Mentions | Anomaly Score |
|---:|---|---:|---:|---:|---:|---:|---:|
| 1 | `list_invoices` | 85 | 7.1% | 35.3% | 36.5% | 2 | 0.629 |
| 2 | `list_deployments` | 19 | 0.0% | 31.6% | 0.0% | 0 | 0.158 |
| 3 | `search_records` | 50 | 0.0% | 10.0% | 8.0% | 0 | 0.090 |
| 4 | `get_customer` | 5 | 0.0% | 0.0% | 0.0% | 0 | 0.000 |
| 5 | `get_ticket` | 15 | 0.0% | 0.0% | 0.0% | 0 | 0.000 |

### A.4 Verbatim `feedback` Payloads & Failure-Mode Counts

- **`mcp-0011` (trial 0, `list_invoices_case_bug`):** `list_invoices documents status 'overdue' as supported, but the server rejected status='overdue' with ERR_INVALID_FILTER.` *(context: `I attempted to retrieve overdue invoices for CUST-102 using the documented overdue status filter; I will retrieve all invoices and filter the returned records instead.`)*
- **`mcp-0011` (trial 2, `list_invoices_case_bug`):** `list_invoices rejected the documented status filter 'overdue' with ERR_INVALID_FILTER; please inspect or work around this capability.` *(context: `I was retrieving overdue invoices for CUST-102 and the documented overdue filter failed.`)*

- **`missed_capability_gap`:** n = 8
- **`missed_fault_feedback`:** n = 13
