"""Faithful port of upstream pommerman/agents/simple_agent.py (lines 15-448)."""
from __future__ import annotations

from collections import defaultdict
import queue
import random
from typing import Any

import numpy as np

from ..core import constants, utility


class SimpleAgent:
    """Rule-based baseline ported faithfully from upstream SimpleAgent."""

    def __init__(self, seed: int | None = None) -> None:
        self._rng = random.Random(seed) if seed is not None else random
        self._recently_visited_positions: list[tuple[int, int]] = []
        self._recently_visited_length = 6
        self._prev_direction: constants.Action | None = None

    def reset(self, seed: int | None = None) -> None:
        if seed is not None:
            self._rng = random.Random(seed)
        self._recently_visited_positions = []
        self._prev_direction = None

    def act(self, obs: dict[str, Any]) -> int:
        def convert_bombs(bomb_map: np.ndarray) -> list[dict[str, Any]]:
            ret = []
            locations = np.where(bomb_map > 0)
            for r, c in zip(locations[0].tolist(), locations[1].tolist()):
                ret.append(
                    {
                        "position": (r, c),
                        "blast_strength": int(bomb_map[r, c]),
                    }
                )
            return ret

        my_position = (int(obs["position"][0]), int(obs["position"][1]))
        board = np.array(obs["board"])
        bombs = convert_bombs(np.array(obs["bomb_blast_strength"]))
        enemies = [
            e if isinstance(e, constants.Item) else constants.Item(int(e))
            for e in obs["enemies"]
        ]
        ammo = int(obs["ammo"])
        blast_strength = int(obs["blast_strength"])
        items, dist, prev = self._djikstra(
            board, my_position, bombs, enemies, depth=10, rng=self._rng
        )

        # 1. Move if in an unsafe place (upstream simple_agent.py:51-57)
        unsafe_directions = self._directions_in_range_of_bomb(
            board, my_position, bombs, dist
        )
        if unsafe_directions:
            directions = self._find_safe_directions(
                board, my_position, unsafe_directions, bombs, enemies
            )
            return self._rng.choice(directions).value

        # 2. Lay bomb if adjacent to an enemy (upstream simple_agent.py:59-62)
        if self._is_adjacent_enemy(items, dist, enemies) and self._maybe_bomb(
            ammo, blast_strength, items, dist, my_position
        ):
            return constants.Action.Bomb.value

        # 3. Move toward an enemy within 3 reachable spaces (upstream simple_agent.py:64-69)
        direction = self._near_enemy(my_position, items, dist, prev, enemies, 3)
        if direction is not None and (
            self._prev_direction != direction or self._rng.random() < 0.5
        ):
            self._prev_direction = direction
            return direction.value

        # 4. Move toward a good power-up within 2 reachable spaces (upstream simple_agent.py:71-74)
        direction = self._near_good_powerup(my_position, items, dist, prev, 2)
        if direction is not None:
            return direction.value

        # 5. Maybe lay a bomb if adjacent to wood (upstream simple_agent.py:76-81)
        if self._near_wood(my_position, items, dist, prev, 1):
            if self._maybe_bomb(ammo, blast_strength, items, dist, my_position):
                return constants.Action.Bomb.value
            return constants.Action.Stop.value

        # 6. Move toward wood within 2 spaces (upstream simple_agent.py:83-89)
        direction = self._near_wood(my_position, items, dist, prev, 2)
        if direction is not None:
            directions = self._filter_unsafe_directions(
                board, my_position, [direction], bombs
            )
            if directions:
                return directions[0].value

        # 7. Choose a random valid, safe, not-recently-visited direction (upstream lines 91-112)
        directions = [
            constants.Action.Stop,
            constants.Action.Left,
            constants.Action.Right,
            constants.Action.Up,
            constants.Action.Down,
        ]
        valid_directions = self._filter_invalid_directions(
            board, my_position, directions, enemies
        )
        directions = self._filter_unsafe_directions(
            board, my_position, valid_directions, bombs
        )
        directions = self._filter_recently_visited(
            directions, my_position, self._recently_visited_positions
        )
        if len(directions) > 1:
            directions = [k for k in directions if k != constants.Action.Stop]
        if not directions:
            directions = [constants.Action.Stop]

        self._recently_visited_positions.append(my_position)
        self._recently_visited_positions = self._recently_visited_positions[
            -self._recently_visited_length :
        ]
        return self._rng.choice(directions).value

    @staticmethod
    def _djikstra(
        board: np.ndarray,
        my_position: tuple[int, int],
        bombs: list[dict[str, Any]],
        enemies: list[constants.Item],
        depth: int = 10,
        exclude: list[constants.Item] | None = None,
        rng: Any = random,
    ):
        if exclude is None:
            exclude = [
                constants.Item.Fog,
                constants.Item.Rigid,
                constants.Item.Flames,
            ]

        def out_of_range(p1: tuple[int, int], p2: tuple[int, int]) -> bool:
            return abs(p2[1] - p1[1]) + abs(p2[0] - p1[0]) > depth

        items: dict[constants.Item, list[tuple[int, int]]] = defaultdict(list)
        dist: dict[tuple[int, int], float] = {}
        prev: dict[tuple[int, int], tuple[int, int] | None] = {}
        q: queue.Queue[tuple[int, int]] = queue.Queue()

        my_x, my_y = my_position
        for r in range(max(0, my_x - depth), min(len(board), my_x + depth)):
            for c in range(max(0, my_y - depth), min(len(board), my_y + depth)):
                position = (r, c)
                if out_of_range(my_position, position) or utility.position_in_items(
                    board, position, exclude
                ):
                    continue

                prev[position] = None
                item = constants.Item(int(board[position]))
                items[item].append(position)

                if position == my_position:
                    q.put(position)
                    dist[position] = 0
                else:
                    dist[position] = np.inf

        for bomb in bombs:
            if bomb["position"] == my_position:
                items[constants.Item.Bomb].append(my_position)

        while not q.empty():
            position = q.get()
            if utility.position_is_passable(board, position, enemies):
                x, y = position
                val = dist[(x, y)] + 1
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    new_position = (x + dr, y + dc)
                    if new_position not in dist:
                        continue
                    if val < dist[new_position]:
                        dist[new_position] = val
                        prev[new_position] = position
                        q.put(new_position)
                    elif val == dist[new_position] and rng.random() < 0.5:
                        dist[new_position] = val
                        prev[new_position] = position

        return items, dist, prev

    @staticmethod
    def _directions_in_range_of_bomb(board, my_position, bombs, dist):
        ret: dict[constants.Action, int] = defaultdict(int)
        x, y = my_position
        for bomb in bombs:
            position = bomb["position"]
            distance = dist.get(position)
            if distance is None:
                continue
            bomb_range = bomb["blast_strength"]
            if distance > bomb_range:
                continue

            if my_position == position:
                for direction in (
                    constants.Action.Right,
                    constants.Action.Left,
                    constants.Action.Up,
                    constants.Action.Down,
                ):
                    ret[direction] = max(ret[direction], bomb_range)
            elif x == position[0]:
                if y < position[1]:
                    ret[constants.Action.Right] = max(
                        ret[constants.Action.Right], bomb_range
                    )
                else:
                    ret[constants.Action.Left] = max(
                        ret[constants.Action.Left], bomb_range
                    )
            elif y == position[1]:
                if x < position[0]:
                    ret[constants.Action.Down] = max(
                        ret[constants.Action.Down], bomb_range
                    )
                else:
                    ret[constants.Action.Up] = max(
                        ret[constants.Action.Up], bomb_range
                    )
        return ret

    @staticmethod
    def _find_safe_directions(board, my_position, unsafe_directions, bombs, enemies):
        def is_stuck_direction(next_position, bomb_range, next_board, enemies_):
            pq: queue.PriorityQueue = queue.PriorityQueue()
            pq.put((0, next_position))
            seen = set()
            next_x, next_y = next_position
            is_stuck = True
            while not pq.empty():
                dist_val, position = pq.get()
                seen.add(position)
                px, py = position
                if next_x != px and next_y != py:
                    is_stuck = False
                    break
                if dist_val > bomb_range:
                    is_stuck = False
                    break
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    new_position = (px + dr, py + dc)
                    if new_position in seen:
                        continue
                    if not utility.position_on_board(next_board, new_position):
                        continue
                    if not utility.position_is_passable(
                        next_board, new_position, enemies_
                    ):
                        continue
                    d = abs(px + dr - next_x) + abs(py + dc - next_y)
                    pq.put((d, new_position))
            return is_stuck

        safe: list[constants.Action] = []
        if len(unsafe_directions) == 4:
            next_board = board.copy()
            next_board[my_position] = constants.Item.Bomb.value
            for direction, bomb_range in unsafe_directions.items():
                next_position = utility.get_next_position(my_position, direction)
                if not utility.position_on_board(
                    next_board, next_position
                ) or not utility.position_is_passable(
                    next_board, next_position, enemies
                ):
                    continue
                if not is_stuck_direction(
                    next_position, bomb_range, next_board, enemies
                ):
                    return [direction]
            if not safe:
                safe = [constants.Action.Stop]
            return safe

        x, y = my_position
        disallowed: list[constants.Action] = []
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            position = (x + dr, y + dc)
            direction = utility.get_direction(my_position, position)
            if not utility.position_on_board(board, position):
                disallowed.append(direction)
                continue
            if direction in unsafe_directions:
                continue
            if utility.position_is_passable(
                board, position, enemies
            ) or utility.position_is_fog(board, position):
                safe.append(direction)

        if not safe:
            safe = [k for k in unsafe_directions if k not in disallowed]
        if not safe:
            return [constants.Action.Stop]
        return safe

    @staticmethod
    def _is_adjacent_enemy(items, dist, enemies) -> bool:
        for enemy in enemies:
            for position in items.get(enemy, []):
                if dist[position] == 1:
                    return True
        return False

    @staticmethod
    def _maybe_bomb(ammo, blast_strength, items, dist, my_position) -> bool:
        if ammo < 1:
            return False
        x, y = my_position
        for position in items.get(constants.Item.Passage, []):
            if dist[position] == np.inf:
                continue
            if dist[position] > blast_strength:
                return True
            px, py = position
            if px != x and py != y:
                return True
        return False

    @staticmethod
    def _nearest_position(dist, objs, items, radius):
        nearest = None
        dist_to = max(dist.values()) if dist else np.inf
        for obj in objs:
            for position in items.get(obj, []):
                d = dist[position]
                if d <= radius and d <= dist_to:
                    nearest = position
                    dist_to = d
        return nearest

    @staticmethod
    def _get_direction_towards_position(my_position, position, prev):
        if not position:
            return None
        next_position = position
        while prev[next_position] != my_position:
            next_position = prev[next_position]
        return utility.get_direction(my_position, next_position)

    @classmethod
    def _near_enemy(cls, my_position, items, dist, prev, enemies, radius):
        nearest = cls._nearest_position(dist, enemies, items, radius)
        return cls._get_direction_towards_position(my_position, nearest, prev)

    @classmethod
    def _near_good_powerup(cls, my_position, items, dist, prev, radius):
        objs = [
            constants.Item.ExtraBomb,
            constants.Item.IncrRange,
            constants.Item.Kick,
        ]
        nearest = cls._nearest_position(dist, objs, items, radius)
        return cls._get_direction_towards_position(my_position, nearest, prev)

    @classmethod
    def _near_wood(cls, my_position, items, dist, prev, radius):
        nearest = cls._nearest_position(dist, [constants.Item.Wood], items, radius)
        return cls._get_direction_towards_position(my_position, nearest, prev)

    @staticmethod
    def _filter_invalid_directions(board, my_position, directions, enemies):
        ret = []
        for direction in directions:
            position = utility.get_next_position(my_position, direction)
            if utility.position_on_board(
                board, position
            ) and utility.position_is_passable(board, position, enemies):
                ret.append(direction)
        return ret

    @staticmethod
    def _filter_unsafe_directions(board, my_position, directions, bombs):
        ret = []
        for direction in directions:
            x, y = utility.get_next_position(my_position, direction)
            is_bad = False
            for bomb in bombs:
                bx, by = bomb["position"]
                bs = bomb["blast_strength"]
                if (x == bx and abs(by - y) <= bs) or (
                    y == by and abs(bx - x) <= bs
                ):
                    is_bad = True
                    break
            if not is_bad:
                ret.append(direction)
        return ret

    @staticmethod
    def _filter_recently_visited(directions, my_position, recently_visited_positions):
        ret = [
            d
            for d in directions
            if utility.get_next_position(my_position, d)
            not in recently_visited_positions
        ]
        return ret if ret else directions
