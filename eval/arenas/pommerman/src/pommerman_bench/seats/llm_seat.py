"""LLM seat adapter with OpenAI-compatible (incl. vLLM/SGLang), Anthropic, and Gemini backends.

API keys are read strictly from environment variables and never hardcoded or logged.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import json
import os
import re
import time
from typing import Any, Callable
import urllib.error
import urllib.request

import numpy as np

from ..core.constants import Action, GameType, Item
from ..core.env import PommermanConfig
from ..core.round_rules import format_clock
from .protocol import Seat, SeatAction, serialize_obs

# Approximate USD per 1M (input, output) tokens for cost estimation.
_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "claude-haiku-4-5": (0.80, 4.00),
    "claude-sonnet-4": (3.00, 15.00),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.5-pro": (1.25, 10.00),
}

_TILE_ASCII: dict[int, str] = {
    Item.Passage.value: ".",
    Item.Rigid.value: "#",
    Item.Wood.value: "W",
    Item.Bomb.value: "B",
    Item.Flames.value: "*",
    Item.Fog.value: "?",
    Item.ExtraBomb.value: "+",
    Item.IncrRange.value: "R",
    Item.Kick.value: "K",
    Item.AgentDummy.value: "D",
    Item.Agent0.value: "0",
    Item.Agent1.value: "1",
    Item.Agent2.value: "2",
    Item.Agent3.value: "3",
}

_ACTION_NAME_MAP: dict[str, int] = {
    "STOP": 0,
    "UP": 1,
    "DOWN": 2,
    "LEFT": 3,
    "RIGHT": 4,
    "BOMB": 5,
}


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    low = model.lower()
    for prefix, (in_p, out_p) in _PRICE_PER_1M.items():
        if prefix in low:
            return (prompt_tokens * in_p + completion_tokens * out_p) / 1_000_000.0
    return 0.0


def format_obs_ascii(obs: dict[str, Any], seat_id: int) -> str:
    """Compact ASCII board + bomb timer table + agent status."""
    board = np.asarray(obs["board"], dtype=int)
    bomb_life = np.asarray(obs["bomb_life"], dtype=int)
    bomb_str = np.asarray(obs["bomb_blast_strength"], dtype=int)
    flame_life = np.asarray(obs["flame_life"], dtype=int)
    h, w = board.shape

    lines = [
        f"Step {obs.get('step_count', 0)} | You are Agent {seat_id} at {tuple(obs['position'])} "
        f"| ammo={obs['ammo']} range={obs['blast_strength']} kick={obs['can_kick']}",
        f"Teammate: {obs['teammate']} | Alive: {obs['alive']}",
        "Legend: .=passage #=rigid W=wood B=bomb *=flame ?=fog +=ammo R=range K=kick 0-3=agents",
        "   " + " ".join(f"{c}" for c in range(w)),
    ]
    for r in range(h):
        row_chars = [_TILE_ASCII.get(int(board[r, c]), "?") for c in range(w)]
        lines.append(f"{r:2d} " + " ".join(row_chars))

    bombs_desc = []
    b_locs = np.where(bomb_life > 0)
    for r, c in zip(b_locs[0].tolist(), b_locs[1].tolist()):
        bombs_desc.append(f"({r},{c} life={bomb_life[r,c]} range={bomb_str[r,c]})")
    if bombs_desc:
        lines.append("Bombs: " + ", ".join(bombs_desc))

    f_locs = np.where(flame_life > 0)
    if len(f_locs[0]) > 0:
        flames_desc = [
            f"({r},{c} ttl={flame_life[r,c]})"
            for r, c in zip(f_locs[0].tolist(), f_locs[1].tolist())
        ]
        lines.append("Flames: " + ", ".join(flames_desc))

    if "message" in obs:
        lines.append(f"Teammate radio message: {list(obs['message'])}")

    lines.extend(_format_round_lines(obs))
    return "\n".join(lines)


def _format_round_lines(obs: dict[str, Any]) -> list[str]:
    """Arcade round clock + Hurry Up collapse warning (absent under classic rules)."""
    if "time_left_s" not in obs:
        return []
    clock = format_clock(float(obs["time_left_s"]))
    upcoming = obs.get("collapse_next") or []
    nxt = ", ".join(f"({r},{c}) in {eta}" for r, c, eta in upcoming)
    if obs.get("hurry_up"):
        return [
            f"Clock {clock} left ({obs.get('steps_left')} steps). HURRY UP! Rigid walls are dropping "
            "from the outer edge inward; anything on a dropping tile dies. "
            f"Next walls (row,col) in N steps: {nxt}"
        ]
    return [
        f"Clock {clock} left ({obs.get('steps_left')} steps). Hurry Up in {obs.get('hurry_up_in')} steps: "
        "then rigid walls drop clockwise from the outer edge inward and crush anything underneath; "
        "time up with several sides alive = draw."
    ]


def format_obs_json(obs: dict[str, Any], seat_id: int) -> str:
    payload = serialize_obs(obs)
    payload["seat_id"] = seat_id
    return json.dumps(payload, separators=(",", ":"))


def extract_llm_thought(text: str) -> str | None:
    """Extract optional thought/reasoning text from <think> blocks or JSON fields."""
    if not text:
        return None
    parts: list[str] = []
    for m in re.finditer(r"<think>(.*?)</think>", text, flags=re.S | re.I):
        snippet = m.group(1).strip()
        if snippet:
            parts.append(snippet)
    for match in re.finditer(r"\{[^{}]*\}", text):
        try:
            obj = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            for key in ("thought", "reasoning", "rationale", "plan"):
                val = obj.get(key)
                if isinstance(val, str) and val.strip():
                    parts.append(val.strip())
                    break
    if not parts:
        return None
    return "\n".join(parts)


def parse_llm_action_strict(
    text: str, is_radio: bool = False
) -> tuple[int, tuple[int, int] | None, bool]:
    """Parse an action integer (and optional radio pair), returning (move, radio, parsed_ok)."""
    # Strip <think>...</think> blocks before looking for action digits/keywords
    cleaned = re.sub(r"<think>.*?</think>", " ", text, flags=re.S | re.I)

    # 1. Try JSON object extraction (prefer last JSON object with an "action" key)
    found_json: tuple[int, tuple[int, int] | None] | None = None
    for match in re.finditer(r"\{[^{}]*\}", cleaned):
        try:
            obj = json.loads(match.group(0))
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "action" in obj:
            raw_act = obj["action"]
            try:
                if isinstance(raw_act, str) and raw_act.upper() in _ACTION_NAME_MAP:
                    move = _ACTION_NAME_MAP[raw_act.upper()]
                else:
                    move = int(raw_act)
            except (TypeError, ValueError):
                continue
            if not (0 <= move <= 5):
                move = Action.Stop.value
            radio = None
            if is_radio and isinstance(obj.get("radio"), (list, tuple)) and len(obj["radio"]) >= 2:
                radio = (int(obj["radio"][0]) % 8, int(obj["radio"][1]) % 8)
            found_json = (move, radio)
    if found_json is not None:
        return found_json[0], found_json[1], True

    # 2. Action keyword fallback
    upper = cleaned.upper()
    for name, val in _ACTION_NAME_MAP.items():
        if re.search(rf"\b{name}\b", upper):
            return val, (0, 0) if is_radio else None, True

    # 3. Single digit 0-5 fallback
    m = re.search(r"\b([0-5])\b", cleaned)
    if m:
        return int(m.group(1)), (0, 0) if is_radio else None, True

    return Action.Stop.value, (0, 0) if is_radio else None, False


def parse_llm_action(text: str, is_radio: bool = False) -> tuple[int, tuple[int, int] | None]:
    """Parse an action integer (and optional radio pair) from model output."""
    move, radio, _ = parse_llm_action_strict(text, is_radio=is_radio)
    return move, radio


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    thinking_tokens: int = 0
    cache_read_tokens: int = 0
    latency_ms: float = 0.0
    cost_usd: float = 0.0


def _http_post_json(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    timeout_s: float,
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


class LLMProvider(ABC):
    """Unified provider interface for OpenAI-compatible, Anthropic, and Gemini APIs."""

    provider_name: str

    def __init__(
        self,
        model: str,
        http_post: Callable[[str, dict[str, str], dict[str, Any], float], dict[str, Any]] | None = None,
    ) -> None:
        self.model = model
        self._http_post = http_post or _http_post_json

    @abstractmethod
    def has_credentials(self) -> bool:
        """Return True when required API key / endpoint env vars are configured."""

    @abstractmethod
    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        """Issue one completion call and return text + usage + latency + cost."""


class OpenAICompatProvider(LLMProvider):
    """Covers OpenAI, vLLM, SGLang, and any OpenAI-compatible /v1/chat/completions server."""

    def __init__(
        self,
        model: str,
        provider_name: str = "openai",
        base_url: str | None = None,
        http_post=None,
    ) -> None:
        super().__init__(model=model, http_post=http_post)
        self.provider_name = provider_name
        self._explicit_base_url = base_url

    def _resolve_endpoint(self) -> tuple[str, str | None]:
        if self.provider_name == "vllm":
            base = self._explicit_base_url or os.environ.get("VLLM_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
            key = os.environ.get("VLLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or ("dummy-key" if base else None)
            return (base.rstrip("/") if base else ""), key
        if self.provider_name == "sglang":
            base = self._explicit_base_url or os.environ.get("SGLANG_BASE_URL") or os.environ.get("OPENAI_BASE_URL")
            key = os.environ.get("SGLANG_API_KEY") or os.environ.get("OPENAI_API_KEY") or ("dummy-key" if base else None)
            return (base.rstrip("/") if base else ""), key
        base = self._explicit_base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1"
        key = os.environ.get("OPENAI_API_KEY")
        return base.rstrip("/"), key

    def has_credentials(self) -> bool:
        base, key = self._resolve_endpoint()
        return bool(base and key)

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        base, key = self._resolve_endpoint()
        if not base or not key:
            raise RuntimeError(
                f"Missing credentials for {self.provider_name}: set OPENAI_API_KEY "
                "(or VLLM_BASE_URL / SGLANG_BASE_URL for local endpoints)."
            )
        url = f"{base}/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        }
        body = {
            "model": self.model,
            "temperature": 0.0,
            "max_tokens": 64,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        t0 = time.perf_counter()
        raw = self._http_post(url, headers, body, timeout_s)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        text = raw["choices"][0]["message"]["content"]
        usage = raw.get("usage") or {}
        pt = int(usage.get("prompt_tokens", 0))
        ct = int(usage.get("completion_tokens", 0))
        return LLMResponse(
            text=text,
            prompt_tokens=pt,
            completion_tokens=ct,
            latency_ms=latency_ms,
            cost_usd=estimate_cost_usd(self.model, pt, ct),
        )


class AnthropicProvider(LLMProvider):
    """Anthropic Messages API provider (reads ANTHROPIC_API_KEY from env)."""

    provider_name = "anthropic"

    def has_credentials(self) -> bool:
        return bool(os.environ.get("ANTHROPIC_API_KEY"))

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("Missing ANTHROPIC_API_KEY environment variable.")
        base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
        url = f"{base}/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        }
        body = {
            "model": self.model,
            "max_tokens": 64,
            "temperature": 0.0,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        t0 = time.perf_counter()
        raw = self._http_post(url, headers, body, timeout_s)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        blocks = raw.get("content") or []
        text = " ".join(b.get("text", "") for b in blocks if isinstance(b, dict))
        usage = raw.get("usage") or {}
        pt = int(usage.get("input_tokens", 0))
        ct = int(usage.get("output_tokens", 0))
        return LLMResponse(
            text=text,
            prompt_tokens=pt,
            completion_tokens=ct,
            latency_ms=latency_ms,
            cost_usd=estimate_cost_usd(self.model, pt, ct),
        )


class GeminiProvider(LLMProvider):
    """Google Gemini generateContent provider (reads GEMINI_API_KEY or GOOGLE_API_KEY)."""

    provider_name = "gemini"

    def _get_key(self) -> str | None:
        return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")

    def has_credentials(self) -> bool:
        return bool(self._get_key())

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        key = self._get_key()
        if not key:
            raise RuntimeError("Missing GEMINI_API_KEY (or GOOGLE_API_KEY) environment variable.")
        base = os.environ.get(
            "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")
        url = f"{base}/models/{self.model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        }
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 64},
        }
        t0 = time.perf_counter()
        raw = self._http_post(url, headers, body, timeout_s)
        latency_ms = (time.perf_counter() - t0) * 1000.0
        candidates = raw.get("candidates") or []
        parts = candidates[0]["content"]["parts"] if candidates else []
        text = " ".join(p.get("text", "") for p in parts if isinstance(p, dict))
        usage = raw.get("usageMetadata") or {}
        pt = int(usage.get("promptTokenCount", 0))
        ct = int(usage.get("candidatesTokenCount", 0))
        return LLMResponse(
            text=text,
            prompt_tokens=pt,
            completion_tokens=ct,
            latency_ms=latency_ms,
            cost_usd=estimate_cost_usd(self.model, pt, ct),
        )


def make_llm_provider(provider_and_model: str, http_post=None) -> LLMProvider:
    if "/" not in provider_and_model:
        raise ValueError(
            f"Expected llm:<provider>/<model>, got {provider_and_model!r}"
        )
    provider, model = provider_and_model.split("/", 1)
    p = provider.lower()
    if p in ("openai", "vllm", "sglang", "openai-compat"):
        return OpenAICompatProvider(model=model, provider_name=p, http_post=http_post)
    if p == "anthropic":
        return AnthropicProvider(model=model, http_post=http_post)
    if p == "gemini":
        return GeminiProvider(model=model, http_post=http_post)
    raise ValueError(
        f"Unsupported LLM provider {provider!r}; expected openai, vllm, sglang, anthropic, or gemini"
    )


_SYSTEM_PROMPT = (
    "You are playing Pommerman (11x11 Bomberman). "
    "Actions: 0=Stop, 1=Up, 2=Down, 3=Left, 4=Right, 5=Bomb. "
    "Avoid flames (*) and bomb blasts (B); bombs explode when life hits 0. "
    'Reply ONLY with JSON: {"action": <0-5>}'
)

_SYSTEM_PROMPT_RADIO = (
    _SYSTEM_PROMPT + ' and optional teammate radio: {"action": <0-5>, "radio": [<0-7>, <0-7>]}.'
)


class LLMSeat(Seat):
    """Seat driven by an LLM provider API, supporting ascii or json observation encoding."""

    def __init__(
        self,
        provider_and_model: str,
        *,
        obs_encoding: str = "ascii",
        timeout_s: float = 30.0,
        max_retries: int = 0,
        provider: LLMProvider | None = None,
    ) -> None:
        if obs_encoding not in ("ascii", "json"):
            raise ValueError(f"obs_encoding must be 'ascii' or 'json', got {obs_encoding!r}")
        self.spec = f"llm:{provider_and_model}"
        self.obs_encoding = obs_encoding
        self.timeout_s = float(timeout_s)
        self.max_retries = max(0, int(max_retries))
        self.provider = provider or make_llm_provider(provider_and_model)
        self._seat_id = 0
        self._is_radio = False

    def has_credentials(self) -> bool:
        return self.provider.has_credentials()

    def reset(
        self,
        seat_id: int,
        config: PommermanConfig,
        seed: int | None = None,
    ) -> None:
        self._seat_id = seat_id
        self._is_radio = config.game_type == GameType.TeamRadio

    def act(self, obs: dict[str, Any], timeout_ms: int | None = None) -> SeatAction:
        base_prompt = (
            format_obs_ascii(obs, self._seat_id)
            if self.obs_encoding == "ascii"
            else format_obs_json(obs, self._seat_id)
        )
        system_prompt = _SYSTEM_PROMPT_RADIO if self._is_radio else _SYSTEM_PROMPT
        retries_log: list[dict[str, Any]] = []
        total_pt = 0
        total_ct = 0
        total_tt = 0
        total_cr = 0
        total_cost = 0.0
        total_latency_ms = 0.0
        last_raw: str | None = None
        last_thought: str | None = None
        last_error: str | None = None
        timed_out = False

        user_prompt = base_prompt
        attempts = 1 + self.max_retries
        for attempt in range(attempts):
            t0 = time.perf_counter()
            try:
                resp = self.provider.complete(system_prompt, user_prompt, timeout_s=self.timeout_s)
                total_pt += resp.prompt_tokens
                total_ct += resp.completion_tokens
                total_tt += resp.thinking_tokens
                total_cr += resp.cache_read_tokens
                total_cost += resp.cost_usd
                total_latency_ms += resp.latency_ms
                last_raw = resp.text
                last_thought = extract_llm_thought(resp.text)
                move, radio, parsed_ok = parse_llm_action_strict(
                    resp.text, is_radio=self._is_radio
                )
                if parsed_ok or attempt == attempts - 1:
                    err = None if parsed_ok else "unparseable_output_fallback_stop"
                    if not parsed_ok:
                        retries_log.append(
                            {
                                "attempt": attempt,
                                "error": err,
                                "raw_output": resp.text[:300],
                            }
                        )
                    return SeatAction(
                        action=move,
                        radio=radio,
                        latency_ms=total_latency_ms,
                        timed_out=False,
                        prompt_tokens=total_pt,
                        completion_tokens=total_ct,
                        thinking_tokens=total_tt,
                        cache_read_tokens=total_cr,
                        cost_usd=total_cost,
                        error=err,
                        raw_output=last_raw,
                        thought=last_thought,
                        prompt=base_prompt,
                        system_prompt=system_prompt,
                        retries=retries_log or None,
                    )
                retries_log.append(
                    {
                        "attempt": attempt,
                        "error": "unparseable_output",
                        "raw_output": resp.text[:300],
                    }
                )
                user_prompt = (
                    base_prompt
                    + "\n\nPrevious response could not be parsed. "
                    + 'Reply ONLY with valid JSON like {"action": 0} (0=Stop, 1=Up, 2=Down, 3=Left, 4=Right, 5=Bomb).'
                )
            except Exception as exc:
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                total_latency_ms += elapsed_ms
                last_error = f"{type(exc).__name__}: {exc}"
                timed_out = isinstance(exc, TimeoutError)
                retries_log.append(
                    {
                        "attempt": attempt,
                        "error": last_error,
                        "timed_out": timed_out,
                    }
                )
                if timed_out or attempt == attempts - 1:
                    break

        return SeatAction(
            action=Action.Stop.value,
            radio=(0, 0) if self._is_radio else None,
            latency_ms=total_latency_ms,
            timed_out=timed_out,
            prompt_tokens=total_pt,
            completion_tokens=total_ct,
            thinking_tokens=total_tt,
            cache_read_tokens=total_cr,
            cost_usd=total_cost,
            error=last_error,
            raw_output=last_raw,
            thought=last_thought,
            prompt=base_prompt,
            system_prompt=system_prompt,
            retries=retries_log or None,
        )
