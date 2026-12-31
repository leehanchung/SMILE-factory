# Monorepo conventions

The root [Makefile](../Makefile) dispatches to individual projects. Run
`uv sync` inside the relevant Python project. There is no root Python workspace.

| Scope | Local checks |
|---|---|
| Discord and Modal | `make check` runs Ruff on both. Run `make -C apps/delulu_discord test` and `make -C apps/delulu_sandbox_modal test` for offline pytest. |
| Local delulu on macOS | In `apps/delulu_local`, run `uv sync --frozen --python 3.14` then `make check` for Ruff, unittest, synthetic MCP checks and Swift type checking. |
| Deep research | `make dr-check` covers `libs/dr_agent`, `services/search_server`, `tools/datagen` and `training/rl_deepresearch`. See [eval](../eval/README.md) for benchmarks. |
| LoRA-Instruct | `make lora-check` runs Ruff. See [development](development.md) for tests and training. |
| HStack | `python3 .github/scripts/hstack_manifests.py check tools/hstack` verifies catalogs, versions and skill names. See [release instructions](../tools/hstack/AGENTS.md#releasing-updates). |

## Four layers, four scopes

The mental model that makes everything else fall into place:

| Layer | Scope | How it identifies "this app" | Config source |
|---|---|---|---|
| `pre-commit` (local) | One file, at commit time | `files:` / `exclude:` globs in `.pre-commit-config.yaml` | Hook version pinned in pre-commit config; ruff itself reads the **nearest** `pyproject.toml` walking up from the file |
| `make -C apps/X` (local) | One whole app directory | Explicit `cd` via `make -C` | The app's own `pyproject.toml` + `uv.lock` + `.venv` |
| GH Actions CI | Changed files across a PR | `dorny/paths-filter` → `changes` job outputs → per-app job `if:` + `defaults.run.working-directory` | The app's own `pyproject.toml` (same as local, on a fresh runner) |
| Branch protection | The PR as a whole | Required status checks by name | GitHub's branch-rule UI |

Each layer answers "what work does this file belong to?" differently,
and they all have to agree for the pipeline to be coherent.

## pre-commit in this monorepo

`pre-commit` is a git hook runner. It doesn't know about venvs or
`uv run`. When you `git commit`:

1. Git calls `.git/hooks/pre-commit` (installed by
   `pre-commit install` — **one-time setup per clone, not
   automatic**).
2. That script hands the list of **staged files** to pre-commit.
3. pre-commit walks `.pre-commit-config.yaml` top-to-bottom. For each
   hook, it filters the file list by `files:` / `exclude:` globs.
4. If any files match, it invokes the hook binary with those files
   as arguments.

Our config has a single ruff setup (`v0.17.5`, `ruff` + `ruff-format`)
scoped by path to the active Python projects:

- `files: ^(apps|training|tools/datagen)/.*\.py$` — runs on Python files under
  `apps/`, `training/` and `tools/datagen/`. The hooks share one Ruff pin.

The key detail: pre-commit's ruff binary lives in its own isolated
env, managed by pre-commit. It is NOT the ruff from
`apps/delulu_discord/.venv`. But when that ruff runs on a file, **ruff
itself** walks up from the file looking for a `pyproject.toml`, finds
`apps/delulu_discord/pyproject.toml` (or
`training/lora_instruct/pyproject.toml`), and uses THAT config
(`target-version`, `line-length`, `[tool.ruff.lint]`, etc.). So the
hook *version* is shared across all matched files, but the *rules* are
per-project.

### Inline comments

The `inline-comments` hook checks the staged snapshot. The PR and merge queue
workflow runs the same checker against the merge base. Both inspect added or
edited lines in Python, Swift, Bash, JavaScript and TypeScript, including JSX
and TSX. Unchanged lines and pure renames keep their existing comments.

Write the intent into the code. Use a separate line above the code for
constraints that a reader cannot infer. Python tooling directives such as
`# noqa: E501`, `# type: ignore[arg-type]` and `# pragma: no cover` remain valid.
The checker parses entire files so a marker inside a string can be distinguished
from a comment. It reports locations without echoing source.

Run `pre-commit run inline-comments` for staged changes or
`pre-commit run inline-comments --from-ref origin/main --to-ref HEAD` for the
branch. A branch check requires local history for both revisions.

### The version-drift trap

The hook pins Ruff 0.17.5. The Discord and Modal locks match it, while
`apps/delulu_local/uv.lock` pins 0.17.7. Run both the staged hooks and
the affected project's checks. When updating Ruff, compare the hook
revision with the resolved versions in the project locks.

## GH Actions CI in this monorepo

CI doesn't share pre-commit's per-file model. It operates at the
**job** level, and each job has a `working-directory`.

The workflow at `.github/workflows/delulu-deploy.yaml` has one job
per app per phase:

- `delulu-discord-ci` — ruff + pytest, `working-directory: apps/delulu_discord`
- `delulu-sandbox-modal-ci` — ruff + pytest, `working-directory: apps/delulu_sandbox_modal`
- `delulu-sandbox-modal-deploy` — `modal deploy`, same working-dir
- `delulu-discord-deploy` — SSH droplet + rebuild container (no working-dir, SSH script does its own `cd`)

The `changes` job runs `dorny/paths-filter` with `predicate-quantifier: some`.
A file only needs to match one pattern. A negated pattern such as
`!apps/delulu_discord/prd/**` matches paths outside that directory,
including unrelated apps and root docs. The [filter log for PR #137](https://github.com/leehanchung/SMILE-factory/actions/runs/49438224599/job/152180623692)
shows Markdown files matching all four filters. Check the actual outputs
before assuming that a job will be skipped.

The per-app `working-directory` is how CI avoids the pre-commit
"walks upward looking for pyproject" trick: CI just `cd`s into the
app before it does anything, so `uv run ruff check .` picks up the
right config automatically.

PRs cannot deploy through this workflow. On a push to main, the workflow
runs for `apps/**`, the root `Makefile` or `.github/workflows/delulu-deploy.yaml`.
**Any of these changes can deploy both services**, including Markdown, tests
and PRDs. Manual dispatch also requests both deployments.
Read the [cutover requirements](../apps/delulu_discord/CLAUDE.md#first-owner-only-rollout)
before merging a change that could deploy.

[Inline comments](../.github/workflows/inline-comments.yml) runs on PRs and
merge groups. [HStack validation](../.github/workflows/hstack-validate.yml)
covers plugin and catalog changes. [Post-merge checks](../.github/workflows/main-post-merge.yml)
cover selected Python projects. [Scheduled end-to-end tests](../.github/workflows/delulu-e2e.yaml)
use deployed services and consume real tokens.

## Agent approvals

[Agent code review](../.github/workflows/agent-review.yml) runs on open,
synchronize, reopen and ready-for-review events for non-draft PRs. It uses
the [publisher](../.github/scripts/agent_review.py). Claude Code uses
`CLAUDE_CODE_OAUTH_TOKEN`, the API reviewer uses `OPENAI_API_KEY`, and
the publisher uses `CODEX_APP_ID` and `CODEX_APP_PRIVATE_KEY`.

The required checks `Claude PR review` and `Codex PR review` run with a
read-only `GITHUB_TOKEN` (`contents: read`, `pull-requests: read`) and each
needs a submitted approval on the PR head. Both publish under the installed
`codex-code-reviewer` GitHub App minted with `pull-requests: write` only.
Read the review heading to identify the agent. The Codex check retains its
branch protection name and uses the OpenAI Responses API with
`CODEX_API_MODEL` (default `gpt-4.1`). The separate Codex GitHub connector
may also leave comments. Its reactions do not count as approvals. No droplet
login or rotating token is used by these checks.

Each agent receives the full text diff, its own open findings, and later
thread replies as untrusted context. An approval must explicitly cover all
those findings before automatic resolution can proceed. Any reply or finding
added, edited, or deleted mid-review or after approval aborts automatic
resolution (fail closed). Findings from other accounts need separate review.

Thread resolution runs in two isolated per-reviewer jobs (`Resolve approved
Claude threads` and `Resolve approved Codex threads`), each depending only on
its corresponding review job so rerunning a failed review resolves only that
reviewer's threads. Each resolver uses only a job-scoped `GITHUB_TOKEN`
(`contents: write`, `pull-requests: write`, as required by GitHub's GraphQL
`resolveReviewThread` mutation), no repository secrets,
`persist-credentials: false`, and only the trusted base SHA policy without
fetching PR head. Each review job hands off only constrained outputs
(`review_id`, validated `thread_ids`, and `conversation_sha256`), and its
resolver re-verifies the immutable PR head, reviewer identity, approval
receipt, and unchanged conversation (including replies and timestamps) before
resolving each approved thread.

A failed check can indicate findings or a service failure. Inspect the review
and job log, then fix and push or rerun the failed job. Forks need a
maintainer-reviewed branch in this repository. The workflow runs the base
revision of the policy, so changes to the policy itself take effect after
merge. Run `python3 .github/scripts/test_agent_review.py` locally when
changing it.

## Branch protection on main

As checked on 2026-12-13, [main protection](https://api.github.com/repos/leehanchung/SMILE-factory/branches/main/protection)
requires both named review checks and conversation resolution. GitHub's
native minimum approval count is zero. Both reviews share one App identity.
Each review job verifies its own submitted decision. Stale approvals are dismissed.
Strict up-to-date checks and admin enforcement are off.

After a push, run `gh pr checks NUMBER --required` and inspect
`gh pr view NUMBER --json headRefOid,reviews,mergeStateStatus`. Match
each approval to the head SHA and reviewer job. Read unresolved threads,
including outdated ones and later connector feedback. The author fixes
findings and pushes again. Reviewers verify and close their own findings.

A skipped job can satisfy a required check, while skipping an entire
workflow by path or branch filter can leave its check pending. See
[GitHub's required check troubleshooting guide](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).
Confirm both review jobs actually ran and published approvals.

## Commit messages and PR titles

main is squash-merge only and GitHub uses the PR title as the commit
subject, so the PR title is what lands in main's history. Two checks
enforce [Conventional Commits](https://www.conventionalcommits.org/):

| Check | Where | What it checks | Effect |
|---|---|---|---|
| `conventional-pre-commit` | `.pre-commit-config.yaml`, `commit-msg` stage | Each local commit message | Local commit when installed |
| `pr-title-lint` | `.github/workflows/pr-title.yml` | The PR title, re-checked on title edits | Reports a failing check on the PR. Main does not require it. |

Allowed types: `feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `ci`,
`build`, `perf`, `style`, `revert`, and the local `prd` type for plan
docs. Keep the hook `args`, workflow `types`, `AGENTS.md` and `CLAUDE.md` in sync.

Merge commits and `fixup!`/`squash!` commits pass the local hook, so
rebasing and autosquash keep working.

Branch names follow `<type>/<slug>`. Agent tools create branches like
`claude/<name>`; rename them with `git branch -m <type>/<slug>` before
the first push.

## Walkthrough: a file edit, end-to-end

Edit `apps/delulu_discord/src/delulu_discord/handlers.py`:

```
# LOCAL — pre-commit catches lint at commit time (if installed)
git add apps/delulu_discord/src/delulu_discord/handlers.py
git commit -m "fix: handle edge case"
  ↓ git invokes .git/hooks/pre-commit
  ↓ pre-commit runs modern ruff hook (matches apps/.*\.py)
  ↓ ruff reads apps/delulu_discord/pyproject.toml for rules
  ↓ auto-fixes what it can, blocks commit on what it can't
  ↓ git invokes .git/hooks/commit-msg → conventional-pre-commit checks the message

# LOCAL (optional) — reproduce CI before pushing
cd apps/delulu_discord && make check && make test
  ↓ runs the exact commands GH Actions runs
  ↓ uses apps/delulu_discord/.venv + its ruff + its pytest config

# REMOTE — push triggers the workflow
git push && gh pr create
  ↓ pull_request event fires delulu-deploy.yaml
  ↓ changes job: bot=true, sandbox=true
  ↓ delulu-discord-ci runs
    ↓ (cd apps/delulu_discord)
    ↓ uv sync --extra dev
    ↓ uv run ruff check .
    ↓ uv run ruff format --check .
    ↓ uv run pytest
  ↓ delulu-sandbox-modal-ci runs in parallel
  ↓ pr-title.yml: pr-title-lint runs (separate workflow, all PRs)
  ↓ agent-review.yml: check both review receipts on this head
  ↓ CD jobs skipped (pull_request event, not push)

# MERGE — branch protection decides
merge → main push → same workflow fires
  ↓ CI jobs run against the merge commit
  ↓ delulu-sandbox-modal-deploy runs after successful sandbox CI
  ↓ delulu-discord-deploy follows successful bot CI and worker deployment
```

Four layers, same file, each with its own scope and its own config
resolution rules.

## Practical rules of thumb

1. **Install pre-commit once per clone:** `uvx pre-commit install`.
   This installs both the file hooks and the commit-msg hook
   (`default_install_hook_types`). Without it, none of the local
   checks run — the config is dead config. Clones that installed
   before the commit-msg hook existed need to run it again.
2. **Keep tool versions aligned across layers.** When bumping ruff
   in an app's `pyproject.toml`, bump `.pre-commit-config.yaml` in
   the same commit.
3. **Run locally what CI runs.** Use `make check test` inside each affected
   cloud app before pushing. The local Mac app bundles tests in `make check`.
4. **Don't put cross-app imports between `apps/delulu_discord/` and
   `apps/delulu_sandbox_modal/`.** They're independent Python
   projects, they can't import each other. Data crossing the
   boundary crosses via Modal function calls (runtime) or via a
   shared schema (design). If you need genuinely shared code, the
   right move is a package under `libs/` that both
   depend on, not cross-reaching.
5. **There is no root `pyproject.toml`.** Each Python project manages its own environment. Don't run `uv sync` at the repo root
   and expect any app to work — `cd` into the project first.
6. **Per-app Makefiles are the source of truth** for "how do I
   check/test/build/deploy this app". The top-level `Makefile` is
   just a thin dispatcher that calls them.

## When this model breaks down

- **Genuinely cross-app refactors** (rare today — we've stayed
  strictly split). The fix is usually a shared package, not
  sidestepping the boundary.
- **Root-level CI checks that need to see multiple apps at once**
  (e.g. a license-header check, a cross-reference link checker).
  Add them as a separate job that doesn't `cd` into any app, and
  write them to be app-aware manually.
- **Shared tool versions drift silently.** The drift trap from
  "pre-commit in this monorepo" above. Catch it by occasionally
  running `grep -rn "ruff>=" apps/*/pyproject.toml training/*/pyproject.toml .pre-commit-config.yaml`
  and checking they agree. Not automated today.

## Related docs

- [`README.md`](../README.md) — the public-facing project landing page
- [`CLAUDE.md`](../CLAUDE.md) — repo-level instructions for AI assistants
- [`docs/prd/`](prd/) — repo-wide plan docs (per-app plans live under [`apps/delulu_discord/prd/`](../apps/delulu_discord/prd/) and [`apps/delulu_sandbox_modal/prd/`](../apps/delulu_sandbox_modal/prd/))
- [`docs/architecture.md`](architecture.md), [`docs/development.md`](development.md) — LoRA-Instruct references
