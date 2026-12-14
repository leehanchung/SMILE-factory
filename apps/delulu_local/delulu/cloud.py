"""Bring a selected native conversation home from a trusted SSH alias."""

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

from .locations import trace_root
from .store import DATA, atomic, prepare


def export_program(provider, sid):
    if provider not in ("agy", "codex", "claude") or str(uuid.UUID(sid)) != sid:
        raise ValueError("Choose an agent and its full session UUID.")
    return (
        f"provider={provider!r}\nsid={sid!r}\n"
        + r"""
from pathlib import Path
import sys
home=Path.home().resolve()
if provider=="claude":
    paths=list(home.glob(".claude/projects/*/"+sid+".jsonl"))
elif provider=="codex":
    paths=list(home.glob(".codex/sessions/*/*/*/rollout-*-"+sid+".jsonl"))
else:
    logs=home/".gemini/antigravity-cli/brain"/sid/".system_generated/logs"
    paths=[logs/"transcript_full.jsonl"] if (logs/"transcript_full.jsonl").exists() else [logs/"transcript.jsonl"]
if len(paths)!=1:
    sys.exit(1)
p=paths[0]
if p.resolve()!=p or not p.is_file() or p.stat().st_size>96*1024**2:
    sys.exit(2)
with p.open("rb") as f:
    data=f.read(96*1024**2+1)
if len(data)>96*1024**2 or not data.endswith(b"\n"):
    sys.exit(3)
sys.stdout.buffer.write(data)
"""
    )


def pull(alias, sid, provider, data=DATA):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,120}", alias):
        raise ValueError("Use an existing SSH host alias.")
    script = export_program(provider, sid)
    data = trace_root(data)
    directory = data / "cloud" / provider
    prepare(data)
    prepare(data / "cloud")
    prepare(directory)
    if shutil.disk_usage(directory).free < 3_100_000_000:
        raise ValueError("Make disk space before importing.")
    result = subprocess.run(
        [
            "/usr/bin/ssh",
            "-T",
            "-a",
            "-x",
            "-oBatchMode=yes",
            "-oStrictHostKeyChecking=yes",
            "-oClearAllForwardings=yes",
            "-oConnectTimeout=8",
            alias,
            "python3 -I -",
        ],
        input=script.encode(),
        timeout=75,
        capture_output=True,
        check=True,
    )
    body = result.stdout
    if not body.startswith(b"{") or not body.endswith(b"\n") or len(body) > 96 * 1024**2:
        raise ValueError("Invalid or incomplete transcript.")
    path = directory / (sid + ".jsonl")
    if path.exists() and not body.startswith(path.read_bytes()):
        raise ValueError("This would overwrite earlier history. Kept the local transcript.")
    atomic(path, body)
    return {"events": body.count(b"\n")}


def save_return(title, body, data=DATA):
    """A manually returned cloud transcript stays a new, untrusted local source."""
    if not body.strip() or len(body) > 500_000:
        raise ValueError("Paste up to 500,000 characters from the remote thread.")
    data = trace_root(data)
    for folder in (data, data / "cloud", data / "cloud" / "delulu"):
        prepare(folder)
    sid = str(uuid.uuid4())
    path = folder / (sid + ".jsonl")
    records = [
        {"sessionId": sid, "type": role, "message": {"content": text}}
        for role, text in (
            ("user", title.strip()[:300] or "Returned cloud session"),
            ("assistant", body),
        )
    ]
    atomic(path, b"".join(json.dumps(r).encode() + b"\n" for r in records))
    return {"text": "Saved on this Mac. Find it under Sessions."}


def modal(project=None):
    """Run the existing, separate Modal installation only from the explicit import actions."""
    python = Path.home() / ".local/share/uv/tools/modal/bin/python"
    if not python.is_file():
        raise ValueError("The Modal SDK is unavailable on this Mac.")
    args = ["list"] if project is None else ["import", "--", project]
    try:
        result = subprocess.run(
            [python, "-m", "delulu.modal_import", *args],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=True,
            timeout=240,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ValueError(
            "Could not read the selected Modal workspace. Check the account and project."
        ) from exc
    if project is None:
        return {
            "projects": [
                line
                for line in result.stdout.splitlines()
                if re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", line)
            ]
        }
    counts = json.loads(result.stdout)
    return {
        "text": f"Imported {counts['imported']} files. {counts['skipped']} were already on this Mac."
    }
