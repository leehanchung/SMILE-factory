"""Subprocess worker executing a user-supplied code:<path.py> policy over JSON lines.

Protocol:
  Reads one JSON line per turn from stdin:
      {"type": "reset", "seat_id": 0, "seed": 42}
      {"type": "act", "obs": {...}}
      {"type": "close"}
  Writes one JSON line per turn to stdout:
      {"type": "ready"}
      {"type": "action", "action": <int>, "radio": [w0, w1] | null}
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import traceback
from typing import Any

from ..core.constants import Action
from .protocol import deserialize_obs


def _load_policy(module_path: str):
    path = Path(module_path).resolve()
    if not path.exists():
        raise FileNotFoundError(f"Agent module not found: {path}")
    spec = importlib.util.spec_from_file_location("submitted_agent", str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(path.parent))
    spec.loader.exec_module(module)
    if hasattr(module, "create_agent") and callable(module.create_agent):
        agent = module.create_agent()
        return agent
    if hasattr(module, "Agent") and callable(module.Agent):
        return module.Agent()
    if hasattr(module, "act") and callable(module.act):
        return module
    raise AttributeError(
        f"{path} must expose act(obs) -> int, Agent class with act(obs), or create_agent()"
    )


def _normalize_output(res: Any) -> tuple[int, list[int] | None]:
    if isinstance(res, (tuple, list)):
        if len(res) == 2 and isinstance(res[1], (tuple, list)):
            move = int(res[0])
            radio = [int(res[1][0]) % 8, int(res[1][1]) % 8]
            return move, radio
        if len(res) >= 3:
            return int(res[0]), [int(res[1]) % 8, int(res[2]) % 8]
        return int(res[0]), None
    return int(res), None


def main() -> None:
    if len(sys.argv) < 2:
        sys.stderr.write("Usage: python -m pommerman_bench.seats._code_worker <agent.py>\n")
        sys.exit(2)

    module_path = sys.argv[1]
    policy = _load_policy(module_path)

    # Signal worker ready
    sys.stdout.write(json.dumps({"type": "ready"}) + "\n")
    sys.stdout.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        msg_type = msg.get("type")
        if msg_type == "close":
            break
        if msg_type == "reset":
            if hasattr(policy, "reset") and callable(policy.reset):
                try:
                    policy.reset(seed=msg.get("seed"))
                except TypeError:
                    try:
                        policy.reset()
                    except Exception:
                        pass
            sys.stdout.write(json.dumps({"type": "ok"}) + "\n")
            sys.stdout.flush()
            continue
        if msg_type == "act":
            try:
                obs = deserialize_obs(msg["obs"])
                res = policy.act(obs)
                move, radio = _normalize_output(res)
                if not (0 <= move <= 5):
                    move = Action.Stop.value
                out = {"type": "action", "action": move, "radio": radio}
            except Exception as exc:
                out = {
                    "type": "action",
                    "action": Action.Stop.value,
                    "radio": None,
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(limit=3),
                }
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
