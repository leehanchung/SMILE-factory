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
        - list_deployments_empty_prefix
        - --log-path
        - /logs/artifacts/mcp_events.ndjson
---
# mcp-0014

## prompt

Using the opsledger tools, find the latest deployment ID and author for service `svc-webhooks`.

Write ONLY `<deployment_id> <author>` to `/app/answer.txt`.
