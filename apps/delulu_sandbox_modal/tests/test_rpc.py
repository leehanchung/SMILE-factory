"""Offline Modal RPC checks. No service calls, mounted volumes or real tokens."""

import os
from unittest.mock import patch

import pytest

from delulu_sandbox_modal import app, repo_provisioner

pytestmark = pytest.mark.filterwarnings("ignore:.*executing locally.*:UserWarning")
_REPO = "https://github.com/example/fixture.git"


@pytest.mark.parametrize(
    ("rpc", "kwargs"),
    [
        (app.provision_workspace, {"thread_id": 42, "repo_url": None}),
        (app.provision_private_workspace, {"thread_id": 42, "repo_url": "fixture", "ref": "HEAD"}),
        (app.commit_workspace, {"thread_id": 42, "message": "private"}),
        (app.validate_repo_access, {"repo_url": "fixture"}),
    ],
)
def test_legacy_clients_are_rejected_before_any_work(rpc, kwargs):
    with (
        patch.object(repo_provisioner, "validate_repo_access") as validate,
        patch.object(repo_provisioner, "commit_workspace_changes") as commit,
        patch.object(app, "volume") as volume,
    ):
        with pytest.raises(TypeError, match="dispatcher_version"):
            rpc.local(**kwargs)
        with pytest.raises(ValueError, match="Upgrade"):
            rpc.local(dispatcher_version=1, **kwargs)
    validate.assert_not_called()
    commit.assert_not_called()
    assert not volume.mock_calls


def test_push_back_is_always_disabled_and_never_logs_or_reads_a_workspace():
    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": "fixture"}),
        patch.object(repo_provisioner, "commit_workspace_changes") as commit,
        patch.object(app, "volume") as volume,
        patch.object(app, "logger") as logger,
    ):
        result = app.commit_workspace.local(123, "sensitive message", dispatcher_version=2)
    assert result == {"status": "disabled", "error": "Cloud push-back is disabled."}
    assert not volume.mock_calls and not logger.mock_calls
    commit.assert_not_called()


def test_public_provisioning_never_uses_a_token(tmp_path):
    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": "sensitive-fixture"}),
        patch.object(app, "_VOLUME_ROOT", tmp_path),
        patch.object(app, "provision_private_workspace") as private,
        patch.object(app, "volume") as volume,
        patch.object(
            repo_provisioner,
            "provision_workspace",
            return_value=("fixture", repo_provisioner.ProvisionTiming()),
        ) as provision,
    ):
        result = app.provision_workspace.local(42, _REPO, dispatcher_version=2)
    assert result == "fixture"
    private.remote.assert_not_called()
    provision.assert_called_once_with(thread_id=42, repo_url=_REPO, ref="HEAD", github_token=None)
    volume.reload.assert_called_once()
    volume.commit.assert_called_once()


def test_private_provisioning_only_sends_version_and_binding_to_worker():
    with (
        patch.object(app, "provision_private_workspace") as private,
        patch.object(app, "volume") as volume,
    ):
        private.remote.return_value = "private-fixture"
        result = app.provision_workspace.local(42, _REPO, is_private=True, dispatcher_version=2)
    assert result == "private-fixture"
    private.remote.assert_called_once_with(
        dispatcher_version=2, thread_id=42, repo_url=_REPO, ref="HEAD"
    )
    assert not volume.mock_calls


def test_private_worker_refuses_without_a_token():
    with (
        patch.dict(os.environ, {}, clear=True),
        patch.object(app, "_provision") as provision,
    ):
        assert app.provision_private_workspace.local(42, _REPO, "HEAD", dispatcher_version=2) == ""
    provision.assert_not_called()


@pytest.mark.parametrize(
    "unsafe",
    [
        "https://user:secret@github.com/org/repo",
        "https://example.test/org/repo",
        "https://github.com/org/..",
    ],
)
def test_reject_urls_with_embedded_credentials_or_unexpected_hosts_before_git(unsafe):
    with (
        patch.dict(os.environ, {"GITHUB_TOKEN": "fixture"}),
        patch.object(app, "volume") as volume,
        patch.object(repo_provisioner, "validate_repo_access") as validate,
    ):
        with pytest.raises(ValueError, match="GitHub"):
            app.provision_workspace.local(42, unsafe, dispatcher_version=2)
        with pytest.raises(ValueError, match="GitHub"):
            app.provision_private_workspace.local(42, unsafe, "HEAD", dispatcher_version=2)
        with pytest.raises(ValueError, match="GitHub"):
            app.validate_repo_access.local(unsafe, dispatcher_version=2)
    assert not volume.mock_calls
    validate.assert_not_called()


def test_direct_unbound_provisioner_refuses_old_workspace(tmp_path):
    with patch.object(app, "_VOLUME_ROOT", tmp_path), patch.object(app, "volume"):
        path = app.provision_workspace.local(42, None, dispatcher_version=2)
        assert path == str(tmp_path / "unbound" / "42")
        (tmp_path / "workspaces" / "43").mkdir(parents=True)
        with pytest.raises(ValueError, match="new Discord thread"):
            app.provision_workspace.local(43, None, dispatcher_version=2)
        assert not (tmp_path / "unbound" / "43").exists()
