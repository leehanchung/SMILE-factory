"""Exercise the VPS Makefile with only disposable files and mock Docker commands."""

import os
import subprocess
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1]
IMAGE = "sha256:" + "a" * 64
DOCKER = r"""
echo "$*" >> "$MOCK/calls"
case "$*" in
    'container ls '*)
        [ "$CASE" != inspect-error ] || exit 1
        if [ "$CASE" != first ]; then echo disco; fi
        case "$CASE" in stale|legacy-stale) echo disco-previous ;; esac ;;
    'container inspect -f {{.Id}} disco') echo old ;;
    'container inspect -f {{.Image}} old') echo current ;;
    'container inspect -f {{.Image}} new') echo candidate ;;
    'image inspect -f '*owner-gate*' current')
        case "$CASE" in
            legacy-v1) echo v1 ;;
            legacy-*) echo missing ;;
            previous-error) echo private-error >&2; exit 1 ;;
            *) echo v2 ;;
        esac ;;
    'image inspect -f '*owner-gate*' candidate')
        case "$CASE" in
            legacy-unmarked|unmarked) echo missing ;;
            marker-error) exit 1 ;;
            candidate-v1) echo v1 ;;
            *) echo v2 ;;
        esac ;;
    'container inspect -f {{.State.Running}} old')
        case "$CASE" in
            stopped|legacy-stopped) echo false ;;
            *) echo true ;;
        esac ;;
    'update --restart=no old')
        if [ "$CASE" = legacy-update-error ]; then echo private-policy >&2; exit 1; fi ;;
    'container inspect -f {{.State.Running}} {{.HostConfig.RestartPolicy.Name}} old')
        case "$CASE" in
            legacy-inspect-error) echo private-inspect >&2; exit 1 ;;
            legacy-state-error) echo unknown ;;
            legacy-policy-error) echo 'false always' ;;
            legacy-running-error) echo 'true no' ;;
            legacy-stopped) echo 'false no' ;;
            *) if [ -f "$MOCK/stopped" ]; then echo 'false no'; else echo 'true no'; fi ;;
        esac ;;
    'update --restart=unless-stopped new')
        case "$CASE" in
            policy-error|legacy-enable-error) echo private-policy >&2; exit 1 ;;
        esac ;;
    'container inspect -f {{.HostConfig.RestartPolicy.Name}} new') echo unless-stopped ;;
    'build --iidfile '*)
        case "$CASE" in build-error|legacy-build-error) exit 1 ;; esac
        if [ "$CASE" = legacy-drift ]; then rm -f "$MOCK/stopped"; fi
        [ "$4" = . ] && [ "$#" = 4 ] || exit 1
        echo "$EXPECTED" > "$3" ;;
    'image tag '*|'stop disco') ;;
    'create '*)
        echo private-config >&2
        [ "$CASE" != create-error ] || exit 1
        echo new ;;
    'start new')
        case "$CASE" in
            start-error|stopped|legacy-stopped|legacy-start-error|legacy-v1)
                echo private-start >&2; exit 1 ;;
        esac ;;
    'container inspect -f {{.State.Running}} {{.RestartCount}} new')
        case "$CASE" in
            crash|legacy-crash) echo 'false 0' ;;
            restarted) echo 'true 1' ;;
            *) echo 'true 0' ;;
        esac ;;
    'logs new')
        echo private-log
        case "$CASE" in timeout|legacy-timeout) ;; *) echo '[info] bot.ready' ;; esac ;;
    'rename new disco') case "$CASE" in rename-error|legacy-rename-error) exit 1 ;; esac ;;
    'stop old')
        [ "$CASE" != legacy-stop-error ] || exit 1
        touch "$MOCK/stopped" ;;
    'rename old disco-previous'|'rm old'|'rm -f new'|'rename old disco'|'start old') ;;
    *) echo "unexpected command" >&2; exit 1 ;;
esac
"""


def run_mock(tmp_path, case, target="deploy"):
    for name, body in {
        "docker": DOCKER,
        "sleep": "exit 0",
        "flock": '[ "$1 $2" = "-n ." ] || exit 1\nshift 2\nexec "$@"',
    }.items():
        command = tmp_path / name
        command.write_text("#!/bin/sh\nset -eu\n" + body)
        command.chmod(0o700)
    (tmp_path / "env").touch()
    if case not in ("missing", "legacy-missing"):
        (tmp_path / "modal").touch()
    result = subprocess.run(
        ["make", "-j2", target],
        cwd=APP,
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "MOCK": str(tmp_path),
            "CASE": case,
            "EXPECTED": IMAGE,
            "ENV_FILE": str(tmp_path / "env"),
            "MODAL_TOML": str(tmp_path / "modal"),
        },
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert "private-" not in result.stdout + result.stderr
    log = tmp_path / "calls"
    return result, log.read_text().splitlines() if log.exists() else []


@pytest.mark.parametrize("case", ["first", "upgrade"])
def test_exact_build_before_cutover(tmp_path, case):
    result, calls = run_mock(tmp_path, case)
    assert result.returncode == 0, result.stderr
    build = next(call for call in calls if call.startswith("build "))
    create = next(call for call in calls if call.startswith("create "))
    assert calls.index(build) < calls.index(create)
    assert create.endswith(f"-v disco-data:/data {IMAGE}")
    assert "--pull=never" in create and "--log-driver=journald" in create
    assert "--restart=no" in create and "readonly" in create
    assert calls.index("logs new") < calls.index("update --restart=unless-stopped new")
    assert "update --restart=no old" not in calls
    assert calls.index("start new") < calls.index("logs new")
    if case == "upgrade":
        assert calls.index(create) < calls.index("stop old") < calls.index("start new")
        assert calls.index("logs new") < calls.index("rm old")
    else:
        assert not any("old" in call.split() for call in calls)
    assert not any("rm -f" in call for call in calls)


@pytest.mark.parametrize(
    "case", ["missing", "stale", "inspect-error", "build-error", "create-error"]
)
def test_preflight_failure_preserves_bot(tmp_path, case):
    result, calls = run_mock(tmp_path, case)
    assert result.returncode != 0
    assert not any(call.startswith(("stop ", "rename ", "rm ", "start ")) for call in calls)


@pytest.mark.parametrize(
    "case",
    ["rename-error", "start-error", "crash", "restarted", "timeout", "stopped", "policy-error"],
)
def test_rollback_preserves_previous_state(tmp_path, case):
    result, calls = run_mock(tmp_path, case)
    assert result.returncode != 0
    expected = ["rm -f new", "rename old disco"]
    if case != "stopped":
        expected.append("start old")
    assert calls[-len(expected) :] == expected
    assert "rm old" not in calls
    assert "update --restart=no old" not in calls


def test_restart_reuses_untagged_running_image(tmp_path):
    result, calls = run_mock(tmp_path, "upgrade", "restart")
    assert result.returncode == 0, result.stderr
    assert not any(call.startswith("build ") for call in calls)
    assert any(call.endswith(":/data current") for call in calls)


def test_stop_retains_current_image(tmp_path):
    result, calls = run_mock(tmp_path, "upgrade", "stop")
    assert result.returncode == 0, result.stderr
    assert calls == ["stop disco"]


def test_standalone_image_does_not_replace_bot(tmp_path):
    result, calls = run_mock(tmp_path, "missing", "image")
    assert result.returncode == 0, result.stderr
    assert len(calls) == 2
    assert calls[-1] == f"image tag {IMAGE} delulu-discord"


def test_build_marks_owner_gated_image():
    assert 'LABEL org.smile-factory.delulu.owner-gate="v2"' in (APP / "Dockerfile").read_text()


@pytest.mark.parametrize("case", ["legacy-running", "legacy-stopped", "legacy-v1"])
def test_restart_rejects_legacy_previous_image(tmp_path, case):
    result, calls = run_mock(tmp_path, case, "restart")
    assert result.returncode != 0 and "reviewed deploy" in result.stderr
    assert not any(
        call.startswith(("build ", "create ", "update ", "stop ", "start ")) for call in calls
    )


@pytest.mark.parametrize(
    ("case", "target"),
    [
        ("unmarked", "restart"),
        ("unmarked", "deploy"),
        ("marker-error", "deploy"),
        ("candidate-v1", "deploy"),
        ("candidate-v1", "restart"),
    ],
)
def test_unverified_candidate_never_starts(tmp_path, case, target):
    result, calls = run_mock(tmp_path, case, target)
    assert result.returncode != 0
    assert calls[-1] == "rm -f new"
    assert not any(call.startswith(("stop ", "start ")) for call in calls)


def test_reviewed_legacy_upgrade_uses_exact_verified_candidate(tmp_path):
    result, calls = run_mock(tmp_path, "legacy-running")
    assert result.returncode == 0, result.stderr
    verified = "container inspect -f {{.State.Running}} {{.HostConfig.RestartPolicy.Name}} old"
    build = next(call for call in calls if call.startswith("build "))
    create = next(call for call in calls if call.startswith("create "))
    gate = next(call for call in calls if "owner-gate" in call and call.endswith(" candidate"))
    assert create.endswith(f"-v disco-data:/data {IMAGE}")
    assert calls.index("update --restart=no old") < calls.index("stop old") < calls.index(verified)
    assert calls.index(verified) < calls.index(build) < calls.index(create) < calls.index(gate)
    assert calls.count(verified) == 2
    assert calls.index("stop old") < calls.index("start new") < calls.index("logs new")
    assert calls.index("logs new") < calls.index("update --restart=unless-stopped new")
    assert calls.index("update --restart=unless-stopped new") < calls.index("rm old")
    assert "start old" not in calls


@pytest.mark.parametrize(
    "case",
    [
        "legacy-update-error",
        "legacy-policy-error",
        "legacy-stop-error",
        "legacy-inspect-error",
        "legacy-state-error",
        "legacy-running-error",
        "legacy-missing",
        "legacy-stale",
        "previous-error",
    ],
)
def test_legacy_shutdown_precedes_preflight_and_uncertainty_blocks_build(tmp_path, case):
    result, calls = run_mock(tmp_path, case)
    assert result.returncode != 0
    assert calls.index("update --restart=no old") < calls.index("stop old")
    assert "container inspect -f {{.State.Running}} {{.HostConfig.RestartPolicy.Name}} old" in calls
    assert not any(call.startswith(("build ", "create ", "start ", "rename ")) for call in calls)


@pytest.mark.parametrize("case", ["legacy-build-error", "legacy-unmarked", "legacy-drift"])
def test_candidate_preparation_failure_leaves_legacy_stopped(tmp_path, case):
    result, calls = run_mock(tmp_path, case)
    assert result.returncode != 0
    assert (tmp_path / "stopped").exists()
    assert not any(call.startswith(("start ", "rename ")) for call in calls)


@pytest.mark.parametrize(
    "case",
    [
        "legacy-stopped",
        "legacy-v1",
        "legacy-start-error",
        "legacy-rename-error",
        "legacy-crash",
        "legacy-timeout",
        "legacy-enable-error",
    ],
)
def test_failed_upgrade_keeps_legacy_bot_stopped(tmp_path, case):
    result, calls = run_mock(tmp_path, case)
    assert result.returncode != 0 and "Legacy bot left stopped" in result.stderr
    assert ("stop old" in calls) == (case != "legacy-stopped")
    if case == "legacy-v1":
        build = next(call for call in calls if call.startswith("build "))
        assert calls.index("stop old") < calls.index(build)
    assert "start old" not in calls
    assert [call for call in calls if call.startswith("update ") and call.endswith(" old")] == [
        "update --restart=no old"
    ]
    assert calls[-2:] == ["rm -f new", "rename old disco"]
