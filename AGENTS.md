# AGENTS.md

SMILE-factory is a multi-project monorepo. The local delulu assistant
([Mac and MCP](apps/delulu_local/README.md)) and the owner-only Discord bot
([gateway](apps/delulu_discord/CLAUDE.md) and [Modal worker](apps/delulu_sandbox_modal/CLAUDE.md))
have separate runtimes and storage. The cloud bot cannot access the local vault.

## Quick Reference

Each project owns its own Makefile and tooling -- there is no repo-wide `poetry`/`pytest`. Use the per-project entrypoints:

- **delulu cloud** — root `make check` runs Ruff on the gateway and worker. Run `make -C apps/delulu_discord test` and `make -C apps/delulu_sandbox_modal test` separately. Before any deployment, read the [owner-only rollout](apps/delulu_discord/CLAUDE.md#first-owner-only-rollout) and [authentication guide](apps/delulu_sandbox_modal/AUTHENTICATION.md).
- **delulu local** — on macOS, run `uv sync --frozen --python 3.14` and `make check` inside `apps/delulu_local`. Reserve `make setup` for real registration and collection.
- **LoRA-Instruct training**: see [`training/lora_instruct/CLAUDE.md`](training/lora_instruct/CLAUDE.md) for setup, lint, test, and training commands -- they no longer live at the repo root.
- **Deep research** — root `make dr-check` covers the shared agent, search server, task generator and RL project. See [eval](eval/README.md) for benchmarks.
- **HStack** — maintain shared Claude Code, Codex and Cursor skills in [`tools/hstack/plugins/hstack/skills/`](tools/hstack/plugins/hstack/skills/). Follow [`tools/hstack/AGENTS.md`](tools/hstack/AGENTS.md) for versioning and validation.

## Docs

Cross-project docs live under [`docs/`](docs/README.md) (reference + plan docs; cross-cutting PRDs under `docs/prd/`):

- [Docs index](docs/README.md) -- full map of what lives where
- [delulu architecture](docs/delulu-architecture.md) -- the active orchestrator's design (Discord → Modal → Claude Code)
- [Monorepo conventions](docs/monorepo-conventions.md) -- how pre-commit, CI, branch protection, and per-app Makefiles interact in this multi-pyproject layout. Read this before touching `.pre-commit-config.yaml`, `.github/workflows/*`, or any root-level tooling
- [Development](docs/development.md) -- LoRA-Instruct setup, linting, testing and training
- [LoRA-Instruct architecture](docs/architecture.md) -- the SFT recipe's design (`training/lora_instruct`)

## Git workflow

- Never commit to `main` -- always branch, push, open a PR.
- Branch: `<type>/<slug>` (e.g. `feat/streaming-renderer`, `fix/dispatcher-timeout`).
- Commits + PR titles: [Conventional Commits](https://www.conventionalcommits.org/) (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `build`, `perf`, `style`, `revert`, plus a local `prd` type for changes under a `prd/` directory -- cross-cutting `docs/prd/` or per-app `apps/<app>/prd/`). Squash-merge uses the PR title, so it must be conventional.
- Only commit, push, or open PRs when explicitly asked. Never merge PRs -- that's a human call.

## PR review loop

When asked to make a PR, push the branch and open it for review. The authoring
agent owns fixes and tests. Code review agents own review decisions, approvals
and resolution of their findings. Never approve your own work or close an
unverified discussion. Read the current review threads after each push, fix
the issues, push again and wait for fresh reviews. Continue until both required
checks have verified approvals for the current commit and every conversation
is resolved. Report any outstanding human decision or service failure. Leave
the merge to a human.

Check [agent approvals](docs/monorepo-conventions.md#agent-approvals) for
reviewer identities, failure handling and local policy tests. The manual
`/review-pr` command cannot replace the required workflow checks.

## Imported Claude Cowork project instructions

## Orchestrator mode

These instructions apply only to the primary agent. Subagents execute their assigned work directly.

- Delegate all substantive work to subagents, including research, file inspection, implementation, testing and tool-based investigation. Keep planning, coordination, evaluation of returned evidence and communication with Han in the primary thread.
- Split independent work into parallel tasks. Choose the number of workers based on the workload and available capacity. Reuse existing workers when appropriate.
- Incorporate new instructions from Han as they arrive and redirect workers as needed.
- Request independent verification when warranted. Synthesize the results and report any unresolved issues.
- If delegation is unavailable, report the blocker to Han instead of doing the delegated work yourself.
