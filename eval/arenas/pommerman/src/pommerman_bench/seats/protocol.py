"""Serializable seat protocol shared by local, subprocess, LLM, and WebSocket seats.

Wire protocol (JSON):
  Server -> Seat:
      {"type": "act", "seat_id": 0, "step": 12, "timeout_ms": 100, "obs": {...}}
  Seat -> Server:
      {"type": "action", "action": 4, "radio": [0, 0] | null, "meta": {...}}
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

import numpy as np

from ..core.constants import Action, Item
from ..core.env import PommermanConfig


@dataclass
class SeatAction:
    """Result of one seat's decision for a single turn."""

    action: int
    radio: tuple[int, int] | None = None
    latency_ms: float = 0.0
    timed_out: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    error: str | None = None
    raw_output: str | None = None
    thought: str | None = None
    prompt: str | None = None
    system_prompt: str | None = None
    retries: list[dict[str, Any]] | None = None
    meta: dict[str, Any] | None = None

    def to_env_action(self, is_radio: bool) -> int | list[int]:
        move = int(self.action) if 0 <= int(self.action) <= 5 else Action.Stop.value
        if is_radio:
            w0, w1 = self.radio if self.radio is not None else (0, 0)
            return [move, int(w0) % 8, int(w1) % 8]
        return move


# Live play runs every model seat at its lowest reasoning effort: one move per call,
# so latency and cost matter far more than deliberation depth.
DEFAULT_LIVE_EFFORT = "low"


def serialize_obs(obs: dict[str, Any]) -> dict[str, Any]:
    """Convert an engine observation dict into pure JSON-serializable primitives."""
    teammate = obs["teammate"]
    teammate_val = teammate.value if isinstance(teammate, Item) else int(teammate)
    enemies = [
        e.value if isinstance(e, Item) else int(e)
        for e in obs["enemies"]
    ]
    out: dict[str, Any] = {
        "alive": [int(x) for x in obs["alive"]],
        "board": np.asarray(obs["board"], dtype=int).tolist(),
        "bomb_blast_strength": np.asarray(obs["bomb_blast_strength"], dtype=int).tolist(),
        "bomb_life": np.asarray(obs["bomb_life"], dtype=int).tolist(),
        "bomb_moving_direction": np.asarray(obs["bomb_moving_direction"], dtype=int).tolist(),
        "flame_life": np.asarray(obs["flame_life"], dtype=int).tolist(),
        "position": [int(obs["position"][0]), int(obs["position"][1])],
        "ammo": int(obs["ammo"]),
        "blast_strength": int(obs["blast_strength"]),
        "can_kick": bool(obs["can_kick"]),
        "teammate": teammate_val,
        "enemies": enemies,
        "step_count": int(obs.get("step_count", 0)),
        "game_type": int(obs.get("game_type", 2)),
    }
    if "message" in obs:
        out["message"] = [int(m) for m in obs["message"]]
    _copy_round_fields(obs, out)
    return out


_ROUND_KEYS = ("steps_left", "time_left_s", "hurry_up", "hurry_up_in")


def _copy_round_fields(src: dict[str, Any], dst: dict[str, Any]) -> None:
    """Pass arcade round-rule keys (clock + collapse preview) through unchanged."""
    for key in _ROUND_KEYS:
        if key in src:
            dst[key] = src[key]
    if "collapse_next" in src:
        dst["collapse_next"] = [[int(v) for v in t] for t in src["collapse_next"]]


def deserialize_obs(data: dict[str, Any]) -> dict[str, Any]:
    """Reconstruct an engine-style observation dict (numpy arrays + Item enums) from JSON."""
    out: dict[str, Any] = {
        "alive": [int(x) for x in data["alive"]],
        "board": np.array(data["board"], dtype=np.uint8),
        "bomb_blast_strength": np.array(data["bomb_blast_strength"], dtype=np.float64),
        "bomb_life": np.array(data["bomb_life"], dtype=np.float64),
        "bomb_moving_direction": np.array(data["bomb_moving_direction"], dtype=np.float64),
        "flame_life": np.array(data["flame_life"], dtype=np.float64),
        "position": (int(data["position"][0]), int(data["position"][1])),
        "ammo": int(data["ammo"]),
        "blast_strength": int(data["blast_strength"]),
        "can_kick": bool(data["can_kick"]),
        "teammate": Item(int(data["teammate"])),
        "enemies": [Item(int(e)) for e in data["enemies"]],
        "step_count": int(data.get("step_count", 0)),
        "game_type": int(data.get("game_type", 2)),
    }
    if "message" in data:
        out["message"] = tuple(int(m) for m in data["message"])
    _copy_round_fields(data, out)
    return out


def make_act_request(
    seat_id: int,
    step: int,
    obs: dict[str, Any],
    timeout_ms: int,
) -> dict[str, Any]:
    """Build the JSON wire payload sent from match server to a seat."""
    return {
        "type": "act",
        "seat_id": int(seat_id),
        "step": int(step),
        "timeout_ms": int(timeout_ms),
        "obs": serialize_obs(obs),
    }


def parse_act_response(payload: dict[str, Any]) -> tuple[int, tuple[int, int] | None, dict[str, Any]]:
    """Parse a JSON wire response from a seat into (action, radio, meta)."""
    raw_action = payload.get("action", Action.Stop.value)
    radio_raw = payload.get("radio")
    if isinstance(raw_action, (list, tuple)) and len(raw_action) >= 1:
        move = int(raw_action[0])
        if radio_raw is None and len(raw_action) >= 3:
            radio_raw = [raw_action[1], raw_action[2]]
    else:
        move = int(raw_action)

    if not (0 <= move <= 5):
        move = Action.Stop.value

    radio: tuple[int, int] | None = None
    if radio_raw is not None and len(radio_raw) >= 2:
        radio = (int(radio_raw[0]) % 8, int(radio_raw[1]) % 8)

    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return move, radio, meta


class Seat(ABC):
    """Unified interface for all Pommerman seat types."""

    spec: str = "seat"

    @abstractmethod
    def reset(
        self,
        seat_id: int,
        config: PommermanConfig,
        seed: int | None = None,
    ) -> None:
        """Prepare the seat for a new episode."""

    @abstractmethod
    def act(self, obs: dict[str, Any], timeout_ms: int | None = None) -> SeatAction:
        """Choose an action (and optional radio words) for the current turn."""

    def close(self) -> None:
        """Release resources (subprocesses, sockets, etc.)."""
