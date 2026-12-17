"""Game entities (Bomber, Bomb, Flame) ported from upstream pommerman/characters.py.

Core module uses stdlib only (no gym dependency).
"""
from __future__ import annotations

from . import constants, utility


class Bomber:
    """Container for an agent's physical state (upstream characters.py:9-101)."""

    def __init__(
        self,
        agent_id: int | None = None,
        game_type: constants.GameType | None = None,
    ) -> None:
        self._game_type = game_type
        self.ammo: int = 1
        self.is_alive: bool = True
        self.blast_strength: int = constants.DEFAULT_BLAST_STRENGTH
        self.can_kick: bool = False
        self.position: tuple[int, int] = (0, 0)
        self.start_position: tuple[int, int] = (0, 0)
        self.agent_id: int = 0
        self.teammate: constants.Item = constants.Item.AgentDummy
        self.enemies: list[constants.Item] = []
        if agent_id is not None:
            self.set_agent_id(agent_id)

    def set_agent_id(self, agent_id: int) -> None:
        self.agent_id = int(agent_id)
        if self._game_type == constants.GameType.FFA:
            self.teammate = constants.Item.AgentDummy
            self.enemies = [
                getattr(constants.Item, f"Agent{id_}")
                for id_ in range(4)
                if id_ != self.agent_id
            ]
        elif self._game_type == constants.GameType.OneVsOne:
            self.teammate = constants.Item.AgentDummy
            self.enemies = [
                getattr(constants.Item, f"Agent{id_}")
                for id_ in range(2)
                if id_ != self.agent_id
            ]
        else:
            teammate_id = (self.agent_id + 2) % 4
            self.teammate = getattr(constants.Item, f"Agent{teammate_id}")
            self.enemies = [
                getattr(constants.Item, f"Agent{id_}")
                for id_ in range(4)
                if id_ != self.agent_id and id_ != teammate_id
            ]
            self.enemies.append(constants.Item.AgentDummy)

    def maybe_lay_bomb(self) -> Bomb | None:
        """Lay a bomb with initial life DEFAULT_BOMB_LIFE + 1 = 10 (upstream characters.py:47-52)."""
        if self.ammo > 0:
            self.ammo -= 1
            return Bomb(
                self,
                self.position,
                constants.DEFAULT_BOMB_LIFE + 1,
                self.blast_strength,
            )
        return None

    def incr_ammo(self) -> None:
        self.ammo = min(self.ammo + 1, 10)

    def get_next_position(self, direction: int | constants.Action) -> tuple[int, int]:
        action = constants.Action(direction)
        return utility.get_next_position(self.position, action)

    def move(self, direction: int | constants.Action) -> None:
        self.position = self.get_next_position(direction)

    def stop(self) -> None:
        pass

    def in_range(self, exploded_map) -> bool:
        row, col = self.position
        return bool(exploded_map[row][col] == 1)

    def die(self) -> None:
        self.is_alive = False

    def set_start_position(self, start_position: tuple[int, int]) -> None:
        self.start_position = (int(start_position[0]), int(start_position[1]))

    def reset(
        self,
        ammo: int = 1,
        is_alive: bool = True,
        blast_strength: int | None = None,
        can_kick: bool = False,
    ) -> None:
        self.position = self.start_position
        self.ammo = int(ammo)
        self.is_alive = bool(is_alive)
        self.blast_strength = (
            int(blast_strength)
            if blast_strength is not None
            else constants.DEFAULT_BLAST_STRENGTH
        )
        self.can_kick = bool(can_kick)

    def pick_up(self, item: constants.Item, max_blast_strength: int) -> None:
        if item == constants.Item.ExtraBomb:
            self.incr_ammo()
        elif item == constants.Item.IncrRange:
            self.blast_strength = min(self.blast_strength + 1, max_blast_strength)
        elif item == constants.Item.Kick:
            self.can_kick = True

    def clone(self) -> Bomber:
        b = Bomber.__new__(Bomber)
        b._game_type = self._game_type
        b.agent_id = self.agent_id
        b.ammo = self.ammo
        b.is_alive = self.is_alive
        b.blast_strength = self.blast_strength
        b.can_kick = self.can_kick
        b.position = self.position
        b.start_position = self.start_position
        b.teammate = self.teammate
        b.enemies = list(self.enemies)
        return b

    def to_json(self) -> dict:
        return {
            "agent_id": self.agent_id,
            "is_alive": self.is_alive,
            "position": [self.position[0], self.position[1]],
            "ammo": self.ammo,
            "blast_strength": self.blast_strength,
            "can_kick": self.can_kick,
        }


class Bomb:
    """Container for a Bomb entity (upstream characters.py:104-161)."""

    def __init__(
        self,
        bomber: Bomber,
        position: tuple[int, int],
        life: int,
        blast_strength: int,
        moving_direction: constants.Action | None = None,
    ) -> None:
        self.bomber = bomber
        self.position = (int(position[0]), int(position[1]))
        self.life = int(life)
        self.blast_strength = int(blast_strength)
        self.moving_direction = moving_direction

    def tick(self) -> None:
        self.life -= 1

    def fire(self) -> None:
        """Encounter flames and detonate immediately."""
        self.life = 0

    def move(self) -> None:
        if self.is_moving():
            self.position = utility.get_next_position(
                self.position, self.moving_direction
            )

    def stop(self) -> None:
        self.moving_direction = None

    def exploded(self) -> bool:
        return self.life == 0

    def explode(self) -> dict[str, list[tuple[int, int]]]:
        """Return cardinal blast rays; 'down' includes origin (upstream characters.py:137-145)."""
        row, col = self.position
        return {
            "up": [(row - i, col) for i in range(1, self.blast_strength)],
            "down": [(row + i, col) for i in range(self.blast_strength)],
            "left": [(row, col - i) for i in range(1, self.blast_strength)],
            "right": [(row, col + i) for i in range(1, self.blast_strength)],
        }

    def in_range(self, exploded_map) -> bool:
        row, col = self.position
        return bool(exploded_map[row][col] == 1)

    def is_moving(self) -> bool:
        return self.moving_direction is not None

    def clone(self, bomber: Bomber) -> Bomb:
        return Bomb(
            bomber=bomber,
            position=self.position,
            life=self.life,
            blast_strength=self.blast_strength,
            moving_direction=self.moving_direction,
        )

    def to_json(self) -> dict:
        return {
            "position": [self.position[0], self.position[1]],
            "bomber_id": self.bomber.agent_id,
            "life": self.life,
            "blast_strength": self.blast_strength,
            "moving_direction": (
                self.moving_direction.value
                if self.moving_direction is not None
                else None
            ),
        }


class Flame:
    """Container for a Flame entity (upstream characters.py:164-178).

    Optional `owner_ids` metadata tracks which bomber(s) spawned this flame for
    downstream death attribution (self-kill / teammate-kill vs enemy-kill) without
    affecting any game-state transitions.
    """

    def __init__(
        self,
        position: tuple[int, int],
        life: int = 2,
        owner_ids: tuple[int, ...] = (),
    ) -> None:
        self.position = (int(position[0]), int(position[1]))
        self.life = int(life)
        self.owner_ids: tuple[int, ...] = tuple(owner_ids)

    def tick(self) -> None:
        self.life -= 1

    def is_dead(self) -> bool:
        return self.life == 0

    def clone(self) -> Flame:
        return Flame(self.position, self.life, self.owner_ids)

    def to_json(self) -> dict:
        return {
            "position": [self.position[0], self.position[1]],
            "life": self.life,
        }
