"""Integration tests for repo provisioning and the commit-back flow.

Tests that the sandbox can:
  - Clone a public repo into the bare cache
  - Create a worktree at the expected workspace path
  - Short-circuit on repeated provisioning (same thread + repo)
  - Run Claude Code against a provisioned workspace
  - Refuse every cloud push-back request
"""

from __future__ import annotations

import modal
import pytest

from .conftest import TEST_REF, TEST_REPO_URL
from .test_sandbox_smoke import _successful_reply


class TestProvisionWorkspace:
    """Test the ``provision_workspace`` Modal function directly."""

    def test_provision_returns_workspace_path(
        self,
        provision_workspace_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """Provisioning a repo should return the workspace path string."""
        workspace_path = provision_workspace_fn.remote(
            dispatcher_version=2,
            thread_id=unique_thread_id,
            repo_url=TEST_REPO_URL,
            ref=TEST_REF,
        )

        if workspace_path != f"/vol/workspaces/{unique_thread_id}":
            pytest.fail("Unexpected repository workspace path", pytrace=False)

    def test_provision_short_circuits_on_repeat(
        self,
        provision_workspace_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """Second call with same (thread_id, repo_url, ref) should short-circuit.

        We can't directly observe the short-circuit from the return
        value (it returns the same path either way), but we can
        verify both calls return the expected path.
        """
        # First call — cold clone
        path1 = provision_workspace_fn.remote(
            dispatcher_version=2,
            thread_id=unique_thread_id,
            repo_url=TEST_REPO_URL,
            ref=TEST_REF,
        )

        # Second call — should short-circuit via .provision.json marker
        path2 = provision_workspace_fn.remote(
            dispatcher_version=2,
            thread_id=unique_thread_id,
            repo_url=TEST_REPO_URL,
            ref=TEST_REF,
        )

        if path1 != f"/vol/workspaces/{unique_thread_id}" or path2 != path1:
            pytest.fail("Repeated provisioning returned an unexpected workspace", pytrace=False)

    def test_provision_no_repo_returns_workspace_path(
        self,
        provision_workspace_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """Provisioning with no repo should still return a valid workspace path."""
        workspace_path = provision_workspace_fn.remote(
            dispatcher_version=2,
            thread_id=unique_thread_id,
            repo_url=None,
        )

        if workspace_path != f"/vol/unbound/{unique_thread_id}":
            pytest.fail("Unexpected unbound workspace path", pytrace=False)


class TestRunWithRepo:
    """Test ``run_claude_code`` with a repo binding."""

    def test_claude_can_read_repo_files(
        self,
        run_claude_code_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """Claude Code should be able to see and read files from the provisioned repo."""
        events = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="repo-read-files",
                prompt=(
                    "List all top-level files and directories, one name per line. No other text."
                ),
                thread_id=unique_thread_id,
                repo_url=TEST_REPO_URL,
                ref=TEST_REF,
            )
        )

        names = {line.strip().rstrip("/") for line in _successful_reply(events).splitlines()}
        if not {"README.md", "apps", "Makefile"}.issubset(names):
            pytest.fail("Claude did not report expected repository entries", pytrace=False)


class TestCommitWorkspace:
    """Test the ``commit_workspace`` Modal function."""

    def test_commit_is_disabled_without_workspace(
        self,
        commit_workspace_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """A refusal should reveal nothing about a missing workspace."""
        result = commit_workspace_fn.remote(
            dispatcher_version=2,
            thread_id=unique_thread_id,
            message="test commit",
        )

        if result != {"status": "disabled", "error": "Cloud push-back is disabled."}:
            pytest.fail("Expected a refusal for a missing workspace", pytrace=False)

    def test_commit_is_disabled_with_workspace(
        self,
        run_claude_code_fn: modal.Function,
        commit_workspace_fn: modal.Function,
        unique_thread_id: int,
    ) -> None:
        """A refusal should reveal nothing about an existing workspace."""
        # Provision the workspace by running a trivial prompt with a repo
        events = list(
            run_claude_code_fn.remote_gen(
                dispatcher_version=2,
                session_id="commit-clean",
                prompt="What is 1+1? Reply with just the number.",
                thread_id=unique_thread_id,
                repo_url=TEST_REPO_URL,
                ref=TEST_REF,
            )
        )

        if _successful_reply(events) != "2":
            pytest.fail("Claude did not complete the clean workspace setup", pytrace=False)

        result = commit_workspace_fn.remote(
            dispatcher_version=2,
            thread_id=unique_thread_id,
            message="test commit on clean workspace",
        )

        if result != {"status": "disabled", "error": "Cloud push-back is disabled."}:
            pytest.fail("Expected a refusal for an unchanged workspace", pytrace=False)
