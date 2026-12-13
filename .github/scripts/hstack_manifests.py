#!/usr/bin/env python3
"""Validate and version-stamp the hstack plugin manifests.

hstack ships one payload to three platforms, each with its own manifest.
Both the repository and tools/hstack expose the same plugin. Run stamp
when releasing an update, then check the manifests and marketplace paths.

Usage:
  hstack_manifests.py check   <hstack_dir>
  hstack_manifests.py version <hstack_dir>            # print current version
  hstack_manifests.py stamp   <hstack_dir> <version>
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

NAME = "hstack"
CLAUDE = ".claude-plugin/marketplace.json"
CODEX = ".agents/plugins/marketplace.json"
VERSIONED = [
    CLAUDE,
    ".cursor-plugin/plugin.json",
    "plugins/hstack/.claude-plugin/plugin.json",
    "plugins/hstack/.codex-plugin/plugin.json",
]
VERSION_RE = re.compile(r'("version"\s*:\s*")(\d+\.\d+\.\d+)(")')
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def fail(msg: str) -> None:
    print(f"::error::{msg}")
    sys.exit(1)


def versions(root: Path) -> dict[str, str]:
    out = {}
    for rel in VERSIONED:
        found = VERSION_RE.findall((root / rel).read_text())
        if len(found) != 1:
            fail(f"{rel}: expected exactly one semver \"version\" field, found {len(found)}")
        out[rel] = found[0][1]
    return out


def read_manifest(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        fail(f"{path}: {e}")


def check_catalogs(base: Path, source: str, version: str) -> None:
    for rel in (CLAUDE, CODEX):
        path = base / rel
        catalog = read_manifest(path)
        entries = [p for p in catalog.get("plugins", []) if p.get("name") == NAME]
        if catalog.get("name") != NAME or len(entries) != 1:
            fail(f"{path}: expected marketplace and plugin named {NAME!r}")
        expected = source if rel == CLAUDE else {"source": "local", "path": source}
        if entries[0].get("source") != expected:
            fail(f"{path}: expected source {expected!r}")
        if entries[0].get("version", version) != version:
            fail(f"{path}: expected version {version}")


def check(root: Path) -> None:
    root = root.resolve()
    plugins = {rel: read_manifest(root / rel) for rel in VERSIONED if rel != CLAUDE}
    for rel, plugin in plugins.items():
        if plugin.get("name") != NAME:
            fail(f"{rel}: expected plugin named {NAME!r}")

    vs = versions(root)
    if len(set(vs.values())) != 1:
        fail("manifest versions disagree: " + ", ".join(f"{k}={v}" for k, v in vs.items()))

    version = next(iter(vs.values()))
    check_catalogs(root, "./plugins/hstack", version)
    check_catalogs(root.parents[1], "./tools/hstack/plugins/hstack", version)

    skills = root / "plugins/hstack/skills"
    if (root / plugins[".cursor-plugin/plugin.json"]["skills"]).resolve() != skills:
        fail("Cursor must load the shared hstack skills")
    codex_skills = plugins["plugins/hstack/.codex-plugin/plugin.json"]["skills"]
    if (root / "plugins/hstack" / codex_skills).resolve() != skills:
        fail("Codex must load the shared hstack skills")
    skill_dirs = sorted(p for p in skills.iterdir() if p.is_dir())
    if not skill_dirs:
        fail("No hstack skills found")
    for skill in skill_dirs:
        md = skill / "SKILL.md"
        if not md.is_file():
            fail(f"{skill.relative_to(root)}: missing SKILL.md")
        m = re.search(r"^name:\s*(\S+)\s*$", md.read_text(), re.M)
        if not m or m.group(1) != skill.name:
            fail(f"{md.relative_to(root)}: frontmatter name must be {skill.name!r}")
    print(f"ok: {NAME} {version}, {len(skill_dirs)} skills")


def current(root: Path) -> str:
    return next(iter(versions(root).values()))


def stamp(root: Path, version: str) -> None:
    if not SEMVER.match(version):
        fail(f"not a semver: {version}")
    for rel in VERSIONED:
        p = root / rel
        p.write_text(VERSION_RE.sub(rf"\g<1>{version}\g<3>", p.read_text(), count=1))


def main(argv: list[str]) -> None:
    cmd, *args = argv
    if cmd == "check":
        check(Path(args[0]))
    elif cmd == "version":
        print(current(Path(args[0])))
    elif cmd == "stamp":
        stamp(Path(args[0]), args[1])
    else:
        fail(f"unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv[1:])
