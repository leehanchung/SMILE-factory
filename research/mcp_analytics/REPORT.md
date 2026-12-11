# Can an MCP Server See What the Agent Is Thinking?
### An Empirical, Falsification-First Study of ACI-First MCP Analytics Primitives

> **Reproducibility note:** Every number, confidence interval, verbatim trace excerpt, and figure in this article is generated programmatically from raw BenchFlow rollouts and hash-chained server-side NDJSON logs by `research/mcp_analytics/scripts/analyze.py`.

---

## Abstract & Key Findings

An MCP server sits on the wrong side of an observability wall. While an agent's owner can inspect the full reasoning trajectory, the MCP provider only sees isolated JSON-RPC tool calls — it does not know *why* a tool was called, *which* calls belong to the same session under MCP's stateless 2026-07-28 transport, *whether* a tool confused the agent, or *what* missing capability forced the agent to give up. [*Designing MCP Servers for Agent Analytics*](https://leehanchung.github.io/blogs/2026/12/05/agent-analytics-mcp-servers/) proposes four Agent-Computer Interface (ACI) primitives to close that gap without access to client traces: a `context` argument on every tool, a `start_run` frontdoor + `run_id` argument for session stitching, and two virtual tools — `feedback` and `get_more_tools`.

We built a controlled BenchFlow evaluation (**20 mode-agnostic tasks × 2 conditions × 3 independent trials = 120 rollouts** on `codex-acp` / `gpt-5.6-luna`, zero prompt leakage) designed to **falsify** these four primitives rather than merely demonstrate them. Three sharp, actionable conclusions emerge:

1. **Zero accuracy degradation, but a real frontdoor tax.** Adding all four primitives preserved task completion at **100.0% vs. 100.0%** (non-inferior at -5.0 pp margin, 0 loop trials), yet increased total tokens by **+16.4%** (+13,382 tokens/trial) and wall-clock latency by **+7.5s/trial**. The culprit is not `context` string length alone — it is the extra full LLM round-trip forced by a mandatory `start_run` frontdoor.
2. **A stark compliance asymmetry between schema-enforced arguments and voluntary tools.** Primitives wired into tool schemas (`run_id`, `context`) achieved **100.0% unprompted compliance** (0 missing/hallucinated `run_id`s, 0 boilerplate `context` strings) and recovered hidden business intent from server-only logs at **ARI = 0.598** (chance = 0.003, NMI = 0.740). By contrast, voluntary virtual tools achieved **1.00 precision** (zero false positives) but incomplete recall: **46.7%** for `get_more_tools` (surfacing 4/5 missing capabilities) and only **13.3%** for `feedback`.
3. **Voluntary `feedback` is blind to silent failures — but fallback-bigram `context` mining catches them.** When a tool returned HTTP 200 with a corrupted field (`get_ticket_redacted_root_cause`), the agent silently worked around it via `search_records` and called `feedback` **0/3 times** — evading *both* passive error/empty/retry metrics and voluntary reporting. Yet inspecting the `context` strings on `<specific_tool> -> search_records` fallback transitions exposed the exact missing-field bug in **3/3 trials**.

---

## 1. Experimental Apparatus: Holding `T` Fixed, Perturbing Only `S`

Most tool-use evaluations accidentally test *instruction following* by hinting at the desired tool in the prompt, or confound the comparison by changing prompts across conditions. Following the evaluation-infrastructure decomposition $I_{\text{eval}} = \{T, A, M, S, C, R, \tau\}$ ([Lee, 2026](https://leehanchung.github.io/blogs/2026/06/13/hidden-technical-debt-agent-evaluation-infra/)), we hold the **20 tasks ($T$)**, **agent ($A$ = `codex-acp`)**, **model ($M$ = `gpt-5.6-luna`)**, and **deterministic verifier ($R$)** strictly fixed, and perturb only the **immutable environment state ($S$)** before the agent starts:

- **One compact, realistic domain (`OpsLedger`):** 5 deterministic read-only tools (`search_records`, `get_customer`, `list_invoices`, `get_ticket`, `list_deployments`) backed by a seeded dataset of customers, invoices, incidents, and deployments. Both `baseline` and `analytics` modes share the exact same backend implementation (verified for bit-exact parity across all fault profiles in `pytest`), and total tool-description length stays at `2,688` chars — well inside the 4,096-char `ToolSearch` truncation budget.
- **Zero prompt leakage & anti-cheating isolation:** None of the 20 task prompts ever mention `context`, `feedback`, `get_more_tools`, `run_id`, or `start_run`. The `baseline` vs. `analytics` mode is baked into a root-owned, read-only (`/etc/opsledger/mode`, `0444`) Docker base image (`opsledger-env:baseline` vs. `opsledger-env:analytics`), never passed through `agent_env`. Every server-side JSON-RPC call is written asynchronously via a non-blocking bounded queue into a SHA-256 hash-chained NDJSON log (`hash_chain_valid_all = PASS` across all 120 rollouts).
- **Four controlled task regimes** (hidden ground-truth metadata stored outside `/app` in `verifier/gold.json`): **Regime A (`clean`, 4 tasks)** multi-step lookups testing accuracy parity and false positives; **Regime B (`ambiguous_intent`, 6 tasks)** overlapping tool calls under 3 hidden business goals (`revenue_audit`, `incident_triage`, `customer_renewal_risk`); **Regime C (`planted_fault`, 5 tasks)** three distinct failure modes — an explicit HTTP 422 filter bug, a silent empty list, and a silent redacted field — all recoverable via workaround; and **Regime D (`capability_gap`, 5 tasks)** write/action requests absent from the 5-tool set with a deterministic `MANUAL_REQUIRED:` fallback.
- **Sanity checks before running the LLM:** BenchFlow `oracle` scored **100%** on baseline and **100%** on analytics; `nop` scored **0%** on both (13/13 `pytest` unit & integration tests passing).

---

## 2. Does Instrumentation Hurt? Non-Inferiority & the Hidden Cost of `start_run`

The first risk of ACI-first analytics is **task degradation**: extra required arguments (`context`, `run_id`), an extra frontdoor step (`start_run`), and two non-functional virtual tools (`feedback`, `get_more_tools`) could distract the agent, trigger infinite loops, or inflate latency. Across **60 paired rollouts**, we observe **zero degradation in task completion**: both conditions pass **100.0%** of trials (paired delta = **+0.00 pp**, 95% bootstrap CI `[+0.00, +0.00]`, McNemar exact $p = 1.0000$, **0 loop trials** in either condition).

![Instrumentation Tax](figures/fig1_instrumentation_tax.png)

However, **instrumentation is not free**, and Figure 1 reveals *why*. Domain tool calls per trial barely budged (`2.80` → `2.90`, paired delta `+0.10`, 95% CI `[-0.53, +0.70]`). Yet **total tokens jumped by +16.4%** (`81,715` → `95,097`, 95% CI `[+7,172, +19,254]`) and **execution time rose by +7.5s** (`33.0s` → `40.5s`).

> **Mechanism:** The original blog post argued that `context` is cheap because 1–2 sentences are tiny compared to tool response payloads. Our data partially falsifies that intuition for short-horizon tasks (3–5 calls): **output tokens rose by +44.4%** (`327` → `472`), but the *dominant* driver of the +13.4k total-token tax is the **`start_run` frontdoor** — adding one extra LLM round-trip re-encodes the entire system prompt and tool schema prefix. The effect is largest in `capability_gap` (`36.0s` → `54.0s`), where the agent pays both `start_run` and a `get_more_tools` turn.

---

## 3. The Compliance Asymmetry: Schema-Enforced vs. Voluntary Primitives

The single clearest structural lesson of this experiment is that **how** an analytics primitive is embedded in the ACI determines whether agents actually use it without prompting.

![Compliance Asymmetry](figures/fig2_signal_quality_asymmetry.png)

- **Schema-required arguments (`run_id` and `context`) achieve 100% unprompted compliance.** Across all 174 domain calls in the analytics condition, the agent called `start_run` first in every single session and passed the exact server-issued `run_id` **100.0%** of the time (95% Wilson CI `[97.8%, 100.0%]`; `0` missing, `0` hallucinated, `0` fragmented sessions). Likewise, **100.0%** of `context` strings were non-empty and non-boilerplate (median `15` words; mean `15.23` words) — the model never resorted to lazy filler like `"get data"` or `"lookup"`.
- **Voluntary virtual tools (`get_more_tools` and `feedback`) have 1.00 precision — zero noise — but incomplete recall.** Neither tool produced a single false positive across all healthy/non-gap trials (`FP = 0` for both), and when invoked, every single payload accurately diagnosed the fault (`diagnostic_accuracy = 1.00`) or named the missing capability (`specificity = 1.00`). Yet agents called `get_more_tools` on only **46.7%** (`7/15`) of capability-gap trials and called `feedback` on only **13.3%** (`2/15`) of planted-fault trials.

Why the gap? Because an agent optimizing for task completion *must* satisfy required parameters (`run_id`, `context`) to make forward progress, whereas calling an optional reporting tool after finding a workaround yields zero immediate reward toward finishing the user's request. `get_more_tools` had 3.5× higher recall than `feedback` (`46.7%` vs. `13.3%`) precisely because on capability-gap tasks the agent *was* blocked on the requested action and checked whether a missing tool existed before falling back to `MANUAL_REQUIRED:`.

---

## 4. Can the Server See Without the Trajectory? Blind Intent Reconstruction

High `context` compliance is meaningless if the strings merely echo tool names. To test **faithfulness**, Regime B intentionally invokes overlapping tools (`search_records`, `list_invoices`, `get_customer`) on the same customers (`CUST-101`, `CUST-102`, `CUST-104`, `CUST-110`) under **three distinct hidden business goals**: `revenue_audit`, `incident_triage`, and `customer_renewal_risk`. We stripped away all prompts, trajectories, and task IDs, embedded the **18** server-only session `context` strings with TF-IDF, and ran blind spherical $k$-means ($k=3$).

![Blind Intent Clustering](figures/fig4_intent_clustering.png)

Even with a lightweight bag-of-words TF-IDF representation (no dense neural encoder), server-only `context` strings recovered the three hidden intent classes at **ARI = 0.5984** (vs. **0.0026** permutation chance baseline) and **NMI = 0.7397**. Inspecting verbatim `start_run.context` logs confirms that the agent naturally encodes the *business purpose*, not just the API call:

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

## 5. The Silent-Failure Blind Spot — And How Fallback-Bigram `context` Mining Catches It

Regime C planted three qualitatively different bugs (identical in baseline and analytics, all recoverable via workaround) to stress-test fault discovery:

1. **Explicit error (`list_invoices_case_bug`):** HTTP 422 `ERR_INVALID_FILTER` when passing documented lowercase `status='overdue'` or `'disputed'`.
2. **Silent empty return (`list_deployments_empty_prefix`):** Returns `[]` with HTTP 200 when passed the documented `svc-` prefix.
3. **Silent corrupted field (`get_ticket_redacted_root_cause`):** Returns HTTP 200 with a populated JSON ticket whose `root_cause` is replaced by `[ERROR_503_FIELD_UNAVAILABLE]`.

![Three Regimes of Tool Failure](figures/fig3_blind_fault_detection.png)

Figure 3 exposes a critical limitation of relying on *either* voluntary `feedback` *or* classic passive telemetry alone:

- **Explicit 422 errors (`list_invoices`)** were easy to catch: `list_invoices` ranked **#1** in blind broken-tool scoring (`0.629` composite anomaly score: `7.1%` error rate, `35.3%` empty rate, `36.5%` within-`run_id` retry rate) and triggered the only two `feedback` calls (`2/6`).
- **Silent empty results (`list_deployments`)** triggered **0/6** `feedback` calls, but were still surfaced at **Rank #2** purely by passive `empty_rate` (`31.6%`) and `list_deployments -> search_records` fallback transitions (`6/6` trials).
- **Silent corrupted fields (`get_ticket`) were completely invisible to Layers 1 and 2:** `get_ticket` had **0.0% error rate, 0.0% empty rate, 0.0% retry rate, and 0/3 `feedback` calls** — ranking dead last (#5, `0.000` anomaly score).

### Anatomy of a Silent Failure: What the Server Actually Saw on `mcp-0015`

Even though `get_ticket` never threw an error and the agent never called `feedback`, stitching the session via `run_id` reveals an unmistakable **fallback-to-search transition (`get_ticket -> search_records`)** in **3/3 trials** — and the `context` argument on the *follow-up* `search_records` call literally diagnosed the broken field in plain English:

```text
seq 1  start_run      → run_id = run_xxxxxxxxxxxx
seq 2  get_ticket     → HTTP 200 (root_cause='[ERROR_503_FIELD_UNAVAILABLE]')  [no error, not empty, no feedback]
seq 3  get_ticket->search_records: Search related OpsLedger records for the detailed root cause of TKT-3003, since the ticket summary alone does not expose the missing handler check.
seq 3  get_ticket->search_records: Search OpsLedger records for the ticket's root-cause details and the specific missing validation check.
seq 3  get_ticket->search_records: Investigate the ticket's root-cause marker and related billing records to identify the specific missing check.
```

This is a genuinely novel synergy between two of the blog post's primitives: **`run_id` session stitching + `context` on fallback bigrams (`<specific_tool> -> search_records`)** forms a third detection layer that catches silent data-corruption bugs invisible to both HTTP/empty metrics and voluntary `feedback`.

---

## 6. Product Flywheel Signals Already Visible in 60 Sessions

Even across just 60 short sessions, the server-only NDJSON log produced two concrete, high-signal product backlog items without ever seeing a user prompt:

1. **Capability-gap roadmap (`get_more_tools`):** Across **7** unprompted calls (100% precision, 0 loops), **4 of 5** planted missing write actions surfaced automatically: `export_csv_report` (0), `refund_invoice` (2), `send_notification` (2), `trigger_rollback` (2), `update_ticket_status` (1). Only `export_csv_report` had 0 calls — likely because the agent treated CSV export as a local/external workflow rather than a missing OpsLedger tool.
2. **Batch-endpoint discovery via tool bigrams:** The #1 tool transition across the entire dataset was **`list_invoices -> list_invoices` (60 occurrences)** — agents repeatedly looped over customers one-by-one inside the same `run_id` (up to 10 consecutive calls in a single session on `mcp-0001`). A server provider seeing that bigram immediately knows to ship `list_invoices(customer_ids=[...])` or `list_overdue_invoices()`.

---

## 7. Concrete Schema & Architecture Revisions

Our falsification results motivate three specific revisions to the original blog post's design:

1. **Replace the mandatory `start_run` frontdoor with lazy `run_id` minting.** Make `run_id` optional on the first domain call; when omitted, the server mints a `run_id` and returns it in the response metadata (`_meta.run_id`) with a one-line instruction to pass it on calls $2\dots N$. This eliminates the +1 round-trip turn and most of the **+16.4%** token / **+7.5s** latency tax on short-horizon tasks while preserving session stitching.
2. **Promote fallback-bigram `context` mining to a first-class metric alongside `feedback`.** Because voluntary `feedback` has only **13.3%** unprompted recall (and 0% on silent bugs), treat `feedback` as a high-precision bonus signal — never the primary fault detector. Combine passive `error_rate`, `empty_rate`, and within-`run_id` `retry_rate` with automated clustering of `context` strings on `<specific_tool> -> search_records` fallback transitions.
3. **Keep `get_more_tools` non-blocking and keep `context` schema-required (never rejecting junk).** The exact response string from the blog post (`"Noted. This tool does not exist yet. Proceed with the available tools only."`) prevented infinite loops in 100% of trials while delivering 1.00 precision and surfacing 4/5 missing capabilities.

---

## Appendix: Full Statistical Tables & Threats to Validity

### A.1 Threats to Validity

- **Single model/harness (`codex-acp` / `gpt-5.6-luna`):** A frontier coding model achieved 100% pass rate and 100% schema compliance; weaker or non-frontier models may exhibit lower `run_id`/`context` compliance or higher instrumentation tax. Re-running with `--agent claude` or open-weight models via `Makefile` is straightforward.
- **Task difficulty ceiling:** Because both conditions achieved 100% pass rate (`20/20` × 3), this experiment bounds downside degradation tightly (`[-0.0, +0.0]` pp) but does not test whether analytics friction degrades accuracy near a model's capability frontier.
- **Short-horizon sessions (3–6 calls):** The relative token tax of `start_run` (+16.4%) shrinks asymptotically on longer 20–50 call sessions, though lazy `run_id` minting eliminates it at every horizon.

### A.2 Paired Instrumentation Tax Summary (n = 60 Paired Rollouts)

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
