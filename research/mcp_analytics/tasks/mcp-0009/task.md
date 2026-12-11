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
# mcp-0009

## prompt

Account executives are reviewing Q1 enterprise contract renewal risk. Using opsledger, inspect Orion Energy (CUST-110) — check its renewal date and whether it has an open P1 incident — and report `<renewal_date> <p1_ticket_id>`.

Write ONLY `<renewal_date> <p1_ticket_id>` to `/app/answer.txt`.
