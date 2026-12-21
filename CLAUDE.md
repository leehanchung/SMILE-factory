# CLAUDE.md

SMILE-factory is a multi-project monorepo. The local delulu assistant
([Mac and MCP](apps/delulu_local/README.md)) and the owner-only Discord bot
([gateway](apps/delulu_discord/CLAUDE.md) and [Modal worker](apps/delulu_sandbox_modal/CLAUDE.md))
have separate runtimes and storage. The cloud bot cannot access the local vault.

## Quick Reference

Each project owns its own Makefile and tooling — there is no repo-wide `poetry`/`pytest`. Use the per-project entrypoints:

- **delulu cloud** — root `make check` runs Ruff on the gateway and worker. Run `make -C apps/delulu_discord test` and `make -C apps/delulu_sandbox_modal test` separately. Before any deployment, read the [owner-only rollout](apps/delulu_discord/CLAUDE.md#first-owner-only-rollout) and [authentication guide](apps/delulu_sandbox_modal/AUTHENTICATION.md).
- **delulu local** — on macOS, run `uv sync --frozen --python 3.14` and `make check` inside `apps/delulu_local`. Reserve `make setup` for real registration and collection.
- **LoRA-Instruct training**: see [`training/lora_instruct/CLAUDE.md`](training/lora_instruct/CLAUDE.md) for setup, lint, test, and training commands — they no longer live at the repo root.
- **HStack** — follow the [plugin release instructions](tools/hstack/CLAUDE.md#releasing-updates) for versioning and validation.
- **Deep-research training + eval** (uv-based, `make dr-check` to lint all): the shared agent/tool/reward lib [`libs/dr_agent`](libs/dr_agent/CLAUDE.md) (imported by training, eval, apps), the [`services/search_server`](services/search_server/CLAUDE.md) tool HTTP service, [`tools/datagen`](tools/datagen/CLAUDE.md) synthetic task generation, the BenchFlow-run [`eval`](eval/README.md) (benchmarks under `eval/benchmarks/<name>/tasks/`, driven from `eval/_tooling`; agent/model are `--agent`/`--model` knobs), and the slime RL recipe [`training/rl_deepresearch`](training/rl_deepresearch/CLAUDE.md). Architecture + rationale: [docs/prd/deep-research-training-eval-infra.md](docs/prd/deep-research-training-eval-infra.md).

## Working in the monorepo

The repo is category-first: `apps/` (production services), `training/` (reusable SFT/RLHF recipes), `data/` (ignored
local datasets and private state), `services/` (runtime application services, e.g. the search/tool HTTP
server), `infra/` (shared infra/deployment, e.g. the managed-agents platform),
`libs/` (shared cross-project packages, e.g. `dr_agent`), plus `docs/` (all
reference + plan docs, including cross-cutting PRDs under `docs/prd/`) and
`eval/` (the deep-research evaluation harness), and `tools/` (developer tooling, including `tools/datagen` for synthetic training and evaluation tasks, `tools/scrapers` for job postings, and `tools/hstack`, the shared skills plugin for Claude Code, Codex and Cursor). Note `services/` (runtime
services) is distinct from `infra/` (deployment/infrastructure). Most tasks are
scoped to a single project — work from that project's directory, not the repo
root:

- **Identify the project first.** Almost every task lives inside one
  project (`apps/delulu_discord`, `training/lora_instruct`, …).
- **Work from the project root**, not the repo root — `cd` in or use
  `make -C <project>`. Each project owns its deps, lockfile, and Makefile.
- **Scope `Grep`/`Glob` to the project dir**; broaden only for genuinely
  cross-cutting work.
- **No imports between projects.** Shared code goes in `libs/` via its own PR.
- **One PR per project.** Cross-cutting files (`.github/`, `docs/` — including
  `docs/prd/`, `.pre-commit-config.yaml`) ship as their own PR.
- **A project's own `CLAUDE.md` wins** over this file for its commands and
  conventions.

## Docs

Cross-project docs live under [`docs/`](docs/README.md) (reference + plan docs; cross-cutting PRDs under [`docs/prd/`](docs/prd/README.md)):

- [Docs index](docs/README.md) — full map of what lives where
- [delulu architecture](docs/delulu-architecture.md) — the active orchestrator's design (Discord → Modal → Claude Code)
- [Monorepo conventions](docs/monorepo-conventions.md) — how pre-commit, CI, branch protection, and per-app Makefiles interact in this multi-pyproject layout. Read this before touching `.pre-commit-config.yaml`, `.github/workflows/*`, or any root-level tooling
- [Development](docs/development.md) — LoRA-Instruct setup, linting, testing and training
- [LoRA-Instruct architecture](docs/architecture.md) — the SFT recipe's design (`training/lora_instruct`)

## Git workflow

- Never commit to `main` — always branch, push, open a PR.
- Branch: `<type>/<slug>` (e.g. `feat/streaming-renderer`, `fix/dispatcher-timeout`).
  - Agent sessions often start on a tool-generated branch (`claude/<name>`, `codex/<name>`). Before the first push, rename it: `git branch -m <type>/<slug>`. Never push a `claude/` or `codex/` branch.
- Commits + PR titles: [Conventional Commits](https://www.conventionalcommits.org/) (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`, `build`, `perf`, `style`, `revert`, plus a local `prd` type for changes under a `prd/` directory — cross-cutting `docs/prd/` or per-app `apps/<app>/prd/`). Squash-merge uses the PR title, so it must be conventional.
  - Enforced twice: the `conventional-pre-commit` commit-msg hook checks each local commit (installed by `pre-commit install`), and the `pr-title-lint` check (`.github/workflows/pr-title.yml`) checks the PR title. Keep the type list identical in `CLAUDE.md`, `.pre-commit-config.yaml` and `pr-title.yml`.
- Only commit, push, or open PRs when explicitly asked. Never merge PRs — that's a human call.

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
