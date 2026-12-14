# delulu in Codex

Open the repository’s `data/delulu/` folder in Codex for daily use. The [local MCP server](tools_server.py) offers nine read-only tools for sessions, handoffs, checkpoints, notes, briefings, standing goals and [SMILE-factory work orders](SECURE_DEVELOPMENT.md).

## Set up on the Mac

Keep `data/delulu/` as a private directory (mode `0700`) inside the SMILE-factory checkout. Ignore `/data/delulu/` in the parent repository and keep every file untracked. Use real directories for both `data/` and `data/delulu/`, with no symlinks or nested `.git` entries. Running `git rev-parse --show-toplevel` there should return the SMILE-factory root.

From the repository root, with uv and Make installed, run

```sh
cd apps/delulu_local
make setup
```

This syncs the Python 3.14 environment, runs [codex_project.py](codex_project.py) to register the server in the existing `SMILE-factory/data/delulu` project, and performs the first local scan. The scan reads supported local client histories and stores a private search index and archive. The optional native viewer is a separate build.

1. Open `SMILE-factory/data/delulu` in Codex. Check `/mcp` for the nine delulu tools and confirm the effective project permissions before using personal data.
2. Ask for a previous conversation by topic. Check the original request, later corrections and last verified result against the cited session. A handoff or checkpoint gives partial history.
3. To refresh the offline index every five minutes, run `.venv/bin/python collector.py` from this directory. This installs a per-user LaunchAgent. Run it again after scanner changes to update its copied code. For a single scan, use `.venv/bin/python -m delulu.store`.

The generated project config requests read-only access and on-request approvals. It disables the shell, web search, apps, plugins, browser and computer use, and known inherited MCP servers. Check again when adding user-level servers. Project trust, instructions, hooks and scheduled sweeps remain separate.

Verify that registration points to a private, versioned MCP snapshot before sharing personal data. After reviewing server changes, refresh it with `.venv/bin/python codex_project.py` and reopen the project. Exact generated configurations can be upgraded automatically. Review conflicts with custom settings or changed server lists in the private project’s `.codex/config.toml`.

## Continue on iPhone

In ChatGPT desktop, open **Settings → Connections → Control this Mac or PC → Set up**. Pair the iPhone with the QR code using the same account and workspace. Keep the Mac awake, online and signed in. On iPhone, select **ChatGPT → Codex or Remote → this Mac → delulu** and open the same chat.

[Remote access](https://learn.chatgpt.com/docs/remote-connections) uses the Mac’s effective permissions and may reach other projects and tools. Prompts and retrieved excerpts can reach model providers. Desktop pairing needs no extra CLI process.

## Optional Discord import

From `apps/`, run `delulu_sandbox_modal/.venv/bin/python -B delulu_local/delulu/modal_import.py sync-discord --dry-run` with a configured Modal account. This contacts Modal for metadata only and prints counts. Confirm the volume is yours and `space_ok` is true. Omit `--dry-run` to copy changed Discord session and subagent transcripts into private local storage. The next local scan indexes them. Cloud imports are manual and never delete remote files or stale local copies.

## Verify and recover

Run `.venv/bin/python verify_local.py` to check all nine tools over stdio against temporary synthetic data. The [stack checklist](STACK_REVIEW.md) separates offline checks from optional checks on a configured system.

The collector saves supported local transcripts, selected editor dialogue and historical revisions. It can index missing conversations by reference from a separate nightly archive, leaving its schedule and files untouched. Files removed between scans can be missed. Raw copies may contain credentials or tool output and have no automatic expiry. Keep a separate private backup.

Back up `archive.sqlite3` with the private `archive/` directory. This catalog preserves the original provider, path and file signature independently of the disposable search index. Run the collector once with the old index intact before rebuilding it so existing source records can migrate. For older copies without metadata, the scanner infers the provider from transcript records and may be unable to recover the original session identity.

Use `.venv/bin/python -m delulu.recover --verify` to check primary copies on a configured Mac. Review discrepancies before using `--repair`, which rebuilds from matching originals while preserving damaged bytes. For individual recovery use `--transcript ID`, or `--find QUERY` followed by `--revision NUMBER` for separate revisions. Recovery writes to a separate folder and leaves client files untouched.

## Deprecated optional Mac viewer

Existing users can still build the native viewer with `make app` on Apple silicon with macOS 14+ and Swift. Keep the app alongside its Python environment. Codex and the scheduled collector work independently of the viewer.

- **Sessions** shows recent dialogue and grouped tool calls. In **Timeline**, press ⌘F to search loaded events, ⌘G or ⇧⌘G to move between matches, and **Latest** to return to the end.
- **Activity** tracks up to three chats in a separate read-only CLI workspace. Stop a running chat or restore a failed prompt while the app stays open. **Team** sends one turn’s prompt and context to both Claude and Codex. The selected lead plans and reviews.
- **Cloud** supports editable handoffs, pasted results, trusted SSH imports and selected Discord workspaces through the Modal SDK. The Discord bot cannot access the Mac vault.
- **Phone** offers separate CLI controls. Anthropic relays and stores synced transcripts and tool events when Claude Remote Control is enabled.
