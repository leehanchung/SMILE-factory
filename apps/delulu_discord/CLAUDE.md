# CLAUDE.md — delulu_discord

The always-on **Discord bot** half of delulu. A discord.py gateway client
routes @mention/thread messages to Claude Code runs dispatched into
ephemeral Modal sandboxes (see `apps/delulu_sandbox_modal`), then streams
results back. Runs as a Docker container on a VPS droplet.

Work from this directory (or `make -C apps/delulu_discord <target>`). This
project owns its `pyproject.toml`, `uv.lock`, `.venv`, and `Makefile` — the
toolchain is **uv**, not repo-root tooling.

## Commands

- `make check` — ruff check + ruff format --check (run before pushing)
- `make test` — pytest
- `make lint` / `make fmt` — ruff check --fix / ruff format
- `make sync-dev` — `uv sync --extra dev`
- `make deploy` — build the image + restart the container (**droplet only**)
- `make logs` — `journalctl -f CONTAINER_NAME=disco`

## Private operation

Only the Discord application owner can use mentions, continue threads, run
slash commands or see autocomplete results. For team applications this means
the team owner. Server admins get no override. Admin commands still require
Manage Server, and repository bindings still use the server allowlist.

Check ownership in the Discord Developer Portal before deployment. Restart
the bot after ownership changes to refresh Discord's cached application
metadata. Missing ownership data denies access. No operator list is needed.

Use a private channel. People who can read the thread can still see the
bot's replies. Restrict direct access to Modal separately. Its credentials
can invoke the sandbox without passing through Discord. The bot disables
`/commit`. Review and publish changes in a separate development worktree.

## First owner-only rollout

Review the replacement and plan a coordinated cutover before interrupting the
old service. At cutover, disable automatic restarts for every legacy bot, stop
it and verify that it is stopped **before updating Modal**. This is required
even on the first scripted deployment. The workflow updates Modal before it
runs `make deploy` on the VPS. A legacy bot can still modify the old records
during that gap.

The deployment script stops and verifies the legacy bot before configuration
checks or builds. Failed upgrades leave it stopped. Only a verified owner-gated
image can be restarted on rollback. Build from reviewed sources and check
Discord and sandbox access separately.

The owner-only bot starts with separate allowlists, channel bindings and
session records. Legacy data is preserved. The owner must explicitly authorize
each repository with `/admin_addrepo` and bind its channel with `/setrepo`.
Start a fresh thread with a top-level bot mention in the intended channel.
Replies in unknown, legacy or purged threads cannot start tasks. Every bound
task requires a current allowlist entry matching the saved visibility.

## Gotchas

- **Deploy runs on the droplet**, not locally. CI SSHes in, `git pull`, then
  `make -C apps/delulu_discord deploy` (docker build + restart). Don't run
  `make deploy` on your machine — it expects the droplet's env-file and
  Modal config at `/root/...`.
- **Persistent state is a SQLite session DB** at `/data/sessions.db`, backed
  by the named Docker volume `disco-data` so `/setrepo` bindings and thread
  sessions survive `docker rm` across deploys.
- Container logs go to **journald** (survive `docker rm`); plain `docker logs`
  loses history on rebuild.
- Plans for this app live in `apps/delulu_discord/prd/`.
