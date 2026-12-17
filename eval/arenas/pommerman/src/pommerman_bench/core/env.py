"""Plain Pommerman environment (gym-free, pure Python + numpy).

Exposes:
  - reset(seed=None, init_state=None) -> list[dict]
  - step(actions) -> (obs, rewards, done, info)
  - clone() -> PommermanEnv
  - get_state() / set_state(state)
"""
from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any, Sequence

import numpy as np

from . import characters, constants, forward_model, round_rules, utility


@dataclass(frozen=True)
class PommermanConfig:
    """Configuration for FFA, Team (2018), and TeamRadio (2019) rules."""

    game_type: constants.GameType = constants.GameType.Team
    board_size: int = constants.BOARD_SIZE
    num_rigid: int = constants.NUM_RIGID
    num_wood: int = constants.NUM_WOOD
    num_items: int = constants.NUM_ITEMS
    max_steps: int = constants.MAX_STEPS
    is_partially_observable: bool = True
    agent_view_size: int | None = constants.AGENT_VIEW_SIZE
    radio_vocab_size: int = constants.RADIO_VOCAB_SIZE
    radio_num_words: int = constants.RADIO_NUM_WORDS
    max_blast_strength: int | None = None  # Defaults to agent_view_size or 10 (upstream v0.py:188)
    # Optional arcade round rules (round clock + "Hurry Up!" arena collapse).
    # None keeps classic Pommerman. See core/round_rules.py.
    hurry_up_step: int | None = None
    hurry_up_rings: int = round_rules.DEFAULT_HURRY_UP_RINGS
    round_seconds: float | None = None

    @property
    def arcade(self) -> bool:
        return self.hurry_up_step is not None

    def round_rule_fields(self) -> dict[str, Any]:
        """Config keys to persist in game logs (empty for classic rules)."""
        if self.hurry_up_step is None:
            return {}
        return {
            "rules": "arcade",
            "hurry_up_step": self.hurry_up_step,
            "hurry_up_rings": self.hurry_up_rings,
            "round_seconds": self.round_seconds,
        }

    @property
    def effective_max_blast_strength(self) -> int:
        if self.max_blast_strength is not None:
            return self.max_blast_strength
        return self.agent_view_size or 10

    @classmethod
    def from_mode(cls, mode: str, **overrides: Any) -> PommermanConfig:
        norm = mode.lower().replace("-", "_")
        if norm in ("ffa", "pommeffacompetition_v0"):
            base: dict[str, Any] = {
                "game_type": constants.GameType.FFA,
                "is_partially_observable": False,
                "agent_view_size": None,
            }
        elif norm in ("team", "team2018", "pommeteamcompetition_v0"):
            base = {
                "game_type": constants.GameType.Team,
                "is_partially_observable": True,
                "agent_view_size": constants.AGENT_VIEW_SIZE,
            }
        elif norm in ("team_radio", "teamradio", "radio", "team2019", "pommeradiocompetition_v2"):
            base = {
                "game_type": constants.GameType.TeamRadio,
                "is_partially_observable": True,
                "agent_view_size": constants.AGENT_VIEW_SIZE,
            }
        else:
            raise ValueError(f"Unknown Pommerman mode: {mode!r} (expected ffa, team, or team_radio)")
        rules = str(overrides.pop("rules", None) or "classic").lower()
        if rules == "arcade":
            steps = int(overrides.get("max_steps") or round_rules.DEFAULT_ROUND_STEPS)
            base["max_steps"] = steps
            base["round_seconds"] = round_rules.DEFAULT_ROUND_SECONDS
            base["hurry_up_step"] = int(steps * round_rules.DEFAULT_HURRY_UP_FRACTION)
        elif rules != "classic":
            raise ValueError(f"Unknown rules: {rules!r} (expected classic or arcade)")
        base.update(overrides)
        return cls(**base)

    @classmethod
    def from_log_dict(cls, cfg: dict[str, Any]) -> PommermanConfig:
        """Rebuild a config from a game log's `config` block (classic or arcade)."""
        overrides: dict[str, Any] = {
            "board_size": cfg.get("board_size", 11),
            "max_steps": cfg.get("max_steps", 800),
            "is_partially_observable": cfg.get("is_partially_observable", True),
            "agent_view_size": cfg.get("agent_view_size", 4),
            "radio_vocab_size": cfg.get("radio_vocab_size", 8),
            "radio_num_words": cfg.get("radio_num_words", 2),
            "max_blast_strength": cfg.get("max_blast_strength"),
        }
        if cfg.get("hurry_up_step") is not None:
            overrides["hurry_up_step"] = int(cfg["hurry_up_step"])
            overrides["hurry_up_rings"] = int(cfg.get("hurry_up_rings", round_rules.DEFAULT_HURRY_UP_RINGS))
            if cfg.get("round_seconds") is not None:
                overrides["round_seconds"] = float(cfg["round_seconds"])
        return cls.from_mode(cfg["mode"], **overrides)


class PommermanEnv:
    """Authoritative, gym-free Pommerman environment with fast cloning."""

    def __init__(self, config: PommermanConfig | None = None, mode: str | None = None) -> None:
        if config is not None:
            self.config = config
        elif mode is not None:
            self.config = PommermanConfig.from_mode(mode)
        else:
            self.config = PommermanConfig.from_mode("team")

        self.model = forward_model.ForwardModel()
        self.training_agent: int | None = None
        self._state: forward_model.GameState | None = None
        self.last_step_events: list[dict[str, Any]] = []

    @property
    def num_agents(self) -> int:
        return 2 if self.config.game_type == constants.GameType.OneVsOne else 4

    @property
    def state(self) -> forward_model.GameState:
        if self._state is None:
            raise RuntimeError("Environment not reset yet. Call reset() first.")
        return self._state

    def reset(
        self,
        seed: int | None = None,
        init_state: forward_model.GameState | dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        self.last_step_events = []
        if init_state is not None:
            if isinstance(init_state, forward_model.GameState):
                self._state = init_state.clone()
            else:
                self._state = forward_model.GameState.from_dict(
                    init_state,
                    game_type=self.config.game_type,
                    is_partially_observable=self.config.is_partially_observable,
                    agent_view_size=self.config.agent_view_size,
                    max_steps=self.config.max_steps,
                    max_blast_strength=self.config.effective_max_blast_strength,
                    radio_vocab_size=self.config.radio_vocab_size,
                    radio_num_words=self.config.radio_num_words,
                    **self._round_state_kwargs(),
                )
            return self.get_observations()

        rng = random.Random(seed)
        board = utility.make_board(
            self.config.board_size,
            self.config.num_rigid,
            self.config.num_wood,
            self.num_agents,
            rng=rng,
        )
        items = utility.make_items(board, self.config.num_items, rng=rng)
        agents: list[characters.Bomber] = []
        for agent_id in range(self.num_agents):
            bomber = characters.Bomber(agent_id, self.config.game_type)
            pos = np.where(board == utility.agent_value(agent_id))
            bomber.set_start_position((int(pos[0][0]), int(pos[1][0])))
            bomber.reset()
            agents.append(bomber)

        radio_from_agent = {
            getattr(constants.Item, f"Agent{i}"): (0,) * self.config.radio_num_words
            for i in range(4)
        }
        self._state = forward_model.GameState(
            board=board,
            agents=agents,
            bombs=[],
            items=items,
            flames=[],
            step_count=0,
            game_type=self.config.game_type,
            board_size=self.config.board_size,
            is_partially_observable=self.config.is_partially_observable,
            agent_view_size=self.config.agent_view_size,
            max_steps=self.config.max_steps,
            max_blast_strength=self.config.effective_max_blast_strength,
            radio_vocab_size=self.config.radio_vocab_size,
            radio_num_words=self.config.radio_num_words,
            radio_from_agent=radio_from_agent,
            **self._round_state_kwargs(),
        )
        return self.get_observations()

    def _round_state_kwargs(self) -> dict[str, Any]:
        if self.config.hurry_up_step is None:
            return {}
        return {
            "hurry_up_step": self.config.hurry_up_step,
            "hurry_up_rings": self.config.hurry_up_rings,
            "round_seconds": self.config.round_seconds,
        }

    def get_observations(self) -> list[dict[str, Any]]:
        st = self.state
        obs = self.model.get_observations(
            st.board,
            st.agents,
            st.bombs,
            st.flames,
            st.is_partially_observable,
            st.agent_view_size,
            st.game_type,
            step_count=st.step_count,
            radio_from_agent=st.radio_from_agent,
        )
        round_rules.annotate_observations(obs, st)
        return obs

    def step(
        self,
        actions: Sequence[int | Sequence[int]],
    ) -> tuple[list[dict[str, Any]], list[int], bool, dict[str, Any]]:
        st = self.state
        personal_actions: list[int] = []
        if st.game_type == constants.GameType.TeamRadio:
            for agent_act, agent in zip(actions, st.agents):
                if isinstance(agent_act, (int, np.integer)) or not agent.is_alive:
                    move = (
                        int(agent_act[0])
                        if isinstance(agent_act, (list, tuple))
                        else int(agent_act)
                    )
                    personal_actions.append(move)
                    radio = (0,) * st.radio_num_words
                elif isinstance(agent_act, (list, tuple)):
                    personal_actions.append(int(agent_act[0]))
                    radio = tuple(int(w) for w in agent_act[1 : 1 + st.radio_num_words])
                else:
                    raise constants.InvalidAction(f"Invalid TeamRadio action: {agent_act!r}")
                st.radio_from_agent[getattr(constants.Item, f"Agent{agent.agent_id}")] = radio
        else:
            personal_actions = [
                int(a[0]) if isinstance(a, (list, tuple)) else int(a) for a in actions
            ]

        events: list[dict[str, Any]] = []
        st.board, st.agents, st.bombs, st.items, st.flames = self.model.step(
            personal_actions,
            st.board,
            st.agents,
            st.bombs,
            st.items,
            st.flames,
            max_blast_strength=st.max_blast_strength,
            step_events=events,
        )
        st.step_count += 1
        round_rules.apply_collapse(st, events)
        self.last_step_events = events

        done = self.model.get_done(
            st.agents, st.step_count, st.max_steps, st.game_type, self.training_agent
        )
        obs = self.get_observations()
        rewards = self.model.get_rewards(
            st.agents, st.game_type, st.step_count, st.max_steps
        )
        info = self.model.get_info(done, rewards, st.game_type, st.agents)
        return obs, rewards, done, info

    def get_state(self) -> forward_model.GameState:
        return self.state.clone()

    def set_state(self, state: forward_model.GameState) -> None:
        self._state = state.clone()

    def state_digest(self) -> str:
        return self.state.digest()

    def clone(self) -> PommermanEnv:
        copied = PommermanEnv(config=self.config)
        copied.training_agent = self.training_agent
        if self._state is not None:
            copied._state = self._state.clone()
        copied.last_step_events = list(self.last_step_events)
        return copied
