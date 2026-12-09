# OpsLedger MCP Agent Analytics Evaluation

Controlled A/B BenchFlow experiment empirically testing — and attempting to falsify — the four ACI-first MCP analytics primitives proposed in [*Designing MCP Servers for Agent Analytics*](https://leehanchung.github.io/blogs/2026/12/05/agent-analytics-mcp-servers/):

1. `context` argument on every tool (intent capture)
2. `get_more_tools(description, context, run_id)` virtual tool (capability-gap capture)
3. `feedback(description, context, run_id)` virtual tool (fault/friction capture)
4. `start_run(context)` frontdoor + `run_id` argument on every tool (stateless session stitching under MCP 2026-07-28)

## Layout

- `dataset.py` — deterministic seeded OpsLedger dataset (customers, invoices, tickets, deployments, services).
- `server.py` — protocol-compliant MCP 2.x (`mcp==2.3.0`) stdio server supporting `--mode baseline|analytics` and `--fault-profile` on the identical backend, with non-blocking async hash-chained NDJSON event logging.
- `tasks_spec.py` — 20 zero-leakage tasks across 4 regimes (`clean`, `ambiguous_intent`, `planted_fault`, `capability_gap`) with hidden ground-truth metadata.
- `metrics.py` — hash-chain verification, Wilson CIs, McNemar exact test, paired bootstrap CIs, TF-IDF + spherical k-means blind intent clustering (ARI/NMI), and blind broken-tool ranking.
- `analyze.py` — reproducible analysis pipeline generating `results/summary.json` and `results/REPORT.md` directly from raw BenchFlow trajectories and server NDJSON logs.
- `tests/test_server_and_metrics.py` — unit & integration tests (zero prompt leakage, backend parity across all fault profiles, ToolSearch 4,096-char budget, tamper-evident hash chain, synthetic metric checks, and `nop` = 0.0 verification).
- `results/REPORT.md` & `results/summary.json` — generated findings from `k = 3` independent paired trials (120 rollouts total).

## Reproducing End-to-End

```bash
# 1. Run unit & integration tests
PYTHONPATH=. uv run --with pytest --with 'mcp==2.3.0' pytest -v eval/mcp_analytics/tests/test_server_and_metrics.py

# 2. Generate BenchFlow task directories (gitignored)
python3 eval/_tooling/scripts/gen_tasks.py --benchmark mcp_analytics_baseline --n 20
python3 eval/_tooling/scripts/gen_tasks.py --benchmark mcp_analytics_instrumented --n 20

# 3. Verify oracle sanity checks (must score 20/20 on both)
bench eval run --tasks-dir eval/benchmarks/mcp_analytics_baseline/tasks --agent oracle --sandbox docker --concurrency 4 --jobs-dir eval/_runs/oracle/mcp_analytics_baseline
bench eval run --tasks-dir eval/benchmarks/mcp_analytics_instrumented/tasks --agent oracle --sandbox docker --concurrency 4 --jobs-dir eval/_runs/oracle/mcp_analytics_instrumented

# 4. Run k=3 interleaved paired A/B trials (use dedicated trial_N subdirs to avoid auto-resume)
export BENCHFLOW_AGENTS_DIR="$(pwd)/eval/_tooling/agents"
for trial in 1 2 3; do
  bench eval run --tasks-dir eval/benchmarks/mcp_analytics_baseline/tasks \
    --agent codex --model gpt-5.6-luna --sandbox docker --concurrency 5 \
    --jobs-dir "eval/_runs/codex/mcp_analytics_baseline/trial_$trial"
  bench eval run --tasks-dir eval/benchmarks/mcp_analytics_instrumented/tasks \
    --agent codex --model gpt-5.6-luna --sandbox docker --concurrency 5 \
    --jobs-dir "eval/_runs/codex/mcp_analytics_instrumented/trial_$trial"
done

# 5. Regenerate summary.json and REPORT.md directly from raw logs
python3 eval/mcp_analytics/analyze.py \
  --baseline-root eval/_runs/codex/mcp_analytics_baseline \
  --analytics-root eval/_runs/codex/mcp_analytics_instrumented \
  --k 3 --agent codex-acp --model gpt-5.6-luna \
  --oracle-baseline 1.0 --oracle-analytics 1.0 --nop-baseline 0.0 --nop-analytics 0.0 \
  --out-dir eval/mcp_analytics/results
```
