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
# mcp-0005

## prompt

Finance is closing the Q4 revenue audit and needs to verify unpaid exposure on Cobalt Financial (CUST-104). Using the opsledger tools, find the combined USD total of CUST-104's overdue and disputed invoices.

Write ONLY the integer USD amount (no dollar sign, no commas) to `/app/answer.txt`.
