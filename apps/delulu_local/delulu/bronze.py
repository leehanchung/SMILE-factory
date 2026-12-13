"""Read-only references to supported dialogue in the independent nightly archive."""

import os
import re
import stat
from contextlib import contextmanager
from pathlib import Path

from .locations import BRONZE, trace_root

ROOT = BRONZE
MAX_FILE = 224 * 1024**2
MAX_SCAN = 512 * 1024**2
_UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$", re.IGNORECASE)


def _identity(provider, path):
    """A client may archive a rollout or move a project without changing its UUID."""
    if provider in ("codex", "claude") and "subagents" not in path.parts:
        name = path.name.removesuffix(".zst").removesuffix(".jsonl")
        match = _UUID.search(path.parent.name if name == "audit" else name)
        if match:
            return provider, match[0].lower()
    return None


def _candidates(root):
    # Mirror live trace keys. Never descend into older versions, tool results,
    # exported database rows, metadata or the encrypted desktop chat cache.
    for folder in ("sessions", "archived_sessions"):
        for path in (root / "codex" / folder).rglob("rollout-*.jsonl*"):
            if path.name.endswith((".jsonl", ".jsonl.zst")):
                yield "codex", path, path.name.removesuffix(".zst").removesuffix(".jsonl")
    projects = root / "claude-code/projects"
    for pattern in ("*/*.jsonl", "*/*/subagents/agent-*.jsonl"):
        for path in projects.glob(pattern):
            yield "claude", path, str(path.relative_to(projects))
    for source, pattern in (("cowork-app", "**/audit.jsonl"), ("cowork-vault", "*/*.jsonl")):
        for path in (root / source).glob(pattern):
            if not {"tool-results", "file-history"}.intersection(path.relative_to(root).parts):
                yield "claude", path, "bronze/" + str(path.relative_to(root))
    for path in (root / "deepseek-harness/sessions").glob("*/session-*/session.v*.jsonl.zstd"):
        yield "deepseek", path, path.parent.name + "/" + path.name
    for path in (root / "gemini/tmp").glob("*/chats/session-*.json"):
        yield "gemini", path, path.parents[1].name + "/" + path.stem
    for source, client in (("antigravity", "antigravity-cli"), ("antigravity-app", "antigravity")):
        for logs in (root / source / "brain").glob("*/.system_generated/logs"):
            path = logs / "transcript_full.jsonl"
            if not path.is_file():
                path = logs / "transcript.jsonl"
            if path.is_file():
                yield "agy", path, client + "/" + logs.parents[1].name


def sources(home, data, conn, seen):
    """Run after live discovery so an existing source or local copy always wins."""
    root = home / ROOT
    if not root.is_dir() or root.resolve() != home.resolve() / ROOT:
        return
    archive = trace_root(data) / "archive"
    known = set()
    for row in conn.execute(
        "SELECT id,provider,path,session_id FROM traces WHERE provider IN ('codex','claude')"
    ):
        if row["id"] not in seen and not (archive / (row["id"] + ".jsonl.zst")).is_file():
            continue
        path = Path(row["path"])
        if native := _identity(row["provider"], path):
            known.add(native)
        if "subagents" not in path.parts and _UUID.fullmatch(row["session_id"] or ""):
            known.add((row["provider"], row["session_id"].lower()))
    for provider, path, key in _candidates(root):
        if path.is_symlink():
            continue
        native = _identity(provider, path)
        if native and native in known:
            continue
        yield provider, path, key
        if native:
            known.add(native)


@contextmanager
def open_reference(root, path, signature):
    """Pin directories under the trusted home and refuse redirected or shared files."""
    flags = os.O_RDONLY | os.O_NOFOLLOW
    folder = os.open(root.resolve(), flags | os.O_DIRECTORY)
    try:
        for part in path.relative_to(root).parts[:-1]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder = child
        fd = os.open(path.name, flags | os.O_NONBLOCK, dir_fd=folder)
    finally:
        os.close(folder)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o022
            or (info.st_ino, info.st_size, info.st_mtime_ns) != signature
        ):
            raise PermissionError("Unsafe or changing archive reference")
        yield stream
        if os.fstat(fd).st_mtime_ns != info.st_mtime_ns:
            raise OSError("Bronze reference changed during indexing")
