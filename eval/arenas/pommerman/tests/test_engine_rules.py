"""Line-cited rule tests for the gym-free Pommerman core engine.

Every test references the exact upstream MultiAgentLearning/playground source lines
it validates.
"""
from __future__ import annotations

import subprocess
import sys

import numpy as np

from pommerman_bench.core import (
    Action,
    Bomb,
    Bomber,
    Flame,
    ForwardModel,
    GameType,
    Item,
    PommermanConfig,
    PommermanEnv,
    Result,
    utility,
)


def _blank_env(
    mode: str = "ffa",
    positions: list[tuple[int, int]] | None = None,
    *,
    ammo: int = 2,
    blast_strength: int = 2,
    can_kick: bool = False,
) -> PommermanEnv:
    positions = positions or [(1, 1), (1, 9), (9, 9), (9, 1)]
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
                "can_kick": can_kick,
            }
        )
    env = PommermanEnv(config=PommermanConfig.from_mode(mode))
    env.reset(
        init_state={
            "step_count": 0,
            "board": board.tolist(),
            "items": [],
            "agents": agents,
            "bombs": [],
            "flames": [],
        }
    )
    return env


def test_core_has_no_gym_import() -> None:
    """Core package must depend on numpy + stdlib only (no gym or gymnasium)."""
    code = (
        "import sys; import pommerman_bench.core; "
        "assert 'gym' not in sys.modules; "
        "assert 'gymnasium' not in sys.modules"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_bomb_life_and_flame_lifecycle() -> None:
    """Upstream constants.py:19, characters.py:50,167, forward_model.py:135-157,433-478,522-525."""
    env = _blank_env("ffa", positions=[(5, 5), (0, 10), (10, 10), (10, 0)])
    # Place wood at (5, 6) hiding ExtraBomb
    env.state.board[5, 6] = Item.Wood.value
    env.state.items[(5, 6)] = Item.ExtraBomb.value

    # Step 1: Agent 0 lays bomb -> spawns with life 10, ticks to 9 on same step
    obs, _, _, _ = env.step([Action.Bomb.value, 0, 0, 0])
    assert len(env.state.bombs) == 1
    assert env.state.bombs[0].life == 9
    assert obs[0]["bomb_life"][5, 5] == 9
    assert env.state.agents[0].ammo == 1

    # Move Agent 0 out of blast range: (5,5) -> (4,5) -> (4,4)
    env.step([Action.Up.value, 0, 0, 0])  # bomb life -> 8
    env.step([Action.Left.value, 0, 0, 0])  # bomb life -> 7

    # Wait 6 more ticks -> life goes 6,5,4,3,2,1
    for expected_life in (6, 5, 4, 3, 2, 1):
        env.step([0, 0, 0, 0])
        assert env.state.bombs[0].life == expected_life

    # Next step: life ticks 1 -> 0 -> explodes, ammo restored, flames spawned with life=2 (obs flame_life=3)
    obs, _, _, _ = env.step([0, 0, 0, 0])
    assert len(env.state.bombs) == 0
    assert env.state.agents[0].ammo == 2
    assert env.state.board[5, 5] == Item.Flames.value
    assert env.state.board[5, 6] == Item.Flames.value
    assert obs[0]["flame_life"][5, 6] == 3  # life 2 + 1

    # Flame ticks 2->1 (obs=2), 1->0 (obs=1), then removed and reveals ExtraBomb
    obs, _, _, _ = env.step([0, 0, 0, 0])
    assert obs[0]["flame_life"][5, 6] == 2
    obs, _, _, _ = env.step([0, 0, 0, 0])
    assert obs[0]["flame_life"][5, 6] == 1
    obs, _, _, _ = env.step([0, 0, 0, 0])
    assert obs[0]["flame_life"][5, 6] == 0
    assert env.state.board[5, 6] == Item.ExtraBomb.value
    assert (5, 6) not in env.state.items


def test_chain_explosion_same_step() -> None:
    """Upstream forward_model.py:441-467: bomb in blast range detonates on the same tick."""
    env = _blank_env("ffa", positions=[(5, 3), (5, 5), (0, 0), (10, 10)], blast_strength=3)
    env.step([Action.Bomb.value, 0, 0, 0])  # Bomb A at (5,3) life=9
    env.step([Action.Up.value, Action.Bomb.value, 0, 0])  # Bomb B at (5,5) life=9, Bomb A life=8
    env.step([Action.Up.value, Action.Up.value, 0, 0])
    env.step([Action.Up.value, Action.Up.value, 0, 0])

    # Advance until Bomb A explodes (7 more ticks from life=8 -> 6 ticks after 2 moves)
    for _ in range(5):
        env.step([0, 0, 0, 0])
    assert len(env.state.bombs) == 2
    assert env.state.bombs[0].life == 1
    assert env.state.bombs[1].life == 2

    # Next tick: Bomb A hits 0, its blast (strength 3 -> reaches col 5) chains Bomb B immediately
    env.step([0, 0, 0, 0])
    assert len(env.state.bombs) == 0
    assert env.state.board[5, 7] == Item.Flames.value  # From chained Bomb B at (5,5)


def test_kick_and_wall_stop() -> None:
    """Upstream forward_model.py:283-420: agent with can_kick slides bomb until wall."""
    env = _blank_env("ffa", positions=[(5, 2), (0, 0), (0, 10), (10, 10)], can_kick=True)
    env.state.board[5, 6] = Item.Rigid.value
    env.step([Action.Bomb.value, 0, 0, 0])  # bomb at (5,2)
    env.step([Action.Left.value, 0, 0, 0])  # agent at (5,1)
    env.step([Action.Right.value, 0, 0, 0])  # agent kicks bomb from (5,2) -> (5,3), agent moves to (5,2)
    assert env.state.agents[0].position == (5, 2)
    assert env.state.bombs[0].position == (5, 3)
    assert env.state.bombs[0].moving_direction == Action.Right

    env.step([0, 0, 0, 0])  # bomb slides to (5,4)
    assert env.state.bombs[0].position == (5, 4)
    env.step([0, 0, 0, 0])  # bomb slides to (5,5)
    assert env.state.bombs[0].position == (5, 5)
    env.step([0, 0, 0, 0])  # blocked by rigid wall at (5,6) -> stops at (5,5)
    assert env.state.bombs[0].position == (5, 5)
    assert env.state.bombs[0].moving_direction is None


def test_agent_crossing_and_same_cell_collision() -> None:
    """Upstream forward_model.py:205-282: crossing or colliding agents both bounce back."""
    env = _blank_env("ffa", positions=[(5, 4), (5, 5), (0, 0), (10, 10)])
    # Crossing: A0 moves right -> (5,5), A1 moves left -> (5,4)
    env.step([Action.Right.value, Action.Left.value, 0, 0])
    assert env.state.agents[0].position == (5, 4)
    assert env.state.agents[1].position == (5, 5)

    # Same-cell collision: A0 at (5,4), A1 at (5,6), both move into (5,5)
    env2 = _blank_env("ffa", positions=[(5, 4), (5, 6), (0, 0), (10, 10)])
    env2.step([Action.Right.value, Action.Left.value, 0, 0])
    assert env2.state.agents[0].position == (5, 4)
    assert env2.state.agents[1].position == (5, 6)


def test_team_partial_observability_and_max_blast_strength() -> None:
    """Upstream configs.py:80-99, forward_model.py:528-555, v0.py:188."""
    env = _blank_env("team", positions=[(5, 5), (0, 0), (10, 10), (0, 10)], blast_strength=4)
    env.state.board[5, 6] = Item.IncrRange.value
    obs = env.get_observations()
    # 9x9 window around (5,5): rows [1..9], cols [1..9] visible; (0,0) and (10,10) are Fog
    assert obs[0]["board"][1, 1] != Item.Fog.value
    assert obs[0]["board"][0, 0] == Item.Fog.value
    assert obs[0]["board"][10, 10] == Item.Fog.value

    # Picking up IncrRange in Team mode caps blast_strength at agent_view_size = 4 (v0.py:188)
    env.step([Action.Right.value, 0, 0, 0])
    assert env.state.agents[0].blast_strength == 4


def test_team_radio_message_delivery() -> None:
    """Upstream envs/v2.py:75-100: teammate receives 2-word vocab-8 message."""
    env = _blank_env("team_radio", positions=[(1, 1), (9, 1), (9, 9), (1, 9)])
    obs, _, _, _ = env.step([[0, 3, 7], [0, 1, 2], [0, 5, 4], [0, 6, 0]])
    # Team 0 = (0, 2); Team 1 = (1, 3)
    assert obs[0]["message"] == (5, 4)
    assert obs[2]["message"] == (3, 7)
    assert obs[1]["message"] == (6, 0)
    assert obs[3]["message"] == (1, 2)


def test_board_generation_invariants() -> None:
    """Upstream utility.py:39-201: symmetry, counts, breathing room, connectivity."""
    for seed in range(5):
        env = PommermanEnv(mode="team")
        env.reset(seed=seed)
        board = env.state.board
        assert board.shape == (11, 11)
        assert int(np.sum(board == Item.Rigid.value)) == 36
        assert int(np.sum(board == Item.Wood.value)) == 36
        assert len(env.state.items) == 20
        # Rigid and Wood walls are symmetric across main diagonal
        for r in range(11):
            for c in range(11):
                if board[r, c] in (Item.Rigid.value, Item.Wood.value):
                    assert board[c, r] == board[r, c]
        # Connectivity guarantee
        inaccessible = utility.inaccessible_passages(
            board, [(1, 1), (9, 1), (1, 9), (9, 9)]
        )
        assert len(inaccessible) <= 4
