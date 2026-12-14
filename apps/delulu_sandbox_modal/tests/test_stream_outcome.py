"""Offline generator checks. No Modal service, credentials, CLI, or repository access."""

import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from delulu_sandbox_modal import app

_PRIVATE = "sensitive-fixture-never-publish"


def _assistant(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def _run(records, *, code=0, stderr=""):
    proc = Mock()
    proc.stdout = io.StringIO(
        "".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in records)
    )
    proc.stderr = io.StringIO(stderr)
    proc.wait.return_value = proc.poll.return_value = code
    with (
        TemporaryDirectory() as root,
        patch.object(app, "_VOLUME_ROOT", Path(root)),
        patch.dict("os.environ", {"CLAUDE_CODE_OAUTH_TOKEN": "offline-fixture"}, clear=True),
        patch("subprocess.Popen", return_value=proc),
        patch.object(app, "volume") as volume,
        patch.object(app, "logger") as logger,
        pytest.warns(UserWarning, match="executing locally"),
    ):
        events = list(
            app.run_claude_code.local("test", _PRIVATE, dispatcher_version=2, thread_id=42)
        )
    volume.commit.assert_called_once()
    assert _PRIVATE not in repr(logger.mock_calls)
    assert _PRIVATE not in repr(events)
    return events


@pytest.mark.parametrize("code", [0, 1])
def test_api_authentication_failure_is_never_streamed_as_a_reply(code):
    record = {
        **_assistant(f"Failed to authenticate: OAuth session expired {_PRIVATE}"),
        "isApiErrorMessage": True,
        "error": "authentication_failed",
    }
    assert app._flatten_stream_event(record, {}) == []
    [error] = _run(
        [
            record,
            _assistant(_PRIVATE),
            {"type": "result", "subtype": "success", "result": _PRIVATE},
        ],
        code=code,
    )
    assert error["type"] == "error"
    assert error["message"].startswith("[authentication_failed] ")
    assert "Authentication failed" in error["message"]
    assert "claude-oauth" in error["message"]


@pytest.mark.parametrize("code", [0, 1])
@pytest.mark.parametrize(
    ("record", "hint"),
    [
        ({"type": "result", "is_error": True, "result": _PRIVATE}, "execution error"),
        ({"type": "result", "subtype": "error_max_turns", "errors": [_PRIVATE]}, "turn limit"),
        (
            {"type": "result", "is_error": True, "result": "Failed to authenticate " + _PRIVATE},
            "Authentication failed",
        ),
        (
            {"type": "error", "error": {"type": "rate_limit_error", "message": _PRIVATE}},
            "rate limited",
        ),
        ({**_assistant(_PRIVATE), "isApiErrorMessage": True, "error": _PRIVATE}, "API error"),
    ],
)
def test_structured_failure_regardless_of_exit_status(record, hint, code):
    [error] = _run([record], code=code)
    assert error["type"] == "error"
    assert hint in error["message"]


@pytest.mark.parametrize("stderr", ["", _PRIVATE * 6000])
def test_nonzero_exit_never_discloses_stderr_or_result(stderr):
    [error] = _run([{"type": "result", "result": _PRIVATE}], code=1, stderr=stderr)
    assert error["type"] == "error"
    assert error["message"].startswith("[process_error] Claude Code exited with code 1.")


def test_safe_stderr_hint_on_nonzero_exit():
    [error] = _run([], code=1, stderr="OAuth session expired " + _PRIVATE)
    assert error["message"].startswith("[authentication_failed] ")


def test_ignore_malformed_records_and_keep_success_stats():
    events = _run(
        [
            _PRIVATE,
            None,
            4,
            [_PRIVATE],
            json.dumps(_PRIVATE),
            {"type": "assistant", "message": "invalid"},
            {"type": "assistant", "message": {"content": 4}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": [_PRIVATE]}]}},
            _assistant("progress"),
            {
                "type": "result",
                "subtype": "success",
                "result": "answer",
                "num_turns": "3",
                "duration_ms": 21,
            },
        ],
        stderr=_PRIVATE,
    )
    assert events == [
        {"type": "text", "text": "progress"},
        {"type": "done", "final_text": "answer", "num_turns": 3, "duration_ms": 21},
    ]


def test_tool_failure_is_recoverable_without_echoing_output():
    events = _run(
        [
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "is_error": True, "content": _PRIVATE},
                    ]
                },
            },
            _assistant("one"),
            _assistant("two"),
            {"type": "result", "subtype": "success", "result": "final"},
        ]
    )
    assert events[0] == {"type": "tool_result", "ok": False, "summary": "", "tool": ""}
    assert events[-1] == {"type": "done", "final_text": "final", "num_turns": 0, "duration_ms": 0}


@pytest.mark.parametrize(
    "records",
    [
        [],
        ["truncated"],
        [_assistant("partial")],
        [{"type": "result", "result": "missing subtype"}],
        [{"type": "result", "subtype": "other", "result": "invalid"}],
        [{"type": "result", "subtype": "success"}],
        [{"type": "result", "subtype": "success", "result": "  "}],
        [_assistant("partial"), {"type": "result", "subtype": "success", "result": None}],
        [{"type": "result", "subtype": "success", "result": ["invalid"]}],
        [{"type": "result", "subtype": "success", "result": "early"}, _assistant("late")],
        [{"type": "result", "subtype": "success", "result": "duplicate"}] * 2,
    ],
)
def test_clean_exit_without_one_terminal_success_is_an_error(records):
    events = _run(records)
    assert events[-1]["type"] == "error"
    assert not any(event["type"] == "done" for event in events)
