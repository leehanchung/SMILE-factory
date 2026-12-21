# HStack — Agent Plugin Monorepo

Personal monorepo of agent skills, commands, and rules for Claude Code, OpenAI Codex, and Cursor.

## Repository Layout

```
hstack/
├── .claude-plugin/marketplace.json # Claude Code marketplace catalog
├── .cursor-plugin/plugin.json   # Cursor manifest
├── .agents/plugins/marketplace.json # OpenAI Codex marketplace catalog
├── plugins/hstack/              # Shared plugin payload
│   ├── .claude-plugin/plugin.json # Claude Code manifest
│   ├── .codex-plugin/plugin.json # OpenAI Codex manifest
│   ├── skills/                  # Shared skill definitions
│   │   └── <name>/
│   │       ├── SKILL.md         # Entry point (frontmatter + instructions)
│   │       └── references/      # Supporting materials
│   ├── agents/                  # Agent persona definitions
│   └── commands/                # Slash commands
├── rules/                       # Cursor .mdc rules (glob-triggered)
├── LICENSE                      # MIT — Han Lee
└── README.md
```

## Conventions

### Skills

Every skill lives in `plugins/hstack/skills/<skill-name>/` with a `SKILL.md` at the root. Frontmatter must include:

```yaml
---
name: skill-name            # Must match directory name
description: ...            # Used for discovery and triggering across all platforms
allowed-tools: "..."        # Codex tool scoping
---
```

Supporting files go in `references/`. Scripts go in `scripts/`. Keep `SKILL.md` body under 500 lines.

### Naming

- Directories: `kebab-case`
- Skill names: must match their parent directory name exactly
- References: `kebab-case.md`

### Adding a New Skill

1. `mkdir -p plugins/hstack/skills/<name>/references`
2. Create `plugins/hstack/skills/<name>/SKILL.md` with required frontmatter
3. Create `rules/<name>.mdc` for Cursor auto-attachment (optional)
4. Update the skill table in `README.md`

### Agents

Agent definitions in `plugins/hstack/agents/` are markdown files that define personas or workflows. Use descriptive filenames.

### Commands

Slash commands in `plugins/hstack/commands/` are markdown files. The filename becomes the command name.

## Codex Compatibility

- Marketplace metadata lives in `.agents/plugins/marketplace.json`
- The Codex plugin root is `plugins/hstack/`
- The Codex manifest must stay at `plugins/hstack/.codex-plugin/plugin.json`
- Test a checkout with `codex plugin marketplace add /path/to/SMILE-factory/tools/hstack`
- Codex currently discovers skills from `plugins/hstack/skills/`; keep Claude/Cursor-only agents and commands out of the Codex manifest unless Codex adds manifest support for them

## Claude Compatibility

- Marketplace metadata lives in `.claude-plugin/marketplace.json`
- The Claude plugin root is `plugins/hstack/`
- The Claude manifest must stay at `plugins/hstack/.claude-plugin/plugin.json`
- Test a checkout with `claude plugin marketplace add /path/to/SMILE-factory/tools/hstack --scope local` and `claude plugin install hstack --scope local`
- Claude auto-discovers `skills/`, `agents/`, and `commands/` from the plugin root

## Releasing updates

- Edit skills under `tools/hstack/plugins/hstack/skills/` in SMILE-factory. The paths above are relative to `tools/hstack/`.
- Claude Code and Codex read marketplace catalogs at the SMILE-factory root for GitHub installs. Keep the local catalogs here pointing to the same plugin.
- For plugin changes, bump the version in all four versioned manifests from the SMILE-factory root with `python3 .github/scripts/hstack_manifests.py stamp tools/hstack <major.minor.patch>`.
- Run `python3 .github/scripts/hstack_manifests.py check tools/hstack` from the same directory. CI checks both sets of catalogs, versions and skill names.
- On every push to `main`, the `hstack-mirror` job in `.github/workflows/hstack-validate.yml` copies `tools/hstack/` to the read-only mirror [leehanchung/hstack](https://github.com/leehanchung/hstack) and tags `v<version>` when that tag is new. Don't commit to the mirror directly; the next sync overwrites it.

## Do Not

- Put anything other than the expected manifest JSON inside manifest directories
- Duplicate skill content across platforms — write once in `plugins/hstack/skills/`
- Add secrets, API keys, or `.env` files to this repo

## Imported Claude Cowork project instructions

This is my personal agent skills and plugin folder
