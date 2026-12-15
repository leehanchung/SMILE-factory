<p align="center">
  <img src="assets/smile-factory-banner.png" alt="SMILE Factory" width="100%">
</p>

# SMILE-factory

> *人造悪魔の実 ―「SMILE工場」* — the Artificial Devil Fruit "SMILE Factory"

A **playground** for **artificial / synthetic data**. In *One Piece*, the SMILE
Factory mass-produces *artificial* Devil Fruits — synthetic stand-ins for natural
powers, churned out by the vat-load from SAD. SMILE-factory is the analog: one
factory for **manufacturing synthetic data to push AI further** — generate tasks,
run them through agents, score the trajectories, feed the signal back into
training. Raw questions in, model capability out.

It's all one thing — nine zones of the same factory:

| Zone | Where | What |
|------|-------|------|
| Task generation | [`tools/datagen`](tools/datagen/) | synthetic deep-research task gen |
| Eval | [`eval`](eval/README.md) | BenchFlow agentic eval harness |
| Agent loop | [`libs/dr_agent`](libs/dr_agent/) | shared loop / tools / reward registry (imported everywhere) |
| Tool service | [`services/search_server`](services/search_server/) | search/tool HTTP server |
| RL training | [`training/rl_deepresearch`](training/rl_deepresearch/) | slime RL recipe |
| SFT training | [`training/lora_instruct`](training/lora_instruct/) | LoRA + PEFT instruct recipe |
| Local assistant | [`apps/delulu_local`](apps/delulu_local/README.md) | Mac app, local MCP tools and private trace collection |
| Orchestrator | [`apps/delulu_discord`](apps/delulu_discord/) · [`apps/delulu_sandbox_modal`](apps/delulu_sandbox_modal/) | Owner-only Discord gateway → Modal → Claude Code |
| Infra | [`infra`](infra/) | shared managed-agents platform |

[HStack](tools/hstack/README.md) provides the shared skills for Claude Code, Codex and Cursor.
[Install from this repository](tools/hstack/README.md#installation) or edit the
[skill definitions](tools/hstack/plugins/hstack/skills/) directly.

The deep-research loop is the spine: `tools/datagen` → `eval` → `training/rl_deepresearch`,
all over the shared `libs/dr_agent`. Architecture + rationale in
[docs/prd/deep-research-training-eval-infra.md](docs/prd/deep-research-training-eval-infra.md).
Two zones have their own walkthroughs below: **[delulu](#delulu)** (the active
orchestrator) and **[LoRA-Instruct](#lora-instruct)**.

---

# delulu

The [local assistant](apps/delulu_local/README.md) runs on the Mac. The
Discord bot runs separately and cannot read the local vault. The following
instructions cover the cloud bot.

## How it works

1. The Discord application owner mentions the bot in a private channel.
2. The gateway creates a thread, records the session in SQLite and checks
   the current repository authorization before dispatching to Modal.
3. Claude Code runs with restricted file tools in a thread-specific workspace.
   The bot streams progress and the answer back to Discord.
4. Replies in a known thread can resume the session. A new top-level mention
   starts a new thread. Cloud publishing via `/commit` is disabled.

See the [command guide](docs/delulu-usage.md) and
[architecture](docs/delulu-architecture.md) for storage and session details.

### Architecture

```mermaid
flowchart LR
    U([Application owner])

    subgraph Discord
      Ch["private channel<br/>(@mention gated)"]
      Th["thread"]
    end

    subgraph Droplet["DO Droplet"]
      Bot["disco<br/>(bot container)"]
      SM["session_manager<br/>thread_id → session"]
      Bot --- SM
    end

    subgraph Modal["Modal"]
      App["discord-orchestrator App"]
      Fn["run_claude_code<br/>(ephemeral sandbox)"]
      Vol[("claude-workspaces<br/>Volume")]
      Sec["claude-oauth<br/>Secret"]
      App --- Fn
    end

    subgraph Anthropic["Anthropic"]
      API["Claude API<br/>(setup token or API key)"]
    end

    U -->|@mention| Ch
    Ch -->|gateway event| Bot
    Bot -->|create| Th
    Bot -->|remote_gen.aio| Fn
    Sec -.->|runtime credential| Fn
    Vol <-.->|thread workspace and history| Fn
    Fn -->|restricted Claude Code| API
    Fn -->|streamed events| Bot
    Bot -->|reply| Th
    Th --> U
```

## Prerequisites

- Python 3.14 and [uv](https://docs.astral.sh/uv/)
- A Discord account
- A [Modal](https://modal.com/) account (`uv tool install modal` or `pip install modal`)
- One supported [Claude credential](apps/delulu_sandbox_modal/AUTHENTICATION.md#choose-one-credential)
- For deployment, a Linux host with Docker, Git, Make, `flock` and journald

## Setup

**Before upgrading an existing installation**, follow the
[owner-only rollout](apps/delulu_discord/CLAUDE.md#first-owner-only-rollout).
Disable legacy restarts, stop the old gateway and verify it is stopped
before updating Modal. Restrict access to Discord channels, Modal functions,
secrets and volumes independently.

### 1. Create the Discord bot

1. Go to https://discord.com/developers/applications → **New Application**.
2. Left sidebar → **Bot**. Scroll to **Privileged Gateway Intents** and enable
   **Message Content Intent**. Save changes.
3. At the top of the **Bot** page, click **Reset Token** → **Copy**. This is
   your `DISCORD_BOT_TOKEN` — save it somewhere, you only see it once.
4. Left sidebar → **OAuth2 → URL Generator**:
   - Scopes: `bot`
   - Bot permissions: `View Channels`, `Send Messages`, `Create Public Threads`,
     `Send Messages in Threads`, `Read Message History`
5. Open the generated URL, pick your server, **Authorize**.

### 2. Set up Modal

```bash
cd apps/delulu_sandbox_modal
uv sync

# Authenticate Modal (opens a browser)
uv run modal setup
```

Configure `claude-oauth` in the Modal dashboard following the
[sandbox authentication guide](apps/delulu_sandbox_modal/AUTHENTICATION.md).
Choose one credential mode. The worker ignores legacy credentials JSON.
The validation and private provisioning functions also reference
`github-pat`. Create this separate secret in the same environment.
For public-only deployments, set `GITHUB_TOKEN` to the literal
`placeholder`. For private repositories use a read-only token scoped
to the intended repositories. Keep credentials out of shell commands and logs.

After completing the rollout checks, deploy the worker from
`apps/delulu_sandbox_modal` with `make modal-deploy`.

### 3. Run the bot

From the repository root, use a private environment file and a writable
`SESSION_DB_PATH` outside the checkout. Only start one gateway for the bot.
The gateway needs access to the intended Modal environment.

```bash
cd apps/delulu_discord
cp -n .env.example .env
# Configure DISCORD_BOT_TOKEN and SESSION_DB_PATH privately before starting.
uv run delulu-discord
```

## Deploying to a Digital Ocean droplet

Prepare the host as described in [droplet prep](#one-time-droplet-prep).
The [deployment script](apps/delulu_discord/deploy.sh) checks the owner
gate and startup readiness before enabling automatic restarts.

From the reviewed checkout on the droplet, after the compatible Modal
worker is deployed, run `make deploy-bot` and inspect
`make -C apps/delulu_discord logs`. Verify that the owner can start a new
thread and a non-owner cannot dispatch. Reauthorize repositories and bind
channels again after the first owner-only cutover.

## Local development

### Lint and format

Ruff (lint + formatter) is the only style tooling. Each sub-project
owns its own `[tool.ruff]` config under `apps/delulu_discord/pyproject.toml`
and `apps/delulu_sandbox_modal/pyproject.toml`. Ruff is installed as a
dev extra in each, so run `make sync-dev` inside the sub-project once
(or whenever you `uv sync` fresh).

```bash
# top-level, runs ruff across both apps
make check

# or scoped to one sub-project
make -C apps/delulu_discord check
make -C apps/delulu_discord lint      # ruff check --fix
make -C apps/delulu_discord fmt       # ruff format (writes)
```

### Pre-commit hook

The repo-root [`.pre-commit-config.yaml`](.pre-commit-config.yaml)
runs Ruff on staged Python files under `apps/`, `training/` and
`tools/datagen/`. It also checks [inline comments](docs/monorepo-conventions.md#inline-comments)
and commit messages. To enable both hooks on your laptop:

```bash
uv tool install pre-commit   # one-time
pre-commit install           # installs pre-commit and commit-msg
```

After this, every `git commit` runs trailing-whitespace, EOF, TOML/YAML,
ruff lint (with auto-fix), and ruff-format on the staged files.
If ruff rewrites anything you'll need to re-stage and commit again.

To run manually across all tracked files without committing:

```bash
pre-commit run --all-files
```

---

## Updating manually

Use the [rollout checklist](apps/delulu_discord/CLAUDE.md#first-owner-only-rollout).
For a coordinated update, deploy Modal from the reviewed revision before
replacing the gateway on the droplet. Verify both revisions and access
controls. The root `make deploy-all` target assumes access to both
environments. Use separate targets on separate hosts.

## CI/CD (GitHub Actions)

> For the full mental model of how pre-commit, CI, branch protection,
> and per-app Makefiles interact across `apps/delulu_discord` and
> `apps/delulu_sandbox_modal` — including the "skipped-check" gotcha
> and the ruff-version drift trap — see
> [`docs/monorepo-conventions.md`](docs/monorepo-conventions.md).

The workflow at
[`.github/workflows/delulu-deploy.yaml`](.github/workflows/delulu-deploy.yaml)
handles both continuous integration and continuous deployment in five
jobs. The two required [agent reviews](docs/monorepo-conventions.md#agent-approvals)
run separately from deployment. PR titles are checked by
[`.github/workflows/pr-title.yml`](.github/workflows/pr-title.yml)
(`pr-title-lint`, Conventional Commits, every PR in the repo); see
[`docs/monorepo-conventions.md`](docs/monorepo-conventions.md#commit-messages-and-pr-titles).

- **`changes`** — a `dorny/paths-filter` job that emits four outputs
  (`bot` / `bot_runtime` / `sandbox` / `sandbox_runtime`) driving
  which CI and deploy jobs run. The current [filter behavior](docs/monorepo-conventions.md#gh-actions-ci-in-this-monorepo)
  can select both deployments even for test or documentation changes.
- **`delulu-discord-ci`** — runs `ruff check`, `ruff format --check`,
  and `pytest` inside `apps/delulu_discord`. Fires on pull requests
  and on pushes to main.
- **`delulu-sandbox-modal-ci`** — same for `apps/delulu_sandbox_modal`.
  Runs on a separate parallel runner so a failure in one suite doesn't
  hide regressions in the other.
- **`delulu-sandbox-modal-deploy`** — runs `uv run modal deploy`
  directly on the GitHub runner using a dedicated CI-only Modal token
  (`MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` repo secrets). Gated on
  sandbox CI passing AND the event not being a `pull_request`.
- **`delulu-discord-deploy`** — SSHes into the droplet, `git pull`s,
  and runs `make -C apps/delulu_discord deploy` to rebuild and restart
  the bot container. Gated on discord CI passing, the sandbox deploy
  succeeding or being skipped, and the event being a push to main or
  manual dispatch. Verify the deployed worker revision separately when
  its deploy job was skipped.

Pull requests run the change filter with deployment disabled. A push to
main touching `apps/**`, the root `Makefile` or the deployment workflow can
deploy **both** services, even for changes to an unrelated app.
**Manual dispatch also requests both production deployments.**
Modal deploys happen on the GH runner with a dedicated CI-only token,
not the droplet's runtime token — the droplet's role is now narrowed
to rebuilding the bot container.

### One-time droplet prep

Prepare the following on the droplet before deploying.

- Docker, Git, Make, journald and `flock` available
- `/root/SMILE-factory` checked out (the workflow runs `git pull` inside it)
- `/root/disco.env` containing `DISCORD_BOT_TOKEN=...`
- `/root/.modal.toml` as a real file (from `uv run modal token new` on
  the droplet) — this is the *runtime* token the bot uses to call
  Modal RPCs. The
  deploy token lives in GitHub Actions secrets now, not on the droplet

The runner needs `DROPLET_HOST` and `DROPLET_SSH_KEY` for SSH.
Set `DROPLET_HOST_FINGERPRINT` from a trusted source. The SSH action
skips host verification if this value is unset. Use separate CI-only `MODAL_TOKEN_ID`
and `MODAL_TOKEN_SECRET` values for deployment. Configure secrets privately
in GitHub Actions. Keep the gateway's runtime credentials separate.

### Testing the workflow

Use a PR for CI without deployment. For local coverage run `make check`,
`make -C apps/delulu_discord test` and `make -C apps/delulu_sandbox_modal test`.
The [scheduled integration suite](.github/workflows/delulu-e2e.yaml)
calls live services. The deploy workflow's **Run workflow** button deploys.

### Rollback

If the owner gate cannot be verified, leave dispatch stopped. Restore only
a verified owner-gated gateway with a compatible Modal worker. Prepare a
revert on a feature branch, run the affected checks and use the ordinary
review process. A human merges the PR. Verify both services after rollout.

## Project structure

```
SMILE-factory/
├── apps/
│   ├── delulu_discord/                     # VPS-hosted Discord bot
│   │   ├── pyproject.toml                  # discord.py, modal (client), pydantic, structlog
│   │   ├── uv.lock
│   │   ├── .python-version
│   │   ├── .env.example                    # bot environment template
│   │   ├── Dockerfile                      # bot image only — no sandbox deps
│   │   ├── Makefile                        # VPS targets: sync / check / image / deploy / logs
│   │   ├── prd/                            # bot-scoped plan docs
│   │   └── src/delulu_discord/
│   │       ├── main.py                     # Bot entrypoint + @mention gating
│   │       ├── handlers.py                 # Message routing + attachment download + result posting
│   │       ├── session_manager.py          # Thread ↔ session mapping with TTL
│   │       ├── dispatcher.py               # SandboxDispatcher (client-side Function.from_name wrapper)
│   │       └── settings.py                 # Pydantic Settings from env vars
│   │
│   ├── delulu_local/                       # Mac assistant, private index, MCP tools
│   └── delulu_sandbox_modal/               # Modal-deployed sandbox function
│       ├── pyproject.toml                  # Modal worker dependencies
│       ├── uv.lock
│       ├── .python-version
│       ├── Makefile                        # Modal targets: sync / check / modal-deploy
│       ├── prd/                            # sandbox-scoped plan docs
│       └── src/delulu_sandbox_modal/
│           └── app.py                      # Modal App, image, volume, secret, run_claude_code
│
├── .github/                               # workflows, review publisher and policy tests
├── tools/                                 # HStack, task generation and scrapers
├── training/                               # LLM training recipes (lora_instruct SFT + rl_deepresearch RL)
├── Makefile                                # top-level dispatcher (check / deploy-bot / deploy-modal / deploy-all)
├── README.md                               # this file
├── docs/                                   # cross-project docs: delulu-architecture.md (design), usage, conventions, + prd/ plan docs
│   └── prd/                                # repo-wide planning docs (per-app plans live under apps/<name>/prd/)
├── .claude/                                # Claude Code config: commands/ agents/ hooks/ settings.json
└── infra/managed-agents/                   # sibling infra work (unrelated to delulu)
```

---

# LoRA-Instruct

LoRA-Instruct (HuggingFace PEFT + LoRA SFT recipe, originally targeting Stanford Alpaca on RedPajama-INCITE) has moved to [`training/lora_instruct/`](training/lora_instruct/) as part of the monorepo reorg. See that directory's README for setup, training commands, and supported models — it's the source of truth for that project.
