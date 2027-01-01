"""`codex:<model>[@<effort>]` seat calling the Codex CLI (`codex exec`) one-shot.

Invocation shape:
    codex exec --ephemeral --ignore-user-config --ignore-rules --skip-git-repo-check
        --sandbox read-only --json -C <empty-temp-dir> [-m <model>]
        [-c model_reasoning_effort=<effort>] <prompt>

Examples:
    codex:gpt-6.2-astra@low
    codex:gpt-6.2-sol@low
    codex:gpt-5.6-sol@low
    codex:default@low
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import time
from typing import Any, Callable

from .llm_seat import LLMProvider, LLMResponse, LLMSeat
from .protocol import DEFAULT_LIVE_EFFORT


def _parse_codex_model_spec(spec: str) -> tuple[str, str | None]:
    """Parse `<model>` or `<model>@<effort>` -> (model, effort)."""
    s = spec.strip()
    if "@" in s:
        model, effort = s.rsplit("@", 1)
        return model.strip(), (effort.strip() or None)
    return s, None


def _parse_codex_jsonl(stdout: str) -> tuple[str, str | None, dict[str, Any], str | None]:
    """Parse `codex exec --json` JSONL events -> (text, thought, usage, error)."""
    texts: list[str] = []
    thoughts: list[str] = []
    usage: dict[str, Any] = {}
    errors: list[str] = []

    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        if etype == "item.completed":
            item = ev.get("item") or {}
            itype = item.get("type")
            if itype == "agent_message" and isinstance(item.get("text"), str):
                texts.append(item["text"])
            elif itype == "reasoning":
                txt = item.get("text") or item.get("summary")
                if isinstance(txt, str) and txt.strip():
                    thoughts.append(txt.strip())
                elif isinstance(txt, list):
                    joined = "\n".join(str(x) for x in txt if x)
                    if joined.strip():
                        thoughts.append(joined.strip())
        elif etype == "turn.completed":
            if isinstance(ev.get("usage"), dict):
                usage = dict(ev["usage"])
        elif etype == "turn.failed":
            err = ev.get("error")
            if isinstance(err, dict):
                errors.append(str(err.get("message") or err))
            elif err:
                errors.append(str(err))
        elif etype == "error":
            msg = ev.get("message")
            if msg:
                errors.append(str(msg))

    text = "\n".join(texts).strip()
    thought = "\n\n".join(thoughts).strip() or None
    err_str = "; ".join(errors) if errors else None
    return text, thought, usage, err_str


class CodexCLIProvider(LLMProvider):
    """One-shot `codex exec --json` backend returning text, thought, tokens, and latency."""

    provider_name = "codex"

    def __init__(
        self,
        model: str,
        *,
        effort: str | None = None,
        codex_bin: str = "codex",
        runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
    ) -> None:
        parsed_model, parsed_effort = _parse_codex_model_spec(model)
        super().__init__(model=parsed_model)
        self.effort = effort or parsed_effort or DEFAULT_LIVE_EFFORT
        self.codex_bin = codex_bin
        self._runner = runner or subprocess.run

    def has_credentials(self) -> bool:
        return shutil.which(self.codex_bin) is not None

    def build_command(self, prompt: str, *, cwd: str) -> list[str]:
        cmd = [
            self.codex_bin,
            "exec",
            "--ephemeral",
            "--ignore-user-config",
            "--ignore-rules",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--json",
            "-C",
            cwd,
        ]
        if self.model and self.model.lower() != "default":
            cmd += ["-m", self.model]
        if self.effort:
            cmd += ["-c", f"model_reasoning_effort={self.effort}"]
        cmd.append(prompt)
        return cmd

    def complete(self, system_prompt: str, user_prompt: str, timeout_s: float) -> LLMResponse:
        combined = (
            f"{system_prompt}\n\n"
            "Do NOT call any tools, shell commands, or read files. "
            "Reply immediately with your JSON action only.\n\n"
            f"{user_prompt}"
        )
        call_cwd = tempfile.mkdtemp(prefix="pommerman-codex-")
        cmd = self.build_command(combined, cwd=call_cwd)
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
            raise TimeoutError(f"codex timed out after {timeout_s}s") from exc
        finally:
            shutil.rmtree(call_cwd, ignore_errors=True)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        text, thought, usage, err_str = _parse_codex_jsonl(proc.stdout or "")
        if not text:
            detail = err_str or (proc.stderr or proc.stdout or "").strip()[:300]
            raise RuntimeError(f"codex exited with code {proc.returncode}: {detail}")

        input_tokens = int(usage.get("input_tokens", 0))
        cached_tokens = int(usage.get("cached_input_tokens", 0))
        output_tokens = int(usage.get("output_tokens", 0))
        reasoning_tokens = int(usage.get("reasoning_output_tokens", 0))
        combined_text = f"<think>{thought}</think>\n{text}" if thought else text
        return LLMResponse(
            text=combined_text,
            prompt_tokens=input_tokens,
            completion_tokens=output_tokens,
            thinking_tokens=reasoning_tokens,
            cache_read_tokens=cached_tokens,
            latency_ms=elapsed_ms,
            cost_usd=0.0,
        )


class CodexSeat(LLMSeat):
    """Seat backed by `codex:<model>[@<effort>]` one-shot CLI invocations."""

    def __init__(
        self,
        model: str,
        *,
        obs_encoding: str = "ascii",
        timeout_s: float = 90.0,
        max_retries: int = 0,
        provider: CodexCLIProvider | None = None,
    ) -> None:
        prov = provider or CodexCLIProvider(model)
        super().__init__(
            f"codex/{model}",
            obs_encoding=obs_encoding,
            timeout_s=timeout_s,
            max_retries=max_retries,
            provider=prov,
        )
        self.spec = f"codex:{model}"
