# delulu — usage guide

A hands-on guide to using the delulu Discord bot to run Claude Code
against a repo from inside Discord. If you want the *design* of the
bot, read [`docs/delulu-architecture.md`](delulu-architecture.md).
If you're setting up a fresh deployment for the first time, read
[`README.md`](../README.md) — this guide assumes the bot is already
running in your server.

## Quick command reference

| Command | Who | What it does |
|---|---|---|
| `@delulu <prompt>` | Owner | Creates a thread and runs Claude Code against the current channel's bound repo (or an empty workspace if no binding). Top-level channel messages only — replies inside a thread don't need the mention. |
| `/setrepo repo:owner/repo ref:HEAD` | Owner | Binds the current channel to a GitHub repo. Repo must be on the server's allowlist. |
| `/unsetrepo` | Owner | Clears the channel's repo binding. New `@delulu` mentions fall back to empty-workspace general Q&A. |
| `/commit` | Disabled | Publishing is disabled for every user. |
| `/admin_addrepo repo:owner/repo` | Owner + Manage Server | Adds a GitHub repo (public or private) to the server's allowlist. Validates it exists and is reachable via `git ls-remote` at add time. Private repos need the `github-pat` secret. |
| `/admin_removerepo repo:owner/repo` | Owner + Manage Server | Removes a repo from the allowlist. Existing channel bindings are NOT retroactively cleared. |
| `/admin_listrepos` | Owner + Manage Server | Ephemeral list of the current server's allowed repos. |

## Permissions and setup

Only the Discord application owner (team owner for team apps) can use the
bot, including command autocomplete. Server administrators have no override.
Keep the channel private. Others who can read it can see the bot's replies.

The owner needs Manage Server for the three admin commands. Add an approved
repository with `/admin_addrepo repo:leehanchung/SMILE-factory` and verify
it with `/admin_listrepos`. Private access uses a read-only token on Modal.
See [sandbox authentication](../apps/delulu_sandbox_modal/AUTHENTICATION.md).
After the owner-only cutover, repeat authorization and binding. Start new
threads rather than replying in legacy threads.

Use `/admin_removerepo` to revoke access. The gateway checks the current
allowlist and visibility before dispatch, including continued threads.

## Day-to-day usage

### Bind a channel to a repo

Bind an authorized repository from the top-level channel.

```
/setrepo repo:leehanchung/SMILE-factory
```

Or, if you want to work against a specific branch rather than the
default:

```
/setrepo repo:leehanchung/SMILE-factory ref:my-branch
```

The `repo:` argument autocompletes from the server's allowlist, so
type `/setrepo` and pick from the dropdown — no need to type the
exact repo name. If the repository is missing, the application owner
needs Manage Server to add it with `/admin_addrepo`.

**Where you run `/setrepo` matters.** Run it from the **top-level
channel view**, not inside an existing thread. Discord's
`interaction.channel_id` is whichever view you're in at the moment
you invoke the slash command, and if you run it from inside a
thread, the binding gets stored against the thread ID rather than
the channel ID. The bot will then look up the channel ID when
the owner mentions the bot in the channel root, find nothing,
and fall back to empty-workspace mode.

If you think `/setrepo` worked but `@delulu` is running in an
empty workspace, that's the first thing to check.

### Run Claude Code against the repo

In the same channel:

```
@delulu summarize the top-level structure of the repo
```

The bot creates a thread and streams progress and results. The first run
can take longer while Modal prepares the repository workspace. Claude Code
can search, read and edit files. Shell commands and cloud pushes are disabled.
Review changes in a separate development checkout before publishing.

### Follow up in the thread

Reply without a mention to continue. The default session TTL is one hour.
A session renewal keeps the thread workspace. For a different repository
or a missing session, start a new top-level mention after checking the binding.

### Clear the binding

If you want to stop running `@delulu` against a repo and fall back
to general Q&A mode in the channel:

```
/unsetrepo
```

New mentions now use separate unbound workspaces. Existing threads keep
their original scope.

## Troubleshooting

- **No response** — verify application ownership and gateway readiness. On
  the droplet, inspect `make -C apps/delulu_discord logs`. Restart after
  ownership changes to refresh cached Discord metadata.
- **Missing repository** — confirm the top-level channel binding, current
  allowlist entry and visibility. Check private repository access on Modal.
- **Authentication failure** — follow the [rotation guide](../apps/delulu_sandbox_modal/AUTHENTICATION.md#upgrade-and-rotate).
  Keep credentials and raw event streams private.
- **Old thread rejected** — start a new top-level mention. The owner-only
  gateway does not resume legacy or purged threads.

### Check the gateway on the droplet

From the droplet checkout, inspect the container and recent logs. Keep
private prompts, answers and credentials out of issue reports.

```bash
docker ps --filter name=disco
journalctl CONTAINER_NAME=disco --since "1 hour ago"
make -C apps/delulu_discord logs
```

Look for `commands.synced` or `commands.sync_failed` if slash commands
are missing. If the gateway is stopped, check the [rollout instructions](../apps/delulu_discord/CLAUDE.md#first-owner-only-rollout)
before restarting it. A failed owner-only upgrade can intentionally leave
a legacy gateway stopped.
