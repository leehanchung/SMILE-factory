"""`claude:<model>` seat calling the Claude Code CLI one-shot, with no tools and no hooks.

Follows the same conventions as `politics_arena.seats.claude_seat`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from typing import Callable

from .llm_seat import LLMProvider, LLMResponse, LLMSeat
from .protocol import DEFAULT_LIVE_EFFORT


class ClaudeCLIProvider(LLMProvider):
    """One-shot `claude -p` backend returning text, token usage, cost, and latency."""

    provider_name = "claude"

    def __init__(
        self,
        model: str,
        *,
        claude_bin: str = "claude",
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        effort: str = DEFAULT_LIVE_EFFORT,
    ) -> None:
        super().__init__(model=model)
        self.claude_bin = claude_bin
        self.effort = effort
        self._runner = runner or subprocess.run

    def has_credentials(self) -> bool:
        return shutil.which(self.claude_bin) is not None

    def build_command(self, system_prompt: str, user_prompt: str) -> list[str]:
        return [
            self.claude_bin,
            "-p",
            user_prompt,
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--system-prompt",
            system_prompt,
            "--output-format",
            "json",
            "--tools",
            "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--disable-slash-commands",
            "--setting-sources",
            "local",
            "--settings",
            json.dumps({"disableAllHooks": True}),
        ]

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        cmd = self.build_command(system_prompt, user_prompt)
        call_cwd = tempfile.mkdtemp(prefix="pommerman-claude-")
        t0 = time.perf_counter()
        try:
            proc = self._runner(
                cmd,
                cwd=call_cwd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"claude timed out after {timeout_s}s") from exc
        finally:
            shutil.rmtree(call_cwd, ignore_errors=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        out = (proc.stdout or "").strip()
        try:
            payload = json.loads(out)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"claude exited with code {proc.returncode}: {(out or proc.stderr or '')[:300]}"
            ) from exc
        if payload.get("is_error") or payload.get("subtype") not in (None, "success"):
            raise RuntimeError(
                f"claude returned an error: {str(payload.get('result', payload))[:300]}"
            )

        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("input_tokens", 0)) + int(
            usage.get("cache_creation_input_tokens", 0)
        )
        cache_read = int(usage.get("cache_read_input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        thinking = int((usage.get("output_tokens_details") or {}).get("thinking_tokens", 0))
        api_ms = payload.get("duration_api_ms")
        return LLMResponse(
            text=str(payload.get("result", "")),
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            thinking_tokens=thinking,
            cache_read_tokens=cache_read,
            latency_ms=float(api_ms) if isinstance(api_ms, (int, float)) else elapsed_ms,
            cost_usd=float(payload.get("total_cost_usd") or 0.0),
        )


class ClaudeSeat(LLMSeat):
    """Seat backed by `claude:<model>` one-shot CLI invocations."""

    def __init__(
        self,
        model: str,
        *,
        obs_encoding: str = "ascii",
        timeout_s: float = 90.0,
        max_retries: int = 0,
        provider: ClaudeCLIProvider | None = None,
    ) -> None:
        prov = provider or ClaudeCLIProvider(model=model)
        super().__init__(
            provider_and_model=f"claude/{model}",
            obs_encoding=obs_encoding,
            timeout_s=timeout_s,
            max_retries=max_retries,
            provider=prov,
        )
        self.spec = f"claude:{model}"
        self.model = model
