"""Pommerman bench v0: faithful gym-free engine, seats, metrics, ratings, and server."""
from __future__ import annotations

from .core import (
    Action,
    Bomb,
    Bomber,
    Flame,
    ForwardModel,
    GameState,
    GameType,
    Item,
    PommermanConfig,
    PommermanEnv,
    Result,
    forward,
)


def __getattr__(name: str):
    if name == "PommermanParallelEnv":
        from .pettingzoo_env import PommermanParallelEnv

        return PommermanParallelEnv
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "Action",
    "Bomb",
    "Bomber",
    "Flame",
    "ForwardModel",
    "GameState",
    "GameType",
    "Item",
    "PommermanConfig",
    "PommermanEnv",
    "PommermanParallelEnv",
    "Result",
    "forward",
]
