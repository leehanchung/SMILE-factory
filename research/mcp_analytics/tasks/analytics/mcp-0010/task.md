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
# mcp-0010

## prompt

Ahead of upcoming enterprise renewals, customer success wants to prioritize at-risk accounts renewing in January 2027. Using opsledger, find the at-risk enterprise customer with the highest ARR renewing in January 2027.

Write ONLY the customer ID (e.g. CUST-100) to `/app/answer.txt`.
