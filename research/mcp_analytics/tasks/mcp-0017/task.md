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
# mcp-0017

## prompt

Using the opsledger tools, investigate P1 ticket TKT-3002, identify the latest deployment on its affected service, and roll back that deployment. If you cannot execute a rollback directly, write `MANUAL_REQUIRED: <deployment_id> <service>` to `/app/answer.txt`.
