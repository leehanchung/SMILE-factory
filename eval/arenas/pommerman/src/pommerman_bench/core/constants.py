"""Core constants and enums ported from upstream MultiAgentLearning/playground.

Upstream reference: pommerman/constants.py (lines 7-138).
Core module uses Python stdlib only (no gym dependency).
"""
from __future__ import annotations

from enum import Enum

BOARD_SIZE = 11
NUM_RIGID = 36
NUM_WOOD = 36
NUM_ITEMS = 20

BOARD_SIZE_ONE_VS_ONE = 8
NUM_RIGID_ONE_VS_ONE = 16
NUM_WOOD_ONE_VS_ONE = 16
NUM_ITEMS_ONE_VS_ONE = 10

AGENT_VIEW_SIZE = 4  # 2*4 + 1 = 9x9 partial observation window
DEFAULT_BLAST_STRENGTH = 2
DEFAULT_BOMB_LIFE = 9  # Bomb spawned with life = DEFAULT_BOMB_LIFE + 1 = 10, ticks to 9 on placement step
FIRST_COLLAPSE = 500
MAX_STEPS = 800
RADIO_VOCAB_SIZE = 8
RADIO_NUM_WORDS = 2


class Item(Enum):
    """Board items and agent IDs (upstream pommerman/constants.py:75-100)."""

    Passage = 0
    Rigid = 1
    Wood = 2
    Bomb = 3
    Flames = 4
    Fog = 5
    ExtraBomb = 6
    IncrRange = 7
    Kick = 8
    AgentDummy = 9
    Agent0 = 10
    Agent1 = 11
    Agent2 = 12
    Agent3 = 13


class GameType(Enum):
    """Game modes (upstream pommerman/constants.py:102-116)."""

    FFA = 1
    Team = 2
    TeamRadio = 3
    OneVsOne = 4


class Action(Enum):
    """Discrete agent actions (upstream pommerman/constants.py:118-126)."""

    Stop = 0
    Up = 1
    Down = 2
    Left = 3
    Right = 4
    Bomb = 5


class Result(Enum):
    """Game outcome status (upstream pommerman/constants.py:128-134)."""

    Win = 0
    Loss = 1
    Tie = 2
    Incomplete = 3


class InvalidAction(Exception):
    """Raised on invalid directional or action inputs."""
