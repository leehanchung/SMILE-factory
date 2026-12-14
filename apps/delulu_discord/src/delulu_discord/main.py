"""Bot entrypoint — sets up the Discord client and registers event handlers."""

from __future__ import annotations

import asyncio
import re
import sys

import discord
import structlog
from discord import app_commands

from delulu_discord.commands import register_slash_commands
from delulu_discord.dispatcher import SandboxDispatcher
from delulu_discord.handlers import MessageHandler
from delulu_discord.repo_allowlist import RepoAllowlist
from delulu_discord.repo_config import RepoConfig
from delulu_discord.session_manager import SessionManager, UnknownThreadError
from delulu_discord.settings import Settings

logger = structlog.get_logger()


def _is_owner(client: discord.Client, user: discord.User | discord.Member) -> bool:
    """Only the application owner may operate this bot, even in shared guilds."""
    app = client.application
    if app is None or user is None or user.bot:
        return False
    # For a team application the generic owner can be a synthetic user.
    # Never fall back to it when the team's owner is unavailable.
    owner_id = app.team.owner_id if app.team is not None else getattr(app.owner, "id", None)
    return owner_id is not None and owner_id > 0 and user.id == owner_id


class _OwnerCommandTree(app_commands.CommandTree):
    async def interaction_check(self, interaction: discord.Interaction, /) -> bool:
        # discord.py runs this before *both* slash commands and autocomplete.
        if _is_owner(self.client, interaction.user):
            return True
        if interaction.type is discord.InteractionType.autocomplete:
            await interaction.response.autocomplete([])
        else:
            await interaction.response.send_message("This bot is private.", ephemeral=True)
        return False


def _strip_mention(content: str, bot_id: int) -> str:
    """Remove the bot's own @-mention tokens from a message, leaving the prompt."""
    # Discord user mentions: <@ID> or <@!ID>
    return re.sub(rf"<@!?{bot_id}>", "", content).strip()


def create_bot(settings: Settings) -> tuple[discord.Client, SessionManager]:
    """Create and configure the Discord client.

    Returns ``(client, session_manager)`` so the caller can drive
    the SessionManager's ``connect()`` / ``close()`` lifecycle in
    the same event loop as ``client.start``.
    """
    intents = discord.Intents.default()
    intents.message_content = True
    intents.guilds = True

    client = discord.Client(intents=intents)
    # CommandTree owns the slash commands. Created here so the
    # closure-over-deps registration in commands.register_slash_commands
    # has a tree to attach to, and on_ready can call .sync() to push
    # the commands to Discord at bot startup.
    tree = _OwnerCommandTree(client)

    # ── Wire up components ───────────────────────────────────
    session_manager = SessionManager(
        db_path=settings.session_db_path,
        ttl_seconds=settings.session_ttl_seconds,
    )
    dispatcher = SandboxDispatcher(settings=settings)
    # Modal-Dict-backed channel→(repo_url, ref) binding store. Set
    # via /setrepo, looked up at @claude dispatch time.
    repo_config = RepoConfig()
    # Modal-Dict-backed per-server allowlist. Populated via the
    # admin slash commands gated on MANAGE_GUILD; consulted by
    # /setrepo to decide whether a binding is permitted.
    repo_allowlist = RepoAllowlist()
    handler = MessageHandler(
        settings=settings,
        session_manager=session_manager,
        dispatcher=dispatcher,
        repo_config=repo_config,
        repo_allowlist=repo_allowlist,
    )

    register_slash_commands(
        tree,
        repo_config=repo_config,
        repo_allowlist=repo_allowlist,
        session_manager=session_manager,
        dispatcher=dispatcher,
    )

    # ── Event handlers ───────────────────────────────────────
    @client.event
    async def on_ready():
        # Push slash command definitions to Discord. This is a
        # global sync, which can take up to ~1 hour to propagate
        # to every server the bot is installed in (Discord
        # caches command definitions per-guild). For development
        # against a single test guild, swap to
        # ``await tree.sync(guild=discord.Object(id=...))`` for
        # near-instant updates. Sync-on-startup is fine here:
        # the bot doesn't restart often, and Discord deduplicates
        # no-op syncs internally.
        try:
            synced = await tree.sync()
            logger.info("commands.synced", count=len(synced))
        except Exception:
            logger.exception("commands.sync_failed")
        logger.info("bot.ready", user=str(client.user), guilds=len(client.guilds))

    @client.event
    async def on_message(message: discord.Message):
        # Reject before any thread lookup, attachment download or dispatch.
        if message.webhook_id is not None or not _is_owner(client, message.author):
            return

        bot_user = client.user
        if bot_user is None:
            return

        bot_mentioned = bot_user in message.mentions
        channel = message.channel

        # Old and new deployments share a bot ID. Only an owner-era session
        # created by a fresh top-level mention authorizes a thread reply.
        if isinstance(channel, discord.Thread):
            prompt = _strip_mention(message.content, bot_user.id)
            if not prompt:
                return
            try:
                await handler.handle_thread_reply(message, prompt)
            except UnknownThreadError:
                if bot_mentioned or channel.owner_id == bot_user.id:
                    await channel.send("Start a new thread by mentioning me in the parent channel.")
            return

        # Top-level channel message: only respond when explicitly mentioned.
        if isinstance(channel, discord.TextChannel):
            if not bot_mentioned:
                return
            prompt = _strip_mention(message.content, bot_user.id)
            if not prompt:
                return
            await handler.handle_channel_message(message, prompt)

    return client, session_manager


async def _run(settings: Settings) -> None:
    """Bring up SessionManager, start the Discord client, tear down cleanly.

    The ``finally`` runs on KeyboardInterrupt and on Discord-side
    exceptions alike, so the SQLite WAL gets checkpointed and the
    connection released even on hard restarts.
    """
    client, session_manager = create_bot(settings)
    await session_manager.connect()
    try:
        await client.start(settings.discord_bot_token.get_secret_value())
    finally:
        await session_manager.close()


def main() -> None:
    """Entrypoint for `delulu-discord` console script."""
    structlog.configure(
        processors=[
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.add_log_level,
            structlog.dev.ConsoleRenderer(),
        ],
    )

    try:
        settings = Settings()  # type: ignore[call-arg]
    except Exception as e:
        logger.error("config.invalid", error=str(e))
        sys.exit(1)

    asyncio.run(_run(settings))


if __name__ == "__main__":
    main()
