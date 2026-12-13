"""Smoke tests for the deployed Modal sandbox.

Each test calls the real ``run_claude_code`` function via Modal RPC
and validates:
  - The container image boots (Node.js, Claude Code CLI present)
  - The ``claude-oauth`` secret is accessible and credentials work
  - The ``claude-workspaces`` volume mounts and is writable
  - The event stream is well-formed (yields events, ends with one successful done event)

These tests burn real Claude tokens. Keep prompts minimal.
"""

from __future__ import annotations

import modal
import pytest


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
    """Require a successful stream and keep provider messages out of pytest output."""
    if not events:
        pytest.fail("Sandbox returned an empty event stream", pytrace=False)
    for index, event in enumerate(events):
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            pytest.fail(f"Malformed event at position {index}", pytrace=False)
        if event["type"] == "error" or event.get("is_error"):
            _fail_claude(event)
        if (event["type"] == "done") != (index == len(events) - 1):
            pytest.fail("Expected exactly one done event at the end", pytrace=False)
    for key in ("num_turns", "duration_ms"):
        value = events[-1].get(key)
        if type(value) is not int or value <= 0:
            pytest.fail(f"Expected a positive integer for {key}", pytrace=False)
    answer = events[-1].get("final_text")
    if not isinstance(answer, str) or not answer.strip():
        pytest.fail("Claude returned no final text", pytrace=False)
    return answer.strip()


class TestSandboxBoots:
    """Verify the sandbox container starts and Claude Code executes."""

    def test_trivial_prompt_returns_done_event(
        self,
        run_claude_code_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """Simplest possible test: send a prompt, get a done event back.

        If this passes, the image, credentials, volume, and event
        streaming all work.
        """
        events = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="smoke-trivial",
                prompt="Reply with exactly the word PONG and nothing else.",
                thread_id=unique_thread_id,
            )
        )

        if _successful_reply(events) != "PONG":
            pytest.fail("Sandbox smoke reply did not match PONG", pytrace=False)


class TestEventStream:
    """Validate the shape and ordering of the event stream."""

    def test_stream_contains_expected_event_types(
        self,
        run_claude_code_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """A prompt that forces tool use should produce tool_use + tool_result events."""
        events = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="smoke-tools",
                prompt=(
                    "Write 'hello' to e2e_canary.txt in the current workspace. "
                    "Read it back and reply with just the file contents."
                ),
                thread_id=unique_thread_id,
            )
        )

        if _successful_reply(events) != "hello":
            pytest.fail("File readback did not match the canary", pytrace=False)
        invoked = set()
        for event in events:
            tool = event.get("tool")
            if not isinstance(tool, str) or not tool:
                continue
            if event["type"] == "tool_use":
                invoked.add(tool)
            if event["type"] == "tool_result" and event.get("ok") is True and tool in invoked:
                return
        pytest.fail("Expected a tool invocation followed by a successful result", pytrace=False)

    def test_all_events_have_type_field(
        self,
        run_claude_code_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """Every event dict must have a 'type' key."""
        events = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="smoke-shape",
                prompt="What is 1+1? Reply with just the number.",
                thread_id=unique_thread_id,
            )
        )

        if _successful_reply(events) != "2":
            pytest.fail("Incorrect arithmetic smoke reply", pytrace=False)
        if any(
            e["type"] not in ("text", "thinking", "tool_use", "tool_result", "done") for e in events
        ):
            pytest.fail("Unknown sandbox event type", pytrace=False)

    def test_done_event_has_required_fields(
        self,
        run_claude_code_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """The terminal ``done`` event must carry final_text, num_turns, and duration_ms."""
        events = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="smoke-done-fields",
                prompt="Reply with just the word HELLO.",
                thread_id=unique_thread_id,
            )
        )

        if _successful_reply(events) != "HELLO":
            pytest.fail("Unexpected reply in done-field check", pytrace=False)


class TestResume:
    """Verify session continuity via --continue."""

    def test_resume_flag_continues_prior_session(
        self,
        run_claude_code_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """First call sets a fact, second call with resume=True recalls it.

        This proves that:
        1. The workspace persists on the volume across invocations
        2. Claude Code's session history (under ~/.claude/projects/) persists
        3. The --continue flag works
        """
        code = f"DOLPHIN-{unique_thread_id}"
        first = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="smoke-resume-1",
                prompt=f"Remember the code {code}. Reply with just the word NOTED.",
                thread_id=unique_thread_id,
            )
        )
        if _successful_reply(first) != "NOTED":
            pytest.fail("Claude did not acknowledge the first turn", pytrace=False)

        resumed = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="smoke-resume-2",
                prompt="Reply with just the complete code I asked you to remember.",
                thread_id=unique_thread_id,
                resume=True,
            )
        )
        if _successful_reply(resumed) != code:
            pytest.fail("Resumed session did not recall the complete code", pytrace=False)
