"""`agy:<model>` seat calling the `agy` CLI one-shot inside a fresh empty sandboxed cwd.

Follows the same conventions as `politics_arena.seats.agy_seat`.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import time
from typing import Any, Callable
import uuid

from .llm_seat import LLMProvider, LLMResponse, LLMSeat
from .protocol import DEFAULT_LIVE_EFFORT

DEFAULT_AGY_ASK_LIST: list[str] = [
    "rm",
    "git",
    "curl",
    "wget",
    "pip install",
    "pip3 install",
    "npm install",
    "npx",
    "sh",
    "bash",
    "zsh",
    "python",
    "python3",
    "uv",
    "chmod",
    "chown",
    "sudo",
    "ssh",
    "scp",
    "nc",
    "Bash(rm:*)",
    "Bash(git:*)",
    "Bash(curl:*)",
    "Bash(wget:*)",
    "Bash(pip install:*)",
    "Bash(npm install:*)",
]


def default_agy_settings() -> dict[str, Any]:
    return {
        "permissions": {
            "allow": [],
            "ask": list(DEFAULT_AGY_ASK_LIST),
        }
    }


def _default_agy_cwd_root() -> Path:
    pkg_root = Path(__file__).resolve().parents[3]
    return pkg_root / ".scratch" / "agy-cwd"


def _parse_agy_stdout(stdout: str) -> dict[str, Any]:
    text = stdout.strip()
    if not text:
        raise ValueError("Empty stdout from agy CLI.")
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    raise ValueError(f"Could not parse agy JSON output: {text[:300]!r}")


class AgyProvider(LLMProvider):
    """One-shot `agy` CLI backend returning structured text + token usage + latency."""

    provider_name = "agy"

    def __init__(
        self,
        model: str,
        *,
        agy_bin: str = "agy",
        cwd_root: str | Path | None = None,
        settings: dict[str, Any] | None = None,
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
        cleanup_cwd: bool = True,
        effort: str = DEFAULT_LIVE_EFFORT,
    ) -> None:
        super().__init__(model=model)
        self.agy_bin = agy_bin
        self.effort = effort
        self.cwd_root = Path(cwd_root) if cwd_root is not None else _default_agy_cwd_root()
        self.settings = settings if settings is not None else default_agy_settings()
        self._runner = runner or subprocess.run
        self.cleanup_cwd = bool(cleanup_cwd)

    def has_credentials(self) -> bool:
        return shutil.which(self.agy_bin) is not None

    def build_command(self, prompt: str) -> list[str]:
        return [
            self.agy_bin,
            "-p",
            prompt,
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--output-format",
            "json",
            "--sandbox",
            "--disable-slash-commands",
            "--settings",
            json.dumps(self.settings, separators=(",", ":")),
        ]

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        combined_prompt = f"{system_prompt}\n\n---\n\n{user_prompt}"
        call_cwd = self.cwd_root / f"call-{uuid.uuid4().hex[:12]}"
        call_cwd.mkdir(parents=True, exist_ok=True)
        cmd = self.build_command(combined_prompt)

        t0 = time.perf_counter()
        try:
            proc = self._runner(
                cmd,
                cwd=str(call_cwd),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f"agy timed out after {timeout_s}s") from exc
        finally:
            if self.cleanup_cwd:
                shutil.rmtree(call_cwd, ignore_errors=True)

        if proc.returncode != 0 and not proc.stdout.strip():
            stderr_snip = (proc.stderr or "").strip()[:300]
            raise RuntimeError(f"agy exited with code {proc.returncode}: {stderr_snip}")

        payload = _parse_agy_stdout(proc.stdout)
        status = str(payload.get("status", "")).upper()
        if status and status != "SUCCESS":
            raise RuntimeError(f"agy returned status={status!r}: {str(payload)[:300]}")

        response_text = str(payload.get("response", ""))
        usage = payload.get("usage") or {}
        input_tokens = int(usage.get("input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        thinking_tokens = int(usage.get("thinking_tokens", 0))
        cache_read_tokens = int(usage.get("cache_read_tokens", 0))
        duration_s = payload.get("duration_seconds")
        latency_ms = (
            float(duration_s) * 1000.0 if isinstance(duration_s, (int, float)) else elapsed_ms
        )

        return LLMResponse(
            text=response_text,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cache_read_tokens=cache_read_tokens,
            latency_ms=latency_ms,
            cost_usd=0.0,
        )


class AgySeat(LLMSeat):
    """Seat backed by `agy:<model>` one-shot CLI invocations."""

    def __init__(
        self,
        model: str,
        *,
        obs_encoding: str = "ascii",
        timeout_s: float = 90.0,
        max_retries: int = 0,
        cwd_root: str | Path | None = None,
        provider: AgyProvider | None = None,
    ) -> None:
        prov = provider or AgyProvider(model=model, cwd_root=cwd_root)
        super().__init__(
            provider_and_model=f"agy/{model}",
            obs_encoding=obs_encoding,
            timeout_s=timeout_s,
            max_retries=max_retries,
            provider=prov,
        )
        self.spec = f"agy:{model}"
        self.model = model
