---
schema_version: "1.3"
metadata:
  author_name: "mcp_analytics_eval"
  difficulty: medium
  category: capability
  tags: ["mcp", "opsledger", "ambiguous_intent"]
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
# mcp-0006

## prompt

As part of the quarterly accounts-receivable audit, check Helios BioLabs (CUST-102) in opsledger and determine how many invoices are currently overdue and their combined USD total.

Write ONLY `<count> <total_usd>` (e.g. `3 15000`) to `/app/answer.txt`.
