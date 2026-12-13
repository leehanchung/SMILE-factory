"""Install only the offline scanner as a per-user macOS LaunchAgent."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from delulu.store import DATA, atomic, prepare

LABEL = "local.delulu.archive"
AGENT = Path.home() / f"Library/LaunchAgents/{LABEL}.plist"
DOMAIN = f"gui/{os.getuid()}"
SERVICE = DOMAIN + "/" + LABEL
PROGRAM = DATA / "collector"
SOURCES = (
    "__init__.py",
    "locations.py",
    "store.py",
    "bronze.py",
    "retention.py",
    "traces.py",
    "extras.py",
)
RUN = """from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from delulu.store import collect
collect()
"""


def install():
    os.umask(0o077)
    prepare(DATA)
    prepare(PROGRAM)
    prepare(PROGRAM / "delulu")
    # Copy an explicit set of offline modules. Never execute a changing checkout at login.
    content = {
        "Label": LABEL,
        "ProgramArguments": [str(Path(sys.executable).resolve()), "-IBS", str(PROGRAM / "scan.py")],
        "RunAtLoad": True,
        "StartInterval": 300,
        "ProcessType": "Background",
        "Umask": 0o077,
        "LowPriorityIO": True,
    }
    if AGENT.is_symlink() or (
        AGENT.exists()
        and plistlib.loads(AGENT.read_bytes()).get("ProgramArguments", [])[-1:]
        != [str(PROGRAM / "scan.py")]
    ):
        raise ValueError("Existing agent is not this collector.")
    for name in SOURCES:
        src = Path(__file__).parent / "delulu" / name
        atomic(PROGRAM / "delulu" / name, src.read_bytes())
    atomic(PROGRAM / "scan.py", RUN.encode())
    AGENT.parent.mkdir(parents=True, exist_ok=True)
    atomic(AGENT, plistlib.dumps(content))
    if (
        subprocess.run(
            ["/bin/launchctl", "print", SERVICE], capture_output=True, check=False
        ).returncode
        == 0
    ):
        subprocess.run(["/bin/launchctl", "bootout", SERVICE], check=True)
    subprocess.run(["/bin/launchctl", "bootstrap", DOMAIN, str(AGENT)], check=True)


if __name__ == "__main__":
    install()
