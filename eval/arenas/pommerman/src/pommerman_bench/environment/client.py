"""Referee RPC client (`pommerman-play` referee mode) for BenchFlow agent containers.

Commands:
    pommerman-play brief
    pommerman-play obs [--encoding ascii|json] [--wait S]
    pommerman-play act <0-5> [--radio W0 W1] [--thought "..."] [--wait S]
    pommerman-play status
    pommerman-play simulate <0-5>
    pommerman-play autoplay --policy simple|random|stop|noop
    pommerman-play final-log

Connection:
    $POMMERMAN_ADDR (default: unix:/run/pommerman/referee.sock)
    $POMMERMAN_TOKEN or $POMMERMAN_TOKEN_FILE (default: /app/.pommerman_token)
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import time
from typing import Any

from ..agents import RandomAgent, SimpleAgent, StopAgent
from ..seats.protocol import deserialize_obs
from .referee import rpc_call

DEFAULT_ADDR = "unix:/run/pommerman/referee.sock"
DEFAULT_TOKEN_FILE = "/app/.pommerman_token"


def resolve_addr(addr: str | None = None) -> str:
    return addr or os.environ.get("POMMERMAN_ADDR") or DEFAULT_ADDR


def resolve_token(token: str | None = None, token_file: str | None = None) -> str | None:
    if token:
        return token.strip()
    env_tok = os.environ.get("POMMERMAN_TOKEN")
    if env_tok:
        return env_tok.strip()
    p = Path(token_file or os.environ.get("POMMERMAN_TOKEN_FILE") or DEFAULT_TOKEN_FILE)
    if p.exists():
        return p.read_text(encoding="utf-8").strip()
    return None


class PommermanRefereeClient:
    """Typed RPC client for interacting with a Pommerman referee / rendezvous server."""

    def __init__(
        self,
        addr: str | None = None,
        token: str | None = None,
        *,
        client_name: str = "cli",
        timeout_s: float = 60.0,
    ) -> None:
        self.addr = resolve_addr(addr)
        self.token = resolve_token(token)
        self.client_name = client_name
        self.timeout_s = float(timeout_s)

    def call(self, op: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "op": op,
            "token": self.token,
            "args": args or {},
            "client": self.client_name,
        }
        return rpc_call(self.addr, payload, timeout=self.timeout_s)

    def hello(self) -> dict[str, Any]:
        return self.call("hello")

    def observe(self, *, wait_s: float = 0.0, since_step: int | None = None) -> dict[str, Any]:
        args: dict[str, Any] = {}
        if wait_s > 0:
            args["wait_s"] = wait_s
        if since_step is not None:
            args["since_step"] = int(since_step)
        return self.call("observe", args)

    def status(self) -> dict[str, Any]:
        return self.call("status")

    def act(
        self,
        action: int,
        *,
        radio: list[int] | tuple[int, int] | None = None,
        thought: str | None = None,
        raw_output: str | None = None,
        wait_s: float = 0.0,
    ) -> dict[str, Any]:
        args: dict[str, Any] = {"action": int(action)}
        if radio is not None:
            args["radio"] = [int(radio[0]), int(radio[1])]
        if thought is not None:
            args["thought"] = thought
        if raw_output is not None:
            args["raw_output"] = raw_output
        if wait_s > 0:
            args["wait_s"] = wait_s
        return self.call("act", args)

    def simulate(self, action: int) -> dict[str, Any]:
        return self.call("simulate", {"action": int(action)})

    def final_log(self, *, wait_s: float = 0.0) -> dict[str, Any]:
        return self.call("final_log", {"wait_s": wait_s})


def autoplay_referee(
    policy: str,
    *,
    addr: str | None = None,
    token: str | None = None,
    seed: int = 0,
    max_calls: int = 4000,
    poll_s: float = 0.05,
    wait_s: float = 5.0,
) -> dict[str, Any]:
    """Drive one external seat over the referee RPC using a local policy."""
    client = PommermanRefereeClient(addr=addr, token=token, client_name=f"autoplay:{policy}")
    hello = client.hello()
    if not hello.get("ok"):
        return hello
    seat_id = int(hello["seat"])
    is_radio = bool(hello.get("is_radio", False))

    agent = None
    if policy == "simple":
        agent = SimpleAgent(seed=seed * 31 + seat_id)
    elif policy == "random":
        agent = RandomAgent(seed=seed * 31 + seat_id)
    elif policy == "stop":
        agent = StopAgent()
    elif policy == "noop":
        obs_res = client.observe()
        return {"ok": bool(obs_res.get("ok")), "noop": True, "seat": seat_id}
    else:
        return {"ok": False, "error": f"Unknown policy {policy!r}"}

    calls = 0
    acts = 0
    while calls < max_calls:
        calls += 1
        res = client.observe(wait_s=wait_s)
        if not res.get("ok"):
            time.sleep(poll_s)
            continue
        ref = res.get("referee") or {}
        if ref.get("game_over"):
            return {
                "ok": True,
                "seat": seat_id,
                "acts": acts,
                "calls": calls,
                "outcome": ref.get("outcome"),
            }
        if not ref.get("alive"):
            # Eliminated: wait for match to finish cleanly
            fl = client.final_log(wait_s=wait_s)
            if fl.get("ok"):
                return {
                    "ok": True,
                    "seat": seat_id,
                    "acts": acts,
                    "calls": calls,
                    "outcome": fl["game_log"]["outcome"],
                }
            time.sleep(poll_s)
            continue
        if not ref.get("your_turn"):
            time.sleep(poll_s)
            continue

        obs = deserialize_obs(res["obs"])
        move = int(agent.act(obs))
        radio = [seat_id % 8, int(ref.get("step", 0)) % 8] if is_radio else None
        act_res = client.act(move, radio=radio, wait_s=wait_s)
        if act_res.get("ok"):
            acts += 1
            a_ref = act_res.get("referee") or {}
            if a_ref.get("game_over"):
                return {
                    "ok": True,
                    "seat": seat_id,
                    "acts": acts,
                    "calls": calls,
                    "outcome": a_ref.get("outcome"),
                }
    return {"ok": False, "error": "max_calls reached", "seat": seat_id, "acts": acts}


def _render_view(res: dict[str, Any], *, encoding: str = "ascii", as_json: bool = False) -> str:
    if as_json or encoding == "json":
        return json.dumps(res, ensure_ascii=False)
    if not res.get("ok"):
        return f"ERROR: {res.get('error')}"
    ref = res.get("referee") or {}
    if ref.get("game_over"):
        return "GAME_OVER: " + json.dumps(ref.get("outcome"), ensure_ascii=False)
    header = (
        f"[Seat {ref.get('seat_id')} | Step {ref.get('step')}/{ref.get('max_steps')} | "
        f"alive={ref.get('alive')} | your_turn={ref.get('your_turn')}]"
    )
    if ref.get("submitted"):
        header += f" (submitted, waiting for seats {ref.get('waiting_for')})"
    body = res.get("ascii", "")
    return f"{header}\n{body}" if body else header


def run_referee_cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="pommerman-play",
        description="Play a Pommerman seat via the authoritative referee / rendezvous server.",
    )
    ap.add_argument("--addr", default=None, help="Referee address (unix:/... or tcp:host:port)")
    ap.add_argument("--token", default=None, help="Seat token (default: $POMMERMAN_TOKEN or /app/.pommerman_token)")
    ap.add_argument("--json", action="store_true", help="Print raw JSON responses")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("brief", help="Show match brief and seat info.")
    p_obs = sub.add_parser("obs", help="Show current observation.")
    p_obs.add_argument("--encoding", choices=["ascii", "json"], default="ascii")
    p_obs.add_argument("--wait", type=float, default=0.0, help="Wait up to N seconds for your turn.")

    p_act = sub.add_parser("act", help="Submit action (0-5) for the current step.")
    p_act.add_argument("action", type=int)
    p_act.add_argument("--radio", nargs=2, type=int, default=None, metavar=("W0", "W1"))
    p_act.add_argument("--thought", default=None, help="Optional brief reasoning note recorded in seat trace.")
    p_act.add_argument("--encoding", choices=["ascii", "json"], default="ascii")
    p_act.add_argument("--wait", type=float, default=15.0, help="Wait up to N seconds for step resolution in multi-agent mode.")

    sub.add_parser("status", help="Show match and seat status.")

    p_sim = sub.add_parser("simulate", help="Read-only 1-step forward lookahead (if enabled).")
    p_sim.add_argument("action", type=int)
    p_sim.add_argument("--encoding", choices=["ascii", "json"], default="ascii")

    p_auto = sub.add_parser("autoplay", help="Drive this seat with a local anchor policy.")
    p_auto.add_argument("--policy", choices=["simple", "random", "stop", "noop"], default="simple")
    p_auto.add_argument("--seed", type=int, default=0)
    p_auto.add_argument("--max-calls", type=int, default=4000)

    p_fl = sub.add_parser("final-log", help="Fetch authoritative final game log after match end.")
    p_fl.add_argument("--wait", type=float, default=0.0)

    args = ap.parse_args(argv)
    client = PommermanRefereeClient(addr=args.addr, token=args.token)

    try:
        if args.cmd == "brief":
            res = client.hello()
            if res.get("ok") and not args.json and res.get("brief"):
                print(res["brief"])
                return 0
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1

        if args.cmd == "obs":
            res = client.observe(wait_s=args.wait)
            print(_render_view(res, encoding=args.encoding, as_json=args.json))
            return 0 if res.get("ok") else 1

        if args.cmd == "status":
            res = client.status()
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1

        if args.cmd == "act":
            res = client.act(
                args.action,
                radio=args.radio,
                thought=args.thought,
                wait_s=args.wait,
            )
            print(_render_view(res, encoding=args.encoding, as_json=args.json))
            return 0 if res.get("ok") else 1

        if args.cmd == "simulate":
            res = client.simulate(args.action)
            if args.json or args.encoding == "json":
                print(json.dumps(res, ensure_ascii=False))
            elif not res.get("ok"):
                print(f"ERROR: {res.get('error')}")
            else:
                print("(SIMULATION ONLY - not committed)\n" + res.get("ascii", ""))
            return 0 if res.get("ok") else 1

        if args.cmd == "autoplay":
            res = autoplay_referee(
                args.policy,
                addr=args.addr,
                token=args.token,
                seed=args.seed,
                max_calls=args.max_calls,
            )
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1

        if args.cmd == "final-log":
            res = client.final_log(wait_s=args.wait)
            print(json.dumps(res, ensure_ascii=False))
            return 0 if res.get("ok") else 1
    except OSError as exc:
        print(f"ERROR: cannot reach referee at {client.addr}: {exc}")
        return 2

    return 2
