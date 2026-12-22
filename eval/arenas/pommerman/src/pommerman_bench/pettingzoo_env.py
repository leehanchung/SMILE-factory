"""PettingZoo ParallelEnv wrapper around the gym-free PommermanEnv."""
from __future__ import annotations

import functools
from typing import Any

import numpy as np

from .core import GameType, Item, PommermanConfig, PommermanEnv

try:
    from gymnasium import spaces
    from pettingzoo import ParallelEnv as _BaseParallelEnv
except ImportError:  # pragma: no cover - optional extra
    spaces = None

    class _BaseParallelEnv:  # type: ignore[no-redef]
        pass


class PommermanParallelEnv(_BaseParallelEnv):
    """PettingZoo ParallelEnv interface for FFA, Team, and TeamRadio modes."""

    metadata = {"name": "pommerman_bench_v0", "is_parallelizable": True}

    def __init__(
        self,
        config: PommermanConfig | None = None,
        mode: str = "team",
    ) -> None:
        self._env = PommermanEnv(config=config, mode=None if config else mode)
        self.possible_agents = [f"agent_{i}" for i in range(self._env.num_agents)]
        self.agents: list[str] = []
        self._agent_id_map = {name: i for i, name in enumerate(self.possible_agents)}

    @functools.lru_cache(maxsize=None)
    def observation_space(self, agent: str):
        if spaces is None:
            raise ImportError(
                "Install optional 'pettingzoo' dependencies to query gymnasium spaces."
            )
        bs = self._env.config.board_size
        obs_spaces: dict[str, Any] = {
            "board": spaces.Box(0, len(Item), shape=(bs, bs), dtype=np.uint8),
            "bomb_blast_strength": spaces.Box(0, bs, shape=(bs, bs), dtype=np.float32),
            "bomb_life": spaces.Box(0, 25, shape=(bs, bs), dtype=np.float32),
            "bomb_moving_direction": spaces.Box(0, 5, shape=(bs, bs), dtype=np.float32),
            "flame_life": spaces.Box(0, 10, shape=(bs, bs), dtype=np.float32),
            "position": spaces.Box(0, bs - 1, shape=(2,), dtype=np.int32),
            "ammo": spaces.Discrete(11),
            "blast_strength": spaces.Discrete(bs + 1),
            "can_kick": spaces.Discrete(2),
            "step_count": spaces.Discrete(self._env.config.max_steps + 2),
        }
        if self._env.config.game_type == GameType.TeamRadio:
            obs_spaces["message"] = spaces.MultiDiscrete(
                [self._env.config.radio_vocab_size] * self._env.config.radio_num_words
            )
        return spaces.Dict(obs_spaces)

    @functools.lru_cache(maxsize=None)
    def action_space(self, agent: str):
        if spaces is None:
            raise ImportError(
                "Install optional 'pettingzoo' dependencies to query gymnasium spaces."
            )
        if self._env.config.game_type == GameType.TeamRadio:
            return spaces.MultiDiscrete(
                [6] + [self._env.config.radio_vocab_size] * self._env.config.radio_num_words
            )
        return spaces.Discrete(6)

    def _pack_obs(self, raw_obs: dict[str, Any]) -> dict[str, Any]:
        packed: dict[str, Any] = {
            "board": np.asarray(raw_obs["board"], dtype=np.uint8),
            "bomb_blast_strength": np.asarray(raw_obs["bomb_blast_strength"], dtype=np.float32),
            "bomb_life": np.asarray(raw_obs["bomb_life"], dtype=np.float32),
            "bomb_moving_direction": np.asarray(raw_obs["bomb_moving_direction"], dtype=np.float32),
            "flame_life": np.asarray(raw_obs["flame_life"], dtype=np.float32),
            "position": np.asarray(raw_obs["position"], dtype=np.int32),
            "ammo": int(raw_obs["ammo"]),
            "blast_strength": int(raw_obs["blast_strength"]),
            "can_kick": int(bool(raw_obs["can_kick"])),
            "step_count": int(raw_obs["step_count"]),
        }
        if "message" in raw_obs:
            packed["message"] = np.asarray(raw_obs["message"], dtype=np.int64)
        return packed

    def reset(
        self,
        seed: int | None = None,
        options: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
        init_state = options.get("init_state") if options else None
        raw_obs_list = self._env.reset(seed=seed, init_state=init_state)
        self.agents = list(self.possible_agents)
        observations = {
            name: self._pack_obs(raw_obs_list[i])
            for i, name in enumerate(self.agents)
        }
        infos = {
            name: {"raw_obs": raw_obs_list[i]}
            for i, name in enumerate(self.agents)
        }
        return observations, infos

    def step(
        self,
        actions: dict[str, Any],
    ) -> tuple[
        dict[str, Any],
        dict[str, float],
        dict[str, bool],
        dict[str, bool],
        dict[str, dict[str, Any]],
    ]:
        if not self.agents:
            return {}, {}, {}, {}, {}

        action_list = []
        is_radio = self._env.config.game_type == GameType.TeamRadio
        for name in self.possible_agents:
            act = actions.get(name, [0, 0, 0] if is_radio else 0)
            if isinstance(act, np.ndarray):
                act = act.tolist()
            action_list.append(act)

        raw_obs_list, raw_rewards, done, raw_info = self._env.step(action_list)
        truncated = bool(done and self._env.state.step_count >= self._env.config.max_steps)
        terminated = bool(done and not truncated)

        observations = {
            name: self._pack_obs(raw_obs_list[i])
            for i, name in enumerate(self.agents)
        }
        rewards = {name: float(raw_rewards[i]) for i, name in enumerate(self.agents)}
        terminations = {name: terminated for name in self.agents}
        truncations = {name: truncated for name in self.agents}
        infos = {
            name: {"raw_obs": raw_obs_list[i], "game_info": raw_info}
            for i, name in enumerate(self.agents)
        }
        if done:
            self.agents = []
        return observations, rewards, terminations, truncations, infos

    def clone(self) -> PommermanParallelEnv:
        copied = PommermanParallelEnv(config=self._env.config)
        copied._env = self._env.clone()
        copied.agents = list(self.agents)
        return copied

    def close(self) -> None:
        pass
