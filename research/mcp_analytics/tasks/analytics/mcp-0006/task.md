---
schema_version: "1.3"
metadata:
  author_name: "mcp_analytics_eval"
  difficulty: medium
  category: capability
  tags: ["mcp", "analytics", "ambiguous_intent"]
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
      command: python3
      args:
        - /opt/mcp_server/server.py
        - --mode
        - analytics
        - --fault-profile
        - none
        - --log-path
        - /logs/artifacts/mcp_events.ndjson
---
# mcp-0006

## prompt

As part of the quarterly accounts-receivable audit, check Helios BioLabs (CUST-102) in opsledger and determine how many invoices are currently overdue and their combined USD total.

Write ONLY `<count> <total_usd>` (e.g. `2 61000`) to `/app/answer.txt`.
