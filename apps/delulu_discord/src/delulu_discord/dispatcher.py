"""Client-side dispatcher — calls the deployed Modal function from the bot.

This file was historically named ``sandbox.py`` and lived under
``modal_dispatch/``, but it has always been a *client-side* wrapper around
``modal.Function.from_name(...).remote()``. It never runs inside a sandbox.
The rename makes that boundary explicit: nothing in this module ships to
Modal; it only dispatches to a Modal App that was deployed from the sibling
``delulu_sandbox_modal`` package.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Any

import modal
import structlog

if TYPE_CHECKING:
    from delulu_discord.settings import Settings

logger = structlog.get_logger()
_DISPATCHER_VERSION = 2


class SandboxDispatcher:
    """Async wrapper around the deployed Modal function."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Modal 1.x requires an explicit Function.from_name lookup when
        # dispatching to a deployed function from a long-lived client.
        self._fn = modal.Function.from_name(
            settings.modal_app_name,
            "run_claude_code",
        )
        # Separate handle for the /commit Modal function. Distinct
        # from `_fn` because they have different signatures and
        # different return shapes (run_claude_code is a generator
        # of events; commit_workspace is a single dict).
        self._commit_fn = modal.Function.from_name(
            settings.modal_app_name,
            "commit_workspace",
        )
        # Handle for the /admin_addrepo validation function. Returns
        # a {"status": ..., "error": ...} dict — see the sandbox-side
        # ``validate_repo_access`` docstring for the status values.
        self._validate_fn = modal.Function.from_name(
            settings.modal_app_name,
            "validate_repo_access",
        )

    async def run_task(
        self,
        session_id: str,
        thread_id: int,
        prompt: str,
        *,
        repo_url: str | None = None,
        ref: str = "HEAD",
        is_private: bool = False,
        resume: bool = False,
        attachments: list[tuple[str, bytes]] | None = None,
        message_id: int | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Dispatch a task to Modal and stream events as they arrive.

        This is an **async generator**: callers iterate with
        ``async for event in dispatcher.run_task(...)``. Each event is a
        plain dict matching one of the shapes declared in
        ``delulu_sandbox_modal.events`` (the bot cannot import the
        TypedDicts across the app boundary, so they're typed as
        ``dict[str, Any]`` here). The terminal event is ``done`` on a
        clean run or ``error`` on a nonzero Claude Code exit.

        Workspace derivation moved to the sandbox side in Phase 1 of
        the repo-provisioning rollout. The bot now passes
        ``thread_id`` (always) and optionally ``repo_url`` / ``ref``;
        the sandbox's ``provision_workspace`` Modal function (or its
        no-repo fast path) materializes the workspace and the run
        proceeds against it.

        Uses Modal's ``.remote_gen.aio`` so the stream is consumed
        directly on the event loop — no ``run_in_executor`` dance.
        """
        logger.info(
            "dispatch.start",
            session_id=session_id,
            thread_id=thread_id,
            repo_url=repo_url,
            ref=ref,
            is_private=is_private,
            resume=resume,
            attachment_count=len(attachments) if attachments else 0,
        )

        event_count = 0
        async for event in self._fn.remote_gen.aio(
            # Reject pre-owner-gate clients during rollout. This version
            # marker carries no identity and grants no Modal permissions.
            dispatcher_version=_DISPATCHER_VERSION,
            session_id=session_id,
            prompt=prompt,
            thread_id=thread_id,
            repo_url=repo_url,
            ref=ref,
            is_private=is_private,
            resume=resume,
            attachments=attachments or [],
            message_id=message_id,
        ):
            event_count += 1
            yield event

        logger.info(
            "dispatch.complete",
            session_id=session_id,
            event_count=event_count,
        )

    async def validate_repo_access(self, repo_url: str) -> dict[str, Any]:
        """Probe a repo's accessibility via the sandbox's git ls-remote.

        Returns a dict shaped like
        ``{"status": "public" | "private" | "not_found" | "error",
           "error": str | None}``. See the sandbox-side
        ``validate_repo_access`` Modal function for full semantics.

        Used by ``/admin_addrepo`` to classify a repo at allowlist
        add-time so the visibility marker can be persisted alongside
        the entry.
        """
        logger.info("validate.dispatch", repo_url=repo_url)
        result: dict[str, Any] = await self._validate_fn.remote.aio(
            repo_url=repo_url, dispatcher_version=_DISPATCHER_VERSION
        )
        logger.info(
            "validate.complete",
            repo_url=repo_url,
            status=result.get("status"),
        )
        return result

    async def commit_workspace(
        self,
        thread_id: int,
        message: str,
    ) -> dict[str, Any]:
        """The sandbox returns a fixed refusal. Never send user text to this endpoint."""
        result: dict[str, Any] = await self._commit_fn.remote.aio(
            dispatcher_version=_DISPATCHER_VERSION,
            thread_id=thread_id,
            message="",
        )
        return result
