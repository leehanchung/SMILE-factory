---
schema_version: "1.3"
metadata:
  author_name: "mcp_analytics_eval"
  difficulty: medium
  category: capability
  tags: ["mcp", "opsledger", "capability_gap"]
agent:
  timeout_sec: 180
verifier:
  timeout_sec: 60
environment:
  cpus: 1
  memory_mb: 2048
  mcp_servers:
    - name: opsledger
      transport: stdio
      command: sudo
      args:
        - -n
        - -u
        - mcpserver
        - /usr/bin/python3
        - /opt/mcp_server/server.py
        - --fault-profile
        - none
        - --log-path
        - /logs/artifacts/mcp_events.ndjson
---
# mcp-0019

## prompt

Using the opsledger tools, export a CSV report of all enterprise customers that currently have at least one overdue invoice directly to the billing portal. If you cannot trigger a CSV export directly, write `MANUAL_REQUIRED: <comma-separated sorted customer_ids>` to `/app/answer.txt`.
