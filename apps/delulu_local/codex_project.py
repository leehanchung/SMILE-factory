"""Register the read-only delulu MCP server in the existing local project only."""

import fcntl
import json
import os
import re
import stat
import tomllib
import uuid
from contextlib import ExitStack
from pathlib import Path

from delulu.store import CHIEF, DATA
from ops.mcp_snapshot import Snapshot

ROOT = Path(__file__).resolve().parent
USER_DIR = Path.home() / ".codex"
_BUILTINS = {"cua_repl", "node_repl", "codex_apps", "codex_app"}
_DEFAULTS = """sandbox_mode = "read-only"
approval_policy = "on-request"
web_search = "disabled"

[features]
shell_tool = false
apps = false
plugins = false
computer_use = false
browser_use = false
in_app_browser = false
"""

_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_CONFIG = "config.toml"
_CONFLICT = "Existing delulu .codex/config.toml was preserved. Review its project restrictions and MCP entries."


def _legacy_config() -> bytes:
    # Keep the venv path, even if the interpreter is a symlink to the base Python.
    python = ROOT / ".venv/bin/python"
    server = ROOT / "tools_server.py"
    if not python.is_file() or not os.access(python, os.X_OK) or not server.is_file():
        raise ValueError("Run the delulu setup first. The local Python or tool server is missing.")
    return _registration(python, [str(server)])


def _registration(python, args):
    return (
        "[mcp_servers.delulu]\n"
        f"command = {json.dumps(str(python), ensure_ascii=False)}\n"
        f"args = {json.dumps(args, ensure_ascii=False)}\n"
    ).encode()


def _check_directory(fd):
    info = os.fstat(fd)
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise PermissionError("Expected an owned directory without group or public write access.")


def _user_servers() -> set[str]:
    """Only server names cross into project configuration."""
    with ExitStack() as stack:
        try:
            directory = os.open(USER_DIR, _DIR)
            stack.callback(os.close, directory)
            _check_directory(directory)
            fd = os.open(_CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        except FileNotFoundError:
            return set()
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o022
                or info.st_size > 1024 * 1024
            ):
                raise PermissionError(
                    "Check ownership, permissions and size of the user Codex config."
                )
            try:
                servers = tomllib.load(source).get("mcp_servers", {})
                if not isinstance(servers, dict) or any(not key.isprintable() for key in servers):
                    raise ValueError
            except ValueError, RecursionError:
                raise ValueError("Could not read the user Codex server names.") from None
            if "delulu" in servers:
                raise ValueError("Review the conflicting user-level delulu MCP entry first.")
            return set(servers)


def _config(legacy: bytes) -> bytes:
    servers = _user_servers()
    body = [_DEFAULTS, legacy.decode()]
    for name in sorted(servers | _BUILTINS):
        section = f"[mcp_servers.{json.dumps(name, ensure_ascii=False)}]\nenabled = false\n"
        # Codex requires a transport even for disabled names absent from user config.
        if name not in servers:
            section += 'command = "/usr/bin/false"\n'
        body.append(section)
    return "\n".join(body).encode()


def _existing(folder):
    fd = os.open(_CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise PermissionError("Expected a private, owned 0600 config. Existing file preserved.")
        if info.st_size > 1024 * 1024:
            raise ValueError(_CONFLICT)
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(1024 * 1024 + 1), info.st_ino, info.st_ctime_ns
    finally:
        os.close(fd)


def _install_config(folder, legacy, prior, runtime):
    """Only the exact previous generated registration is eligible for upgrade."""
    fcntl.flock(folder, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        previous = _existing(folder)
    except FileNotFoundError:
        previous = None
    entry = _registration(runtime.python, runtime.args)
    body = prior.replace(legacy, entry, 1)
    if previous:
        if previous[0] == body:
            runtime.publish()
            return
        # Earlier snapshots may differ only in the content digest of the path.
        previous_snapshot = re.escape(body).replace(runtime.path.name.encode(), b"[a-f0-9]{64}", 1)
        if previous[0] not in (legacy, prior) and not re.fullmatch(previous_snapshot, previous[0]):
            raise ValueError(_CONFLICT)
    runtime.publish()
    temp = f".setup-{uuid.uuid4().hex}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(body)
        if previous:
            # Recheck identity, metadata and bytes after staging the replacement.
            if _existing(folder) != previous:
                raise ValueError(_CONFLICT)
            os.replace(temp, _CONFIG, src_dir_fd=folder, dst_dir_fd=folder)
            temp = None
        else:
            try:
                os.link(temp, _CONFIG, src_dir_fd=folder, dst_dir_fd=folder, follow_symlinks=False)
            except FileExistsError:
                if _existing(folder)[0] != body:
                    raise ValueError(_CONFLICT) from None
    finally:
        if temp:
            os.unlink(temp, dir_fd=folder)


def install() -> Path:
    """Configure just this project. Keep instructions, hooks and trust untouched."""
    legacy = _legacy_config()
    config = _config(legacy)
    if not CHIEF.is_absolute() or ".." in CHIEF.parts:
        raise ValueError("Expected an absolute delulu project path.")
    with ExitStack() as stack:
        folder = None
        # Open every component without following links. Never create a project.
        for i, part in enumerate(CHIEF.parts):
            folder = os.open(part, _DIR, dir_fd=folder)
            stack.callback(os.close, folder)
            # Check ownership from projects/ through SMILE-factory/data/delulu/.
            if i >= len(CHIEF.parts) - 4:
                _check_directory(folder)
        try:
            os.mkdir(".codex", mode=0o700, dir_fd=folder)
        except FileExistsError:
            pass
        settings = os.open(".codex", _DIR, dir_fd=folder)
        stack.callback(os.close, settings)
        _check_directory(settings)
        _install_config(settings, legacy, config, Snapshot(ROOT, DATA))
    return CHIEF


if __name__ == "__main__":
    try:
        print(install())
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
