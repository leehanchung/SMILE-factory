"""In-process seats for rule-based anchors (simple, random, stop)."""
from __future__ import annotations

import time
from typing import Any

from ..agents import RandomAgent, SimpleAgent, StopAgent
from ..core.constants import Action
from ..core.env import PommermanConfig
from .protocol import Seat, SeatAction


class LocalAgentSeat(Seat):
    """Wraps a local Python anchor agent under the unified Seat protocol."""

    def __init__(self, kind: str, seed: int | None = None) -> None:
        self.kind = kind.lower()
        self.spec = self.kind
        self._base_seed = seed
        if self.kind == "simple":
            self._agent = SimpleAgent(seed=seed)
        elif self.kind == "random":
            self._agent = RandomAgent(seed=seed)
        elif self.kind == "stop":
            self._agent = StopAgent()
        else:
            raise ValueError(f"Unknown local agent kind: {kind!r}")

    def reset(
        self,
        seat_id: int,
        config: PommermanConfig,
        seed: int | None = None,
    ) -> None:
        eff_seed = seed if seed is not None else self._base_seed
        if eff_seed is not None:
            eff_seed = eff_seed * 31 + seat_id
        self._agent.reset(seed=eff_seed)

    def act(self, obs: dict[str, Any], timeout_ms: int | None = None) -> SeatAction:
        t0 = time.perf_counter()
        raw = self._agent.act(obs)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        move = int(raw) if 0 <= int(raw) <= 5 else Action.Stop.value
        timed_out = timeout_ms is not None and elapsed_ms > timeout_ms
        if timed_out:
            move = Action.Stop.value
        return SeatAction(action=move, latency_ms=elapsed_ms, timed_out=timed_out)
