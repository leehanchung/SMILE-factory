"""Seat factory and exports."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .agy_seat import DEFAULT_AGY_ASK_LIST, AgyProvider, AgySeat, default_agy_settings
from .claude_seat import ClaudeCLIProvider, ClaudeSeat
from .code_seat import CodeSeat
from .codex_seat import CodexCLIProvider, CodexSeat
from .llm_seat import (
    AnthropicProvider,
    GeminiProvider,
    LLMProvider,
    LLMResponse,
    LLMSeat,
    OpenAICompatProvider,
    extract_llm_thought,
    format_obs_ascii,
    format_obs_json,
    make_llm_provider,
    parse_llm_action,
    parse_llm_action_strict,
)
from .local import LocalAgentSeat
from .protocol import (
    Seat,
    SeatAction,
    deserialize_obs,
    make_act_request,
    parse_act_response,
    serialize_obs,
)


def make_seat(
    spec: str,
    *,
    timeout_ms: int = 100,
    obs_encoding: str = "ascii",
    llm_timeout_s: float = 30.0,
    max_retries: int = 0,
    agy_cwd_root: str | Path | None = None,
) -> Seat:
    """Instantiate a Seat from a CLI/config spec string.

    Supported specs:
      - simple | random | stop
      - code:<path.py>
      - llm:<provider>/<model>
      - agy:<model>
      - claude:<model>
    """
    s = spec.strip()
    low = s.lower()
    if low in ("simple", "random", "stop"):
        return LocalAgentSeat(low)
    if s.startswith("code:"):
        return CodeSeat(s[len("code:") :], timeout_ms=timeout_ms)
    if s.startswith("llm:"):
        return LLMSeat(
            s[len("llm:") :],
            obs_encoding=obs_encoding,
            timeout_s=llm_timeout_s,
            max_retries=max_retries,
        )
    if s.startswith("agy:"):
        return AgySeat(
            s[len("agy:") :],
            obs_encoding=obs_encoding,
            timeout_s=llm_timeout_s,
            max_retries=max_retries,
            cwd_root=agy_cwd_root,
        )
    if s.startswith("claude:"):
        return ClaudeSeat(
            s[len("claude:") :],
            obs_encoding=obs_encoding,
            timeout_s=llm_timeout_s,
            max_retries=max_retries,
        )
    if s.startswith("codex:"):
        return CodexSeat(
            s[len("codex:") :],
            obs_encoding=obs_encoding,
            timeout_s=llm_timeout_s,
            max_retries=max_retries,
        )
    raise ValueError(
        f"Unknown seat spec {spec!r}. Expected simple, random, stop, "
        "code:<path.py>, llm:<provider>/<model>, agy:<model>, claude:<model>, or codex:<model>."
    )


def load_match_config(path: str | Path) -> dict[str, Any]:
    """Load match configuration from YAML or JSON."""
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if p.suffix.lower() == ".json":
        return json.loads(text)
    return yaml.safe_load(text)


__all__ = [
    "AgyProvider",
    "AgySeat",
    "AnthropicProvider",
    "ClaudeCLIProvider",
    "ClaudeSeat",
    "CodeSeat",
    "CodexCLIProvider",
    "CodexSeat",
    "DEFAULT_AGY_ASK_LIST",
    "GeminiProvider",
    "LLMProvider",
    "LLMResponse",
    "LLMSeat",
    "LocalAgentSeat",
    "OpenAICompatProvider",
    "Seat",
    "SeatAction",
    "default_agy_settings",
    "deserialize_obs",
    "extract_llm_thought",
    "format_obs_ascii",
    "format_obs_json",
    "load_match_config",
    "make_act_request",
    "make_llm_provider",
    "make_seat",
    "parse_act_response",
    "parse_llm_action",
    "parse_llm_action_strict",
    "serialize_obs",
]
