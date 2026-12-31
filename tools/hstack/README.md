# HStack

Personal agent plugin monorepo — one set of skills, three platforms.

Works as a native plugin on **Claude Code**, **OpenAI Codex**, and **Cursor** without any build step. Each platform reads its own manifest and discovers the shared `plugins/hstack/skills/` directory.

> HStack lives in [SMILE-factory](https://github.com/leehanchung/SMILE-factory/tree/main/tools/hstack). Edit skills in [`plugins/hstack/skills/`](plugins/hstack/skills/). The [standalone repository](https://github.com/leehanchung/hstack) is a read-only mirror, synced from SMILE-factory `main` on every change.

## Skills

| Skill | Description |
|-------|-------------|
| [`agent-map`](plugins/hstack/skills/agent-map/SKILL.md) | Build a local, METR-style circular agent orchestration map (`agent coworking infographic`) from Codex, Claude Code, and Antigravity session logs — outputs `index.html`, `map.svg`, and `audit.json` from verified parent links using stdlib Python 3.10+ only |
| [`ambitious`](plugins/hstack/skills/ambitious/SKILL.md) | Deepen a prompt rather than enlarge it: answer what an expert would do, which raw sources, methods and outside checks they would use, then rewrite the ask and plan a subagent fan-out with independent verification |
| `concept-infographic` | Source-grounded visual explanations of paper mechanisms, mathematics, and conceptual relationships, with adaptive layouts, checked equations, and a bundled illustrated example |
| `copy-editing` | Professional copy editing, grammar, style guide, AI writing pattern detection, and verbosity diagnosis |
| `data-ai-tech-strategy` | Tech strategy and engineering principles for Data/AI/ML organizations |
| `executive-coaching` | Executive coaching frameworks: GROW model, NVC, active listening, burnout prevention, co-founder dynamics, CTO transition |
| `manning-tech-book-writing` | Manning Publications style, chapter structure, and writing standards |
| `ml-paper-writing` | Publication-ready ML/AI research papers for NeurIPS, ICML, ICLR, ACL, AAAI, COLM — full writing process, citation verification, LaTeX, conference checklists |
| [`muse-video-replica`](plugins/hstack/skills/muse-video-replica/SKILL.md) | Break a reference short video into a measured prompt pack for Meta Muse Video or another generator: ffmpeg specs, per-shot camera cards, continuity checks, tiered prompt templates and targeted rework (adapted from [Jasper1277/muse-video-replica](https://github.com/Jasper1277/muse-video-replica), MIT) |
| `open-kimi-ppt` | Create, edit, replicate, and export presentations via Moonshot AI's PPTD format — delivers a self-contained `.pptd` project plus a locally exported `.pptx`. Fully offline; needs only Node.js 18+ (vendored from [jinwyp/open-ppt-skill](https://github.com/jinwyp/open-ppt-skill), MIT) |
| [`setup-agent-code-review`](plugins/hstack/skills/setup-agent-code-review/SKILL.md) | Set up independent GitHub PR reviewers, verify approvals on each commit, and iterate on findings until review is complete |
| `tech-writing` | Strategic tech blog posts and industry analysis — short-form (800-1,500 words) and long-form (2,000-4,000 words) with concision rules and AI pattern avoidance |

For example, ask `concept-infographic` to explain a paper subsection, Bradley–Terry loss with a numerical example, or Conway's law with corresponding team and system diagrams. It produces a standalone infographic plus a source/verification brief. Raster rendering requires an available image-generation tool; a host without one can prepare the brief and production prompt. Use `agent-map` for a local circular agent orchestration map or `agent coworking infographic` built from verified session logs, and `open-kimi-ppt` when the requested output is a slide deck or PPTD/PPTX project.

## Repository Structure

```
hstack/
├── .claude-plugin/
│   └── marketplace.json      # Claude Code marketplace catalog
├── .cursor-plugin/
│   └── plugin.json           # Cursor manifest
├── .agents/plugins/
│   └── marketplace.json      # OpenAI Codex marketplace catalog
├── plugins/hstack/           # Shared plugin payload
│   ├── .claude-plugin/
│   │   └── plugin.json       # Claude Code manifest
│   ├── .codex-plugin/
│   │   └── plugin.json       # OpenAI Codex manifest
│   ├── skills/               # Shared skills
│   │   └── <skill-name>/
│   │       ├── SKILL.md      # Entry point with frontmatter
│   │       └── references/   # Supporting materials
│   ├── agents/               # Custom agent definitions
│   └── commands/             # Slash commands
├── rules/                    # Cursor .mdc rules (auto-attach by file type)
│   └── <skill-name>.mdc
├── LICENSE
└── README.md
```

## How Each Platform Discovers Skills

| Platform | Manifest | Skills | Extras |
|----------|----------|--------|--------|
| **Claude Code** | `.claude-plugin/marketplace.json` -> `plugins/hstack/.claude-plugin/plugin.json` | `plugins/hstack/skills/*/SKILL.md` | `plugins/hstack/agents/`, `plugins/hstack/commands/` |
| **OpenAI Codex** | `.agents/plugins/marketplace.json` -> `plugins/hstack/.codex-plugin/plugin.json` | `plugins/hstack/skills/*/SKILL.md` | `interface` branding |
| **Cursor** | `.cursor-plugin/plugin.json` | `plugins/hstack/skills/*/SKILL.md` | `rules/*.mdc` with glob triggers |

All three platforms use the same `SKILL.md` frontmatter format:

```yaml
---
name: skill-name
description: When and how to use this skill
allowed-tools: "Read,Write,Edit,Bash,Glob,Grep,WebSearch,WebFetch"
---
```

- `name` + `description` — required by all platforms
- `allowed-tools` — used by Codex to scope tool access; ignored by Claude and Cursor

## Installation

The GitHub marketplace catalogs at the SMILE-factory root point to `tools/hstack/plugins/hstack/`. The paths in the table above are relative to `tools/hstack/` and also work for a local checkout.

**Installing from `leehanchung/hstack`?** That repository is a read-only mirror of `tools/hstack/`, synced from SMILE-factory `main` and tagged per version, so existing installs from it keep receiving updates. SMILE-factory remains the recommended source. To switch, uninstall the plugin and remove the `leehanchung/hstack` marketplace before adding the new source. The marketplace and plugin names are unchanged.

### Claude Code

```bash
claude plugin marketplace add leehanchung/SMILE-factory
claude plugin install hstack@hstack
```

For a one-off session from the SMILE-factory root, run `claude --plugin-dir ./tools/hstack/plugins/hstack`.

### OpenAI Codex

```bash
codex plugin marketplace add leehanchung/SMILE-factory
codex plugin add hstack@hstack
```

In the Codex app, add `leehanchung/SMILE-factory` as the GitHub marketplace source and enable HStack.

### Local checkout

From the SMILE-factory root, use the local marketplace in place of the GitHub source.

```bash
# Claude Code
claude plugin marketplace add "$PWD/tools/hstack" --scope local
claude plugin install hstack@hstack --scope local

# Codex
codex plugin marketplace add "$PWD/tools/hstack"
codex plugin add hstack@hstack
```

### Cursor

Symlink or copy `tools/hstack/` into your Cursor plugins directory as `hstack`. Include `.cursor-plugin/` and `rules/` so file-type triggers work.

## Adding a New Skill

Work from `tools/hstack/` in SMILE-factory.

1. Create `plugins/hstack/skills/<skill-name>/SKILL.md` with frontmatter
2. Add reference files in `plugins/hstack/skills/<skill-name>/references/`
3. Create `rules/<skill-name>.mdc` for Cursor glob-based auto-attachment
4. Update the skill table in this README

For a release, run these commands from the SMILE-factory root. Replace the example version with the next version number.

```bash
python3 .github/scripts/hstack_manifests.py stamp tools/hstack 1.1.1
python3 .github/scripts/hstack_manifests.py check tools/hstack
```

## License

MIT

The `open-kimi-ppt` skill is vendored from [jinwyp/open-ppt-skill](https://github.com/jinwyp/open-ppt-skill)
and remains under its own MIT license. It ships its own offline editor mirror (~20 MB)
because the upstream npm package was unpublished; provenance, local modifications, and
the upstream license are recorded in
[`plugins/hstack/skills/open-kimi-ppt/ATTRIBUTION.md`](plugins/hstack/skills/open-kimi-ppt/ATTRIBUTION.md).
Verify a checkout with `plugins/hstack/skills/open-kimi-ppt/tests/selftest.sh`.

The `muse-video-replica` skill is adapted from
[Jasper1277/muse-video-replica](https://github.com/Jasper1277/muse-video-replica) (MIT,
pinned at commit `56f8cb21bc690919af6774cf47a36c48c80cf92c`). The upstream license and local
modifications are recorded in
[`plugins/hstack/skills/muse-video-replica/LICENSE`](plugins/hstack/skills/muse-video-replica/LICENSE) and
[`ATTRIBUTION.md`](plugins/hstack/skills/muse-video-replica/ATTRIBUTION.md), which also credits
[a separate X post by @Call_sLy31](https://x.com/Call_sLy31/status/2134597610761805880) as the idea source for the camera
reference (summarised in original wording; not part of the MIT upstream).
