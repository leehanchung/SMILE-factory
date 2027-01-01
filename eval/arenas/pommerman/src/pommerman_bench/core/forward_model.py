"""Authoritative Pommerman ForwardModel and clonable GameState.

Ported line-by-line from upstream MultiAgentLearning/playground:
  - pommerman/forward_model.py (lines 126-673)
  - pommerman/envs/v0.py (lines 185-212)
  - pommerman/envs/v2.py (lines 75-100)

Pure numpy + stdlib; zero gym dependencies; zero I/O in the step loop.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any, Sequence

import numpy as np

from . import characters, constants, round_rules, utility


@dataclass
class GameState:
    """Complete, cheaply clonable snapshot of an authoritative Pommerman game."""

    board: np.ndarray
    agents: list[characters.Bomber]
    bombs: list[characters.Bomb]
    items: dict[tuple[int, int], int]
    flames: list[characters.Flame]
    step_count: int = 0
    game_type: constants.GameType = constants.GameType.Team
    board_size: int = constants.BOARD_SIZE
    is_partially_observable: bool = True
    agent_view_size: int | None = constants.AGENT_VIEW_SIZE
    max_steps: int = constants.MAX_STEPS
    max_blast_strength: int = 4
    radio_vocab_size: int = constants.RADIO_VOCAB_SIZE
    radio_num_words: int = constants.RADIO_NUM_WORDS
    # Optional arcade round rules (see round_rules.py); None = classic Pommerman.
    hurry_up_step: int | None = None
    hurry_up_rings: int = 0
    round_seconds: float | None = None
    radio_from_agent: dict[constants.Item, tuple[int, ...]] = field(
        default_factory=lambda: {
            constants.Item.Agent0: (0, 0),
            constants.Item.Agent1: (0, 0),
            constants.Item.Agent2: (0, 0),
            constants.Item.Agent3: (0, 0),
        }
    )

    def clone(self) -> GameState:
        """Cheap deep clone for online tree search (MCTS / rollout)."""
        cloned_agents = [a.clone() for a in self.agents]
        agent_by_id = {a.agent_id: a for a in cloned_agents}
        cloned_bombs = [b.clone(agent_by_id[b.bomber.agent_id]) for b in self.bombs]
        cloned_flames = [f.clone() for f in self.flames]
        return GameState(
            board=self.board.copy(),
            agents=cloned_agents,
            bombs=cloned_bombs,
            items=dict(self.items),
            flames=cloned_flames,
            step_count=self.step_count,
            game_type=self.game_type,
            board_size=self.board_size,
            is_partially_observable=self.is_partially_observable,
            agent_view_size=self.agent_view_size,
            max_steps=self.max_steps,
            max_blast_strength=self.max_blast_strength,
            radio_vocab_size=self.radio_vocab_size,
            radio_num_words=self.radio_num_words,
            hurry_up_step=self.hurry_up_step,
            hurry_up_rings=self.hurry_up_rings,
            round_seconds=self.round_seconds,
            radio_from_agent=dict(self.radio_from_agent),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize canonical game state (matches oracle fixture schema)."""
        out: dict[str, Any] = {
            "step_count": int(self.step_count),
            "board": self.board.astype(int).tolist(),
            "items": [
                [[int(k[0]), int(k[1])], int(v)]
                for k, v in sorted(self.items.items())
            ],
            "agents": [a.to_json() for a in self.agents],
            "bombs": [b.to_json() for b in self.bombs],
            "flames": [f.to_json() for f in self.flames],
        }
        if self.game_type == constants.GameType.TeamRadio:
            out["radio_from_agent"] = {
                k.name: list(v) for k, v in sorted(self.radio_from_agent.items(), key=lambda kv: kv[0].value)
            }
        return out

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        game_type: constants.GameType = constants.GameType.Team,
        is_partially_observable: bool = True,
        agent_view_size: int | None = constants.AGENT_VIEW_SIZE,
        max_steps: int = constants.MAX_STEPS,
        max_blast_strength: int | None = None,
        radio_vocab_size: int = constants.RADIO_VOCAB_SIZE,
        radio_num_words: int = constants.RADIO_NUM_WORDS,
        hurry_up_step: int | None = None,
        hurry_up_rings: int = 0,
        round_seconds: float | None = None,
    ) -> GameState:
        board = np.array(data["board"], dtype=np.uint8)
        board_size = len(board)
        agents: list[characters.Bomber] = []
        for a in data["agents"]:
            bomber = characters.Bomber(a["agent_id"], game_type)
            pos = (int(a["position"][0]), int(a["position"][1]))
            bomber.set_start_position(pos)
            bomber.reset(
                ammo=int(a["ammo"]),
                is_alive=bool(a["is_alive"]),
                blast_strength=int(a["blast_strength"]),
                can_kick=bool(a["can_kick"]),
            )
            agents.append(bomber)

        agent_by_id = {a.agent_id: a for a in agents}
        bombs: list[characters.Bomb] = []
        for b in data.get("bombs", []):
            md = b.get("moving_direction")
            moving_dir = constants.Action(md) if md is not None else None
            bombs.append(
                characters.Bomb(
                    bomber=agent_by_id[int(b["bomber_id"])],
                    position=(int(b["position"][0]), int(b["position"][1])),
                    life=int(b["life"]),
                    blast_strength=int(b["blast_strength"]),
                    moving_direction=moving_dir,
                )
            )

        flames = [
            characters.Flame(
                position=(int(f["position"][0]), int(f["position"][1])),
                life=int(f["life"]),
            )
            for f in data.get("flames", [])
        ]

        items: dict[tuple[int, int], int] = {}
        for pos_pair, val in data.get("items", []):
            items[(int(pos_pair[0]), int(pos_pair[1]))] = int(val)

        radio_from_agent = {
            constants.Item.Agent0: (0,) * radio_num_words,
            constants.Item.Agent1: (0,) * radio_num_words,
            constants.Item.Agent2: (0,) * radio_num_words,
            constants.Item.Agent3: (0,) * radio_num_words,
        }
        if "radio_from_agent" in data:
            for k_name, v_list in data["radio_from_agent"].items():
                radio_from_agent[constants.Item[k_name]] = tuple(int(x) for x in v_list)

        mbs = max_blast_strength if max_blast_strength is not None else (agent_view_size or 10)
        return cls(
            board=board,
            agents=agents,
            bombs=bombs,
            items=items,
            flames=flames,
            step_count=int(data.get("step_count", 0)),
            game_type=game_type,
            board_size=board_size,
            is_partially_observable=is_partially_observable,
            agent_view_size=agent_view_size,
            max_steps=max_steps,
            max_blast_strength=mbs,
            radio_vocab_size=radio_vocab_size,
            radio_num_words=radio_num_words,
            hurry_up_step=hurry_up_step,
            hurry_up_rings=hurry_up_rings,
            round_seconds=round_seconds,
            radio_from_agent=radio_from_agent,
        )

    def digest(self) -> str:
        """Canonical SHA-256 hex digest of the game state for replay verification."""
        canonical = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


class ForwardModel:
    """Faithful port of upstream pommerman/forward_model.py."""

    @staticmethod
    def step(
        actions: Sequence[int],
        curr_board: np.ndarray,
        curr_agents: list[characters.Bomber],
        curr_bombs: list[characters.Bomb],
        curr_items: dict[tuple[int, int], int],
        curr_flames: list[characters.Flame],
        max_blast_strength: int = 10,
        step_events: list[dict[str, Any]] | None = None,
    ):
        """Advance the physical world by one tick (upstream forward_model.py:126-486).

        If `step_events` is provided (a list), death attribution dicts are appended
        for analytics without altering any state transition.
        """
        board_size = len(curr_board)

        # 1. Tick existing flames; reveal hidden items when dead (upstream lines 135-157)
        flames: list[characters.Flame] = []
        for flame in curr_flames:
            position = flame.position
            if flame.is_dead():
                item_value = curr_items.get(position)
                if item_value:
                    del curr_items[position]
                else:
                    item_value = constants.Item.Passage.value
                curr_board[position] = item_value
            else:
                flame.tick()
                flames.append(flame)
        curr_flames = flames

        preexisting_flame_owners: dict[tuple[int, int], set[int]] = defaultdict(set)
        for flame in curr_flames:
            curr_board[flame.position] = constants.Item.Flames.value
            preexisting_flame_owners[flame.position].update(flame.owner_ids)

        # 2. Gather desired next positions for alive agents (upstream lines 170-191)
        alive_agents = [agent for agent in curr_agents if agent.is_alive]
        desired_agent_positions = [agent.position for agent in alive_agents]

        for num_agent, agent in enumerate(alive_agents):
            position = agent.position
            curr_board[position] = constants.Item.Passage.value
            action = int(actions[agent.agent_id])

            if action == constants.Action.Stop.value:
                pass
            elif action == constants.Action.Bomb.value:
                if not utility.position_is_bomb(curr_bombs, position):
                    bomb = agent.maybe_lay_bomb()
                    if bomb:
                        curr_bombs.append(bomb)
            elif utility.is_valid_direction(curr_board, position, action):
                desired_agent_positions[num_agent] = agent.get_next_position(action)

        # 3. Gather desired next positions for moving bombs (upstream lines 192-204)
        desired_bomb_positions = [bomb.position for bomb in curr_bombs]

        for num_bomb, bomb in enumerate(curr_bombs):
            curr_board[bomb.position] = constants.Item.Passage.value
            if bomb.is_moving():
                desired_position = utility.get_next_position(
                    bomb.position, bomb.moving_direction
                )
                if (
                    utility.position_on_board(curr_board, desired_position)
                    and not utility.position_is_powerup(curr_board, desired_position)
                    and not utility.position_is_wall(curr_board, desired_position)
                ):
                    desired_bomb_positions[num_bomb] = desired_position

        # 4. Position switches / border crossings (upstream lines 205-246)
        crossings: dict[tuple[str, int, int], tuple[int, bool]] = {}

        def crossing(current: tuple[int, int], desired: tuple[int, int]) -> tuple[str, int, int]:
            current_x, current_y = current
            desired_x, desired_y = desired
            if current_x != desired_x:
                assert current_y == desired_y
                return ("X", min(current_x, desired_x), current_y)
            assert current_x == desired_x
            return ("Y", current_x, min(current_y, desired_y))

        for num_agent, agent in enumerate(alive_agents):
            if desired_agent_positions[num_agent] != agent.position:
                desired_position = desired_agent_positions[num_agent]
                border = crossing(agent.position, desired_position)
                if border in crossings:
                    desired_agent_positions[num_agent] = agent.position
                    num_agent2, _ = crossings[border]
                    desired_agent_positions[num_agent2] = alive_agents[num_agent2].position
                else:
                    crossings[border] = (num_agent, True)

        for num_bomb, bomb in enumerate(curr_bombs):
            if desired_bomb_positions[num_bomb] != bomb.position:
                desired_position = desired_bomb_positions[num_bomb]
                border = crossing(bomb.position, desired_position)
                if border in crossings:
                    desired_bomb_positions[num_bomb] = bomb.position
                    num, is_agent = crossings[border]
                    if not is_agent:
                        desired_bomb_positions[num] = curr_bombs[num].position
                else:
                    crossings[border] = (num_bomb, False)

        # 5. Iterative collision resolution for >=2 agents or >=2 bombs (upstream lines 248-282)
        agent_occupancy: dict[tuple[int, int], int] = defaultdict(int)
        bomb_occupancy: dict[tuple[int, int], int] = defaultdict(int)
        for desired_position in desired_agent_positions:
            agent_occupancy[desired_position] += 1
        for desired_position in desired_bomb_positions:
            bomb_occupancy[desired_position] += 1

        change = True
        while change:
            change = False
            for num_agent, agent in enumerate(alive_agents):
                desired_position = desired_agent_positions[num_agent]
                curr_position = agent.position
                if desired_position != curr_position and (
                    agent_occupancy[desired_position] > 1
                    or bomb_occupancy[desired_position] > 1
                ):
                    desired_agent_positions[num_agent] = curr_position
                    agent_occupancy[curr_position] += 1
                    change = True

            for num_bomb, bomb in enumerate(curr_bombs):
                desired_position = desired_bomb_positions[num_bomb]
                curr_position = bomb.position
                if desired_position != curr_position and (
                    bomb_occupancy[desired_position] > 1
                    or agent_occupancy[desired_position] > 1
                ):
                    desired_bomb_positions[num_bomb] = curr_position
                    bomb_occupancy[curr_position] += 1
                    change = True

        # 6. Handle kicks & agent-bomb collisions (upstream lines 283-409)
        agent_indexed_by_kicked_bomb: dict[int, int] = {}
        kicked_bomb_indexed_by_agent: dict[int, int] = {}
        delayed_bomb_updates: list[tuple[int, tuple[int, int]]] = []
        delayed_agent_updates: list[tuple[int, tuple[int, int]]] = []

        for num_bomb, bomb in enumerate(curr_bombs):
            desired_position = desired_bomb_positions[num_bomb]
            if agent_occupancy[desired_position] == 0:
                continue

            agent_list = [
                (num_agent, agent)
                for num_agent, agent in enumerate(alive_agents)
                if desired_position == desired_agent_positions[num_agent]
            ]
            if not agent_list:
                continue

            assert len(agent_list) == 1
            num_agent, agent = agent_list[0]

            if desired_position == agent.position:
                if desired_position != bomb.position:
                    delayed_bomb_updates.append((num_bomb, bomb.position))
                continue

            if not agent.can_kick:
                delayed_bomb_updates.append((num_bomb, bomb.position))
                delayed_agent_updates.append((num_agent, agent.position))
                continue

            direction = constants.Action(int(actions[agent.agent_id]))
            target_position = utility.get_next_position(desired_position, direction)
            if (
                utility.position_on_board(curr_board, target_position)
                and agent_occupancy[target_position] == 0
                and bomb_occupancy[target_position] == 0
                and not utility.position_is_powerup(curr_board, target_position)
                and not utility.position_is_wall(curr_board, target_position)
            ):
                bomb_occupancy[desired_position] = 0
                delayed_bomb_updates.append((num_bomb, target_position))
                agent_indexed_by_kicked_bomb[num_bomb] = num_agent
                kicked_bomb_indexed_by_agent[num_agent] = num_bomb
                bomb.moving_direction = direction
            else:
                delayed_bomb_updates.append((num_bomb, bomb.position))
                delayed_agent_updates.append((num_agent, agent.position))

        for num_bomb, bomb_position in delayed_bomb_updates:
            desired_bomb_positions[num_bomb] = bomb_position
            bomb_occupancy[bomb_position] += 1
            change = True

        for num_agent, agent_position in delayed_agent_updates:
            desired_agent_positions[num_agent] = agent_position
            agent_occupancy[agent_position] += 1
            change = True

        while change:
            change = False
            for num_agent, agent in enumerate(alive_agents):
                desired_position = desired_agent_positions[num_agent]
                curr_position = agent.position
                if desired_position != curr_position and (
                    agent_occupancy[desired_position] > 1
                    or bomb_occupancy[desired_position] != 0
                ):
                    if num_agent in kicked_bomb_indexed_by_agent:
                        num_bomb = kicked_bomb_indexed_by_agent[num_agent]
                        bomb = curr_bombs[num_bomb]
                        desired_bomb_positions[num_bomb] = bomb.position
                        bomb_occupancy[bomb.position] += 1
                        del agent_indexed_by_kicked_bomb[num_bomb]
                        del kicked_bomb_indexed_by_agent[num_agent]
                    desired_agent_positions[num_agent] = curr_position
                    agent_occupancy[curr_position] += 1
                    change = True

            for num_bomb, bomb in enumerate(curr_bombs):
                desired_position = desired_bomb_positions[num_bomb]
                curr_position = bomb.position
                if (
                    desired_position == curr_position
                    and num_bomb not in agent_indexed_by_kicked_bomb
                ):
                    continue

                bomb_occupancy_ = bomb_occupancy[desired_position]
                agent_occupancy_ = agent_occupancy[desired_position]
                if bomb_occupancy_ > 1 or agent_occupancy_ != 0:
                    desired_bomb_positions[num_bomb] = curr_position
                    bomb_occupancy[curr_position] += 1
                    num_agent_opt = agent_indexed_by_kicked_bomb.get(num_bomb)
                    if num_agent_opt is not None:
                        agent = alive_agents[num_agent_opt]
                        desired_agent_positions[num_agent_opt] = agent.position
                        agent_occupancy[agent.position] += 1
                        del kicked_bomb_indexed_by_agent[num_agent_opt]
                        del agent_indexed_by_kicked_bomb[num_bomb]
                    change = True

        # 7. Commit bomb and agent moves + power-up pickups (upstream lines 410-428)
        for num_bomb, bomb in enumerate(curr_bombs):
            if (
                desired_bomb_positions[num_bomb] == bomb.position
                and num_bomb not in agent_indexed_by_kicked_bomb
            ):
                bomb.stop()
            else:
                bomb.position = desired_bomb_positions[num_bomb]

        for num_agent, agent in enumerate(alive_agents):
            if desired_agent_positions[num_agent] != agent.position:
                agent.move(int(actions[agent.agent_id]))
                if utility.position_is_powerup(curr_board, agent.position):
                    agent.pick_up(
                        constants.Item(int(curr_board[agent.position])),
                        max_blast_strength=max_blast_strength,
                    )

        # 8. Tick & chain-explode bombs (upstream lines 429-467)
        exploded_map = np.zeros_like(curr_board)
        cell_blast_owners: dict[tuple[int, int], set[int]] = defaultdict(set)
        has_new_explosions = False

        for bomb in curr_bombs:
            bomb.tick()
            if bomb.exploded():
                has_new_explosions = True
            elif int(curr_board[bomb.position]) == constants.Item.Flames.value:
                bomb.fire()
                has_new_explosions = True

        while has_new_explosions:
            next_bombs: list[characters.Bomb] = []
            has_new_explosions = False
            for bomb in curr_bombs:
                if not bomb.exploded():
                    next_bombs.append(bomb)
                    continue

                bomb.bomber.incr_ammo()
                owner_id = bomb.bomber.agent_id
                for _, indices in bomb.explode().items():
                    for r, c in indices:
                        if not (0 <= r < board_size and 0 <= c < board_size):
                            break
                        if int(curr_board[r, c]) == constants.Item.Rigid.value:
                            break
                        exploded_map[r, c] = 1
                        cell_blast_owners[(r, c)].add(owner_id)
                        if int(curr_board[r, c]) == constants.Item.Wood.value:
                            break

            curr_bombs = next_bombs
            for bomb in curr_bombs:
                if bomb.in_range(exploded_map):
                    bomb.fire()
                    has_new_explosions = True

        # 9. Redraw surviving bombs and new flames (upstream lines 468-478)
        for bomb in curr_bombs:
            curr_board[bomb.position] = constants.Item.Bomb.value

        flame_positions = np.where(exploded_map == 1)
        for row, col in zip(flame_positions[0].tolist(), flame_positions[1].tolist()):
            owners = tuple(sorted(cell_blast_owners[(row, col)]))
            curr_flames.append(characters.Flame((row, col), owner_ids=owners))
        for flame in curr_flames:
            curr_board[flame.position] = constants.Item.Flames.value

        # 10. Kill agents standing on flames; draw living agents (upstream lines 479-485)
        for agent in alive_agents:
            if int(curr_board[agent.position]) == constants.Item.Flames.value:
                agent.die()
                if step_events is not None:
                    pos = agent.position
                    new_owners = sorted(cell_blast_owners.get(pos, set()))
                    pre_owners = sorted(preexisting_flame_owners.get(pos, set()))
                    walked_into_existing_flame = (pos in preexisting_flame_owners) and (
                        len(new_owners) == 0
                    )
                    owners = new_owners if new_owners else pre_owners
                    teammate_id = (
                        agent.teammate.value - constants.Item.Agent0.value
                        if agent.teammate != constants.Item.AgentDummy
                        else None
                    )
                    if walked_into_existing_flame:
                        cause = "walked_into_flame"
                    elif agent.agent_id in owners:
                        cause = "self_bomb"
                    elif teammate_id is not None and teammate_id in owners:
                        cause = "teammate_bomb"
                    elif owners:
                        cause = "enemy_bomb"
                    else:
                        cause = "unknown_flame"
                    step_events.append(
                        {
                            "type": "death",
                            "agent_id": agent.agent_id,
                            "position": [pos[0], pos[1]],
                            "cause": cause,
                            "killer_ids": owners,
                            "walked_into_flame": walked_into_existing_flame,
                        }
                    )
            else:
                curr_board[agent.position] = utility.agent_value(agent.agent_id)

        return curr_board, curr_agents, curr_bombs, curr_items, curr_flames

    @staticmethod
    def get_observations(
        curr_board: np.ndarray,
        agents: Sequence[characters.Bomber],
        bombs: Sequence[characters.Bomb],
        flames: Sequence[characters.Flame],
        is_partially_observable: bool,
        agent_view_size: int | None,
        game_type: constants.GameType,
        game_env: str = "pommerman_bench",
        step_count: int = 0,
        radio_from_agent: dict[constants.Item, tuple[int, ...]] | None = None,
    ) -> list[dict[str, Any]]:
        """Build per-agent observation dicts (upstream forward_model.py:488-570, v2.py:75-81)."""
        board_size = len(curr_board)

        def in_view_range(position: tuple[int, int], v_row: int, v_col: int) -> bool:
            assert agent_view_size is not None
            row, col = position
            return (
                row >= v_row - agent_view_size
                and row <= v_row + agent_view_size
                and col >= v_col - agent_view_size
                and col <= v_col + agent_view_size
            )

        def make_bomb_maps(position: tuple[int, int]):
            blast_strengths = np.zeros((board_size, board_size), dtype=np.float64)
            life = np.zeros((board_size, board_size), dtype=np.float64)
            moving_direction = np.zeros((board_size, board_size), dtype=np.float64)
            for bomb in bombs:
                x, y = bomb.position
                if not is_partially_observable or in_view_range(position, x, y):
                    blast_strengths[x, y] = bomb.blast_strength
                    life[x, y] = bomb.life
                    if bomb.moving_direction is not None:
                        moving_direction[x, y] = bomb.moving_direction.value
            return blast_strengths, life, moving_direction

        def make_flame_map(position: tuple[int, int]):
            life = np.zeros((board_size, board_size), dtype=np.float64)
            for flame in flames:
                x, y = flame.position
                if not is_partially_observable or in_view_range(position, x, y):
                    # +1 matches upstream forward_model.py:522-525 (2 -> 1 -> 0 -> dead)
                    life[x, y] = flame.life + 1
            return life

        alive_agents = [
            utility.agent_value(agent.agent_id)
            for agent in agents
            if agent.is_alive
        ]

        observations: list[dict[str, Any]] = []
        for agent in agents:
            agent_obs: dict[str, Any] = {"alive": list(alive_agents)}
            board = curr_board.copy()
            if is_partially_observable:
                row, col = agent.position
                assert agent_view_size is not None
                r0 = max(0, row - agent_view_size)
                r1 = min(board_size, row + agent_view_size + 1)
                c0 = max(0, col - agent_view_size)
                c1 = min(board_size, col + agent_view_size + 1)
                masked = np.full(
                    (board_size, board_size),
                    constants.Item.Fog.value,
                    dtype=board.dtype,
                )
                masked[r0:r1, c0:c1] = board[r0:r1, c0:c1]
                board = masked

            agent_obs["board"] = board
            bbs, bl, bmd = make_bomb_maps(agent.position)
            agent_obs["bomb_blast_strength"] = bbs
            agent_obs["bomb_life"] = bl
            agent_obs["bomb_moving_direction"] = bmd
            agent_obs["flame_life"] = make_flame_map(agent.position)
            agent_obs["game_type"] = game_type.value
            agent_obs["game_env"] = game_env
            agent_obs["step_count"] = step_count

            agent_obs["position"] = agent.position
            agent_obs["blast_strength"] = agent.blast_strength
            agent_obs["can_kick"] = agent.can_kick
            agent_obs["teammate"] = agent.teammate
            agent_obs["ammo"] = agent.ammo
            agent_obs["enemies"] = list(agent.enemies)

            if game_type == constants.GameType.TeamRadio and radio_from_agent is not None:
                agent_obs["message"] = radio_from_agent[agent.teammate]

            observations.append(agent_obs)

        return observations

    @staticmethod
    def get_done(
        agents: Sequence[characters.Bomber],
        step_count: int,
        max_steps: int,
        game_type: constants.GameType,
        training_agent: int | None = None,
    ) -> bool:
        """Termination check (upstream forward_model.py:573-588)."""
        alive = [agent for agent in agents if agent.is_alive]
        alive_ids = sorted(agent.agent_id for agent in alive)
        if step_count >= max_steps:
            return True
        if game_type in (constants.GameType.FFA, constants.GameType.OneVsOne):
            if training_agent is not None and training_agent not in alive_ids:
                return True
            return len(alive) <= 1
        if len(alive_ids) <= 1 or alive_ids == [0, 2] or alive_ids == [1, 3]:
            return True
        return False

    @staticmethod
    def get_rewards(
        agents: Sequence[characters.Bomber],
        game_type: constants.GameType,
        step_count: int,
        max_steps: int,
    ) -> list[int]:
        """Reward calculation (upstream forward_model.py:629-673)."""
        alive_agents = [num for num, agent in enumerate(agents) if agent.is_alive]
        if game_type == constants.GameType.FFA:
            if len(alive_agents) == 1:
                return [2 * int(agent.is_alive) - 1 for agent in agents]
            if step_count >= max_steps:
                return [-1] * 4
            return [int(agent.is_alive) - 1 for agent in agents]
        if game_type == constants.GameType.OneVsOne:
            if len(alive_agents) == 1:
                return [2 * int(agent.is_alive) - 1 for agent in agents]
            if step_count >= max_steps:
                return [-1] * 2
            return [0, 0]
        # Team / TeamRadio
        if alive_agents in ([0, 2], [0], [2]):
            return [1, -1, 1, -1]
        if alive_agents in ([1, 3], [1], [3]):
            return [-1, 1, -1, 1]
        if step_count >= max_steps or len(alive_agents) == 0:
            return [-1] * 4
        return [0] * 4

    @staticmethod
    def get_info(
        done: bool,
        rewards: Sequence[int],
        game_type: constants.GameType,
        agents: Sequence[characters.Bomber],
    ) -> dict[str, Any]:
        """Outcome info dict (upstream forward_model.py:591-626)."""
        if game_type in (constants.GameType.FFA, constants.GameType.OneVsOne):
            alive = [agent for agent in agents if agent.is_alive]
            if done:
                if len(alive) != 1:
                    return {"result": constants.Result.Tie}
                return {
                    "result": constants.Result.Win,
                    "winners": [num for num, r in enumerate(rewards) if r == 1],
                }
            return {"result": constants.Result.Incomplete}
        if done:
            if list(rewards) == [-1] * 4:
                return {"result": constants.Result.Tie}
            return {
                "result": constants.Result.Win,
                "winners": [num for num, r in enumerate(rewards) if r == 1],
            }
        return {"result": constants.Result.Incomplete}


def forward(
    state: GameState,
    actions: Sequence[int | Sequence[int]],
    *,
    training_agent: int | None = None,
) -> tuple[GameState, list[dict[str, Any]], list[int], bool, dict[str, Any]]:
    """Pure functional transition: forward(state, actions) -> (next_state, obs, rewards, done, info).

    Never mutates `state`; intended for online tree search and rollout planning.
    """
    nxt = state.clone()
    personal_actions: list[int] = []
    if nxt.game_type == constants.GameType.TeamRadio:
        for agent_act, agent in zip(actions, nxt.agents):
            if isinstance(agent_act, (int, np.integer)) or not agent.is_alive:
                move = int(agent_act[0]) if isinstance(agent_act, (list, tuple)) else int(agent_act)
                personal_actions.append(move)
                radio = (0,) * nxt.radio_num_words
            elif isinstance(agent_act, (list, tuple)):
                personal_actions.append(int(agent_act[0]))
                radio = tuple(int(w) for w in agent_act[1 : 1 + nxt.radio_num_words])
            else:
                raise constants.InvalidAction(f"Invalid TeamRadio action: {agent_act!r}")
            nxt.radio_from_agent[getattr(constants.Item, f"Agent{agent.agent_id}")] = radio
    else:
        personal_actions = [int(a[0]) if isinstance(a, (list, tuple)) else int(a) for a in actions]

    nxt.board, nxt.agents, nxt.bombs, nxt.items, nxt.flames = ForwardModel.step(
        personal_actions,
        nxt.board,
        nxt.agents,
        nxt.bombs,
        nxt.items,
        nxt.flames,
        max_blast_strength=nxt.max_blast_strength,
    )
    nxt.step_count += 1
    round_rules.apply_collapse(nxt)
    done = ForwardModel.get_done(
        nxt.agents, nxt.step_count, nxt.max_steps, nxt.game_type, training_agent
    )
    obs = ForwardModel.get_observations(
        nxt.board,
        nxt.agents,
        nxt.bombs,
        nxt.flames,
        nxt.is_partially_observable,
        nxt.agent_view_size,
        nxt.game_type,
        step_count=nxt.step_count,
        radio_from_agent=nxt.radio_from_agent,
    )
    round_rules.annotate_observations(obs, nxt)
    rewards = ForwardModel.get_rewards(
        nxt.agents, nxt.game_type, nxt.step_count, nxt.max_steps
    )
    info = ForwardModel.get_info(done, rewards, nxt.game_type, nxt.agents)
    return nxt, obs, rewards, done, info
