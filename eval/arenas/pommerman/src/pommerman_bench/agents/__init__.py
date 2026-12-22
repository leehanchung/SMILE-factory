"""Rule-based anchor agents: SimpleAgent, RandomAgent, StopAgent."""
from __future__ import annotations

import random
from typing import Any

from ..core.constants import Action
from .simple import SimpleAgent


class RandomAgent:
    """Uniform random action anchor over {0..5}."""

    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed) if seed is not None else random

    def reset(self, seed: int | None = None) -> None:
        if seed is not None:
            self._rng = random.Random(seed)

    def act(self, obs: dict[str, Any]) -> int:
        return self._rng.randint(0, 5)


class StopAgent:
    """Static anchor that always plays Action.Stop (0)."""

    def reset(self, seed: int | None = None) -> None:
        pass

    def act(self, obs: dict[str, Any]) -> int:
        return Action.Stop.value


__all__ = ["RandomAgent", "SimpleAgent", "StopAgent"]
