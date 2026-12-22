"""Board generation and spatial helpers ported from upstream pommerman/utility.py.

Core module uses numpy + stdlib only (no gym dependency).
"""
from __future__ import annotations

import itertools
import random
from typing import Iterable, Sequence

import numpy as np

from . import constants


def make_board(
    size: int,
    num_rigid: int = 0,
    num_wood: int = 0,
    num_agents: int = 4,
    rng: random.Random | None = None,
) -> np.ndarray:
    """Make a random symmetric Pommerman board.

    Upstream reference: pommerman/utility.py:39-154.
    Uses sorted coordinate candidates so Python 3.12 random sampling is
    deterministic and avoids deprecated random.sample(set, 1).
    """
    if rng is None:
        rng = random

    def lay_wall(value: int, num_left: int, coordinates: set[tuple[int, int]], board: np.ndarray) -> int:
        ordered = sorted(coordinates)
        x, y = rng.choice(ordered)
        coordinates.remove((x, y))
        coordinates.remove((y, x))
        board[x, y] = value
        board[y, x] = value
        return num_left - 2

    def make(size_: int, num_rigid_: int, num_wood_: int, num_agents_: int):
        board = np.ones((size_, size_), dtype=np.uint8) * constants.Item.Passage.value

        coordinates = {
            (x, y)
            for x, y in itertools.product(range(size_), range(size_))
            if x != y
        }

        assert num_agents_ % 2 == 0
        if num_agents_ == 2:
            board[1, 1] = constants.Item.Agent0.value
            board[size_ - 2, size_ - 2] = constants.Item.Agent1.value
            agents = [(1, 1), (size_ - 2, size_ - 2)]
        else:
            board[1, 1] = constants.Item.Agent0.value
            board[size_ - 2, 1] = constants.Item.Agent1.value
            board[size_ - 2, size_ - 2] = constants.Item.Agent2.value
            board[1, size_ - 2] = constants.Item.Agent3.value
            agents = [
                (1, 1),
                (size_ - 2, 1),
                (1, size_ - 2),
                (size_ - 2, size_ - 2),
            ]

        for position in agents:
            coordinates.discard(position)

        # Exclude breathing room around each agent (upstream utility.py:106-118)
        for i in range(2, 4):
            coordinates.remove((1, i))
            coordinates.remove((i, 1))
            coordinates.remove((size_ - 2, size_ - i - 1))
            coordinates.remove((size_ - i - 1, size_ - 2))
            if num_agents_ == 4:
                coordinates.remove((1, size_ - i - 1))
                coordinates.remove((size_ - i - 1, 1))
                coordinates.remove((i, size_ - 2))
                coordinates.remove((size_ - 2, i))

        # Guaranteed wooden walls along corridors between agents (upstream utility.py:119-132)
        wood = constants.Item.Wood.value
        if num_agents_ == 4:
            for i in range(4, size_ - 4):
                board[1, i] = wood
                board[size_ - i - 1, 1] = wood
                board[size_ - 2, size_ - i - 1] = wood
                board[size_ - i - 1, size_ - 2] = wood
                coordinates.remove((1, i))
                coordinates.remove((size_ - i - 1, 1))
                coordinates.remove((size_ - 2, size_ - i - 1))
                coordinates.remove((size_ - i - 1, size_ - 2))
                num_wood_ -= 4

        while num_rigid_ > 0:
            num_rigid_ = lay_wall(constants.Item.Rigid.value, num_rigid_, coordinates, board)

        while num_wood_ > 0:
            num_wood_ = lay_wall(constants.Item.Wood.value, num_wood_, coordinates, board)

        return board, agents

    assert num_rigid % 2 == 0
    assert num_wood % 2 == 0
    board, agents = make(size, num_rigid, num_wood, num_agents)
    while len(inaccessible_passages(board, list(agents))) > 4:
        board, agents = make(size, num_rigid, num_wood, num_agents)
    return board


def make_items(
    board: np.ndarray,
    num_items: int,
    rng: random.Random | None = None,
) -> dict[tuple[int, int], int]:
    """Place hidden power-ups under wooden tiles (upstream utility.py:156-172)."""
    if rng is None:
        rng = random
    item_positions: dict[tuple[int, int], int] = {}
    powerups = [
        constants.Item.ExtraBomb,
        constants.Item.IncrRange,
        constants.Item.Kick,
    ]
    while num_items > 0:
        row = rng.randint(0, len(board) - 1)
        col = rng.randint(0, len(board[0]) - 1)
        if board[row, col] != constants.Item.Wood.value:
            continue
        if (row, col) in item_positions:
            continue
        item_positions[(row, col)] = rng.choice(powerups).value
        num_items -= 1
    return item_positions


def inaccessible_passages(
    board: np.ndarray,
    agent_positions: list[tuple[int, int]],
) -> list[tuple[int, int]]:
    """Return passages unreachable from an agent without crossing rigid walls (upstream utility.py:175-201)."""
    seen: set[tuple[int, int]] = set()
    agent_position = agent_positions.pop()
    passage_positions = np.where(board == constants.Item.Passage.value)
    positions = list(zip(passage_positions[0].tolist(), passage_positions[1].tolist()))

    queue = [agent_position]
    while queue:
        row, col = queue.pop()
        for dr, dc in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            next_position = (row + dr, col + dc)
            if next_position in seen:
                continue
            if not position_on_board(board, next_position):
                continue
            if position_is_rigid(board, next_position):
                continue

            if next_position in positions:
                positions.remove(next_position)
                if not positions:
                    return []

            seen.add(next_position)
            queue.append(next_position)
    return positions


def is_valid_direction(
    board: np.ndarray,
    position: tuple[int, int],
    direction: int | constants.Action,
    invalid_values: Sequence[int] | None = None,
) -> bool:
    """Check whether moving in `direction` stays on board and avoids walls (upstream utility.py:204-229)."""
    row, col = position
    if invalid_values is None:
        invalid_values = (constants.Item.Rigid.value, constants.Item.Wood.value)

    action = constants.Action(direction)
    if action == constants.Action.Stop:
        return True
    if action == constants.Action.Up:
        return row - 1 >= 0 and int(board[row - 1, col]) not in invalid_values
    if action == constants.Action.Down:
        return row + 1 < len(board) and int(board[row + 1, col]) not in invalid_values
    if action == constants.Action.Left:
        return col - 1 >= 0 and int(board[row, col - 1]) not in invalid_values
    if action == constants.Action.Right:
        return col + 1 < len(board[0]) and int(board[row, col + 1]) not in invalid_values

    raise constants.InvalidAction(f"We did not receive a valid direction: {direction}")


def _position_is_item(board: np.ndarray, position: tuple[int, int], item: constants.Item) -> bool:
    return int(board[position]) == item.value


def position_is_flames(board: np.ndarray, position: tuple[int, int]) -> bool:
    return _position_is_item(board, position, constants.Item.Flames)


def position_is_bomb(bombs: Iterable, position: tuple[int, int]) -> bool:
    """Check if any bomb occupies `position` (upstream utility.py:242-251)."""
    for bomb in bombs:
        if position == bomb.position:
            return True
    return False


def position_is_powerup(board: np.ndarray, position: tuple[int, int]) -> bool:
    return int(board[position]) in (
        constants.Item.ExtraBomb.value,
        constants.Item.IncrRange.value,
        constants.Item.Kick.value,
    )


def position_is_wall(board: np.ndarray, position: tuple[int, int]) -> bool:
    return position_is_rigid(board, position) or position_is_wood(board, position)


def position_is_passage(board: np.ndarray, position: tuple[int, int]) -> bool:
    return _position_is_item(board, position, constants.Item.Passage)


def position_is_rigid(board: np.ndarray, position: tuple[int, int]) -> bool:
    return _position_is_item(board, position, constants.Item.Rigid)


def position_is_wood(board: np.ndarray, position: tuple[int, int]) -> bool:
    return _position_is_item(board, position, constants.Item.Wood)


def position_is_agent(board: np.ndarray, position: tuple[int, int]) -> bool:
    return int(board[position]) in (
        constants.Item.Agent0.value,
        constants.Item.Agent1.value,
        constants.Item.Agent2.value,
        constants.Item.Agent3.value,
    )


def position_is_enemy(
    board: np.ndarray,
    position: tuple[int, int],
    enemies: Sequence[constants.Item],
) -> bool:
    return constants.Item(int(board[position])) in enemies


def position_is_passable(
    board: np.ndarray,
    position: tuple[int, int],
    enemies: Sequence[constants.Item],
) -> bool:
    """Upstream utility.py:298-306."""
    return (
        position_is_agent(board, position)
        or position_is_powerup(board, position)
        or position_is_passage(board, position)
    ) and not position_is_enemy(board, position, enemies)


def position_is_fog(board: np.ndarray, position: tuple[int, int]) -> bool:
    return _position_is_item(board, position, constants.Item.Fog)


def agent_value(id_: int) -> int:
    return constants.Item.Agent0.value + int(id_)


def position_in_items(
    board: np.ndarray,
    position: tuple[int, int],
    items: Sequence[constants.Item],
) -> bool:
    val = int(board[position])
    return any(val == item.value for item in items)


def position_on_board(board: np.ndarray, position: tuple[int, int]) -> bool:
    x, y = position
    return 0 <= x < len(board) and 0 <= y < len(board[0])


def get_direction(position: tuple[int, int], next_position: tuple[int, int]) -> constants.Action:
    """Get adjacent direction from position -> next_position (upstream utility.py:330-348)."""
    x, y = position
    next_x, next_y = next_position
    if x == next_x:
        if y < next_y:
            return constants.Action.Right
        return constants.Action.Left
    if y == next_y:
        if x < next_x:
            return constants.Action.Down
        return constants.Action.Up
    raise constants.InvalidAction("We did not receive a valid position transition.")


def get_next_position(
    position: tuple[int, int],
    direction: constants.Action | int,
) -> tuple[int, int]:
    """Return coordinates after moving one cell in `direction` (upstream utility.py:351-364)."""
    x, y = position
    action = constants.Action(direction)
    if action == constants.Action.Right:
        return (x, y + 1)
    if action == constants.Action.Left:
        return (x, y - 1)
    if action == constants.Action.Down:
        return (x + 1, y)
    if action == constants.Action.Up:
        return (x - 1, y)
    if action == constants.Action.Stop:
        return (x, y)
    raise constants.InvalidAction("We did not receive a valid direction.")
