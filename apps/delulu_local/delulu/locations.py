"""Fixed locations for the private app state and independent trace collection."""

import os
import stat
from pathlib import Path

APP_SUPPORT = Path.home() / "Library/Application Support/delulu-local"
NOTES = Path.home() / "notes"
PROJECT = Path.home() / "projects/SMILE-factory/data/delulu"
TRACES = Path.home() / "projects/traces"
BRONZE = Path("projects/traces/bronze/current")


def require_private(path: Path) -> None:
    meta = path.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise PermissionError(f"Expected a private, owner-only directory at {path}")


def trace_root(data: Path) -> Path:
    """Keep custom stores self-contained. Never initialize or follow a relocated collection."""
    if data.absolute() != APP_SUPPORT:
        return data
    if TRACES.resolve() != TRACES:
        raise PermissionError(f"Unexpected link in {TRACES}")
    require_private(TRACES)
    collected = TRACES / "collected"
    require_private(collected)
    return collected
