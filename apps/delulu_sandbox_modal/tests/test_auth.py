"""Synthetic owner authorization, billing isolation, and cross-turn storage tests."""

import io
import os
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from delulu_sandbox_modal import app

_TOKEN = "owner-fixture-not-a-real-credential"
_KEY = "api-fixture-not-a-real-credential"
_PROMPT = "--settings ./untrusted.json"
_OBSOLETE = '{"claudeAiOauth":{"accessToken":"obsolete-fixture-marker"}}'


@pytest.fixture
def sandbox(tmp_path):
    with (
        patch.dict(os.environ, {}, clear=True),
        patch.object(app, "_VOLUME_ROOT", tmp_path),
        patch.object(app, "volume") as volume,
        patch.object(app, "logger") as logger,
        patch("subprocess.Popen") as launch,
    ):
        yield tmp_path, launch, volume
        assert _TOKEN not in repr(logger.mock_calls)
        assert _KEY not in repr(logger.mock_calls)
        assert "obsolete-fixture-marker" not in repr(logger.mock_calls)


def _turn(**options):
    with pytest.warns(UserWarning, match="executing locally"):
        return list(app.run_claude_code.local("thread", _PROMPT, **options))


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"ANTHROPIC_API_KEY": _KEY},
        {"DELULU_AUTH_MODE": "api", "CLAUDE_CODE_OAUTH_TOKEN": _TOKEN},
        {"CLAUDE_CODE_OAUTH_TOKEN": _TOKEN, "ANTHROPIC_API_KEY": _KEY},
        {"DELULU_AUTH_MODE": "api", "CLAUDE_CODE_OAUTH_TOKEN": _TOKEN, "ANTHROPIC_API_KEY": _KEY},
        {"DELULU_AUTH_MODE": "unknown", "CLAUDE_CODE_OAUTH_TOKEN": _TOKEN},
    ],
)
def test_no_credentials_or_implicit_billing_switch(sandbox, options):
    root, launch, volume = sandbox
    old = root / "claude-home" / ".claude"
    old.mkdir(parents=True)
    (old / ".credentials.json").write_text("expired")
    os.environ.update(options)
    [error] = _turn(dispatcher_version=2, thread_id=123)
    assert error["type"] == "error"
    assert error["message"].startswith("[authentication_failed]")
    assert _TOKEN not in str(error) and _KEY not in str(error)
    launch.assert_not_called()
    volume.reload.assert_not_called()


def test_pre_owner_gate_dispatchers_fail_before_launch(sandbox):
    _, launch, volume = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    with pytest.raises(TypeError, match="dispatcher_version"):
        _turn(thread_id=123)
    [error] = _turn(dispatcher_version=1, thread_id=123)
    assert error["type"] == "error"
    launch.assert_not_called()
    volume.reload.assert_not_called()


def _process(stdout):
    proc = Mock(stdout=io.StringIO(stdout), stderr=io.StringIO(""))
    proc.poll.return_value = proc.wait.return_value = 0
    return proc


@pytest.mark.parametrize("with_token", [True, False])
def test_existing_oauth_secret_ignores_obsolete_json(sandbox, with_token):
    root, launch, volume = sandbox
    assert app.claude_auth_secret.name == "claude-oauth"
    os.environ["CLAUDE_CREDENTIALS_JSON"] = _OBSOLETE
    if with_token:
        os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN

    def fake_cli(cmd, *, stdin, env, **kwargs):
        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == _TOKEN
        assert "ANTHROPIC_API_KEY" not in env
        assert "CLAUDE_CREDENTIALS_JSON" not in env
        assert "obsolete-fixture-marker" not in repr((cmd, env, stdin.read()))
        assert not list(Path(env["HOME"]).rglob(".credentials.json"))
        return _process('{"type":"result","subtype":"success","result":"ok"}')

    launch.side_effect = fake_cli
    [event] = _turn(dispatcher_version=2, thread_id=123)
    assert "obsolete-fixture-marker" not in repr(event)
    assert not list(root.rglob(".credentials.json"))
    if with_token:
        assert event["type"] == "done"
        launch.assert_called_once()
    else:
        assert event["type"] == "error"
        assert event["message"].startswith("[authentication_failed]")
        assert "claude-oauth" in event["message"]
        launch.assert_not_called()
        volume.reload.assert_not_called()


@pytest.mark.parametrize("api", [False, True])
def test_only_selected_credential_and_this_threads_history_survive(sandbox, api):
    root, launch, volume = sandbox
    old = root / "claude-home" / ".claude"
    (old / "projects" / "-vol-workspaces-999").mkdir(parents=True)
    (old / ".credentials.json").write_text("expired")
    (old / "settings.json").write_text("old settings")
    os.environ.update(
        GITHUB_TOKEN="private",
        GH_TOKEN="private",
        MODAL_TOKEN_SECRET="private",
        CLAUDE_CREDENTIALS_JSON="expired",
        ANTHROPIC_AUTH_TOKEN="wrong",
        ANTHROPIC_BASE_URL="wrong",
        CLAUDE_CONFIG_DIR=str(old),
        CLAUDE_CODE_SIMPLE="1",
    )
    if api:
        os.environ.update(DELULU_AUTH_MODE="api", ANTHROPIC_API_KEY=_KEY)
    else:
        os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN

    homes = []

    def fake_cli(cmd, *, stdin, env, cwd, **kwargs):
        assert _PROMPT not in cmd and stdin.read() == _PROMPT.encode()
        assert _KEY not in str(cmd) and _TOKEN not in str(cmd)
        assert ("--continue" in cmd) == bool(homes)
        assert ("--bare" in cmd) == api
        assert "--restricted" in cmd and "--strict-mcp-config" in cmd
        assert "--disable-slash-commands" in cmd
        assert cmd[cmd.index("--tools") + 1] == "Read,Glob,Grep,Edit,Write"
        assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
        assert env.get("ANTHROPIC_API_KEY") == (_KEY if api else None)
        assert env.get("CLAUDE_CODE_OAUTH_TOKEN") == (None if api else _TOKEN)
        assert not {"wrong", "private", "expired"}.intersection(env.values())
        assert "CLAUDE_CODE_SIMPLE" not in env
        home = Path(env["HOME"])
        config = Path(env["CLAUDE_CONFIG_DIR"])
        assert config == home / ".claude" and home not in homes
        assert not (config / ".credentials.json").exists()
        assert not (config / "settings.json").exists()
        assert Path(cwd) == root / "unbound" / "123"
        project = env["CLAUDE_CODE_PROJECT_DIR_NAME"]
        assert project == "-vol-unbound-123"
        history = config / "projects" / project
        assert history.resolve() == old / "projects" / project
        assert list(history.parent.iterdir()) == [history]
        transcript = history / "turn.jsonl"
        if homes:
            assert transcript.read_text() == "turn one"
        else:
            transcript.write_text("turn one")
            (config / ".credentials.json").write_text("discard")
        homes.append(home)
        return _process('{"type":"result","subtype":"success","result":"ok"}\n')

    launch.side_effect = fake_cli
    for resume in (False, True):
        [done] = _turn(dispatcher_version=2, thread_id=123, resume=resume)
        assert done["type"] == "done" and not homes[-1].exists()
    assert (old / ".credentials.json").read_text() == "expired"
    assert volume.commit.call_count == volume.reload.call_count == 2


def test_secret_echo_cannot_reach_discord(sandbox):
    _, launch, _ = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    launch.return_value = _process(
        '{"type":"result","subtype":"success","result":"' + _TOKEN + '"}\n'
    )
    [error] = _turn(dispatcher_version=2, thread_id=123)
    assert error["type"] == "error" and _TOKEN not in str(error)


def test_legacy_paths_and_linked_attachment_directories_cannot_select_credentials(sandbox):
    root, launch, _ = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    with pytest.raises(ValueError, match="workspace"):
        _turn(dispatcher_version=2, workspace_path="/vol/claude-home")
    workspace = root / "unbound" / "123"
    workspace.mkdir(parents=True)
    (workspace / "_attachments").symlink_to(root)
    with pytest.raises(ValueError, match="link"):
        _turn(dispatcher_version=2, thread_id=123, attachments=[("file", b"value")])
    launch.assert_not_called()


def test_private_repo_missing_pat_fails_before_inference(sandbox):
    _, launch, _ = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    with patch.object(app, "provision_workspace") as provision:
        provision.remote.return_value = ""
        [error] = _turn(dispatcher_version=2, thread_id=123, repo_url="fixture", is_private=True)
        provision.remote.assert_called_once_with(
            dispatcher_version=2, thread_id=123, repo_url="fixture", ref="HEAD", is_private=True
        )
    assert error["type"] == "error"
    launch.assert_not_called()


def _legacy(thread_id=123, prefix="a"):
    return f"---{prefix * 5}-1234567-ab-{'Z' * 22}-workspaces-{thread_id}"


@pytest.mark.parametrize(
    "stale",
    [
        "workspaces/123",
        "workspaces/123/.git",
        "workspaces/123/.provision.json",
        "unbound/123/.git",
        "unbound/123/.provision.json",
        "unbound/123/.commit-branch",
        "claude-home/.claude/projects/-vol-workspaces-123",
        "claude-home/.claude/projects/" + _legacy(),
    ],
)
@pytest.mark.parametrize("resume", [False, True])
def test_lost_session_never_reopens_old_files_or_history(sandbox, stale, resume):
    root, launch, volume = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    path = root / stale
    path.mkdir(parents=True)
    (path / "private").write_text("hidden")
    [error] = _turn(
        dispatcher_version=2, thread_id=123, resume=resume, attachments=[("upload", b"new")]
    )
    assert error == {"type": "error", "message": app._THREAD_CONFLICT}
    assert not list(root.rglob("_attachments"))
    assert (path / "private").read_text() == "hidden"
    launch.assert_not_called()
    volume.commit.assert_not_called()


@pytest.mark.parametrize(
    "unbound", ["unbound/123", "claude-home/.claude/projects/-vol-unbound-123"]
)
def test_unbound_cannot_become_repository_thread(sandbox, unbound):
    root, launch, _ = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    (root / unbound).mkdir(parents=True)
    with patch.object(app, "provision_workspace") as provision:
        [error] = _turn(dispatcher_version=2, thread_id=123, repo_url="fixture")
    assert error["type"] == "error"
    provision.remote.assert_not_called()
    launch.assert_not_called()


@pytest.mark.parametrize("original", [_legacy(), "-vol-workspaces-123"])
def test_bound_resume_uses_only_exact_original_transcript_directory(sandbox, original):
    root, launch, _ = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    projects = root / "claude-home" / ".claude" / "projects"
    existing = projects / original
    existing.mkdir(parents=True)
    (projects / _legacy(9123)).mkdir()
    (projects / _legacy(1234)).mkdir()
    transcript = existing / "turn.jsonl"
    transcript.write_text("one")
    (root / "workspaces" / "123" / ".git").mkdir(parents=True)

    def fake_cli(cmd, *, env, cwd, **kwargs):
        assert "--continue" in cmd
        assert Path(cwd) == root / "workspaces" / "123"
        assert env["CLAUDE_CODE_PROJECT_DIR_NAME"] == "-vol-workspaces-123"
        links = Path(env["CLAUDE_CONFIG_DIR"]) / "projects"
        [alias] = list(links.iterdir())
        assert alias.name == "-vol-workspaces-123"
        assert alias.resolve() == existing
        assert (alias / "turn.jsonl").read_text() == "one"
        with (alias / "turn.jsonl").open("a") as file:
            file.write("two")
        return _process('{"type":"result","subtype":"success","result":"ok"}')

    launch.side_effect = fake_cli
    with patch.object(app, "provision_workspace") as provision:
        provision.remote.return_value = "/vol/workspaces/123"
        [done] = _turn(dispatcher_version=2, thread_id=123, repo_url="fixture", resume=True)
    assert done["type"] == "done"
    assert transcript.read_text() == "onetwo"
    assert len(list(projects.iterdir())) == 3


@pytest.mark.parametrize("conflict", ["duplicate", "mixed", "linked_project", "linked_transcript"])
def test_ambiguous_or_linked_legacy_history_never_starts_a_turn(sandbox, conflict):
    root, launch, _ = sandbox
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = _TOKEN
    projects = root / "claude-home" / ".claude" / "projects"
    projects.mkdir(parents=True)
    first = projects / _legacy()
    if conflict == "linked_project":
        first.symlink_to(root)
    else:
        first.mkdir()
        if conflict == "linked_transcript":
            (first / "turn.jsonl").symlink_to(root / "private")
        elif conflict == "duplicate":
            (projects / _legacy(prefix="b")).mkdir()
        else:
            (projects / "-vol-workspaces-123").mkdir()
    with patch.object(app, "provision_workspace") as provision:
        [error] = _turn(
            dispatcher_version=2,
            thread_id=123,
            repo_url="fixture",
            resume=True,
            attachments=[("upload", b"new")],
        )
        assert error["type"] == "error"
    provision.remote.assert_not_called()
    launch.assert_not_called()
    assert not list(root.rglob("_attachments"))
