"""Optional arcade round rules: a round clock plus a "Hurry Up!" arena collapse.

Not part of upstream Pommerman. Disabled unless `PommermanConfig.hurry_up_step`
is set, so classic FFA / Team / TeamRadio games (and oracle parity) are unchanged.

Rules when enabled:
  - The round lasts `max_steps` steps, shown as a `round_seconds` clock
    (default 2:00 over 240 steps, so one step is half a second).
  - At `hurry_up_step` (default 3/4 of the round, i.e. 1:30 elapsed / 0:30 left)
    "Hurry Up!" starts: rigid walls drop one tile at a time in a clockwise spiral
    from the outer edge inward, closing `hurry_up_rings` rings by the end of the
    round. The drop schedule is fixed and public, so agents can plan around it.
  - A dropping wall crushes whatever is on its tile: an agent there dies
    (death cause "crushed"); a bomb there is removed and its ammo returned;
    flames, wood, power-ups and hidden items there are destroyed.
  - If more than one side is still alive when the clock hits 0:00, the round
    is a draw (the existing max-steps tie rule).
"""
from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING, Any

from . import constants

if TYPE_CHECKING:
    from .forward_model import GameState

DEFAULT_ROUND_SECONDS = 120.0
DEFAULT_ROUND_STEPS = 240
DEFAULT_HURRY_UP_FRACTION = 0.75
DEFAULT_HURRY_UP_RINGS = 3
COLLAPSE_PREVIEW = 8


def ring_spiral(board_size: int, rings: int) -> list[tuple[int, int]]:
    """Tiles of the outer `rings` rings, clockwise from each ring's top-left corner."""
    order: list[tuple[int, int]] = []
    for k in range(rings):
        lo, hi = k, board_size - 1 - k
        if lo > hi:
            break
        if lo == hi:
            order.append((lo, lo))
            break
        order += [(lo, c) for c in range(lo, hi)]  # top row, left -> right
        order += [(r, hi) for r in range(lo, hi)]  # right column, top -> bottom
        order += [(hi, c) for c in range(hi, lo, -1)]  # bottom row, right -> left
        order += [(r, lo) for r in range(hi, lo, -1)]  # left column, bottom -> top
    return order


@lru_cache(maxsize=64)
def collapse_schedule(
    board_size: int, hurry_up_step: int, max_steps: int, rings: int
) -> tuple[tuple[int, int, int], ...]:
    """(step, row, col) for every dropping wall, spread evenly over the Hurry Up window."""
    tiles = ring_spiral(board_size, rings)
    window = max(1, max_steps - hurry_up_step)
    n = len(tiles)
    return tuple(
        (hurry_up_step + 1 + (i * window) // n, r, c) for i, (r, c) in enumerate(tiles)
    )


def is_enabled(state: GameState) -> bool:
    return state.hurry_up_step is not None


def apply_collapse(state: GameState, step_events: list[dict[str, Any]] | None = None) -> None:
    """Drop the walls scheduled for `state.step_count`, crushing whatever is underneath."""
    if state.hurry_up_step is None or state.step_count <= state.hurry_up_step:
        return
    schedule = collapse_schedule(
        state.board_size, state.hurry_up_step, state.max_steps, state.hurry_up_rings
    )
    rigid = constants.Item.Rigid.value
    for step, r, c in schedule:
        if step != state.step_count:
            continue
        pos = (r, c)
        for agent in state.agents:
            if agent.is_alive and tuple(agent.position) == pos:
                agent.die()
                if step_events is not None:
                    step_events.append(
                        {
                            "type": "death",
                            "agent_id": agent.agent_id,
                            "position": [r, c],
                            "cause": "crushed",
                            "killer_ids": [],
                            "walked_into_flame": False,
                        }
                    )
        kept_bombs = []
        for bomb in state.bombs:
            if tuple(bomb.position) == pos:
                bomb.bomber.incr_ammo()
            else:
                kept_bombs.append(bomb)
        state.bombs = kept_bombs
        state.flames = [f for f in state.flames if tuple(f.position) != pos]
        state.items.pop(pos, None)
        state.board[r, c] = rigid


def round_fields(state: GameState) -> dict[str, Any]:
    """Extra observation keys describing the round clock and upcoming wall drops."""
    step = state.step_count
    seconds = state.round_seconds or DEFAULT_ROUND_SECONDS
    remaining = max(0, state.max_steps - step)
    schedule = collapse_schedule(
        state.board_size, state.hurry_up_step, state.max_steps, state.hurry_up_rings
    )
    upcoming = [[r, c, s - step] for s, r, c in schedule if s > step][:COLLAPSE_PREVIEW]
    return {
        "steps_left": remaining,
        "time_left_s": round(seconds * remaining / max(1, state.max_steps), 1),
        "hurry_up": step >= state.hurry_up_step,
        "hurry_up_in": max(0, state.hurry_up_step - step),
        "collapse_next": upcoming,
    }


def annotate_observations(observations: list[dict[str, Any]], state: GameState) -> None:
    if state.hurry_up_step is None:
        return
    extra = round_fields(state)
    for obs in observations:
        obs.update({k: (list(v) if isinstance(v, list) else v) for k, v in extra.items()})


def format_clock(time_left_s: float) -> str:
    total = max(0, round(time_left_s))
    return f"{total // 60}:{total % 60:02d}"
