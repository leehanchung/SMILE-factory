"""Discord event handlers — message routing, thread creation, result posting."""

from __future__ import annotations

from typing import TYPE_CHECKING

import discord
import structlog

from delulu_discord.repo_allowlist import OWNER_REPO_RE, VISIBILITY_PRIVATE, VISIBILITY_PUBLIC
from delulu_discord.streaming import LiveStatus, _render

if TYPE_CHECKING:
    from delulu_discord.dispatcher import SandboxDispatcher
    from delulu_discord.repo_allowlist import RepoAllowlist
    from delulu_discord.repo_config import RepoConfig
    from delulu_discord.session_manager import SessionManager
    from delulu_discord.settings import Settings

logger = structlog.get_logger()
ACCESS_DENIED = (
    "Repository access could not be verified. Check the server allowlist and start a new thread."
)


class MessageHandler:
    """Handles incoming Discord messages and dispatches Claude Code tasks."""

    def __init__(
        self,
        settings: Settings,
        session_manager: SessionManager,
        dispatcher: SandboxDispatcher,
        repo_config: RepoConfig,
        repo_allowlist: RepoAllowlist,
    ) -> None:
        self.settings = settings
        self.sessions = session_manager
        self.dispatcher = dispatcher
        self.repo_config = repo_config
        self.repo_allowlist = repo_allowlist

    async def _visibility(self, guild: discord.Guild | None, repo_url: str) -> str | None:
        repo = _short_repo_from_url(repo_url)
        if guild is None or not guild.id or not repo:
            return None
        try:
            value = await self.repo_allowlist.get_visibility(guild.id, repo)
        except Exception:
            logger.warning("repo_allowlist.unavailable")
            return None
        return value if value in (VISIBILITY_PUBLIC, VISIBILITY_PRIVATE) else None

    async def _still_allowed(self, guild, session) -> bool:
        if session.repo_url is None:
            return not session.is_private
        expected = VISIBILITY_PRIVATE if session.is_private else VISIBILITY_PUBLIC
        return await self._visibility(guild, session.repo_url) == expected

    async def handle_channel_message(self, message: discord.Message, prompt: str) -> None:
        """New @-mention in a channel → create thread, dispatch task.

        Looks up the channel's repo binding via ``RepoConfig.get()``
        — if the channel is bound, the new session is created with
        the (repo_url, ref) tuple, which the sandbox's
        ``provision_workspace`` will use to clone+worktree the repo.
        If unbound (the current default for every channel until
        Phase 3 ships ``/setrepo``), the session has ``repo_url=None``
        and the sandbox falls through to the empty-workspace
        general-Q&A path.
        """
        binding = await self.repo_config.get(message.channel.id)
        if binding is None:
            repo_url, ref = None, self.settings.default_git_ref
            is_private = False
        else:
            repo_url, ref = binding
            visibility = await self._visibility(message.guild, repo_url)
            if visibility is None:
                await message.channel.send(ACCESS_DENIED)
                return
            is_private = visibility == VISIBILITY_PRIVATE

        thread = await message.create_thread(name=prompt[:50].strip() or "Claude Code task")
        session = await self.sessions.create_session(
            thread.id,
            repo_url=repo_url,
            ref=ref,
            is_private=is_private,
        )
        attachments = await _download_attachments(message)

        logger.info(
            "task.new",
            thread_id=thread.id,
            session_id=session.session_id,
            prompt_length=len(prompt),
            attachment_count=len(attachments),
            repo_url=repo_url,
            ref=ref,
            is_private=is_private,
        )

        await self._dispatch_and_respond(
            thread, session, prompt, attachments, message.id, resume=False
        )

    async def handle_thread_reply(self, message: discord.Message, prompt: str) -> None:
        """Reply inside an existing thread → resume or start new session."""
        thread = message.channel
        assert isinstance(thread, discord.Thread)

        session, is_new = await self.sessions.get_or_create(thread.id)
        if not await self._still_allowed(message.guild, session):
            await thread.send(ACCESS_DENIED)
            return
        resume = not is_new
        attachments = await _download_attachments(message)

        logger.info(
            "task.reply",
            thread_id=thread.id,
            session_id=session.session_id,
            resume=resume,
            prompt_length=len(prompt),
            attachment_count=len(attachments),
        )

        await self._dispatch_and_respond(
            thread, session, prompt, attachments, message.id, resume=resume
        )

    async def _dispatch_and_respond(
        self,
        thread: discord.Thread,
        session,
        prompt: str,
        attachments: list[tuple[str, bytes]],
        message_id: int,
        *,
        resume: bool,
    ) -> None:
        """Run Claude Code and stream live progress into a status message.

        Posts an initial ``💭 Thinking…`` message, spawns a background
        flush loop that edits that message at most once per second as
        events arrive, collapses the status to ``✅ Done • N tools • Ts``
        when the stream ends, and then posts the final assistant text
        as a separate message (so it's findable in Discord search and
        isn't buried inside a long transcript).

        On error the status message freezes on its last rendered state
        and a separate ``⚠️`` message carries the error details.
        """
        # ``suppress_embeds`` is set here on the send — it's valid on
        # ``Messageable.send`` but NOT on ``Message.edit`` in discord.py
        # 2.4 (that's the crash that broke the initial Commit 3 ship).
        # The flag sticks across edits, so setting it once at post time
        # is enough to keep the live status from unfurling any URLs
        # that might appear in tool summaries.
        # Render the initial placeholder with the repo subtitle (if
        # bound) baked in, so the very first state the user sees is
        # already oriented to the repo. ``_render`` with an empty
        # transcript and no done_footer returns the placeholder; the
        # repo line is appended below it when ``repo_url`` is set.
        # The subsequent flush loop and finalize_done will continue
        # to pass repo_url/ref through _render so the subtitle stays
        # visible across the whole message lifecycle.
        initial_content = _render(
            [],
            repo_url=session.repo_url,
            ref=session.ref,
            is_private=session.is_private,
        )
        status_msg = await thread.send(
            initial_content,
            allowed_mentions=discord.AllowedMentions.none(),
            suppress_embeds=True,
        )
        live = LiveStatus(
            status_msg,
            repo_url=session.repo_url,
            ref=session.ref,
            is_private=session.is_private,
        )
        live.start()

        # The allowlist can change during downloads or thread setup. Recheck
        # just before every dispatch, including TTL renewals and resumed tasks.
        if not await self._still_allowed(thread.guild, session):
            await live.finalize_error()
            await thread.send(ACCESS_DENIED)
            return

        final_text = None
        duration_ms = 0
        try:
            async for event in self.dispatcher.run_task(
                session_id=session.session_id,
                thread_id=session.thread_id,
                prompt=prompt,
                repo_url=session.repo_url,
                ref=session.ref,
                is_private=session.is_private,
                resume=resume,
                attachments=attachments,
                message_id=message_id,
            ):
                if not isinstance(event, dict) or final_text is not None or event.get("is_error"):
                    raise ValueError("Invalid sandbox event stream")
                kind = event.get("type")
                if kind == "done":
                    final_text = event.get("final_text")
                    if not isinstance(final_text, str) or not final_text.strip():
                        raise ValueError("Empty final response")
                    duration_ms = int(event.get("duration_ms", 0))
                elif kind not in ("thinking", "text", "tool_use", "tool_result"):
                    raise ValueError("Sandbox failed or returned an unknown event")
                live.push(event)
            if final_text is None:
                raise ValueError("Missing final response")
        except Exception:
            logger.warning("task.failed")
            await live.finalize_error()
            await thread.send("The task did not complete successfully. Check the sandbox status.")
            return

        num_tools = sum(
            1 for e in live.transcript if isinstance(e, dict) and e.get("type") == "tool_use"
        )

        await live.finalize_done(num_tools=num_tools, duration_ms=duration_ms)
        await self._post_result(thread, final_text)

    async def _post_result(self, thread: discord.Thread, output: str) -> None:
        """Post output to thread, falling back to file upload if too long."""
        if not output.strip():
            await thread.send("*(Claude Code produced no output)*")
            return

        if len(output) <= self.settings.max_output_length:
            # `suppress_embeds=True` stops Discord from auto-unfurling URLs,
            # and `allowed_mentions` prevents Claude's output from accidentally
            # pinging @everyone/@here or specific users/roles.
            await thread.send(
                output,
                allowed_mentions=discord.AllowedMentions.none(),
                suppress_embeds=True,
            )
        else:
            # Upload as a text file
            file = discord.File(
                fp=__import__("io").BytesIO(output.encode()),
                filename="claude-output.txt",
            )
            await thread.send("Output was too long for a message:", file=file)


def _short_repo_from_url(repo_url: str) -> str | None:
    """Accept only an exact GitHub repository URL, never arbitrary matching suffixes."""
    if not isinstance(repo_url, str):
        return None
    for prefix in ("https://github.com/", "git@github.com:"):
        if repo_url.startswith(prefix):
            repo = repo_url[len(prefix) :].removesuffix("/").removesuffix(".git")
            return repo if OWNER_REPO_RE.fullmatch(repo) else None
    return None


async def _download_attachments(message: discord.Message) -> list[tuple[str, bytes]]:
    """Download every attachment on a Discord message as (filename, bytes).

    Claude Code inside the sandbox only sees the text prompt, so anything the
    user attached has to be fetched here and shipped across to Modal as bytes.
    """
    out: list[tuple[str, bytes]] = []
    for att in message.attachments:
        try:
            data = await att.read()
        except Exception:
            logger.exception(
                "attachment.download_failed",
                filename=att.filename,
                size=att.size,
            )
            continue
        out.append((att.filename, data))
    return out
