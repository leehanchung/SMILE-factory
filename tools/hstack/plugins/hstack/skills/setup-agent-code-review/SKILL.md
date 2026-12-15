---
name: setup-agent-code-review
description: Set up, migrate, or repair automated GitHub pull request review and approval workflows for Claude, Codex, or other agents. Use for repository-wide review gates, stale approvals, thread resolution, and author remediation loops. For a one-off code review, use the repository's reviewer instead.
allowed-tools: "Read,Write,Edit,Bash,Glob,Grep,WebSearch,WebFetch"
---

# Set up agent code review

Give each reviewer an independent decision on the exact commit under review. The author fixes findings. Reviewers verify fixes and own approvals. Leave the merge to a human.

## Establish the current state

1. Identify the target repository, default and protected branches, host, existing PR instructions and deployment triggers. Read its agent instructions, workflows, review prompts, scripts and relevant tests. Check for shared workflows outside the repository.
2. Inspect effective rulesets and branch protection, required check names and sources, stale review dismissal, conversation resolution, bypasses, Actions permissions and installed reviewer identities. Inventory credential **names only**. Treat unavailable settings as unknown. Record the existing configuration before changing it.
3. Compare one recent PR's actual review receipts and open discussions with its job results. For GitHub.com only, from this skill directory run `python3 scripts/review_evidence.py OWNER/REPO NUMBER` with authenticated GitHub CLI access. It prints evidence without review text. For enterprise hosts query the actual target host directly. Read the linked discussions separately. A successful command only means the evidence was collected.
4. Identify gaps and implement the requested scope. An audit stays read-only. Respect existing authorization for PRs, repository administration and model access. Do not infer authority to change billing, install Apps, transfer credentials, or send private source to a new provider.

## Build the review system

Read [GitHub implementation and tests](references/github-review.md) when implementing or debugging. Reuse sound existing workflows. Adapt the reference design to this repository's stack, CI, release process and trust boundaries.

- Default to independent Claude Code and native Codex reviews when available. Follow explicit provider and model choices. Prefer separate App identities. If a route is unavailable, report it and use an alternative only when allowed. Label the actual engine in receipts and documentation. Two checks from one App represent one GitHub identity. For a shared App, verify the separate job receipts described in the implementation guide before claiming independent decisions.
- Review the entire change against its merge base and use head versions of relevant project instructions as context. Cover concrete correctness, security, and missing regression tests. Add stack-specific checks. For a static site, include the build, links, metadata, responsive rendering and deployment. Preserve the author's voice.
- Require a successful check per reviewer backed by a submitted approval for the current head. Missing, partial, stale, skipped, or failed reviews block completion. Preserve existing human review requirements and CI. Require resolution of conversations and dismissal of stale approvals where authorized. Stage new required checks only after observing them run. Verify the effective settings afterward.
- Update the target's existing agent instructions and contributor documentation with the review loop below, configured reviewer identities, required checks, credential names, recovery steps and any manual setup. Avoid duplicate or conflicting rules.

## Author and reviewer loop

When authorized to make the PR, run local tests, push a feature branch, and open it ready for review unless the user requested a draft. When working on an existing PR, continue there.

1. Capture the current head. Wait for every configured review, including asynchronous integrations that post after CI. Inspect all pages of reviews, inline threads, issue comments and failing job logs. Check for summary-only concerns.
2. Reproduce findings, fix valid issues, add regression tests and push. Recheck the complete diff at the new head. Explain disagreements with evidence to the reviewer through an authorized channel. The author must never approve their own work, dismiss a review or resolve discussions on the reviewer's behalf.
3. Reviewers recheck earlier findings against the new code. Resolve only explicitly verified findings within the reviewer's authority. Keep human discussions open for their participants. A new push, an outdated diff position or a later review alone never establishes resolution.
4. Repeat while fixes or useful retries remain. Stop on a concrete permission or service blocker, a decision requiring human judgment, or repeated identical failures without progress. Preserve failing checks and report exactly what remains. Avoid empty commits and repeated paid reviews to obtain a different verdict.

Before reporting success, refresh the head, approvals, outstanding conversations and CI together. Restart if the head moved. Provide the PR link, reviewed SHA, reviewer receipts, unresolved count, tests and any unverified or pending settings. Distinguish changes proposed in a PR from protections active on the default branch.
