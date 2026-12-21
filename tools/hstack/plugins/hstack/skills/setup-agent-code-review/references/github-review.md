# GitHub implementation and tests

## Working example

[SMILE-factory PR #134](https://github.com/leehanchung/SMILE-factory/pull/134) followed a merge where two green checks had produced zero approvals. One client returned while reviewers were running in the background. Another converted an authentication error to success.

Inspect the pinned [workflow](https://github.com/leehanchung/SMILE-factory/blob/d09fdea1e67f743341f85bae11018e45491a9775/.github/workflows/agent-review.yml), [publisher](https://github.com/leehanchung/SMILE-factory/blob/d09fdea1e67f743341f85bae11018e45491a9775/.github/scripts/agent_review.py) and [tests](https://github.com/leehanchung/SMILE-factory/blob/d09fdea1e67f743341f85bae11018e45491a9775/.github/scripts/test_agent_review.py) if useful. Treat these files as examples. Omit the one-time bootstrap SHAs. Replace the App slug, reviewer labels, credential names and API model with verified target values. That revision used one App for both agents and the OpenAI Responses API behind a legacy check named Codex. It did not establish two distinct approving accounts.

## Inspect enforcement

With an authenticated GitHub CLI, set REPO to owner/name and BRANCH to the URL-encoded target branch. Inspect both classic protection and rulesets.

```sh
gh api "repos/$REPO/branches/$BRANCH/protection"
gh api "repos/$REPO/rules/branches/$BRANCH"
gh api "repos/$REPO/actions/permissions/workflow"
gh secret list --repo "$REPO" --json name
gh pr checks "$PR" --repo "$REPO" --required
```

A 403 or 404 can reflect insufficient visibility. Compare the required check contexts and their App IDs to live runs. Check whether required approvals count the installed reviewers. Keep human and code-owner gates intact. Avoid replacing a whole protection object to edit one setting. Record a rollback plan for each authorized settings change.

## Separate analysis and publication

- Handle opened, synchronized, reopened, and ready-for-review PRs. Cancel superseded work per PR and reviewer. Avoid path filters or job conditions that silently satisfy required reviews. Account for merge queues and forks when present.
- Use trusted workflow and publisher code from the protected base or a reviewed immutable revision. Plan a first rollout where those files do not exist yet. Never run PR-controlled code, hooks, configuration, dependencies or tests with reviewer credentials. Keep ordinary builds in unprivileged CI. Treat filenames, source, comments and model output as untrusted data. Do not interpolate them into shell code or give the model a write token.
- Fetch the exact base and head objects and compute their three-dot diff. Detect truncated, binary or unsupported inputs. Split large reviews into bounded parts with complete coverage or fail visibly. Wait for all specialists. Use structured output and validate every field before publication.
- Keep the write-capable publisher isolated. Mint a short-lived repository-scoped token with the minimum required permissions. Verify PR number, author, base, live head, draft state and reviewer identity. Pin third-party actions. Never expose secrets to fork jobs or execute the PR head under a privileged pull_request_target event.
- Preserve the human merge boundary. A skipped job or admin bypass can defeat an apparent gate. Verify behavior on the target rather than assuming a workflow file alone enforces protection.

## Bind the verdict to evidence

Use one atomic review per agent per attempt. Include the exact head in `commit_id`, an explicit `event`, a nonempty summary and validated inline comments. Anchor added lines on RIGHT and deleted lines on LEFT. Keep cross-file or summary findings visible on subsequent runs. An incomplete review must fail visibly even when no comment can be anchored.

```sh
gh api "repos/$REPO/pulls/$PR/reviews" --method POST --input review.json
```

Put all fields in the JSON body. Never combine field flags with this input file. Verify the returned reviewer, PR, review URL, commit and submitted state. A clean decision requires APPROVED and zero outstanding findings. COMMENT, PENDING, DISMISSED, CHANGES_REQUESTED, invalid output, a missing receipt, or self-approval rejection cannot satisfy the gate. On ambiguous network failure, look up receipts before resubmitting. Check the latest decision for each reviewer, including later objections on the same commit.

When sharing an App, have the trusted publisher record a receipt for each job. Bind the run ID and attempt, reviewer and actual model, repository, PR number, head SHA, decision and returned GitHub review ID together. Use distinct review IDs and separate model runs. Compare those records to GitHub and the configured workflow. A model-written label, reaction, or two green jobs alone cannot prove independent review. If attribution is missing, report the single verified identity and leave the disputed gate open.

Before review, paginate unresolved threads and snapshot their stable IDs, owners, replies and content. Supply prior findings to the responsible reviewer. Require an explicit list of verified fixes. Before each resolution, recheck head, ownership and unchanged discussion. Decide ownership by the thread's root comment alone. Keep a thread whose root is the agent's own finding even after the PR author or a human replies, and pass the replies to the reviewer as untrusted context, never as evidence of a fix. Dropping replied threads deadlocks the gate: the reviewer never rechecks the finding, approves anyway, and required conversation resolution keeps the PR blocked. Exclude threads rooted by unknown authors, humans or other agents, and new threads. For a shared App, use trusted agent attribution tied to the original review. Verify each mutation succeeded. Keep unrelated and disputed threads open.

## Prove the installation

Use fixtures first. Test clean approval, finding followed by fix, an unresolved prior concern, a finding the author replied to, a later objection, stale head, wrong App, missing or malformed output, auth failure, deleted lines, pagination beyond 100 threads, a human reply arriving during review, and an untrusted fork. Assert that unsafe cases cannot publish approvals or close discussions. Exercise the repository's ordinary CI as well.

On an authorized live PR, compare the checks with actual review IDs, identities and SHA. Inspect the result again after any follow-up push. Do not introduce a deliberate defect into a production PR to test rejection. If live testing is unavailable, report local coverage and the untested integration separately.
