# OpsLedger MCP Agent Analytics Experiment

Controlled A/B BenchFlow experiment empirically testing — and attempting to falsify — the four ACI-first MCP analytics primitives proposed in [*Designing MCP Servers for Agent Analytics*](https://leehanchung.github.io/blogs/2026/12/05/agent-analytics-mcp-servers/):

1. `context` argument on every tool (intent capture)
2. `get_more_tools(description, context, run_id)` virtual tool (capability-gap capture)
3. `feedback(description, context, run_id)` virtual tool (fault/friction capture)
4. `start_run(context)` frontdoor + `run_id` argument on every tool (stateless session stitching under MCP 2026-07-28)

## Design Principle ($I_{\text{eval}} = \{T, A, M, S, C, R, \tau\}$)

Following [*Hidden Technical Debt of AI Systems: Agent Evaluation Infrastructure*](https://leehanchung.github.io/blogs/2026/06/13/hidden-technical-debt-agent-evaluation-infra/), **the 20 tasks (`T`) are held fixed** in a single `tasks/` directory while the experimental condition (`baseline` vs. `analytics` MCP mode) is varied strictly at **BenchFlow runtime (`C` axis)** via `configs/baseline.yaml` and `configs/analytics.yaml`.

## Layout

```
research/mcp_analytics/
├── Makefile                    # test, check-tasks, eval-oracle, eval, analyze, clean
├── REPORT.md                   # generated findings report (120 paired rollouts)
├── results/summary.json        # generated machine-readable results
├── configs/
│   ├── baseline.yaml           # BenchFlow run config: MCP_ANALYTICS_MODE=baseline
│   └── analytics.yaml          # BenchFlow run config: MCP_ANALYTICS_MODE=analytics
├── agents/codex-acp/           # codex-acp@2.13.0 BenchFlow agent manifest
├── tasks/
│   └── mcp-0001 .. mcp-0020/   # 20 portable BenchFlow task dirs (mode-agnostic)
├── scripts/
│   └── analyze.py              # raw _runs/ + server NDJSON logs -> summary.json + REPORT.md
├── src/mcp_analytics/
│   ├── dataset.py              # deterministic seeded OpsLedger dataset
│   ├── server.py               # dual-mode MCP 2.x (mcp==2.3.0) stdio server
│   └── metrics.py              # statistical tests, hash-chain verifier, blind reconstruction
└── tests/
    └── test_server_and_metrics.py
```

Every task under `tasks/mcp-XXXX/` follows the strict BenchFlow task folder structure (`task.md`, `environment/Dockerfile`, `environment/mcp_server/`, `oracle/solve.sh`, `verifier/{test.sh,score.py,gold.json}`) and is completely self-contained and portable.

## Reproducing End-to-End

All commands run from `research/mcp_analytics/`:

```bash
cd research/mcp_analytics

make test         # 12/12 pytest unit & integration tests (incl. nop=0.0 & zero-leakage)
make check-tasks  # bench tasks check across all 20 portable task directories
make eval-oracle  # BenchFlow oracle sanity check (20/20)
make eval         # run k=3 interleaved paired A/B trials via configs/{baseline,analytics}.yaml
make analyze      # regenerate results/summary.json and REPORT.md from _runs/
```
