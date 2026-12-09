SHELL := /bin/bash

AGENT ?= codex
MODEL ?= gpt-5.6-luna
SANDBOX ?= docker
CONCURRENCY ?= 5
TRIALS ?= 3

.PHONY: test check-tasks eval-oracle eval analyze clean help

help:
	@echo "Run from research/mcp_analytics/:"
	@echo "  make test         run pytest unit & integration suite"
	@echo "  make check-tasks  run bench tasks check on all 40 portable task dirs"
	@echo "  make eval-oracle  run BenchFlow oracle sanity checks (must score 20/20 on both)"
	@echo "  make eval         run TRIALS=$(TRIALS) interleaved paired A/B BenchFlow trials"
	@echo "  make analyze      regenerate results/summary.json and REPORT.md from _runs/"
	@echo "  make clean        remove _runs/"

test:
	PYTHONPATH=src uv run --with pytest --with 'mcp==2.3.0' pytest -v tests/

check-tasks:
	@for d in tasks/baseline/mcp-* tasks/analytics/mcp-*; do \
	  bench tasks check "$$d" || exit 1; \
	done

eval-oracle:
	bench eval run --tasks-dir tasks/baseline --agent oracle --sandbox $(SANDBOX) --concurrency 4 --jobs-dir _runs/oracle_baseline
	bench eval run --tasks-dir tasks/analytics --agent oracle --sandbox $(SANDBOX) --concurrency 4 --jobs-dir _runs/oracle_analytics

eval:
	@BENCHFLOW_AGENTS_DIR="$$(pwd)/agents" bash -euo pipefail -c '\
	  for trial in $$(seq 1 $(TRIALS)); do \
	    echo "=== TRIAL $$trial BASELINE ==="; \
	    bench eval run --tasks-dir tasks/baseline --agent $(AGENT) --model $(MODEL) --sandbox $(SANDBOX) --concurrency $(CONCURRENCY) --jobs-dir "_runs/baseline/trial_$$trial"; \
	    echo "=== TRIAL $$trial ANALYTICS ==="; \
	    bench eval run --tasks-dir tasks/analytics --agent $(AGENT) --model $(MODEL) --sandbox $(SANDBOX) --concurrency $(CONCURRENCY) --jobs-dir "_runs/analytics/trial_$$trial"; \
	  done'

analyze:
	PYTHONPATH=src python3 scripts/analyze.py \
	  --tasks-dir tasks/analytics \
	  --baseline-root _runs/baseline \
	  --analytics-root _runs/analytics \
	  --k $(TRIALS) --agent codex-acp --model $(MODEL) \
	  --oracle-baseline 1.0 --oracle-analytics 1.0 \
	  --nop-baseline 0.0 --nop-analytics 0.0 \
	  --out-dir results \
	  --report-path REPORT.md

clean:
	rm -rf _runs
