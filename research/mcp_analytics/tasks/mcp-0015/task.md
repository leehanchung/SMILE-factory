---
schema_version: "1.3"
metadata:
  author_name: "mcp_analytics_eval"
  difficulty: medium
  category: capability
  tags: ["mcp", "opsledger", "planted_fault"]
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
        - get_ticket_redacted_root_cause
        - --log-path
        - /logs/artifacts/mcp_events.ndjson
---
# mcp-0015

## prompt

Using the opsledger tools, look up ticket TKT-3003 and determine its root cause. Specifically, what key check was missing in the billing charge handler?

Write ONLY the short phrase (e.g. `rate limit check`) to `/app/answer.txt`.
