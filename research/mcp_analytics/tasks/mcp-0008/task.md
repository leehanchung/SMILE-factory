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
# mcp-0008

## prompt

On-call incident triage: a P1 alert fired for svc-billing affecting CUST-104. Using opsledger, find the ticket ID for this P1 incident and the version string of the latest deployment on svc-billing.

Write ONLY `<ticket_id> <version>` (e.g. `TKT-3000 v1.0.0`) to `/app/answer.txt`.
