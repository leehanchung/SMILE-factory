"""Isolated entry point copied into each private delulu MCP snapshot."""

import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    if not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
        raise SystemExit("Start the installed delulu snapshot with Python -IBS.")
    root = Path(__file__).resolve().parent
    sys.path.extend((str(root), str(root / "deps")))
    runpy.run_path(str(root / "tools_server.py"), run_name="__main__")
