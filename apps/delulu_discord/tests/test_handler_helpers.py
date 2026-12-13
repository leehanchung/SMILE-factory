"""Offline repository authorization and terminal event checks."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from delulu_discord import handlers
from delulu_discord.handlers import MessageHandler, _short_repo_from_url


def test_short_repo_from_url_https():
    assert _short_repo_from_url("https://github.com/alice/api-service") == "alice/api-service"


def test_short_repo_from_url_https_trailing_git():
    assert _short_repo_from_url("https://github.com/alice/api-service.git") == "alice/api-service"


def test_short_repo_from_url_ssh():
    assert _short_repo_from_url("git@github.com:alice/api-service.git") == "alice/api-service"


def test_short_repo_from_url_unparseable_returns_none():
    """Unlike streaming._short_repo_name, this helper returns None on bad input.

    The caller uses the result as an allowlist key — querying for
    a nonsense entry pollutes the lookup and might surface as a
    weird visibility result. None lets the caller skip the lookup
    entirely.
    """
    assert _short_repo_from_url("not-a-url") is None
    assert _short_repo_from_url("") is None


@pytest.mark.parametrize(
    "url",
    [
        "https://invalid.test/alice/api",
        "https://github.com/org/alice/api",
        "git@invalid.test:alice/api",
        "https://github.com/alice/api?other",
        "https://github.com/../api",
        "https://github.com/alice/api#suffix",
    ],
)
def test_allowlist_excludes_noncanonical_sources(url):
    assert _short_repo_from_url(url) is None


URL = "https://github.com/alice/api"
DONE = {"type": "done", "final_text": "Success", "duration_ms": 3}


@pytest.fixture
def task(monkeypatch):
    thread = MagicMock(spec=discord.Thread)
    thread.guild = SimpleNamespace(id=42)
    thread.id = 7
    thread.send = AsyncMock()
    message = SimpleNamespace(
        id=5,
        guild=thread.guild,
        channel=thread,
        attachments=[],
        create_thread=AsyncMock(return_value=thread),
    )
    session = SimpleNamespace(
        thread_id=thread.id, session_id="sample", repo_url=URL, ref="HEAD", is_private=True
    )
    sessions = AsyncMock()
    sessions.create_session.return_value = session
    sessions.get_or_create.return_value = (session, False)
    allowlist = AsyncMock()
    allowlist.get_visibility.return_value = "private"
    config = AsyncMock()
    config.get.return_value = (URL, "HEAD")
    live = MagicMock(transcript=[], finalize_done=AsyncMock(), finalize_error=AsyncMock())
    monkeypatch.setattr(handlers, "LiveStatus", MagicMock(return_value=live))
    events = [DONE]

    async def stream(**kwargs):
        for item in events:
            yield item

    dispatcher = MagicMock()
    dispatcher.run_task.side_effect = stream
    handler = MessageHandler(
        SimpleNamespace(default_git_ref="HEAD", max_output_length=1900),
        sessions,
        dispatcher,
        config,
        allowlist,
    )
    return SimpleNamespace(
        handler=handler,
        message=message,
        session=session,
        live=live,
        events=events,
        visibility=allowlist.get_visibility,
        run=dispatcher.run_task,
    )


@pytest.mark.parametrize("new", [True, False])
@pytest.mark.parametrize(
    "case", ["missing", "removed", "unknown", "malformed", "unavailable", "revoked"]
)
async def test_bound_dispatch_denied(task, new, case):
    if case == "missing":
        task.message.guild = None
    elif case == "removed":
        task.visibility.return_value = None
    elif case == "unknown":
        task.visibility.return_value = "pending"
    elif case == "malformed":
        bad = "https://invalid.test/alice/api"
        task.handler.repo_config.get.return_value = (bad, "HEAD")
        task.session.repo_url = bad
    elif case == "unavailable":
        task.visibility.side_effect = RuntimeError("private details")
    else:
        task.visibility.side_effect = ["private", None]
    method = task.handler.handle_channel_message if new else task.handler.handle_thread_reply
    await method(task.message, "test")
    task.run.assert_not_called()
    task.message.channel.send.assert_awaited_with(handlers.ACCESS_DENIED)


@pytest.mark.parametrize("is_private", [True, False])
async def test_resumed_session_refuses_changed_visibility(task, is_private):
    task.session.is_private = is_private
    task.visibility.return_value = "public" if is_private else "private"
    await task.handler.handle_thread_reply(task.message, "test")
    task.run.assert_not_called()


@pytest.mark.parametrize("new", [True, False])
@pytest.mark.parametrize("visibility", ["private", "public", None])
async def test_authorized_dispatch_and_unbound_questions(task, new, visibility):
    if visibility is None:
        task.handler.repo_config.get.return_value = None
        task.session.repo_url = None
    task.visibility.return_value = visibility
    task.session.is_private = visibility == "private"
    method = task.handler.handle_channel_message if new else task.handler.handle_thread_reply
    await method(task.message, "test")
    task.run.assert_called_once()
    assert task.run.call_args.kwargs["is_private"] is task.session.is_private
    assert task.run.call_args.kwargs["resume"] is not new
    if visibility:
        task.visibility.assert_awaited_with(42, "alice/api")
    else:
        task.visibility.assert_not_awaited()
    task.live.finalize_done.assert_awaited_once()


@pytest.mark.parametrize(
    "events",
    [
        [],
        [{"type": "text", "text": "partial"}],
        [{"type": "done"}],
        [{"type": "error", "message": "private details"}, DONE],
        [dict(DONE, is_error=True)],
        [DONE, DONE],
        [DONE, {"type": "text", "text": "late"}],
    ],
)
async def test_only_a_single_terminal_done_can_succeed(task, events):
    task.events[:] = events
    await task.handler.handle_thread_reply(task.message, "test")
    task.live.finalize_done.assert_not_awaited()
    task.live.finalize_error.assert_awaited_once()
    assert "private details" not in str(task.message.channel.send.await_args_list)
