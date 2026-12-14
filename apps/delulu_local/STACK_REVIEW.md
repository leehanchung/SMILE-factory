# delulu verification checklist

Use the commands below from `apps/delulu_local` unless a different project is named. Record the tested revision, checks run, outcomes and skipped checks. Keep session content, machine paths, deployment identifiers and credentials out of shared reports.

## Offline checks

- [ ] Run `uv sync --frozen --python 3.14`, then `.venv/bin/ruff check .` and `.venv/bin/python -m unittest discover -s tests`. Confirm the tests pass with temporary fixtures.
- [ ] Run `.venv/bin/python verify_local.py`. Expect nine read-only MCP tools and six rejected invalid inputs. This uses an isolated project and local stdio.
- [ ] Run `make -n setup`. Confirm it prepares the environment, registers the Codex project and lists a single scan. No viewer build or background installation should appear.
- [ ] If maintaining the deprecated viewer, run `make check` with the macOS Swift toolchain. Use `make -n app` to inspect the separate build commands.
- [ ] For each of the sibling Discord and Modal apps, run its own `make check` and `make test`. The default pytest configuration excludes live integration tests.

## Configured Mac

- [ ] Open the repository’s `data/delulu/` project in Codex. Verify `/mcp` lists the local server. Confirm read-only mode, on-request approvals, and disabled shell, web, apps, plugins, browser, computer use and inherited servers. Check that project instructions, hooks and trust were preserved.
- [ ] From reviewed code, run `.venv/bin/python -IBS ops/preflight.py` to check the installed MCP snapshot and local services. Investigate drift before refreshing registration.
- [ ] Follow [Secure development](SECURE_DEVELOPMENT.md) with a synthetic scope. Verify a plain-text work order, a separate Codex Worktree and no private context in the development thread.
- [ ] Confirm the collector’s latest run completed. Review deferred files, scan errors and the separate nightly archive’s verification result. Count references separately from retained copies.
- [ ] Run `.venv/bin/python -m delulu.recover --verify` and review unresolved or archive-only entries. Test recovery on a synthetic copy before attempting a repair.
- [ ] If sweeps or reviews are enabled, compare their latest run status with the actual output. Check for fresh, usable findings and provider errors even when a scheduler reports success.

## Optional end-to-end checks

- [ ] On a paired device, reopen a synthetic Codex conversation and confirm a follow-up appears in the same thread on the Mac. Leave pairing unverified if only local tools were tested.
- [ ] For an authorized cloud check, confirm bot health and sandbox authentication separately. Use a synthetic prompt. Require a successful final event and the requested answer. Confirm tool calls have successful results and a resumed turn recalls its test value.
- [ ] Treat an error, a skipped live test or a missing response as incomplete verification. Record only the approved error category and check the active provider session before retrying.
