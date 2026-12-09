"""Minimal authoritative WebSocket match server (`pommerman_bench.server`).

Allows remote seats (remote Python agents, or later a browser human client) to
connect over WebSocket using the exact same JSON wire protocol as local seats:
  1. Client connects and sends: {"type": "join", "seat_id": <0-3>, "name": "..."}
  2. Server sends each turn:    {"type": "act", "seat_id": <int>, "step": <int>, "timeout_ms": <int>, "obs": {...}}
  3. Client responds in budget: {"type": "action", "action": <0-5>, "radio": [w0, w1] | null}
  4. Server sends at end:       {"type": "game_over", "outcome": {...}, "metrics": {...}}

Non-remote seats run locally inside the server process. No browser UI yet.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any, Callable

import websockets

from .core import Action, GameType, PommermanConfig, PommermanEnv
from .metrics import compute_game_metrics, project_danger_cells
from .runner import write_jsonl
from .seats import make_seat
from .seats.protocol import (
    Seat,
    SeatAction,
    deserialize_obs,
    make_act_request,
    parse_act_response,
)


class MatchServer:
    """Headless authoritative WebSocket server hosting one Pommerman match."""

    def __init__(
        self,
        seat_specs: list[str],
        config: PommermanConfig,
        *,
        seed: int = 0,
        timeout_ms: int = 500,
        host: str = "127.0.0.1",
        port: int = 8765,
    ) -> None:
        if len(seat_specs) != 4:
            raise ValueError(f"Expected 4 seats, got {len(seat_specs)}")
        self.seat_specs = list(seat_specs)
        self.config = config
        self.seed = seed
        self.timeout_ms = int(timeout_ms)
        self.host = host
        self.port = port

        self._remote_seats: set[int] = {
            i for i, spec in enumerate(seat_specs) if spec.startswith("remote")
        }
        self._local_seats: dict[int, Seat] = {
            i: make_seat(spec, timeout_ms=timeout_ms)
            for i, spec in enumerate(seat_specs)
            if i not in self._remote_seats
        }
        self._connections: dict[int, Any] = {}
        self._remote_names: dict[int, str] = {}
        self._all_joined = asyncio.Event()
        self._server = None
        self.bound_port: int = port

    async def _handle_client(self, ws) -> None:
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
            msg = json.loads(raw)
        except Exception:
            await ws.close(code=1008, reason="Expected join message")
            return

        if msg.get("type") != "join":
            await ws.close(code=1008, reason="First message must be type='join'")
            return

        seat_id = msg.get("seat_id")
        if seat_id is None:
            # Assign first unclaimed remote seat
            available = sorted(self._remote_seats - set(self._connections.keys()))
            if not available:
                await ws.close(code=1008, reason="No open remote seats")
                return
            seat_id = available[0]
        else:
            seat_id = int(seat_id)

        if seat_id not in self._remote_seats or seat_id in self._connections:
            await ws.close(code=1008, reason=f"Seat {seat_id} unavailable")
            return

        self._connections[seat_id] = ws
        self._remote_names[seat_id] = str(msg.get("name") or self.seat_specs[seat_id])
        await ws.send(json.dumps({"type": "joined", "seat_id": seat_id}))

        if set(self._connections.keys()) == self._remote_seats:
            self._all_joined.set()

        # Keep handler alive until socket closes
        await ws.wait_closed()

    async def start(self) -> int:
        self._server = await websockets.serve(self._handle_client, self.host, self.port)
        sockets = self._server.sockets
        if sockets:
            self.bound_port = sockets[0].getsockname()[1]
        if not self._remote_seats:
            self._all_joined.set()
        return self.bound_port

    async def close(self) -> None:
        for ws in list(self._connections.values()):
            try:
                await ws.close()
            except Exception:
                pass
        self._connections.clear()
        for seat in self._local_seats.values():
            seat.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _query_remote(
        self, seat_id: int, step: int, obs: dict[str, Any]
    ) -> SeatAction:
        ws = self._connections.get(seat_id)
        if ws is None:
            return SeatAction(action=Action.Stop.value, error="disconnected")
        req = make_act_request(seat_id, step, obs, self.timeout_ms)
        t0 = time.perf_counter()
        try:
            await ws.send(json.dumps(req, separators=(",", ":")))
            raw = await asyncio.wait_for(ws.recv(), timeout=self.timeout_ms / 1000.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            payload = json.loads(raw)
            move, radio, _ = parse_act_response(payload)
            return SeatAction(action=move, radio=radio, latency_ms=elapsed_ms)
        except asyncio.TimeoutError:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return SeatAction(
                action=Action.Stop.value,
                latency_ms=elapsed_ms,
                timed_out=True,
                error=f"timeout>{self.timeout_ms}ms",
            )
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return SeatAction(
                action=Action.Stop.value,
                latency_ms=elapsed_ms,
                error=f"{type(exc).__name__}: {exc}",
            )

    async def run_match(self, join_timeout_s: float = 30.0) -> dict[str, Any]:
        """Wait for all remote seats to join, run the match, and return the replayable log."""
        if self._server is None:
            await self.start()
        await asyncio.wait_for(self._all_joined.wait(), timeout=join_timeout_s)

        env = PommermanEnv(config=self.config)
        obs = env.reset(seed=self.seed)
        init_state_dict = env.state.to_dict()
        init_digest = env.state_digest()

        for sid, seat in self._local_seats.items():
            seat.reset(seat_id=sid, config=self.config, seed=self.seed)

        is_radio = self.config.game_type == GameType.TeamRadio
        steps_log: list[dict[str, Any]] = []
        done = False
        info: dict[str, Any] = {}
        rewards = [0, 0, 0, 0]

        while not done:
            danger_map = project_danger_cells(
                env.state.board, env.state.bombs, env.state.flames
            )
            danger_flags = [
                bool(danger_map[a.position[0], a.position[1]]) if a.is_alive else None
                for a in env.state.agents
            ]

            # Query remote seats concurrently, local seats in-process
            remote_tasks = {
                sid: asyncio.create_task(self._query_remote(sid, env.state.step_count, obs[sid]))
                for sid in self._remote_seats
                if env.state.agents[sid].is_alive
            }

            seat_actions: list[SeatAction] = []
            for sid in range(4):
                if not env.state.agents[sid].is_alive:
                    seat_actions.append(
                        SeatAction(action=Action.Stop.value, radio=(0, 0) if is_radio else None)
                    )
                elif sid in remote_tasks:
                    seat_actions.append(await remote_tasks[sid])
                else:
                    seat_actions.append(
                        self._local_seats[sid].act(obs[sid], timeout_ms=self.timeout_ms)
                    )

            env_actions = [sa.to_env_action(is_radio=is_radio) for sa in seat_actions]
            raw_moves = [a[0] if isinstance(a, list) else a for a in env_actions]
            radio_msgs = [a[1:3] if isinstance(a, list) else None for a in env_actions]

            obs, rewards, done, info = env.step(env_actions)
            steps_log.append(
                {
                    "step": env.state.step_count,
                    "actions": raw_moves,
                    "radio": radio_msgs if is_radio else None,
                    "state_digest": env.state_digest(),
                    "latencies_ms": [round(sa.latency_ms, 3) for sa in seat_actions],
                    "timed_out": [bool(sa.timed_out) for sa in seat_actions],
                    "danger_flags": danger_flags,
                    "deaths": list(env.last_step_events),
                    "llm_usage": [None] * 4,
                }
            )

        mode_str = {
            GameType.FFA: "ffa",
            GameType.Team: "team",
            GameType.TeamRadio: "team_radio",
            GameType.OneVsOne: "one_vs_one",
        }[self.config.game_type]

        resolved_specs = [
            self._remote_names.get(i, self.seat_specs[i]) for i in range(4)
        ]
        game_log: dict[str, Any] = {
            "schema_version": "1.0",
            "config": {
                "mode": mode_str,
                "board_size": self.config.board_size,
                "max_steps": self.config.max_steps,
                "is_partially_observable": self.config.is_partially_observable,
                "agent_view_size": self.config.agent_view_size,
                "radio_vocab_size": self.config.radio_vocab_size,
                "radio_num_words": self.config.radio_num_words,
                **self.config.round_rule_fields(),
                "max_blast_strength": self.config.effective_max_blast_strength,
                "timeout_ms": self.timeout_ms,
            },
            "seats": resolved_specs,
            "seed": self.seed,
            "init_state": init_state_dict,
            "init_digest": init_digest,
            "steps": steps_log,
            "outcome": {
                "result": info["result"].name,
                "winners": [int(w) for w in info.get("winners", [])],
                "rewards": [int(r) for r in rewards],
                "total_steps": env.state.step_count,
            },
        }
        game_log["metrics"] = compute_game_metrics(game_log)

        over_msg = json.dumps(
            {
                "type": "game_over",
                "outcome": game_log["outcome"],
                "metrics": game_log["metrics"]["overall"],
            },
            separators=(",", ":"),
        )
        for ws in list(self._connections.values()):
            try:
                await ws.send(over_msg)
            except Exception:
                pass
        return game_log


async def run_remote_client(
    url: str,
    act_fn: Callable[[dict[str, Any]], int | tuple[int, tuple[int, int]]],
    *,
    seat_id: int | None = None,
    name: str = "remote-client",
) -> dict[str, Any]:
    """Connect to a MatchServer over WebSocket and play one episode."""
    connect_kwargs: dict[str, Any] = {}
    if url.startswith(("ws://127.0.0.1", "ws://localhost", "ws://[::1]")):
        connect_kwargs["proxy"] = None
    async with websockets.connect(url, **connect_kwargs) as ws:
        await ws.send(json.dumps({"type": "join", "seat_id": seat_id, "name": name}))
        join_ack = json.loads(await ws.recv())
        if join_ack.get("type") != "joined":
            raise RuntimeError(f"Unexpected join response: {join_ack}")

        async for raw in ws:
            msg = json.loads(raw)
            mtype = msg.get("type")
            if mtype == "act":
                obs = deserialize_obs(msg["obs"])
                res = act_fn(obs)
                if isinstance(res, (tuple, list)) and len(res) == 2 and isinstance(res[1], (tuple, list)):
                    move, radio = int(res[0]), list(res[1])
                else:
                    move, radio = int(res), None
                await ws.send(
                    json.dumps({"type": "action", "action": move, "radio": radio})
                )
            elif mtype == "game_over":
                return msg
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a WebSocket Pommerman match server.")
    parser.add_argument("--seats", default="remote,simple,simple,random")
    parser.add_argument("--mode", default="team", choices=["ffa", "team", "team_radio"])
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max-steps", type=int, default=800)
    parser.add_argument("--timeout-ms", type=int, default=500)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--out", help="Optional JSONL path to save the completed game log")
    args = parser.parse_args(argv)

    seat_specs = [s.strip() for s in args.seats.split(",") if s.strip()]
    config = PommermanConfig.from_mode(args.mode, max_steps=args.max_steps)

    async def _run() -> dict[str, Any]:
        server = MatchServer(
            seat_specs,
            config,
            seed=args.seed,
            timeout_ms=args.timeout_ms,
            host=args.host,
            port=args.port,
        )
        bound = await server.start()
        print(f"Pommerman MatchServer listening on ws://{args.host}:{bound}")
        try:
            return await server.run_match()
        finally:
            await server.close()

    game_log = asyncio.run(_run())
    if args.out:
        write_jsonl(args.out, [game_log])
    print("Match complete:", game_log["outcome"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
