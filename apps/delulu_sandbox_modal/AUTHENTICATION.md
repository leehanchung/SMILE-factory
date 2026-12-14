# delulu sandbox authentication

Run this Discord bot only for the Discord application owner (or the team owner).
Keep its channels private. Anyone with channel access may see replies. Restrict
Modal deployment, function invocation, secrets and volume access to the same
owner and trusted infrastructure. A caller with Modal RPC access can bypass the
Discord gate. The dispatcher version only rejects obsolete clients.

## Choose one credential

Reuse the existing `claude-oauth` secret in the intended Modal environment.
An existing `CLAUDE_CODE_OAUTH_TOKEN` works alongside the obsolete
`CLAUDE_CREDENTIALS_JSON` field. The sandbox ignores that field entirely.
It never logs the JSON, copies it to disk, forwards it to Claude or uses it
as a fallback. JSON alone fails authentication.

Enter values directly in the Modal dashboard. Never put credentials in a
command line, shell history, source file, chat, agent request, or CI output.

- **Owner subscription, the default.** Use only for the subscription holder's
  own automation where permitted by their plan. Keep a working token in place.
  For setup or rotation, on a private local terminal
  with screen sharing, recording and logging off, the owner runs
  `claude setup-token` and completes Anthropic's browser flow. The command
  displays a token once. Transfer it directly to the secret field
  `CLAUDE_CODE_OAUTH_TOKEN`. Clear the clipboard and terminal scrollback.
  Leave `ANTHROPIC_API_KEY` absent. Set a reminder to replace the token before
  its one-year expiry. Never upload a personal credentials file.
- **API billing, explicit opt-in.** Set `DELULU_AUTH_MODE=api` and enter a
  dedicated Claude Console key in `ANTHROPIC_API_KEY`. Remove
  `CLAUDE_CODE_OAUTH_TOKEN`. Review spend limits and billing before enabling
  this mode. Discord remains owner-only.

The sandbox refuses to start if both the token and API key are present or if
the selected credential is missing. Failure never switches billing methods.
Keep subscription credentials out of shared bots and services.
Review [Anthropic's credential use rules](https://code.claude.com/docs/en/legal-and-compliance)
and [authentication instructions](https://code.claude.com/docs/en/authentication)
before enabling either mode.

## Upgrade and rotate

1. Confirm the owner-only bot and sandbox will roll out together. Pause legacy
   clients. Inference, repository validation, provisioning and the disabled
   commit endpoint all require `dispatcher_version=2`. Old clients fail closed.
2. Keep `claude-oauth` in place. Verify the selected mode has the appropriate
   credential. No edit is needed solely because the legacy JSON field is present.
   Keep `github-pat` separate and read-only for private repositories and access
   checks. Review the volume for obsolete credential files or untrusted workspaces.
   The sandbox leaves historical credentials untouched.
3. Use the approved deployment process after credential changes so new containers
   receive the updated secret. If a token expires, replace it privately and roll
   out again. Disable dispatch if the owner gate or credentials cannot be verified.
4. Run `make check` and `make test` for offline checks. With explicit authorization
   for live usage, run `uv run pytest tests/integration -m integration --timeout=180`
   against the intended deployment. These checks consume tokens, create persistent
   test workspaces and exercise repository operations. Verify successful replies,
   workspace file access and two-turn recall. A successful stream must end
   with one explicit success result containing a nonblank answer. Confirm
   non-owner Discord requests cannot dispatch. Report only fixed error
   categories and keep the full stream private.

## Runtime boundaries

After the owner-only cutover, reauthorize repositories and bind channels again.
Start each chat with a new top-level mention. Legacy threads, approvals and
bindings grant no access, even when a transcript still exists on the volume.

New owner threads clone repositories into `/vol/owner-v1-repo-cache/` on first
use. Later fetches use that cache. Leave `/vol/repo-cache/` untouched so older
Git configuration is never imported into the owner cache.

Each turn starts with a clean home and links only its own history directory
under `/vol/claude-home/.claude/projects/`. Repository threads use
`/vol/workspaces/<thread_id>` and the stable CLI alias `-vol-workspaces-<thread_id>`.
When exactly one older Modal mount directory matches the thread, the alias
points directly to it. New turns continue writing there without creating a
second transcript tree. For new repository threads the directory name matches
the alias. Ambiguous histories and linked transcripts are refused before
uploads or Claude execution.

Unbound chats use `/vol/unbound/<thread_id>` and `-vol-unbound-<thread_id>`
for files, uploads and resumable history. A thread cannot switch between these
two storage locations.

If the bot loses a session row, an unbound request cannot reopen legacy storage,
even if repository markers were removed. This also protects orphan transcripts.
Older unbound chats used the same storage as repositories and require a new
Discord thread. Do not move old files into the new namespace to bypass a refusal.
The old settings and OAuth files remain outside the active configuration. See
[Claude Code session directories](https://code.claude.com/docs/en/sessions).

The CLI runs with [restricted file tools](https://code.claude.com/docs/en/cli-reference),
no Bash, subagents, project MCP servers or slash commands, and
[subprocess credential scrubbing](https://code.claude.com/docs/en/env-vars).
Only API mode adds [bare mode](https://code.claude.com/docs/en/headless), which
ignores setup tokens.

Public provisioning runs without the GitHub secret. The serialized provisioner
routes private bindings to a separate worker with a read-only token. Configure
the token for the intended repositories only. Use direct GitHub HTTPS URLs
because alternate hosts and redirects are rejected. Anonymous Git processes
start with a clean environment and no credential helper.

Cloud push-back is disabled. The `/commit` endpoint always refuses and has
no volume or secret mount. A workspace can contain private Discord uploads
and untrusted branch metadata. Never publish the entire workspace.

These controls still require a trusted host, volume and repositories. The CLI
process receives the chosen credential, and the mounted volume contains other
threads and potentially sensitive historical data. File permissions and tool
restrictions do not provide tenant isolation. Use a fresh volume if the old
one is untrusted and accept that its session history will be unavailable.
