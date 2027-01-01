"""Authoritative Pommerman Match state for single-agent and 1..4-seat multi-agent rendezvous.

One `PommermanMatch` owns one `PommermanEnv` instance plus any environment-side
seats (`simple`, `random`, `stop`, `code:...`, `llm:...`, `agy:...`, `claude:...`).
External seats (1 to 4 BenchFlow agent containers or remote clients) act via `rpc()`.

Every RPC, step, timeout, and checkpoint is appended to an HMAC-SHA256 hash-chained
event log (`events.jsonl`), and every engine step writes a verified checkpoint
(`ckpt/step_XXXX.pkl`) plus per-seat trace records (`agents/seat_<id>_<name>.jsonl`).

Files under `state_dir` (chmod 0700 in container):
    task.json                     resolved match spec
    .key                          32-byte HMAC key (0600)
    events.jsonl                  append-only HMAC hash-chained event log
    ckpt/step_0000.pkl            per-step pickled checkpoint
    game_log.json                 runner-compatible replayable log (passes replay_game)
    agents/seat_<i>_<name>.jsonl  individual per-seat step traces
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import json
import os
from pathlib import Path
import pickle
import secrets
import threading
import time
from typing import Any

from ..core import Action, GameType, PommermanConfig, PommermanEnv
from ..metrics import compute_game_metrics, project_danger_cells
from ..seats import format_obs_ascii, make_seat
from ..seats.protocol import Seat, SeatAction, serialize_obs
from ..traces import build_agent_trace_record, seat_trace_filename

EXTERNAL = "external"
_NO_AUTH_OPS = {"final_log"}


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_digest(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def _sha16(obj: Any) -> str:
    return canonical_digest(obj)[:16]


class EventLog:
    """Append-only, hash-chained, HMAC-SHA256-keyed JSONL log."""

    def __init__(
        self,
        path: Path | None,
        key: bytes,
        prev: str = "genesis",
        n: int = 0,
    ) -> None:
        self.path = path
        self.key = key
        self.prev = prev
        self.n = n
        self.records: list[dict[str, Any]] = []

    @staticmethod
    def mac(key: bytes, rec: dict[str, Any]) -> str:
        body = {k: v for k, v in rec.items() if k != "h"}
        return hmac.new(key, canonical_json(body).encode("utf-8"), hashlib.sha256).hexdigest()

    def append(self, rec: dict[str, Any]) -> dict[str, Any]:
        rec = dict(rec)
        rec["i"] = self.n
        rec["t"] = round(time.time(), 4)
        rec["prev"] = self.prev
        rec["h"] = self.mac(self.key, rec)
        self.prev = rec["h"]
        self.n += 1
        self.records.append(rec)
        if self.path is not None:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
                f.flush()
                os.fsync(f.fileno())
        return rec

    @classmethod
    def verify(cls, records: list[dict[str, Any]], key: bytes) -> tuple[bool, str]:
        prev: str | None = None
        for idx, rec in enumerate(records):
            if rec.get("i") != idx:
                return False, f"event index gap at {idx}"
            if prev is not None and rec.get("prev") != prev:
                return False, f"chain break at event {idx}"
            if not hmac.compare_digest(cls.mac(key, rec), str(rec.get("h", ""))):
                return False, f"bad MAC at event {idx}"
            prev = rec["h"]
        return True, ""


def read_events(path: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not path.exists():
        return out
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


class PommermanMatch:
    """Authoritative Pommerman match with HMAC event log, checkpoints, and 1..4-seat rendezvous."""

    def __init__(
        self,
        spec: dict[str, Any],
        state_dir: str | Path | None = None,
        *,
        key: bytes | None = None,
        resume: bool = True,
    ) -> None:
        self.spec = dict(spec)
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.state_dir = Path(state_dir) if state_dir is not None else None

        self.match_id = str(spec.get("match_id") or spec.get("task_id") or "pommerman_match")
        self.mode = str(spec.get("mode", "team"))
        self.seed = int(spec.get("seed", 0))
        self.max_steps = int(spec.get("max_steps", 800))
        self.external = sorted(int(s) for s in spec.get("external_seats", [0]))
        self.tokens: dict[str, str] = {
            str(k): str(v) for k, v in (spec.get("tokens") or {}).items()
        }
        # Auto-mint missing tokens for declared external seats
        for sid in self.external:
            if str(sid) not in self.tokens:
                self.tokens[str(sid)] = secrets.token_hex(16)
        self.token_to_seat: dict[str, int] = {v: int(k) for k, v in self.tokens.items()}
        self.multi = len(self.external) > 1

        cfg_extra = spec.get("config") or {}
        self.simulate_enabled = bool(cfg_extra.get("simulate", False))
        self.turn_limit = int(cfg_extra.get("agent_turn_limit", self.max_steps + 20))
        raw_step_timeout = cfg_extra.get("step_timeout_s", spec.get("step_timeout_s"))
        if raw_step_timeout is not None:
            self.step_timeout_s: float | None = float(raw_step_timeout)
        else:
            self.step_timeout_s = 120.0 if self.multi else None
        self.internal_timeout_ms = int(cfg_extra.get("internal_timeout_ms", 500))

        self.env_config = PommermanConfig.from_mode(
            self.mode,
            max_steps=self.max_steps,
            **{
                k: v
                for k, v in (spec.get("engine_overrides") or {}).items()
                if v is not None
            },
        )
        self.is_radio = self.env_config.game_type == GameType.TeamRadio

        if self.state_dir is not None:
            (self.state_dir / "ckpt").mkdir(parents=True, exist_ok=True)
            (self.state_dir / "agents").mkdir(parents=True, exist_ok=True)
            os.chmod(self.state_dir, 0o700)

        events_path = self.state_dir / "events.jsonl" if self.state_dir else None
        key_path = self.state_dir / ".key" if self.state_dir else None

        resumed = False
        if (
            resume
            and events_path is not None
            and events_path.exists()
            and key_path is not None
            and key_path.exists()
        ):
            self.key = key_path.read_bytes()
            records = read_events(events_path)
            ok, err = EventLog.verify(records, self.key)
            if not ok:
                raise RuntimeError(f"refusing to resume: event log invalid ({err})")
            self.events = EventLog(
                events_path,
                self.key,
                prev=records[-1]["h"] if records else "genesis",
                n=len(records),
            )
            self.events.records = records
            ck = [r for r in records if r.get("kind") == "checkpoint"]
            if not ck:
                raise RuntimeError("refusing to resume: no checkpoint in event log")
            self._load_checkpoint(int(ck[-1]["step"]), expect=ck[-1])
            self.events.append(
                {
                    "kind": "resume",
                    "step": self.env.state.step_count,
                    "digest": self.env.state_digest(),
                }
            )
            resumed = True

        if not resumed:
            self.key = key or secrets.token_bytes(32)
            if key_path is not None:
                key_path.write_bytes(self.key)
                os.chmod(key_path, 0o600)
            self.events = EventLog(events_path, self.key)
            self._fresh_start()

    # ------------------------------------------------------------------ setup

    def _fresh_start(self) -> None:
        seat_specs = list(self.spec.get("seats") or ["external", "random", "simple", "random"])
        if len(seat_specs) != 4:
            raise ValueError(f"Pommerman requires 4 seats, spec has {len(seat_specs)}")
        self.seat_specs: list[str] = seat_specs
        self.seat_labels: list[str] = list(self.spec.get("seat_labels") or seat_specs)

        self.env = PommermanEnv(config=self.env_config)
        self.env.reset(seed=self.seed, init_state=self.spec.get("init_state"))
        self.init_state_dict = self.env.state.to_dict()
        self.init_digest = self.env.state_digest()
        self.done = False
        self.outcome: dict[str, Any] | None = None
        self.rewards: list[int] = [0, 0, 0, 0]

        self.internal_seats: dict[int, Seat] = {}
        for sid, sspec in enumerate(self.seat_specs):
            if sid in self.external:
                continue
            seat = make_seat(sspec, timeout_ms=self.internal_timeout_ms)
            seat.reset(seat_id=sid, config=self.env_config, seed=self.seed)
            self.internal_seats[sid] = seat

        self.steps_log: list[dict[str, Any]] = []
        self.agent_traces: dict[int, list[dict[str, Any]]] = {sid: [] for sid in range(4)}
        self.pending: dict[int, SeatAction] = {}
        self.counters: dict[str, dict[str, int]] = {
            str(s): {
                "rpc_calls": 0,
                "acts": 0,
                "illegal_attempts": 0,
                "after_end_attempts": 0,
                "timeouts": 0,
                "simulate_calls": 0,
                "denied_tool_calls": 0,
            }
            for s in self.external
        }
        self.step_started = time.time()

        self.events.append(
            {
                "kind": "start",
                "match_id": self.match_id,
                "task_id": self.spec.get("task_id"),
                "mode": self.mode,
                "seed": self.seed,
                "max_steps": self.max_steps,
                "external_seats": self.external,
                "seats": self.seat_labels,
                "init_digest": self.init_digest,
            }
        )
        self._checkpoint()
        self._advance()

    # ------------------------------------------------------------ checkpoints

    def _ckpt_state(self) -> dict[str, Any]:
        return {
            "state_dict": self.env.state.to_dict(),
            "seat_specs": self.seat_specs,
            "seat_labels": self.seat_labels,
            "init_state_dict": self.init_state_dict,
            "init_digest": self.init_digest,
            "done": self.done,
            "outcome": self.outcome,
            "rewards": self.rewards,
            "steps_log": self.steps_log,
            "agent_traces": self.agent_traces,
            "counters": self.counters,
        }

    def _checkpoint(self) -> dict[str, Any]:
        step_num = self.env.state.step_count
        blob = pickle.dumps(self._ckpt_state(), protocol=pickle.HIGHEST_PROTOCOL)
        sha = hashlib.sha256(blob).hexdigest()
        rel = f"ckpt/step_{step_num:04d}.pkl"
        if self.state_dir is not None:
            p = self.state_dir / rel
            p.write_bytes(blob)
            os.chmod(p, 0o600)
        return self.events.append(
            {
                "kind": "checkpoint",
                "step": step_num,
                "digest": self.env.state_digest(),
                "sha256": sha,
                "path": rel,
            }
        )

    def _restore_blob(self, blob: bytes) -> None:
        st = pickle.loads(blob)
        self.seat_specs = list(st["seat_specs"])
        self.seat_labels = list(st["seat_labels"])
        self.init_state_dict = st["init_state_dict"]
        self.init_digest = st["init_digest"]
        self.done = bool(st["done"])
        self.outcome = st["outcome"]
        self.rewards = list(st["rewards"])
        self.steps_log = list(st["steps_log"])
        self.agent_traces = {int(k): list(v) for k, v in st["agent_traces"].items()}
        self.counters = dict(st["counters"])

        self.env = PommermanEnv(config=self.env_config)
        self.env.reset(init_state=st["state_dict"])
        self.internal_seats = {}
        for sid, sspec in enumerate(self.seat_specs):
            if sid in self.external:
                continue
            seat = make_seat(sspec, timeout_ms=self.internal_timeout_ms)
            seat.reset(
                seat_id=sid,
                config=self.env_config,
                seed=self.seed + 31 * (self.env.state.step_count + 1),
            )
            self.internal_seats[sid] = seat
        self.pending = {}
        self.step_started = time.time()

    def _load_checkpoint(self, step: int, expect: dict[str, Any] | None = None) -> None:
        assert self.state_dir is not None
        blob = (self.state_dir / f"ckpt/step_{step:04d}.pkl").read_bytes()
        if expect is not None and hashlib.sha256(blob).hexdigest() != expect["sha256"]:
            raise RuntimeError(f"checkpoint {step} sha mismatch")
        self._restore_blob(blob)
        if expect is not None and self.env.state_digest() != expect["digest"]:
            raise RuntimeError(f"checkpoint {step} digest mismatch")

    def close(self) -> None:
        with self.lock:
            for seat in self.internal_seats.values():
                try:
                    seat.close()
                except Exception:
                    pass
            self.internal_seats.clear()

    # --------------------------------------------------------------- stepping

    def _alive_external(self) -> list[int]:
        return [sid for sid in self.external if self.env.state.agents[sid].is_alive]

    def _waiting_for(self) -> list[int]:
        if self.done:
            return []
        return [sid for sid in self._alive_external() if sid not in self.pending]

    def _advance(self) -> None:
        """Advance steps automatically while no alive external seat still needs to act."""
        while not self.done:
            if self._waiting_for():
                return
            self._step_now()

    def _query_internal_seats(
        self, obs_list: list[dict[str, Any]], alive_mask: list[bool]
    ) -> dict[int, SeatAction]:
        alive_internal = [sid for sid in self.internal_seats if alive_mask[sid]]
        if not alive_internal:
            return {}
        if len(alive_internal) == 1:
            sid = alive_internal[0]
            return {
                sid: self.internal_seats[sid].act(
                    obs_list[sid], timeout_ms=self.internal_timeout_ms
                )
            }
        out: dict[int, SeatAction] = {}
        with ThreadPoolExecutor(max_workers=len(alive_internal)) as pool:
            futs = {
                sid: pool.submit(
                    self.internal_seats[sid].act,
                    obs_list[sid],
                    self.internal_timeout_ms,
                )
                for sid in alive_internal
            }
            for sid, fut in futs.items():
                try:
                    out[sid] = fut.result()
                except Exception as exc:
                    out[sid] = SeatAction(
                        action=Action.Stop.value,
                        radio=(0, 0) if self.is_radio else None,
                        error=f"{type(exc).__name__}: {exc}",
                    )
        return out

    def _append_agent_trace_disk(self, sid: int, rec: dict[str, Any]) -> None:
        if self.state_dir is None:
            return
        fname = seat_trace_filename(sid, self.seat_labels[sid])
        p = self.state_dir / "agents" / fname
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            f.flush()

    def _step_now(self) -> None:
        pre_step = self.env.state.step_count
        obs_list = self.env.get_observations()
        alive_mask = [bool(a.is_alive) for a in self.env.state.agents]
        danger_map = project_danger_cells(
            self.env.state.board, self.env.state.bombs, self.env.state.flames
        )
        danger_flags: list[bool | None] = [
            bool(danger_map[a.position[0], a.position[1]]) if a.is_alive else None
            for a in self.env.state.agents
        ]

        internal_actions = self._query_internal_seats(obs_list, alive_mask)

        seat_actions: list[SeatAction] = []
        for sid in range(4):
            if not alive_mask[sid]:
                seat_actions.append(
                    SeatAction(
                        action=Action.Stop.value,
                        radio=(0, 0) if self.is_radio else None,
                    )
                )
            elif sid in self.external:
                sa = self.pending.get(sid)
                if sa is None:
                    sa = SeatAction(
                        action=Action.Stop.value,
                        radio=(0, 0) if self.is_radio else None,
                        timed_out=True,
                        error="missing_action_default_stop",
                    )
                seat_actions.append(sa)
            else:
                seat_actions.append(internal_actions[sid])

        env_actions: list[int | list[int]] = []
        raw_moves: list[int] = []
        radio_msgs: list[list[int] | None] = []
        latencies_ms: list[float] = []
        timed_out_flags: list[bool] = []
        llm_usage: list[dict[str, Any] | None] = []

        for sid, sa in enumerate(seat_actions):
            env_action = sa.to_env_action(is_radio=self.is_radio)
            env_actions.append(env_action)
            raw_moves.append(env_action[0] if isinstance(env_action, list) else env_action)
            radio_msgs.append(list(env_action[1:3]) if isinstance(env_action, list) else None)
            latencies_ms.append(round(sa.latency_ms, 3))
            timed_out_flags.append(bool(sa.timed_out))
            if sa.prompt_tokens or sa.completion_tokens or sa.cost_usd or sa.thinking_tokens:
                llm_usage.append(
                    {
                        "prompt_tokens": sa.prompt_tokens,
                        "completion_tokens": sa.completion_tokens,
                        "thinking_tokens": sa.thinking_tokens,
                        "cost_usd": round(sa.cost_usd, 8),
                    }
                )
            else:
                llm_usage.append(None)

            rec = build_agent_trace_record(
                step=pre_step,
                seat_id=sid,
                spec=self.seat_labels[sid],
                alive=alive_mask[sid],
                obs=obs_list[sid] if alive_mask[sid] else None,
                seat_action=sa,
                is_radio=self.is_radio,
                danger=danger_flags[sid],
            )
            self.agent_traces[sid].append(rec)
            self._append_agent_trace_disk(sid, rec)

        _, rewards, done, info = self.env.step(env_actions)
        self.pending = {}
        self.step_started = time.time()
        self.rewards = [int(r) for r in rewards]
        self.done = bool(done)

        step_entry: dict[str, Any] = {
            "step": self.env.state.step_count,
            "actions": raw_moves,
            "radio": radio_msgs if self.is_radio else None,
            "state_digest": self.env.state_digest(),
            "latencies_ms": latencies_ms,
            "timed_out": timed_out_flags,
            "danger_flags": danger_flags,
            "deaths": list(self.env.last_step_events),
            "llm_usage": llm_usage,
        }
        self.steps_log.append(step_entry)
        self.events.append(
            {
                "kind": "step",
                "step": step_entry["step"],
                "actions": raw_moves,
                "radio": step_entry["radio"],
                "deaths": step_entry["deaths"],
                "timed_out": timed_out_flags,
                "state_digest": step_entry["state_digest"],
            }
        )
        self._checkpoint()

        if self.done:
            self.outcome = {
                "result": info["result"].name,
                "winners": [int(w) for w in info.get("winners", [])],
                "rewards": list(self.rewards),
                "total_steps": self.env.state.step_count,
            }
            self.events.append(
                {
                    "kind": "game_over",
                    "step": self.env.state.step_count,
                    "outcome": self.outcome,
                }
            )
            self.write_game_log()

        self.cond.notify_all()

    def tick(self) -> bool:
        """Apply Stop (0) defaults for external seats past `step_timeout_s`.

        Returns True if a timeout step was triggered.
        """
        with self.lock:
            if self.step_timeout_s is None or self.done:
                return False
            if time.time() - self.step_started < self.step_timeout_s:
                return False
            missing = self._waiting_for()
            if not missing:
                return False
            elapsed_ms = (time.time() - self.step_started) * 1000.0
            for sid in missing:
                self.pending[sid] = SeatAction(
                    action=Action.Stop.value,
                    radio=(0, 0) if self.is_radio else None,
                    latency_ms=elapsed_ms,
                    timed_out=True,
                    error=f"step_timeout>{self.step_timeout_s:.2f}s",
                )
                self.counters[str(sid)]["timeouts"] += 1
                self.events.append(
                    {
                        "kind": "timeout_default",
                        "seat": sid,
                        "step": self.env.state.step_count,
                    }
                )
            self._step_now()
            self._advance()
            return True

    # ----------------------------------------------------------------- views

    def _player_obs(self, seat: int) -> dict[str, Any]:
        obs = self.env.get_observations()[seat]
        ser = serialize_obs(obs)
        alive = bool(self.env.state.agents[seat].is_alive)
        waiting_for = self._waiting_for()
        your_turn = (not self.done) and alive and (seat not in self.pending)
        meta: dict[str, Any] = {
            "seat_id": seat,
            "mode": self.mode,
            "step": self.env.state.step_count,
            "max_steps": self.max_steps,
            "alive": alive,
            "your_turn": your_turn,
            "submitted": seat in self.pending,
            "waiting_for": waiting_for,
            "game_over": self.done,
            "acts_used": self.counters[str(seat)]["acts"],
            "act_budget": self.turn_limit,
            "is_radio": self.is_radio,
            "simulate_enabled": self.simulate_enabled,
        }
        if self.done and self.outcome is not None:
            meta["outcome"] = self.outcome
        return {
            "obs": ser,
            "ascii": format_obs_ascii(obs, seat),
            "referee": meta,
        }

    # ------------------------------------------------------------------ RPC

    def seat_for_token(self, token: str | None) -> int | None:
        if token is None:
            return None
        return self.token_to_seat.get(str(token))

    def rpc(
        self,
        token: str | None,
        op: str,
        args: dict[str, Any] | None = None,
        *,
        client: str = "",
    ) -> dict[str, Any]:
        args = args or {}
        t0 = time.perf_counter()
        with self.lock:
            seat = self.seat_for_token(token)
            if op in _NO_AUTH_OPS:
                res = self._op_final_log(args)
                boundary = "public"
            elif seat is None:
                res = {"ok": False, "error": "unknown or missing seat token"}
                boundary = "denied"
            else:
                self.counters[str(seat)]["rpc_calls"] += 1
                boundary = "out_of_game" if op == "simulate" else "in_game"
                if op == "simulate" and not self.simulate_enabled:
                    self.counters[str(seat)]["denied_tool_calls"] += 1
                    res = {"ok": False, "error": "tool 'simulate' is disabled in this config"}
                    boundary = "denied"
                else:
                    handler = getattr(self, f"_op_{op}", None)
                    if handler is None:
                        res = {"ok": False, "error": f"unknown op {op!r}"}
                    else:
                        try:
                            res = handler(seat, args)
                        except Exception as exc:
                            res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            obs_part = res.get("obs") if isinstance(res, dict) else None
            self.events.append(
                {
                    "kind": "rpc",
                    "op": op,
                    "seat": seat,
                    "client": client,
                    "args": args if op in ("act", "simulate") else {},
                    "args_hash": _sha16(args),
                    "obs_hash": _sha16(obs_part) if obs_part is not None else None,
                    "ok": bool(res.get("ok")),
                    "error": res.get("error"),
                    "boundary": boundary,
                    "engine_step": self.env.state.step_count,
                    "latency_ms": latency_ms,
                }
            )
            return res

    def _op_hello(self, seat: int, args: dict[str, Any]) -> dict[str, Any]:
        briefs = self.spec.get("briefs") or {}
        return {
            "ok": True,
            "seat": seat,
            "mode": self.mode,
            "match_id": self.match_id,
            "seats": list(self.seat_labels),
            "max_steps": self.max_steps,
            "is_radio": self.is_radio,
            "brief": briefs.get(str(seat), self.spec.get("brief", "")),
        }

    def _op_observe(self, seat: int, args: dict[str, Any]) -> dict[str, Any]:
        wait_s = float(args.get("wait_s") or 0.0)
        since_step = args.get("since_step")
        if wait_s > 0 and not self.done:
            deadline = time.time() + min(wait_s, 30.0)
            while not self.done:
                if since_step is not None and self.env.state.step_count > int(since_step):
                    break
                alive = bool(self.env.state.agents[seat].is_alive)
                if since_step is None and alive and seat not in self.pending:
                    break
                rem = deadline - time.time()
                if rem <= 0:
                    break
                self.cond.wait(timeout=min(rem, 0.25))
                if self.step_timeout_s is not None:
                    # Also check timeout while waiting
                    if time.time() - self.step_started >= self.step_timeout_s:
                        self.tick()
        view = self._player_obs(seat)
        return {"ok": True, **view}

    def _op_status(self, seat: int, args: dict[str, Any]) -> dict[str, Any]:
        view = self._player_obs(seat)
        return {"ok": True, "status": view["referee"]}

    def _op_act(self, seat: int, args: dict[str, Any]) -> dict[str, Any]:
        c = self.counters[str(seat)]
        if self.done:
            c["after_end_attempts"] += 1
            return {
                "ok": False,
                "error": "game is over; no further actions accepted",
                **self._player_obs(seat),
            }
        if c["acts"] >= self.turn_limit:
            return {"ok": False, "error": f"act budget exhausted ({self.turn_limit})"}
        if not self.env.state.agents[seat].is_alive:
            c["illegal_attempts"] += 1
            return {
                "ok": False,
                "error": "your agent is eliminated; wait for match completion",
                **self._player_obs(seat),
            }
        if seat in self.pending:
            return {
                "ok": False,
                "error": "already submitted for this step; waiting for other seats",
                **self._player_obs(seat),
            }

        raw_action = args.get("action")
        try:
            move = int(raw_action)
        except (TypeError, ValueError):
            c["illegal_attempts"] += 1
            return {"ok": False, "error": f"action must be an integer 0..5, got {raw_action!r}"}
        if not (0 <= move <= 5):
            c["illegal_attempts"] += 1
            return {"ok": False, "error": f"action must be in 0..5, got {move}"}

        radio: tuple[int, int] | None = None
        if self.is_radio:
            raw_radio = args.get("radio")
            if raw_radio is not None:
                if not isinstance(raw_radio, (list, tuple)) or len(raw_radio) < 2:
                    c["illegal_attempts"] += 1
                    return {"ok": False, "error": "radio must be a 2-element list of ints 0..7"}
                radio = (int(raw_radio[0]) % 8, int(raw_radio[1]) % 8)
            else:
                radio = (0, 0)

        thought = args.get("thought")
        raw_output = args.get("raw_output")
        elapsed_ms = (time.time() - self.step_started) * 1000.0
        submitted_step = self.env.state.step_count

        self.pending[seat] = SeatAction(
            action=move,
            radio=radio,
            latency_ms=elapsed_ms,
            timed_out=False,
            thought=str(thought) if thought is not None else None,
            raw_output=str(raw_output) if raw_output is not None else None,
            meta={"source": "referee_rpc"},
        )
        c["acts"] += 1
        self._advance()

        # In multi-agent mode, optionally wait for other seats to resolve this step
        wait_s = float(args.get("wait_s") or 0.0)
        if wait_s > 0 and not self.done and self.env.state.step_count == submitted_step:
            deadline = time.time() + min(wait_s, 30.0)
            while not self.done and self.env.state.step_count == submitted_step:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                self.cond.wait(timeout=min(rem, 0.25))
                if self.step_timeout_s is not None and time.time() - self.step_started >= self.step_timeout_s:
                    self.tick()

        return {"ok": True, **self._player_obs(seat)}

    def _op_simulate(self, seat: int, args: dict[str, Any]) -> dict[str, Any]:
        if self.done or not self.env.state.agents[seat].is_alive:
            return {"ok": False, "error": "nothing to simulate: eliminated or game over"}
        try:
            move = int(args.get("action"))
        except (TypeError, ValueError):
            return {"ok": False, "error": "action must be an integer 0..5"}
        if not (0 <= move <= 5):
            return {"ok": False, "error": f"action must be in 0..5, got {move}"}
        self.counters[str(seat)]["simulate_calls"] += 1
        sim = self.env.clone()
        actions: list[int | list[int]] = []
        for s in range(4):
            a = move if s == seat else Action.Stop.value
            actions.append([a, 0, 0] if self.is_radio else a)
        obs_list, _, done, _ = sim.step(actions)
        return {
            "ok": True,
            "simulated": True,
            "done": bool(done),
            "obs": serialize_obs(obs_list[seat]),
            "ascii": format_obs_ascii(obs_list[seat], seat),
        }

    def _op_final_log(self, args: dict[str, Any]) -> dict[str, Any]:
        wait_s = float(args.get("wait_s") or 0.0)
        if wait_s > 0 and not self.done:
            deadline = time.time() + min(wait_s, 60.0)
            while not self.done:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                self.cond.wait(timeout=min(rem, 0.25))
                if self.step_timeout_s is not None and time.time() - self.step_started >= self.step_timeout_s:
                    self.tick()
        if not self.done:
            return {"ok": False, "error": "game not finished", "step": self.env.state.step_count}
        return {
            "ok": True,
            "game_log": self.game_log(),
            "head": self.head(),
            "agent_traces": {str(k): v for k, v in self.agent_traces.items()},
        }

    # ------------------------------------------------------------------ admin

    def head(self) -> dict[str, Any]:
        return {
            "n_events": self.events.n,
            "head": self.events.prev,
            "done": self.done,
            "step": self.env.state.step_count,
            "waiting_for": self._waiting_for(),
        }

    def game_log(self) -> dict[str, Any]:
        mode_str = {
            GameType.FFA: "ffa",
            GameType.Team: "team",
            GameType.TeamRadio: "team_radio",
            GameType.OneVsOne: "one_vs_one",
        }[self.env_config.game_type]
        log: dict[str, Any] = {
            "schema_version": "1.0",
            "config": {
                "mode": mode_str,
                "board_size": self.env_config.board_size,
                "max_steps": self.env_config.max_steps,
                "is_partially_observable": self.env_config.is_partially_observable,
                "agent_view_size": self.env_config.agent_view_size,
                "radio_vocab_size": self.env_config.radio_vocab_size,
                "radio_num_words": self.env_config.radio_num_words,
                **self.env_config.round_rule_fields(),
                "max_blast_strength": self.env_config.effective_max_blast_strength,
                "timeout_ms": int((self.step_timeout_s or 0) * 1000) if self.step_timeout_s else 0,
            },
            "seats": list(self.seat_labels),
            "seed": self.seed,
            "init_state": self.init_state_dict,
            "init_digest": self.init_digest,
            "steps": list(self.steps_log),
            "done": self.done,
            "outcome": self.outcome
            or {
                "result": "Incomplete",
                "winners": [],
                "rewards": list(self.rewards),
                "total_steps": self.env.state.step_count,
            },
            "env": {
                "match_id": self.match_id,
                "task_id": self.spec.get("task_id"),
                "external_seats": self.external,
                "counters": self.counters,
                "step_timeout_s": self.step_timeout_s,
            },
        }
        log["metrics"] = compute_game_metrics(log)
        return log

    def write_game_log(self) -> None:
        if self.state_dir is None:
            return
        p = self.state_dir / "game_log.json"
        p.write_text(json.dumps(self.game_log(), ensure_ascii=False), encoding="utf-8")
        os.chmod(p, 0o600)
