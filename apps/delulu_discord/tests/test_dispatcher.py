"""Exercise versioned Discord RPC requests without network access."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from delulu_discord import dispatcher


async def test_privileged_calls_require_current_dispatcher(monkeypatch):
    def handle(name, method):
        return functions[method]

    functions = {
        name: MagicMock()
        for name in ("run_claude_code", "validate_repo_access", "commit_workspace")
    }
    validate = functions["validate_repo_access"].remote
    validate.aio = AsyncMock(return_value={"status": "public"})
    commit = functions["commit_workspace"].remote
    commit.aio = AsyncMock(return_value={"status": "disabled"})
    monkeypatch.setattr(dispatcher.modal.Function, "from_name", handle)
    client = dispatcher.SandboxDispatcher(SimpleNamespace(modal_app_name="test"))
    assert await client.validate_repo_access("fixture") == {"status": "public"}
    validate.aio.assert_awaited_once_with(dispatcher_version=2, repo_url="fixture")
    assert await client.commit_workspace(3, "sensitive message") == {"status": "disabled"}
    commit.aio.assert_awaited_once_with(dispatcher_version=2, thread_id=3, message="")
