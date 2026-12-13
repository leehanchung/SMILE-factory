"""Run .venv/bin/python -IBS ops/preflight.py from apps/delulu_local.

Read-only macOS release checks. Exit 1 for local failures, 0 otherwise.
Warnings require separate evidence. No service starts, network calls or secret reads.
"""

import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import time
import tomllib
from datetime import datetime
from functools import partial
from pathlib import Path
from xml.parsers.expat import ExpatError

APP = Path(__file__).resolve().parents[1]
if __package__:
    from .mcp_snapshot import Snapshot
else:
    # -IBS omits the script directory. Import only the reviewed sibling helper.
    sys.path.append(str(APP / "ops"))
    from mcp_snapshot import Snapshot


def command(*args):
    return subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=10,
        check=True,
        env={
            "PATH": "/usr/bin:/bin",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        },
    ).stdout


def git(root, *args):
    return command(
        "/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-C", str(root), *args
    )


def owned(path, *, folder=False, private=False):
    info = path.lstat()
    valid = (
        stat.S_ISDIR(info.st_mode)
        if folder
        else (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
    )
    return (
        valid
        and info.st_uid == os.getuid()
        and not info.st_mode & (0o077 if private else 0o022)
        and path.resolve(strict=True) == path
    )


def read(path):
    if not owned(path):
        raise PermissionError
    with path.open("rb") as stream:
        content = stream.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError
    return content


def isolated(root, project):
    if not owned(root, folder=True):
        return False
    # Reject links and nested Git directories or pointers before running Git here.
    for directory in (project.parent, project):
        if not owned(directory, folder=True, private=directory == project):
            return False
        if (directory / ".git").exists(follow_symlinks=False):
            return False
    if git(project, "rev-parse", "--show-toplevel") != os.fsencode(root) + b"\n":
        return False
    relative = str(project.relative_to(root))
    git(root, "check-ignore", "-q", "--", relative + "/")
    return not git(root, "ls-files", "-z", "--", relative)


def secrets(root, project):
    # Never read or enumerate the contents of a secret file.
    for directory in (
        root,
        project,
        root / "apps/delulu_discord",
        root / "apps/delulu_sandbox_modal",
    ):
        for path in directory.glob(".env*"):
            if path.name in (".env.example", ".env.sample", ".env.template"):
                continue
            if not owned(path, private=True) or git(
                root, "ls-files", "-z", "--", str(path.relative_to(root))
            ):
                return False
    return True


def mcp(home, project, app):
    config = project / ".codex/config.toml"
    if not owned(config, private=True):
        return False
    runtime = Snapshot(app, home / "Library/Application Support/delulu-local")
    runtime.verify()
    # Check the installed policy independently of the installer. Only retain
    # names from the user's configuration and never display parsing errors.
    user = home / ".codex/config.toml"
    try:
        inherited = set(tomllib.loads(read(user).decode()).get("mcp_servers", {}).keys())
    except FileNotFoundError:
        inherited = set()
    if "delulu" in inherited:
        return False
    expected = {name: {"enabled": False} for name in inherited}
    for name in ("cua_repl", "node_repl", "codex_app", "codex_apps"):
        expected.setdefault(name, {"enabled": False, "command": "/usr/bin/false"})
    expected["delulu"] = {"command": str(runtime.python), "args": runtime.args}
    features = ("shell_tool", "apps", "plugins", "computer_use", "browser_use", "in_app_browser")
    actual = tomllib.loads(read(config).decode())
    expected_config = {
        "sandbox_mode": "read-only",
        "approval_policy": "on-request",
        "web_search": "disabled",
        "features": dict.fromkeys(features, False),
        "mcp_servers": expected,
    }
    # TOML integer zero compares equal to False in Python but Codex requires booleans.
    return json.dumps(actual, sort_keys=True) == json.dumps(expected_config, sort_keys=True)


def independent(app):
    setup = re.search(r"^setup:.*(?:\n\t.*)*", read(app / "Makefile").decode(), re.MULTILINE)
    return bool(setup and not re.search(r"\bapp\b|swiftc|codesign|\$\(APP\)", setup[0]))


def agent(home, suffix, script, *, cwd=None, extra=()):
    (path,) = (home / "Library/LaunchAgents").glob("*." + suffix + ".plist")
    label = path.stem
    info = plistlib.loads(read(path))
    args = info["ProgramArguments"]
    if not isinstance(args, list) or not args or info["Label"] != label or info.get("Disabled"):
        return False
    if cwd and info.get("WorkingDirectory") != str(cwd):
        return False
    if info.get("Program", args[0]) != args[0] or any(".app/" in arg for arg in args):
        return False
    if not owned(script) or not Path(args[0]).is_absolute() or not os.access(args[0], os.X_OK):
        return False
    if suffix == "delulu.archive":
        if args[1:] != ["-IBS", str(script)] or info["StartInterval"] != 300:
            return False
    else:
        target = args[1] if Path(args[0]).name.startswith("python") else args[0]
        if Path(info.get("WorkingDirectory", "/")) / target != script or not all(
            item in args for item in extra
        ):
            return False
    # A sandbox can hide all jobs from 'list' while allowing per-label queries.
    status = command("/bin/launchctl", "print", f"gui/{os.getuid()}/{label}").decode()
    fields = {field.strip() for field in status.splitlines()}
    if f"path = {path}" not in fields or not set(args).issubset(fields):
        return False
    if "runs = 0" in fields and "last exit code = (never exited)" in fields:
        return None
    return "last exit code = 0" in fields


def checks(home, app, now):
    root = home / "projects/SMILE-factory"
    project = root / "data/delulu"
    data = home / "Library/Application Support/delulu-local"
    traces = home / "projects/traces"
    results = []

    def check(label, test, action):
        try:
            ok = test()
        except (
            OSError,
            subprocess.SubprocessError,
            ValueError,
            TypeError,
            LookupError,
            AttributeError,
            plistlib.InvalidFileException,
            RecursionError,
            ExpatError,
        ):
            ok = False
        if ok is None:
            results.append(
                (
                    "WARN",
                    f"{label} — Loaded but has not run yet. Verify after its next scheduled run.",
                )
            )
            return
        results.append(("PASS" if ok else "FAIL", label if ok else f"{label} — {action}"))

    def fresh(timestamp, hours):
        return -300 <= now - timestamp <= hours * 3600

    def index():
        report = json.loads(read(data / "index.json"))
        return (
            owned(data, folder=True, private=True)
            and owned(data / "traces.sqlite3", private=True)
            and fresh(report["checked"], 0.25)
            and all(
                report[key] == 0
                for key in ("errors", "extra_errors", "deferred", "agy_deferred", "bronze_deferred")
            )
        )

    def nightly():
        report = json.loads(read(traces / "bronze/_meta/status.json"))
        return (
            fresh(datetime.fromisoformat(report["finished"]).timestamp(), 36)
            and report["errors"] == []
            and report["retention_issues"] == []
        )

    check(
        "Private project directory",
        lambda: owned(project, folder=True, private=True) and owned(project / "AGENTS.md"),
        "Check the owner, 0700 directory mode and local instructions.",
    )
    check(
        "Git isolation",
        lambda: isolated(root, project),
        "Keep /data/delulu/ ignored and untracked, with no links or nested .git entries.",
    )
    check(
        "Local secret files",
        lambda: secrets(root, project),
        "Check owner, private mode and tracking of local environment files.",
    )
    check(
        "MCP registration",
        lambda: mcp(home, project, app),
        "Check the private snapshot, project restrictions and inherited servers. Refresh reviewed code via setup.",
    )
    check(
        "Headless setup",
        lambda: independent(app),
        "Keep Swift and the app build out of the default setup target.",
    )

    jobs = [
        ("delulu.sweep", project / "bin/sweep.py", project, ()),
        ("delulu.review", project / "bin/review.py", project, ()),
        ("delulu.archive", data / "collector/scan.py", None, ()),
        ("ai-trace-archive", traces / "src/bronze.py", None, ("scan",)),
    ]
    for label, target, cwd, extra in jobs:
        check(
            label,
            partial(agent, home, label, target, cwd=cwd, extra=extra),
            "Inspect the LaunchAgent target, loaded service and last exit status.",
        )
    check(
        "Last sweep within 24h",
        lambda: fresh(
            datetime.fromisoformat(read(project / "state/last_sweep").decode().strip()).timestamp(),
            24,
        ),
        "Check the scheduled sweep and its timestamp.",
    )
    check(
        "Trace storage",
        lambda: (
            owned(traces, folder=True, private=True)
            and owned(traces / "collected", folder=True, private=True)
            and not any(
                (data / leaf).exists(follow_symlinks=False)
                for leaf in (
                    "archive",
                    "agy-archive.sqlite3",
                    "modal/projects",
                    "cloud",
                    "chats",
                    "extras",
                    "recovered",
                )
            )
        ),
        "Check the private traces/collected directory and any retained data in app support.",
    )
    check("Index within 15m", index, "Inspect the local scan, errors and deferred files.")
    check("Nightly archive within 36h", nightly, "Check nightly scan and retention issues.")
    check(
        "Free space ≥2 GB",
        lambda: shutil.disk_usage(home).free >= 2_000_000_000,
        "Check free space and private backup coverage before collecting more data.",
    )
    results.extend(
        [
            (
                "WARN",
                "Discord and Modal need separate deployment, dispatch and OAuth verification.",
            ),
            ("WARN", "Phone continuity needs a same-thread check on the paired device."),
        ]
    )
    return results


def main():
    results = checks(Path.home(), APP, time.time())
    for level, message in results:
        print(f"{level}  {message}")
    return int(any(level == "FAIL" for level, _ in results))


if __name__ == "__main__":
    raise SystemExit(main())
