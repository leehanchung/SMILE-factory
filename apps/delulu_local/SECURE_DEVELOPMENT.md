# Develop SMILE-factory from delulu

1. In the private `data/delulu/` project, ask for one change in a single line, up to 320 characters. For example, “Prepare a SMILE-factory work order to test Discord retry handling with synthetic responses.”
2. Review the plain text from `delulu_smile_handoff`. It quotes the scope you supplied and adds fixed instructions. Remove sensitive details before sharing. The formatter checks common credential patterns but cannot recognize all personal data.
3. Open **SMILE-factory → New thread → Worktree** in Codex. Confirm the checkout is separate from both the primary checkout and the nested `data/delulu/` assistant. Start a fresh thread with only the reviewed work order. Keep private tools disconnected.
4. Require a read-only [DevOps review](ops/devops.toml) before changes and before release. Check the diff and run the affected app’s lint and tests with synthetic fixtures. Keep `.codex/` and `.agents/` unchanged. Commit, push, open a PR or deploy only with separate authorization.
5. Bring back just the outcome, paths changed, checks and outstanding risks. Leave logs, transcripts, credentials and personal notes out of both directions.

The handoff tool formats text locally. It reads no history or files, starts no process and makes no Git changes. A worktree separates edits but shares Git metadata and can inherit host access. Check the development thread’s effective permissions. For untrusted code, use an isolated account or environment without personal files, credentials or private tools.
