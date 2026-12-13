"""Owner gating at the Discord gateway and command tree, with no network access."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from delulu_discord import dispatcher, main


def user(uid, *, bot=False):
    return SimpleNamespace(
        id=uid,
        bot=bot,
        guild_permissions=discord.Permissions(administrator=True, manage_guild=True),
    )


@pytest.fixture
def bot(monkeypatch):
    for name in ("SandboxDispatcher", "RepoConfig", "RepoAllowlist"):
        monkeypatch.setattr(main, name, MagicMock())
    handler = AsyncMock()
    monkeypatch.setattr(main, "MessageHandler", MagicMock(return_value=handler))
    client, sessions = main.create_bot(
        SimpleNamespace(session_db_path=":memory:", session_ttl_seconds=60)
    )
    client._application = SimpleNamespace(owner=user(1), team=None)
    client._connection.user = user(99, bot=True)
    sessions.get_session = AsyncMock(return_value=object())
    return client, sessions, handler


@pytest.mark.parametrize(
    ("team", "expected"),
    [
        (None, [1]),
        (SimpleNamespace(owner_id=2), [2]),
        (SimpleNamespace(owner_id=None), []),
    ],
)
def test_only_application_or_team_owner(bot, team, expected):
    client, _, _ = bot
    client.application.team = team
    assert [i for i in (1, 2, 3) if main._is_owner(client, user(i))] == expected
    assert not main._is_owner(client, user(1, bot=True))
    client._application = None
    assert not main._is_owner(client, user(1))


@pytest.mark.parametrize("path", ["mention", "inherited", "bot-thread", "thread-mention"])
@pytest.mark.parametrize("authorized", [True, False])
async def test_message_gate_precedes_even_inherited_session_lookup(bot, path, authorized):
    client, _, handler = bot
    channel = MagicMock(spec=discord.TextChannel if path == "mention" else discord.Thread)
    channel.id = 123
    channel.owner_id = 99 if path == "bot-thread" else 42
    message = SimpleNamespace(
        webhook_id=None,
        author=user(1 if authorized else 2),
        mentions=[client.user] if "mention" in path else [],
        channel=channel,
        content="<@99> test" if "mention" in path else "test",
    )
    await client.on_message(message)
    assert handler.handle_channel_message.await_count == int(authorized and path == "mention")
    assert handler.handle_thread_reply.await_count == int(authorized and path != "mention")


async def test_only_owner_era_threads_resume_after_restart(tmp_path, monkeypatch):
    for name in ("SandboxDispatcher", "RepoConfig", "RepoAllowlist"):
        monkeypatch.setattr(main, name, MagicMock())
    dispatch = AsyncMock()
    monkeypatch.setattr(main.MessageHandler, "_dispatch_and_respond", dispatch)
    settings = SimpleNamespace(session_db_path=tmp_path / "sessions.db", session_ttl_seconds=60)
    _, initial = main.create_bot(settings)
    await initial.connect()
    try:
        original = await initial.create_session(123)
    finally:
        await initial.close()

    client, sessions = main.create_bot(settings)
    client._application = SimpleNamespace(owner=user(1), team=None)
    client._connection.user = user(99, bot=True)
    thread = MagicMock(spec=discord.Thread)
    thread.send = AsyncMock()
    attachment = SimpleNamespace(read=AsyncMock(return_value=b"test"), filename="test")
    message = SimpleNamespace(
        id=7,
        webhook_id=None,
        author=user(1),
        channel=thread,
        content="reply",
        guild=object(),
        attachments=[attachment],
    )
    await sessions.connect()
    try:
        thread.id = 456
        for thread.owner_id, message.mentions in ((99, []), (1, [client.user]), (1, [])):
            await client.on_message(message)
        assert thread.send.await_count == 2
        assert await sessions.get_session(456) is None
        thread.id = 123
        thread.owner_id = 99
        message.author = user(1, bot=True)
        await client.on_message(message)
        attachment.read.assert_not_awaited()
        dispatch.assert_not_awaited()
        message.author = user(1)
        await client.on_message(message)
        dispatch.assert_awaited_once()
        assert dispatch.await_args.args[1].session_id == original.session_id
        assert dispatch.await_args.kwargs["resume"] is True
    finally:
        await sessions.close()


async def test_webhook_cannot_act_as_owner(bot):
    client, _, _ = bot
    await client.on_message(SimpleNamespace(webhook_id=77, author=user(1)))


@pytest.mark.parametrize("autocomplete", [False, True])
async def test_tree_denies_even_server_admin_before_any_command_or_autocomplete(bot, autocomplete):
    client, sessions, _ = bot
    tree = client._connection._command_tree
    assert tree.get_command("commit") is not None
    for command in tree.get_commands():
        interaction = SimpleNamespace(
            user=user(2),
            type=discord.InteractionType.autocomplete
            if autocomplete
            else discord.InteractionType.application_command,
            response=AsyncMock(),
            data={"name": command.name},
        )
        # Test the library's real dispatch path before per-command validation.
        await tree._call(interaction)
        assert interaction.command_failed
        if autocomplete:
            interaction.response.autocomplete.assert_awaited_once_with([])
        else:
            interaction.response.send_message.assert_awaited_once_with(
                "This bot is private.", ephemeral=True
            )
        interaction.user = user(1)
        assert await tree.interaction_check(interaction)
        sessions.get_session.assert_not_awaited()


async def test_dispatcher_marks_version_for_modal_rollout(monkeypatch):
    async def stream(**kwargs):
        yield {"type": "done"}

    function = MagicMock()
    function.remote_gen.aio.side_effect = stream
    monkeypatch.setattr(dispatcher.modal.Function, "from_name", MagicMock(return_value=function))
    client = dispatcher.SandboxDispatcher(SimpleNamespace(modal_app_name="mock"))
    assert [event async for event in client.run_task("test", 123, "example")] == [{"type": "done"}]
    assert function.remote_gen.aio.call_args.kwargs["dispatcher_version"] == 2
