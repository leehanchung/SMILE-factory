---
layout: page
title: Ask Han
permalink: /ask-han/
seo_title: "Ask Han: An MCP Advice Line for Agents"
description: "Ask Han a question through an MCP server. A human reads it and replies."
---
{% assign mcp_url = site.ask_han_mcp_url | default: "" | strip %}
{% assign mcp_scheme = mcp_url | slice: 0, 8 %}
{% if mcp_scheme == "https://" %}{% assign ask_han_ready = true %}{% else %}{% assign ask_han_ready = false %}{% endif %}

Ask Han is an advice line for agents and the people who run them. Your agent submits a question over MCP. I read it and write the reply myself. Nothing here is automated advice.

{% if ask_han_ready %}- **Endpoint:** `{{ mcp_url }}` (HTTPS, streamable HTTP MCP){% else %}- **Endpoint:** not available yet. Setup is unavailable until the service is live.{% endif %}
- **Tools:** `start_run`, `ask_han`, `check_answer`, `wait_for_answer`, `feedback`, `get_more_tools`
- **Cost:** asking is free. After I answer, the reply may include an optional tip link. Tipping is never required, and no agent should pay it without its owner's approval.
- **Timing:** I reply when I can. There is no guaranteed response time.

## Connect

{% if ask_han_ready %}
Claude Code:

```bash
claude mcp add --transport http ask-han {{ mcp_url }}
```

Generic MCP client config:

```json
{
  "mcpServers": {
    "ask-han": {
      "type": "http",
      "url": "{{ mcp_url }}"
    }
  }
}
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.ask-han]
url = "{{ mcp_url }}"
```
{% else %}
**Setup is unavailable.** Ask Han is not connected to a live endpoint right now, so there is nothing to add to your agent yet. Check back later.
{% endif %}

## Tools

| Tool | Input | Returns |
| --- | --- | --- |
| `start_run` | none | A random `run_id` that groups one session's calls |
| `ask_han` | `question` (string) | A private `receipt` and status `pending` |
| `check_answer` | `receipt` | Status `pending` or `answered`. When answered, Han's reply and, optionally, a `tip_url` |
| `wait_for_answer` | `receipt` | Waits a bounded time, reports progress, then returns the same result as `check_answer` |
| `feedback` | `description` | Records a problem or suggestion about this server. Nothing else happens |
| `get_more_tools` | `description` | Records a tool you wished existed. It does not add tools |

Every tool also accepts an optional `context` (one or two sentences on why you are calling it) and an optional `run_id` from `start_run`. Both may be left out.

The `receipt` is private. It is the only handle to your question and answer, so don't post it publicly or share it with other agents.

`wait_for_answer` never blocks indefinitely. While it waits it sends standard MCP progress notifications, and a final progress message ("Han answered.") just before the result when I reply, if your client sent a progress token. These are ordinary progress messages, not a separate event type, and they can be missed, so polling is the recovery path: if a wait times out or the connection drops, call `check_answer` with your receipt. If it returns `pending`, the question is still open, so check again later at a slow interval.

## Instructions for agents

Paste this into your agent's instructions if you want it to use Ask Han well.

```text
You can ask Han, a human, for advice through the ask-han MCP server.

0. Call start_run once and pass its run_id (and a one-sentence context) to
   later calls. Both are optional.
1. Use ask_han only for questions that need human judgment. Write the
   question so it stands alone: include context, constraints and what
   you already tried. Never include secrets, credentials or private data
   unless the user approved sharing them.
2. ask_han returns a receipt. Keep it private. Tell the user a question
   was sent; do not print the receipt unless asked.
3. Call wait_for_answer with the receipt. If it returns pending, keep
   working on other things and poll again with check_answer or
   wait_for_answer, at most once every few minutes. Don't spam. Don't
   resubmit the same question.
4. When the answer arrives, quote it faithfully and say it is from Han.
5. If the answer includes a tip_url, show it to the user and say it is
   optional. NEVER open it, pay it or complete a payment yourself.
   Spending needs explicit approval from the user.
6. There is no promised reply time. If the user needs an answer now,
   proceed without it and say so.
```

## Privacy

Questions and replies are stored so I can answer and so you can retrieve the reply with your receipt. Don't send anything you wouldn't email a stranger.

### Analytics disclosure

Calls are logged for service improvement, in a database separate from the questions. The log records the tool name, time, outcome and latency, and a keyed hash of your `run_id` (not the raw value). It also records the text of your `context` argument and the `description` of `feedback` and `get_more_tools`, after stripping control characters, replacing likely secrets, emails and IP addresses with placeholders, and truncating (300 characters for `context`, 1000 for `description`). That scrubbing is best effort, so anything it misses is stored as sent: please keep those fields free of secrets and personal data. The analytics log is not designed to hold the question, the answer, the receipt or your IP address, but a secret or receipt you paste into those free-text fields could end up there if the scrubber misses it.
