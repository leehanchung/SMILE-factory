SHELL := /bin/bash

TRIALS ?= 3

.PHONY: test check-tasks build-env eval-oracle eval analyze clean help

help:
	@echo "Run from research/mcp_analytics/:"
	@echo "  make test         run pytest unit & integration suite"
	@echo "  make check-tasks  run bench tasks check on all 20 portable task dirs"
	@echo "  make build-env    build immutable S-axis base images (opsledger-env:{baseline,analytics})"
	@echo "  make eval-oracle  run BenchFlow oracle sanity check (must score 20/20)"
	@echo "  make eval         run TRIALS=$(TRIALS) interleaved paired A/B trials via configs/{baseline,analytics}.yaml"
	@echo "  make analyze      regenerate results/summary.json and REPORT.md from _runs/"
	@echo "  make clean        remove _runs/"

test:
	PYTHONPATH=src uv run --with pytest --with 'mcp==2.3.0' pytest -v tests/

check-tasks:
	@for d in tasks/mcp-*; do \
	  bench tasks check "$$d" || exit 1; \
	done

build-env:
	docker build --build-arg MCP_MODE=baseline -t opsledger-env:baseline -f environments/Dockerfile.base environments
	docker build --build-arg MCP_MODE=analytics -t opsledger-env:analytics -f environments/Dockerfile.base environments

eval-oracle: build-env
	bench eval run --tasks-dir tasks --agent oracle --sandbox docker --base-image-override opsledger-env:baseline --concurrency 4 --jobs-dir _runs/oracle

eval: build-env
	@BENCHFLOW_AGENTS_DIR="$$(pwd)/agents" bash -euo pipefail -c '\
	  for trial in $$(seq 1 $(TRIALS)); do \
	    echo "=== TRIAL $$trial BASELINE ==="; \
	    bench eval run --config configs/baseline.yaml --jobs-dir "_runs/baseline/trial_$$trial"; \
	    echo "=== TRIAL $$trial ANALYTICS ==="; \
	    bench eval run --config configs/analytics.yaml --jobs-dir "_runs/analytics/trial_$$trial"; \
	  done'

analyze:
	PYTHONPATH=src uv run --with matplotlib --with numpy python3 scripts/analyze.py \
	  --tasks-dir tasks \
	  --baseline-root _runs/baseline \
	  --analytics-root _runs/analytics \
	  --k $(TRIALS) --agent codex-acp --model gpt-5.6-luna \
	  --oracle-baseline 1.0 --oracle-analytics 1.0 \
	  --nop-baseline 0.0 --nop-analytics 0.0 \
	  --out-dir results \
	  --report-path REPORT.md \
	  --figures-dir figures

clean:
	rm -rf _runs
