"""Subprocess-isolated seat for code:<path.py> policies with real wall-clock timeout."""
from __future__ import annotations

import json
from pathlib import Path
import selectors
import subprocess
import sys
import time
from typing import Any

from ..core.constants import Action
from ..core.env import PommermanConfig
from .protocol import Seat, SeatAction, make_act_request, parse_act_response


class CodeSeat(Seat):
    """Runs a Python module exposing `act(obs) -> int` in a persistent subprocess.

    Enforces a measured wall-clock budget (`timeout_ms`, default 100 ms) using
    non-blocking I/O selection — never a sleep. A late move plays Stop (0) and
    recycles the subprocess so subsequent turns stay synchronized.
    """

    def __init__(
        self,
        module_path: str | Path,
        timeout_ms: int = 100,
        startup_timeout_s: float = 5.0,
    ) -> None:
        self.module_path = str(Path(module_path).resolve())
        self.spec = f"code:{module_path}"
        self.default_timeout_ms = int(timeout_ms)
        self.startup_timeout_s = float(startup_timeout_s)
        self._proc: subprocess.Popen[str] | None = None
        self._selector: selectors.DefaultSelector | None = None
        self._seat_id: int = 0
        self._seed: int | None = None

    def _start_worker(self) -> None:
        self._stop_worker()
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "pommerman_bench.seats._code_worker", self.module_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        assert self._proc.stdout is not None
        self._selector = selectors.DefaultSelector()
        self._selector.register(self._proc.stdout, selectors.EVENT_READ)

        ready_line = self._readline_with_timeout(self.startup_timeout_s)
        if ready_line is None:
            stderr_out = ""
            if self._proc.poll() is not None and self._proc.stderr is not None:
                stderr_out = self._proc.stderr.read().strip()
            self._stop_worker()
            raise RuntimeError(
                f"CodeSeat worker failed to start for {self.module_path}: {stderr_out}"
            )
        msg = json.loads(ready_line)
        if msg.get("type") != "ready":
            self._stop_worker()
            raise RuntimeError(f"Unexpected worker handshake: {msg!r}")

    def _stop_worker(self) -> None:
        if self._selector is not None:
            try:
                self._selector.close()
            except Exception:
                pass
            self._selector = None
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                self._proc.terminate()
                self._proc.wait(timeout=0.5)
            except Exception:
                try:
                    self._proc.kill()
                    self._proc.wait(timeout=0.5)
                except Exception:
                    pass
            self._proc = None

    def _readline_with_timeout(self, timeout_s: float) -> str | None:
        if self._proc is None or self._proc.stdout is None or self._selector is None:
            return None
        deadline = time.perf_counter() + timeout_s
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return None
            events = self._selector.select(timeout=remaining)
            if not events:
                return None
            line = self._proc.stdout.readline()
            if not line:
                return None
            return line

    def reset(
        self,
        seat_id: int,
        config: PommermanConfig,
        seed: int | None = None,
    ) -> None:
        self._seat_id = seat_id
        self._seed = seed
        if self._proc is None or self._proc.poll() is not None:
            self._start_worker()
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(
            json.dumps({"type": "reset", "seat_id": seat_id, "seed": seed}) + "\n"
        )
        self._proc.stdin.flush()
        ack = self._readline_with_timeout(self.startup_timeout_s)
        if ack is None:
            self._start_worker()

    def act(self, obs: dict[str, Any], timeout_ms: int | None = None) -> SeatAction:
        budget_ms = self.default_timeout_ms if timeout_ms is None else int(timeout_ms)
        if self._proc is None or self._proc.poll() is not None:
            self._start_worker()
        assert self._proc is not None and self._proc.stdin is not None

        req = make_act_request(
            seat_id=self._seat_id,
            step=int(obs.get("step_count", 0)),
            obs=obs,
            timeout_ms=budget_ms,
        )
        payload = json.dumps(req, separators=(",", ":")) + "\n"

        t0 = time.perf_counter()
        try:
            self._proc.stdin.write(payload)
            self._proc.stdin.flush()
        except BrokenPipeError:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self._stop_worker()
            return SeatAction(
                action=Action.Stop.value,
                latency_ms=elapsed_ms,
                timed_out=False,
                error="worker_broken_pipe",
            )

        line = self._readline_with_timeout(budget_ms / 1000.0)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        if line is None:
            # Exceeded wall-clock budget -> play Stop and recycle worker cleanly
            self._stop_worker()
            return SeatAction(
                action=Action.Stop.value,
                latency_ms=elapsed_ms,
                timed_out=True,
                error=f"timeout>{budget_ms}ms",
            )

        msg = json.loads(line)
        move, radio, _ = parse_act_response(msg)
        return SeatAction(
            action=move,
            radio=radio,
            latency_ms=elapsed_ms,
            timed_out=False,
            error=msg.get("error"),
        )

    def close(self) -> None:
        self._stop_worker()
