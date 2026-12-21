# Discord Orchestrator — Architecture

## Overview

A lightweight system that lets the Discord application owner trigger Claude Code tasks from Discord. Modal provides ephemeral compute, Discord provides the conversational interface, and a persistent Modal Volume holds workspaces and session history.

```
┌──────────────┐         ┌──────────────────┐         ┌──────────────────┐
│   Discord    │         │   Bot Process    │         │  Modal Sandbox   │
│   (Owner)    │◄───────►│   (always-on)    │────────►│  (ephemeral)     │
│              │  d.py    │                  │  modal   │                  │
│  threads =   │  gateway │  - route msgs    │  spawn   │  - claude code   │
│  sessions    │         │  - map threads   │         │  - task exec     │
└──────────────┘         │  - post results  │         │  - stdout/stderr │
                         └──────────────────┘         └────────┬─────────┘
                                                               │
                                                      ┌────────▼─────────┐
                                                      │  Modal Volume    │
                                                      │  (persistent)    │
                                                      │                  │
                                                      │  /workspaces/    │
                                                      │    <thread-id>/  │
                                                      │  /claude-home/   │
                                                      │    .claude/      │
                                                      └──────────────────┘
```

## Components

### 1. Discord Bot (`apps/delulu_discord/`)

**Always-on process** running as a Docker container on a VPS droplet (journald logging, secrets in `/root/disco.env`). Responsibilities:

- Verify application ownership for mentions, replies, commands and autocomplete.
- Keep thread sessions in the `owner_sessions` table in `/data/sessions.db` on the `disco-data` Docker volume.
- Check the repository allowlist and saved visibility before dispatch.
- Stream results to the originating thread. Anyone with channel access can read replies.

Key files (under `src/delulu_discord/`):
- `main.py` — bot entrypoint, client setup, event registration
- `handlers.py` — message/command event handlers, attachment download
- `session_manager.py` — thread↔session mapping (workspace keyed on `thread_id`), TTL expiry
- `dispatcher.py` — `SandboxDispatcher`, a client-side wrapper around Modal RPCs including `remote_gen.aio`
- `commands.py` — slash-command definitions + registration (`/setrepo`, `/commit`, admin repo commands)
- `repo_allowlist.py` — per-guild repo allowlist with public/private visibility (backed by a `modal.Dict`)
- `repo_config.py` — channel bindings in a separate Modal Dict
- `streaming.py` — live status renderer that edits the Discord message as Claude's tool calls stream in
- `settings.py` — Pydantic Settings model, loads from env vars / .env

### 2. Modal Sandbox Function (`apps/delulu_sandbox_modal/`)

The gateway calls a Modal function with `dispatcher_version=2`. The version check rejects obsolete clients. Restrict direct Modal access separately. Each turn:

- Mounts the persistent volume at `/vol`
- Has Claude Code installed (via image build)
- Receives: thread_id, prompt, a continue flag, and any attachments the user uploaded
- Runs the `claude` CLI with `--output-format stream-json --verbose` (and `--continue` to resume)
- Streams stream-json events back to the bot; returns the final result
- Uses a clean home with only the current thread history linked for continuation

Key files (under `src/delulu_sandbox_modal/`):
- `app.py` — Modal App definition, image build spec, volume config, `run_claude_code` function body, and the `--output-format stream-json` parser
- `events.py` — internal event dict shapes the stream-json parser emits
- `repo_provisioner.py` — repo validation (`git ls-remote`), clone/fetch, public/private classification

## Session lifecycle and storage

A top-level owner mention creates a new thread. Replies to a known session
resume with `--continue` until the configured TTL expires (one hour by
default). Renewal retains the workspace. Unknown, purged and legacy
threads cannot create a session through a reply.

| Modal volume path | Contents |
|---|---|
| `/vol/owner-v1-repo-cache/` | Repository cache for the owner-only gateway |
| `/vol/workspaces/<thread_id>` | Bound repository workspace |
| `/vol/unbound/<thread_id>` | Separate workspace for unbound chats |
| `/vol/claude-home/.claude/projects/` | Per-thread Claude history |

The serialized provisioner routes private repositories to a separate worker
with a read-only credential. The inference worker accepts a setup token or
an explicitly selected API key. It restricts tools to file operations.
`/commit` refuses publication. See [authentication and storage boundaries](../apps/delulu_sandbox_modal/AUTHENTICATION.md)
and the [Discord guide](delulu-usage.md).

## Future Enhancements

- **Workspace management** slash commands (`/workspace list`, `/workspace delete`, GC of stale workspaces)
- **Cost tracking** — log Modal compute seconds per user/session
- **GitHub webhook integration** — trigger Claude Code on PR events
