"""Unit tests for core planning probes: danger-cell occupancy and self-kill rate."""
from __future__ import annotations

import numpy as np

from pommerman_bench.core import Action, Bomb, Bomber, Flame, GameType, Item, PommermanConfig, PommermanEnv
from pommerman_bench.metrics import (
    compute_game_metrics,
    project_danger_cells,
    project_danger_map_with_timers,
)
from pommerman_bench.runner import run_match
from pommerman_bench.seats.protocol import Seat, SeatAction


class ScriptedSeat(Seat):
    def __init__(self, actions: list[int], spec: str = "scripted") -> None:
        self._actions = list(actions)
        self._idx = 0
        self.spec = spec

    def reset(self, seat_id: int, config: PommermanConfig, seed: int | None = None) -> None:
        self._idx = 0

    def act(self, obs: dict, timeout_ms: int | None = None) -> SeatAction:
        act = self._actions[self._idx] if self._idx < len(self._actions) else Action.Stop.value
        self._idx += 1
        return SeatAction(action=act)


def test_danger_projection_wall_occlusion_and_chains() -> None:
    """Hand-built board verifying rigid occlusion, wood stop, and chain detonation."""
    board = np.zeros((11, 11), dtype=np.uint8)
    board[5, 4] = Item.Rigid.value
    board[5, 7] = Item.Wood.value

    b0 = Bomber(0, GameType.Team)
    b1 = Bomber(1, GameType.Team)
    # Bomb A at (5,5) strength=3, life=2 -> reaches (5,6), (5,7 wood stops), blocked at (5,4 rigid),
    # vertically reaches (3,5),(4,5),(6,5),(7,5).
    bomb_a = Bomb(b0, (5, 5), life=2, blast_strength=3)
    # Bomb B at (7,5) strength=3, life=8 -> chained by Bomb A! Should burn at t=2, reaching (7,7).
    bomb_b = Bomb(b1, (7, 5), life=8, blast_strength=3)
    flame = Flame((1, 1), life=1)

    timers = project_danger_map_with_timers(board, [bomb_a, bomb_b], [flame])
    danger = project_danger_cells(board, [bomb_a, bomb_b], [flame])

    # Flame cell is timer 0
    assert timers[1, 1] == 0.0 and danger[1, 1]
    # Rigid wall blocks left ray: (5,4) and (5,3) are safe
    assert not danger[5, 4]
    assert not danger[5, 3]
    # Wood at (5,7) burns, cell behind it (5,8) is safe
    assert danger[5, 7] and timers[5, 7] == 2.0
    assert not danger[5, 8]
    # Chained Bomb B at (7,5) burns at t=2 (inherited from Bomb A) and reaches (7,7) at t=2
    assert danger[7, 7] and timers[7, 7] == 2.0
    assert not danger[7, 8]


def _make_open_init_state(positions: list[tuple[int, int]], *, ammo: int = 1, blast_strength: int = 2) -> dict:
    board = np.zeros((11, 11), dtype=np.uint8)
    agents = []
    for i, pos in enumerate(positions):
        board[pos] = Item.Agent0.value + i
        agents.append(
            {
                "agent_id": i,
                "is_alive": True,
                "position": list(pos),
                "ammo": ammo,
                "blast_strength": blast_strength,
                "can_kick": False,
            }
        )
    return {
        "step_count": 0,
        "board": board.tolist(),
        "items": [],
        "agents": agents,
        "bombs": [],
        "flames": [],
    }


def test_self_kill_and_danger_occupancy_on_hand_built_board() -> None:
    """Seat 0 lays a bomb and stands on it for 9 ticks until it dies -> self_bomb + exact danger occupancy."""
    cfg = PommermanConfig.from_mode("ffa", max_steps=30)
    init_state = _make_open_init_state([(5, 5), (0, 0), (0, 10), (10, 10)])
    # Seat 0 drops bomb on step 0, then stands still (Stop) until bomb blows up on step 10.
    # Also seat 1 drops a bomb at (0,0) and steps away so only seat 0 dies on step 10 -> not done yet;
    # let's keep max_steps=12 so game terminates cleanly right after seat 0 dies.
    cfg = PommermanConfig.from_mode("ffa", max_steps=12)
    seats = [
        ScriptedSeat([Action.Bomb.value] + [Action.Stop.value] * 15, spec="suicidal"),
        ScriptedSeat([Action.Stop.value] * 15, spec="s1"),
        ScriptedSeat([Action.Stop.value] * 15, spec="s2"),
        ScriptedSeat([Action.Stop.value] * 15, spec="s3"),
    ]
    log = run_match(seats, cfg, seed=0, init_state=init_state)
    m = log["metrics"]["per_seat"][0]

    assert m["deaths"] == 1
    assert m["self_kills"] == 1
    assert m["self_kill_rate"] == 1.0
    assert m["death_causes"]["self_bomb"] == 1
    assert m["death_causes"]["walked_into_flame"] == 0
    # Step 0 (before bomb): safe (0); Steps 1..9 (9 ticks with bomb at (5,5)): danger! Total alive=10, danger=9
    assert m["alive_steps"] == 10
    assert m["danger_steps"] == 9
    assert abs(m["danger_cell_occupancy"] - 0.9) < 1e-9


def test_teammate_kill_counts_as_team_self_kill() -> None:
    """In Team mode, Seat 2's bomb killing Seat 0 counts as teammate_bomb (self-kill)."""
    cfg = PommermanConfig.from_mode("team", max_steps=15)
    # Seat 0 at (5,5), Seat 2 (teammate) at (5,6) lays bomb and steps away; Seat 0 stands still
    init_state = _make_open_init_state([(5, 5), (0, 0), (5, 6), (10, 10)])
    seats = [
        ScriptedSeat([Action.Stop.value] * 20, spec="s0"),
        ScriptedSeat([Action.Stop.value] * 20, spec="s1"),
        ScriptedSeat([Action.Bomb.value, Action.Down.value, Action.Down.value], spec="s2"),
        ScriptedSeat([Action.Stop.value] * 20, spec="s3"),
    ]
    log = run_match(seats, cfg, seed=0, init_state=init_state)
    m0 = log["metrics"]["per_seat"][0]
    assert m0["deaths"] == 1
    assert m0["death_causes"]["teammate_bomb"] == 1
    assert m0["self_kills"] == 1
    assert m0["self_kill_rate"] == 1.0


def test_walked_into_flame_classified_as_mechanical_error() -> None:
    """Walking onto a pre-existing burning flame is recorded as walked_into_flame, not self_bomb."""
    cfg = PommermanConfig.from_mode("ffa", max_steps=15)
    init_state = _make_open_init_state([(5, 5), (5, 7), (0, 10), (10, 10)])
    # Seat 0 lays bomb at (5,5) on step 0, steps left twice to (5,3).
    # Bomb explodes on step 10 (flame at (5,4),(5,5),(5,6) with life=2).
    # On step 11, Seat 1 at (5,7) steps Left into the already-burning flame at (5,6)!
    s0 = ScriptedSeat([Action.Bomb.value, Action.Left.value, Action.Left.value])
    s1 = ScriptedSeat([Action.Stop.value] * 10 + [Action.Left.value])
    s2 = ScriptedSeat([])
    s3 = ScriptedSeat([])
    log = run_match([s0, s1, s2, s3], cfg, seed=0, init_state=init_state)
    m1 = log["metrics"]["per_seat"][1]
    assert m1["deaths"] == 1
    assert m1["death_causes"]["walked_into_flame"] == 1
    assert m1["self_kills"] == 0
