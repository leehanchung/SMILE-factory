"""Integration test for the bot-side dispatcher against the real sandbox.

Lives in ``apps/delulu_discord/`` — not the sandbox app — because
the sandbox-side import boundary documented in ``CLAUDE.md``
forbids ``delulu_sandbox_modal`` from importing
``delulu_discord``-side types like ``SandboxDispatcher``. Putting
this test here also means the dispatcher is a normal local import,
no cross-app venv install required.

This test exercises the ``SandboxDispatcher`` class — the bot's
client-side wrapper around ``modal.Function.from_name().remote_gen.aio()``
— against the deployed Modal sandbox. Discord is NOT involved; only
the dispatcher → Modal → sandbox → event-stream path is tested.

This validates:
  - The dispatcher correctly looks up deployed Modal functions
  - Async generator streaming works end-to-end (``remote_gen.aio``)
  - Event dicts cross the Modal RPC boundary intact
  - Successful calls stream text and end with exactly one done event
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import pytest


@dataclass
class _FakeSettings:
    """Minimal stand-in for ``delulu_discord.settings.Settings``.

    Only the fields that ``SandboxDispatcher.__init__`` reads are
    included — we don't need the full pydantic model for this test.
    """

    modal_app_name: str = "discord-orchestrator"
    modal_volume_name: str = "claude-workspaces"
    sandbox_memory_mb: int = 4096
    sandbox_timeout_seconds: int = 300
    session_ttl_seconds: int = 3600
    max_output_length: int = 1900
    discord_bot_token: str = "fake"
    repo_cache_root: str = "/vol/repo-cache"
    default_git_ref: str = "HEAD"


def _unique_thread_id() -> int:
    return int(time.time_ns())


def _fail_claude(event: dict) -> None:
    """Report only fixed sandbox categories, even if older deployments echo raw errors."""
    message = event.get("message")
    for label in (
        "authentication_failed",
        "rate_limit",
        "billing_error",
        "permission_error",
        "overloaded_error",
        "error_max_turns",
        "error_max_budget_usd",
        "error_max_structured_output_retries",
        "error_during_execution",
        "api_error",
        "process_error",
    ):
        if isinstance(message, str) and message.startswith(f"[{label}]"):
            pytest.fail(f"Claude failed ({label})", pytrace=False)
    pytest.fail("Claude returned an error", pytrace=False)


def _successful_reply(events: list[dict]) -> str:
    """Validate the RPC stream without putting provider output in CI failures."""
    if not events or any(
        not isinstance(e, dict) or not isinstance(e.get("type"), str) for e in events
    ):
        pytest.fail("Missing or malformed dispatcher stream", pytrace=False)
    kinds = [event.get("type") for event in events]
    for event in events:
        if event["type"] == "error" or event.get("is_error"):
            _fail_claude(event)
    if kinds[-1] != "done" or kinds.count("done") != 1:
        pytest.fail("Expected a single final done event", pytrace=False)
    if not any(
        e.get("type") == "text" and isinstance(e.get("text"), str) and e["text"].strip()
        for e in events[:-1]
    ):
        pytest.fail("Dispatcher did not stream Claude text before completion", pytrace=False)
    answer = events[-1].get("final_text")
    if not isinstance(answer, str) or not answer.strip():
        pytest.fail("Dispatcher returned no final text", pytrace=False)
    return answer.strip()


class TestDispatcherRunTask:
    """Call ``SandboxDispatcher.run_task()`` against the live sandbox."""

    @pytest.fixture()
    def dispatcher(self):
        """Create a real dispatcher pointing at the deployed app."""
        from delulu_discord.dispatcher import SandboxDispatcher

        return SandboxDispatcher(settings=_FakeSettings())

    def test_run_task_streams_events(self, dispatcher) -> None:
        """The dispatcher should yield event dicts ending with a done event."""
        thread_id = _unique_thread_id()

        async def _run():
            events = []
            async for event in dispatcher.run_task(
                session_id="dispatcher-smoke",
                thread_id=thread_id,
                prompt="Reply with exactly PONG.",
            ):
                events.append(event)
            return events

        events = asyncio.run(_run())

        if _successful_reply(events) != "PONG":
            pytest.fail("Dispatcher smoke reply did not match PONG", pytrace=False)

    def test_run_task_with_repo(self, dispatcher) -> None:
        """The dispatcher should pass repo_url/ref through to the sandbox."""
        thread_id = _unique_thread_id()

        async def _run():
            events = []
            async for event in dispatcher.run_task(
                session_id="dispatcher-repo",
                thread_id=thread_id,
                prompt="List all top-level files and directories. One name per line, nothing else.",
                repo_url="https://github.com/leehanchung/SMILE-factory.git",
                ref="main",
            ):
                events.append(event)
            return events

        events = asyncio.run(_run())

        names = {line.strip().rstrip("/") for line in _successful_reply(events).splitlines()}
        if not {"README.md", "apps", "Makefile"}.issubset(names):
            pytest.fail("Dispatcher reply lacked expected repository entries", pytrace=False)


class TestDispatcherCommit:
    """Call ``SandboxDispatcher.commit_workspace()`` against the live sandbox."""

    @pytest.fixture()
    def dispatcher(self):
        from delulu_discord.dispatcher import SandboxDispatcher

        return SandboxDispatcher(settings=_FakeSettings())

    def test_cloud_commit_is_disabled(self, dispatcher) -> None:
        """The deployed sandbox must unconditionally refuse push-back."""
        thread_id = _unique_thread_id()

        async def _run():
            return await dispatcher.commit_workspace(
                thread_id=thread_id,
                message="test commit from dispatcher",
            )

        result = asyncio.run(_run())

        if result != {"status": "disabled", "error": "Cloud push-back is disabled."}:
            pytest.fail("Expected push-back to be disabled", pytrace=False)
