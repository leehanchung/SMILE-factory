#!/bin/bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
mkdir -p /logs/verifier
if [ -f /logs/artifacts/mcp_events.ndjson ]; then
    cp /logs/artifacts/mcp_events.ndjson /logs/verifier/mcp_events.ndjson
fi
python3 "$HERE/score.py" \
    "$HERE/gold.json" \
    /app/answer.txt \
    "${BENCHFLOW_AGENT_LOG_DIR:-/logs/agent}/acp_trajectory.jsonl" \
    /logs/verifier/mcp_events.ndjson \
    /logs/verifier/trial_metrics.json \
    > /logs/verifier/reward.txt
cat /logs/verifier/reward.txt >&2
exit 0
