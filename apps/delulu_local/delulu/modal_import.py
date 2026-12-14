"""Explicit, read-only imports from the Claude projects folder on Modal.

Run with the Python that has the Modal SDK installed:
    python -m delulu.modal_import sync-discord --dry-run
    python -m delulu.modal_import list
    python -m delulu.modal_import import -- PROJECT [PROJECT ...]
"""

import argparse
import json
import os
import re
import secrets
import shutil
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, redirect_stderr, redirect_stdout, suppress
from pathlib import Path

REMOTE = "/claude-home/.claude/projects"
# This script also runs standalone under the Modal SDK. Keep it dependency-free.
DATA_DIR = Path.home() / "projects/traces/collected"
_PROJECT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*")
_SESSION = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_AGENT = re.compile(r"agent-[a-zA-Z0-9_-]+\.jsonl")


_DISCORD = re.compile(
    r"(?:-vol-(?:workspaces|unbound)|---[a-zA-Z0-9]{5}-[a-zA-Z0-9]{7}-"
    r"[a-zA-Z0-9]{2}-[a-zA-Z0-9]{22}-workspaces)"
    r"-[1-9][0-9]{0,19}"
)
_RESERVE = 3_000_000_000
_LOCAL_ERRORS = (ValueError, OSError)


def _children(volume, directory):
    """Validate full volume-relative paths returned by Modal. Never follow links."""
    prefix = directory.lstrip("/") + "/"
    for entry in volume.listdir(directory, recursive=False):
        path = entry.path.removeprefix("/")
        if not path.startswith(prefix):
            continue
        name = path[len(prefix) :]
        if name not in ("", ".", "..") and "/" not in name:
            yield name, entry


def list_projects(volume):
    return sorted(
        name
        for name, entry in _children(volume, REMOTE)
        if entry.type.name == "DIRECTORY" and _PROJECT.fullmatch(name)
    )


def _sessions(volume, project):
    root = f"{REMOTE}/{project}"
    for name, entry in _children(volume, root):
        if entry.type.name == "FILE" and name.endswith(".jsonl") and _SESSION.fullmatch(name[:-6]):
            yield (project, name), entry
        elif entry.type.name == "DIRECTORY" and _SESSION.fullmatch(name):
            for child, folder in _children(volume, f"{root}/{name}"):
                if child != "subagents" or folder.type.name != "DIRECTORY":
                    continue
                for agent, file in _children(volume, f"{root}/{name}/subagents"):
                    if file.type.name == "FILE" and _AGENT.fullmatch(agent):
                        yield (project, name, "subagents", agent), file


@contextmanager
def _private_dir(path, *, create=True):
    """Pin each directory by descriptor so a symlink cannot redirect a write."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    path = path.absolute()
    fd = os.open(path.anchor, flags)
    try:
        production = path.is_relative_to(DATA_DIR)
        for depth, part in enumerate(path.parts[1:], 1):
            if part == "..":
                raise ValueError("Invalid local directory")
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create or (production and depth < len(DATA_DIR.parts)):
                    raise
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if production and depth >= len(DATA_DIR.parts) - 2:
                meta = os.fstat(fd)
                if meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                    raise PermissionError("Expected private trace storage")
        yield fd
    finally:
        os.close(fd)


def _current(folder, name, entry):
    try:
        info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise ValueError("Unsafe local transcript destination")
    return (
        info.st_size == entry.size
        and info.st_mtime == entry.mtime
        and stat.S_IMODE(info.st_mode) == 0o600
    )


def _copy(volume, entry, relative, data_dir):
    """Only replace after a complete, size-checked download into the same directory."""
    name = relative[-1]
    with _private_dir(data_dir.joinpath("modal", "projects", *relative[:-1])) as folder:
        if _current(folder, name, entry):
            return "skipped"

        temp = ".import-" + secrets.token_hex(12)
        fd = os.open(
            temp, os.O_CREAT | os.O_WRONLY | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder
        )
        try:
            with os.fdopen(fd, "wb") as output:
                for block in volume.read_file(REMOTE + "/" + "/".join(relative)):
                    if output.tell() + len(block) > entry.size:
                        raise OSError("Transcript exceeded its advertised size")
                    output.write(block)
                if output.tell() != entry.size:
                    raise OSError("Transcript size changed during import. Retry the import.")
                output.flush()
                os.utime(fd, (entry.mtime, entry.mtime))
                os.fsync(fd)
            os.replace(temp, name, src_dir_fd=folder, dst_dir_fd=folder)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temp, dir_fd=folder)
    return "imported"


def import_projects(volume, projects, data_dir=DATA_DIR):
    """Copy only explicitly selected projects. Never remove stale local copies."""
    if (
        not projects
        or isinstance(projects, str)
        or not all(_PROJECT.fullmatch(p) for p in projects)
    ):
        raise ValueError("Select one or more exact project names from 'list'")
    selected = set(projects)
    if not selected.issubset(list_projects(volume)):
        raise ValueError("Unknown project. Check the exact names with 'list'.")
    counts = {"imported": 0, "skipped": 0}
    for project in sorted(selected):
        for relative, entry in _sessions(volume, project):
            if (
                shutil.disk_usage(data_dir if data_dir.is_dir() else Path.home()).free
                < _RESERVE + entry.size
            ):
                raise OSError("Insufficient disk space for import")
            counts[_copy(volume, entry, relative, data_dir)] += 1
    return counts


def _discord_files(volume):
    """Use one recursive snapshot. Require real directory entries for every ancestor."""
    prefix = REMOTE.lstrip("/") + "/"
    directories = set()
    files = {}
    for entry in volume.listdir(REMOTE, recursive=True):
        path = entry.path.removeprefix("/")
        if not path.startswith(prefix):
            continue
        parts = tuple(path[len(prefix) :].split("/"))
        if not _DISCORD.fullmatch(parts[0]):
            continue
        if entry.type.name == "DIRECTORY":
            directories.add(parts)
        elif entry.type.name == "FILE" and (
            (len(parts) == 2 and parts[1].endswith(".jsonl") and _SESSION.fullmatch(parts[1][:-6]))
            or (
                len(parts) == 4
                and _SESSION.fullmatch(parts[1])
                and parts[2] == "subagents"
                and _AGENT.fullmatch(parts[3])
            )
        ):
            files[parts] = entry
    return {
        parts: entry
        for parts, entry in files.items()
        if all(parts[:i] in directories for i in range(1, len(parts)))
    }


def sync_discord(volume, data_dir=DATA_DIR, *, dry_run=False):
    """Plan before writing. No scheduler, remote writes, deletion or local index updates."""
    files = _discord_files(volume)
    counts = {
        "projects": len({p[0] for p in files}),
        "files": len(files),
        "skipped": 0,
        "pending": 0,
        "bytes": 0,
        "imported": 0,
        "errors": 0,
        "dry_run": dry_run,
        "space_ok": True,
    }
    pending = []
    for parts, entry in files.items():
        if (
            type(getattr(entry, "size", None)) is not int
            or entry.size < 0
            or type(getattr(entry, "mtime", None)) is not int
        ):
            counts["errors"] += 1
            continue
        folder = data_dir.joinpath("modal", "projects", *parts[:-1])
        try:
            with _private_dir(folder, create=False) as fd:
                if _current(fd, parts[-1], entry):
                    counts["skipped"] += 1
                    continue
        except FileNotFoundError:
            pass
        except _LOCAL_ERRORS:
            counts["errors"] += 1
            continue
        pending.append((parts, entry))
        counts["bytes"] += entry.size
    counts["pending"] = len(pending)
    if not pending:
        return counts

    # Reserve space for all staged files, including replacements of existing copies.
    free = shutil.disk_usage(data_dir if data_dir.is_dir() else Path.home()).free
    if free < _RESERVE + counts["bytes"]:
        counts["space_ok"] = False
        counts["errors"] += len(pending)
        return counts
    if dry_run:
        return counts

    def transfer(item):
        parts, entry = item
        try:
            return _copy(volume, entry, parts, data_dir)
        except Exception:  # noqa: BLE001 - suppress signed URLs and private SDK diagnostics
            return "errors"

    with ThreadPoolExecutor(max_workers=4) as pool:
        for outcome in pool.map(transfer, pending):
            counts[outcome] += 1
            if outcome != "errors":
                counts["pending"] -= 1
    return counts


def _volume():
    from modal import Volume

    return Volume.from_name("claude-workspaces", create_if_missing=False)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="action", required=True)
    sync = commands.add_parser("sync-discord", help="Import only Discord workspace transcripts")
    sync.add_argument("--dry-run", action="store_true", help="Read metadata and report counts only")
    commands.add_parser("list", help="List project directories only")
    pull = commands.add_parser("import", help="Copy selected projects' raw session transcripts")
    pull.add_argument("projects", nargs="+", metavar="PROJECT")
    args = parser.parse_args(argv)
    if args.action == "sync-discord":
        try:
            with open(os.devnull, "w") as quiet, redirect_stdout(quiet), redirect_stderr(quiet):
                counts = sync_discord(_volume(), dry_run=args.dry_run)
        except Exception:  # noqa: BLE001 - only the fixed message may reach the console
            parser.error(
                "Discord sync failed. Check the Modal SDK, volume access and local storage."
            )
        print(json.dumps(counts))
        if counts["errors"]:
            raise SystemExit(1)
        return
    try:
        volume = _volume()
    except ImportError:
        parser.error("Run this module using the Python interpreter with the Modal SDK installed.")
    if args.action == "list":
        for project in list_projects(volume):
            print(project)
    else:
        try:
            counts = import_projects(volume, args.projects)
        except _LOCAL_ERRORS as exc:
            parser.error(str(exc))
        print(json.dumps(counts))


if __name__ == "__main__":
    main()
