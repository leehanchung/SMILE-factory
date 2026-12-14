"""Modal app definition — image, volume, secrets, and the sandbox function.

This is the sole deploy target: `modal deploy src/delulu_sandbox_modal/app.py`.

The sandbox function `run_claude_code` is defined here (not in a separate
module) so Modal's deploy importer and Python's package importer agree on a
single `app` instance. Previously the function lived in a sibling file and
this module re-imported it at the bottom — which worked when imported as a
package but broke under `modal deploy`, because Modal imports this file as a
standalone script, which then imports the package path a *second* time and
registers the decorator on a different `app` object.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import modal
import structlog

if TYPE_CHECKING:
    # Imported for type-checking only. At runtime the generator yields plain
    # dicts — keeping this off the runtime import graph avoids any chance of
    # re-entering app.py through a sibling module during ``modal deploy``
    # (see the module docstring for the full rationale).
    from delulu_sandbox_modal.events import Event

logger = structlog.get_logger()

# ── Modal App ────────────────────────────────────────────────
app = modal.App("discord-orchestrator")

# ── Persistent Volume ────────────────────────────────────────
# Shared across all sandboxes. Holds workspaces and Claude Code session history.
volume = modal.Volume.from_name("claude-workspaces", create_if_missing=True)

# ── Container Image ──────────────────────────────────────────
# Pinned Claude Code CLI version baked into the sandbox image. Pinning keeps
# image rebuilds reproducible and stops an unreviewed npm release from
# landing in production on the next deploy. To bump: run
# `npm view @anthropic-ai/claude-code version`, update this constant, then
# redeploy (`make modal-deploy` / CI) and smoke-test a task.
CLAUDE_CODE_VERSION = "2.1.327"

# Pre-bake Claude Code into the image so sandbox startup is fast.
sandbox_image = (
    # Requires Modal Image Builder 2025.06 or newer — the default 2023.12
    # builder only supports Python 3.10–3.12. Set workspace-wide with:
    #   modal config set image_builder_version 2025.06
    modal.Image.debian_slim(python_version="3.14")
    .apt_install("git", "curl", "ca-certificates", "gnupg")
    # app.py is imported inside the sandbox to call run_claude_code, so any
    # third-party module it imports at module level must be present here too.
    .pip_install("structlog>=25.5")
    .run_commands(
        # Install Node.js (required by Claude Code). Node 24 is the
        # current LTS line; Node 20 reached end-of-life in April 2026.
        # Uses NodeSource's apt repo with its signing key pinned via
        # `signed-by=` (verified by apt) instead of piping
        # their setup script into bash, so apt verifies every package.
        "mkdir -p -m 755 /etc/apt/keyrings",
        (
            # Download to a file first (not a pipe) so a failed fetch fails
            # the build instead of dearmoring empty input under /bin/sh.
            "curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key "
            "-o /tmp/nodesource-repo.gpg.key "
            "&& gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg "
            "/tmp/nodesource-repo.gpg.key "
            "&& rm /tmp/nodesource-repo.gpg.key "
            "&& chmod go+r /etc/apt/keyrings/nodesource.gpg"
        ),
        (
            'echo "deb [arch=$(dpkg --print-architecture) '
            "signed-by=/etc/apt/keyrings/nodesource.gpg] "
            'https://deb.nodesource.com/node_24.x nodistro main" '
            "| tee /etc/apt/sources.list.d/nodesource.list > /dev/null"
        ),
        "apt-get update && apt-get install -y nodejs",
        # Install Claude Code globally, pinned (see CLAUDE_CODE_VERSION).
        f"npm install -g @anthropic-ai/claude-code@{CLAUDE_CODE_VERSION}",
    )
    # Bundle the whole `delulu_sandbox_modal` package into the image so
    # that runtime `from delulu_sandbox_modal import repo_provisioner`
    # resolves inside the container. `modal deploy` only auto-mounts
    # the entry file (app.py) at /root/app.py by default — sibling
    # modules in the same package have to be added explicitly. Without
    # this line, provision_workspace crashes at import time with
    # `ModuleNotFoundError: No module named 'delulu_sandbox_modal'`.
    .add_local_python_source("delulu_sandbox_modal")
)

# ── Secrets ──────────────────────────────────────────────────
# Reuse the existing deployment secret. Its obsolete credentials JSON is
# intentionally ignored. Only the credential selected by _credential reaches Claude.
_AUTH_SECRET_NAME = "claude-oauth"
claude_auth_secret = modal.Secret.from_name(_AUTH_SECRET_NAME)

# Git operations run separately. The inference function never mounts this secret.
github_pat_secret = modal.Secret.from_name("github-pat")


# ── Stream-json helpers (module-level for testability) ───────
# These parse Claude Code's ``--output-format stream-json`` lines into the
# internal event dicts declared in ``events.py``. They live here rather
# than in a sibling module because ``app.py`` is imported as ``__main__``
# by ``modal deploy`` (see the module docstring); keeping helpers inline
# avoids the double-import footgun that broke the previous layout.


# CLI errors may echo prompts and credentials. Only fixed diagnostics leave the sandbox.
_FAILURES = {
    "authentication_failed": f"Authentication failed. Check the {_AUTH_SECRET_NAME} secret.",
    "rate_limit": "Claude is rate limited. Try again later.",
    "billing_error": "Check Claude billing or account limits.",
    "permission_error": "Claude denied access to the request.",
    "overloaded_error": "Claude is temporarily unavailable. Try again later.",
    "error_max_turns": "Claude reached the turn limit.",
    "error_max_budget_usd": "Claude reached the budget limit.",
    "error_max_structured_output_retries": "Claude could not produce the required response format.",
    "error_during_execution": "Claude reported an execution error.",
    "api_error": "Claude reported an API error.",
    "process_error": "Claude stopped without a recognized error.",
}


def _failure_hint(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value[:4096].lower()
    if any(
        word in text
        for word in (
            "authentication_failed",
            "authentication_error",
            "failed to authenticate",
            "oauth session expired",
            "invalid api key",
            "not logged in",
        )
    ):
        return "authentication_failed"
    if "rate_limit" in text or "rate limit" in text:
        return "rate_limit"
    return text if text in _FAILURES else None


def _stream_failure(record: dict[str, Any]) -> str | None:
    """Recognize API errors before assistant content can be sent to Discord."""
    kind = record.get("type")
    subtype = record.get("subtype")
    if kind not in ("assistant", "result", "error"):
        return None
    error = record.get("error")
    if not (
        kind == "error"
        or record.get("isApiErrorMessage")
        or record.get("is_error")
        or error
        or (kind == "result" and isinstance(subtype, str) and subtype.startswith("error"))
    ):
        return None
    details = [error, record.get("result")]
    if isinstance(error, dict):
        details.extend([error.get("type"), error.get("message")])
    if isinstance(record.get("errors"), list):
        details.extend(record["errors"][:8])
    message = record.get("message")
    if isinstance(message, dict) and isinstance(message.get("content"), list):
        details.extend(
            block.get("text") for block in message["content"][:8] if isinstance(block, dict)
        )
    for detail in details:
        if hint := _failure_hint(detail):
            return hint
    return _failure_hint(subtype) or ("error_during_execution" if kind == "result" else "api_error")


def _summarize_tool_input(tool: str, input_data: dict[str, Any]) -> str:
    """Return a short one-liner describing a tool invocation for display."""
    if not isinstance(input_data, dict):
        return ""
    if tool in ("Read", "Edit", "Write"):
        path = input_data.get("file_path") or ""
        return f"`{path}`" if path else ""
    if tool == "Bash":
        cmd = input_data.get("command") or ""
        return f"`{cmd[:80]}`" if isinstance(cmd, str) and cmd else ""
    if tool in ("Grep", "Glob"):
        pattern = input_data.get("pattern") or ""
        return f"`{pattern}`" if pattern else ""
    return ""


def _summarize_tool_result(content: Any) -> str:
    """Return a short preview of a tool result.

    Claude Code's ``tool_result`` content may be a string, a list of
    content blocks, or something else depending on CC version — parse
    defensively.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        stripped = content.strip()
        if not stripped:
            return ""
        first_line = stripped.splitlines()[0]
        return (first_line[:80] + "…") if len(first_line) > 80 else first_line
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                return _summarize_tool_result(block.get("text"))
        return ""
    return str(content)[:80]


def _flatten_stream_event(
    parsed: dict[str, Any],
    tool_names_by_id: dict[str, str],
) -> list[dict[str, Any]]:
    """Map a Claude Code stream-json line to zero-or-more internal events.

    Unknown event types are skipped. ``tool_names_by_id`` is mutated so
    subsequent ``tool_result`` blocks can be labelled with their tool name.
    """
    out: list[dict[str, Any]] = []
    if not isinstance(parsed, dict) or _stream_failure(parsed):
        return out
    kind = parsed.get("type")
    message = parsed.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), list):
        return out

    if kind == "assistant":
        for block in message["content"]:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "text":
                text = block.get("text") or ""
                if isinstance(text, str) and text:
                    out.append({"type": "text", "text": text})
            elif btype == "tool_use":
                tool_id = block.get("id") or ""
                tool = block.get("name") or "?"
                if not isinstance(tool, str):
                    continue
                if isinstance(tool_id, str) and tool_id:
                    tool_names_by_id[tool_id] = tool
                summary = _summarize_tool_input(tool, block.get("input") or {})
                out.append({"type": "tool_use", "tool": tool, "summary": summary})
            elif btype == "thinking":
                thought = block.get("thinking") or ""
                if isinstance(thought, str) and thought:
                    out.append({"type": "thinking", "text": thought})
    elif kind == "user":
        for block in message["content"]:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                tool_id = block.get("tool_use_id") or ""
                tool = tool_names_by_id.get(tool_id, "") if isinstance(tool_id, str) else ""
                is_error = bool(block.get("is_error"))
                summary = "" if is_error else _summarize_tool_result(block.get("content"))
                out.append(
                    {
                        "type": "tool_result",
                        "tool": tool,
                        "ok": not is_error,
                        "summary": summary,
                    }
                )
    return out


def _require_current_dispatcher(version: int) -> None:
    """Reject old clients before work begins. Modal credentials control RPC access."""
    if type(version) is not int or version != 2:
        raise ValueError("Upgrade the Discord dispatcher before sending tasks.")


# ── Provisioning Modal Function ──────────────────────────────
# Dedicated function for git operations (clone, fetch, worktree add).
# `max_containers=1` is load-bearing: it's how we get cross-container
# mutual exclusion on provisioning without writing any lock code. The
# flock scout at `tools/verify_flock.py` empirically confirmed that no
# filesystem lock primitive (flock, mkdir, link) provides cross-
# container atomicity on Modal Volumes, so concurrency has to live at
# Modal's orchestration layer instead. See the "Concurrency" section
# of `apps/delulu_discord/prd/repo-provisioning.md` for the full rationale.
#
# The image intentionally omits nodejs/claude-code — this function
# only needs git, and reusing `sandbox_image` would pull in the
# ~200MB Claude Code install on every provisioning container spin-up.
provisioner_image = (
    modal.Image.debian_slim(python_version="3.14")
    .apt_install("git", "ca-certificates")
    .pip_install("structlog>=25.5")
    # Both provisioning and validation import `repo_provisioner` at
    # runtime, so the package has to be in the container.
    .add_local_python_source("delulu_sandbox_modal")
)


def _check_repository(repo_url: str) -> None:
    # The bot binds owner/repo pairs. Never accept URL credentials, redirects
    # to other hosts, or alternate Git transports from an RPC client.
    import re

    if not re.fullmatch(r"https://github\.com/[a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+", repo_url):
        raise ValueError("Expected an HTTPS GitHub repository URL.")
    if repo_url.rsplit("/", 1)[-1].removesuffix(".git") in ("", ".", ".."):
        raise ValueError("Invalid GitHub repository name.")


@app.function(
    image=provisioner_image,
    volumes={"/vol": volume},
    max_containers=1,
    timeout=300,
)
def provision_workspace(
    thread_id: int,
    repo_url: str | None,
    ref: str = "HEAD",
    is_private: bool = False,
    *,
    dispatcher_version: int,
) -> str:
    """Serialize all provisioning. This public path has no GitHub secret.

    Wait for private provisioning here so the next request cannot race the
    private worker's volume commit. An empty result signals a missing PAT.
    """
    _require_current_dispatcher(dispatcher_version)
    if type(is_private) is not bool or (is_private and not repo_url):
        raise ValueError("Invalid repository visibility.")
    if is_private and repo_url:
        return provision_private_workspace.remote(
            thread_id=thread_id, repo_url=repo_url, ref=ref, dispatcher_version=dispatcher_version
        )
    return _provision(thread_id, repo_url, ref, github_token=None)


@app.function(
    image=provisioner_image,
    volumes={"/vol": volume},
    secrets=[github_pat_secret],
    max_containers=1,
    timeout=270,
)
def provision_private_workspace(
    thread_id: int, repo_url: str, ref: str, *, dispatcher_version: int
) -> str:
    """Called only by the serialized provisioner for a private binding."""
    _require_current_dispatcher(dispatcher_version)
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if not github_token or github_token == "placeholder":
        return ""
    return _provision(thread_id, repo_url, ref, github_token=github_token)


def _provision(thread_id: int, repo_url: str | None, ref: str, *, github_token: str | None) -> str:
    from delulu_sandbox_modal import repo_provisioner

    if type(thread_id) is not int or not 0 < thread_id < 10**20:
        raise ValueError("Invalid Discord thread ID.")
    if repo_url is not None:
        _check_repository(repo_url)
    if not ref or ref.startswith("-"):
        raise ValueError("Invalid Git reference.")

    volume.reload()
    if _scope_conflict(thread_id, bound=repo_url is not None):
        raise ValueError(_THREAD_CONFLICT)
    if repo_url is None:
        workspace = _volume_directory("unbound", str(thread_id))
        volume.commit()
        return str(workspace)
    workspace_path, timings = repo_provisioner.provision_workspace(
        thread_id=thread_id,
        repo_url=repo_url,
        ref=ref,
        github_token=github_token or None,
    )

    logger.info(
        "provision.timing",
        thread_id=thread_id,
        repo_url=repo_url,
        ref=ref,
        workspace_path=workspace_path,
        total_ms=timings.total_ms,
        cold_clone_ms=timings.cold_clone_ms,
        fetch_ms=timings.fetch_ms,
        worktree_ms=timings.worktree_ms,
        short_circuit=timings.short_circuit,
    )

    # Commit so the caller (`run_claude_code` in its own container)
    # can `volume.reload()` and see the fresh worktree + bare cache.
    volume.commit()
    return workspace_path


# ── Allowlist validation Modal Function ──────────────────────
# Sandbox-side `git ls-remote` probe used by /admin_addrepo.
# Lives here (not on the bot) because the bot's image is
# `python:3.14-slim` with no git binary and no github-pat secret
# mounted — extending either would widen the bot's secret/binary
# surface for a single-call admin command. The provisioner image
# already has both, and the call is cheap (~1s warm) so the Modal
# round-trip fits inside Discord's 3s interaction-token budget
# (the slash command defers immediately, giving us 15 minutes).
@app.function(
    image=provisioner_image,
    secrets=[github_pat_secret],
    timeout=30,
)
def validate_repo_access(repo_url: str, *, dispatcher_version: int) -> dict[str, Any]:
    """Classify ``repo_url`` as public / private / not_found.

    Wraps ``repo_provisioner.validate_repo_access`` (which does the
    actual ``git ls-remote`` probes). The PAT is read from the
    mounted ``github-pat`` secret; placeholder/empty values are
    treated as no-token, which means private repos that need the
    PAT to be visible will return ``not_found`` rather than
    ``private`` — the right failure mode (admin gets a clear
    error, fixes the secret, retries).

    Returns a JSON-serializable dict so Modal's RPC layer doesn't
    try to (de)serialize the dataclass across the boundary.
    """
    _require_current_dispatcher(dispatcher_version)
    _check_repository(repo_url)
    from delulu_sandbox_modal import repo_provisioner

    github_token = (os.environ.get("GITHUB_TOKEN") or "").strip()
    if github_token == "placeholder":
        github_token = ""

    result = repo_provisioner.validate_repo_access(
        repo_url,
        github_token=github_token or None,
    )

    logger.info(
        "validate_repo_access",
        repo_url=repo_url,
        status=result.status,
        had_token=bool(github_token),
    )

    return {"status": result.status, "error": result.error}


# Keep a versioned refusal for current clients. This function has no volume
# or secrets and must never touch the workspace, even for a valid owner.
@app.function(image=provisioner_image, timeout=30)
def commit_workspace(thread_id: int, message: str, *, dispatcher_version: int) -> dict[str, str]:
    _require_current_dispatcher(dispatcher_version)
    return {"status": "disabled", "error": "Cloud push-back is disabled."}


_VOLUME_ROOT = Path("/vol")
_THREAD_CONFLICT = "This thread cannot be reopened safely. Start a new Discord thread."


def _present(path: Path) -> bool:
    # A dangling link still counts. Permission and I/O failures must stop the turn.
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _legacy_projects(thread_id: int) -> list[Path]:
    """Match historical Modal mount names only for this exact Discord thread."""
    import re

    projects = _volume_directory("claude-home", ".claude", "projects")
    pattern = re.compile(
        r"---[A-Za-z0-9]{5}-[A-Za-z0-9]{7}-[A-Za-z0-9]{2}-[A-Za-z0-9]{22}"
        rf"-workspaces-{thread_id}"
    )
    return [p for p in projects.iterdir() if pattern.fullmatch(p.name)]


def _history_target(thread_id: int, *, bound: bool) -> Path | None:
    """Choose exactly one history without relocating, copying or merging sessions."""
    import stat

    namespace = "workspaces" if bound else "unbound"
    projects = _volume_directory("claude-home", ".claude", "projects")
    target = projects / f"-vol-{namespace}-{thread_id}"
    if bound:
        legacy = _legacy_projects(thread_id)
        if len(legacy) > 1 or (legacy and _present(target)):
            return None
        if legacy:
            target = legacy[0]
    if _present(target):
        if target.is_symlink() or not target.is_dir():
            return None
        for entry in target.iterdir():
            if entry.is_symlink():
                return None
            if entry.suffix == ".jsonl":
                info = entry.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return None
    return target


def _scope_conflict(thread_id: int, *, bound: bool) -> bool:
    """Never infer repository authorization from a thread ID or missing marker.

    Legacy storage mixed chats and worktrees. After the bot forgets a thread,
    even a markerless legacy directory or an orphan transcript is ambiguous.
    """
    other = "unbound" if bound else "workspaces"
    projects = _VOLUME_ROOT / "claude-home" / ".claude" / "projects"
    if _present(_VOLUME_ROOT / other / str(thread_id)) or _present(
        projects / f"-vol-{other}-{thread_id}"
    ):
        return True
    if bound:
        return False
    if _legacy_projects(thread_id):
        return True
    chat = _VOLUME_ROOT / "unbound" / str(thread_id)
    return any(_present(chat / marker) for marker in (".git", ".provision.json", ".commit-branch"))


def _credential() -> tuple[str, str] | None:
    """Never infer a switch in billing method from available credentials."""
    mode = os.environ.get("DELULU_AUTH_MODE", "owner")
    token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if mode == "owner" and token and not key:
        return "CLAUDE_CODE_OAUTH_TOKEN", token
    if mode == "api" and key and not token:
        return "ANTHROPIC_API_KEY", key
    return None


def _volume_directory(*parts: str) -> Path:
    """Only descend through actual directories on the trusted volume."""
    path = _VOLUME_ROOT
    for part in parts:
        path /= part
        if path.is_symlink():
            raise ValueError("Unexpected link in sandbox storage.")
        path.mkdir(mode=0o700, exist_ok=True)
    return path


def _cli_environment(
    home: Path, workspace: Path, history: Path, credential: tuple[str, str]
) -> dict[str, str]:
    # Always use a short stable CLI alias, even for long resolved mount names.
    project = f"-vol-{workspace.parent.name}-{workspace.name}"
    config = home / ".claude"
    projects = config / "projects"
    projects.mkdir(parents=True, mode=0o700)
    (projects / project).symlink_to(history, target_is_directory=True)
    name, value = credential
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "CLAUDE_CONFIG_DIR": str(config),
        "CLAUDE_CODE_PROJECT_DIR_NAME": project,
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        name: value,
    }


@app.function(
    image=sandbox_image,
    volumes={"/vol": volume},
    secrets=[claude_auth_secret],
    memory=4096,
    timeout=300,
)
def run_claude_code(
    session_id: str,
    prompt: str,
    *,
    dispatcher_version: int,
    workspace_path: str | None = None,
    thread_id: int | None = None,
    repo_url: str | None = None,
    ref: str = "HEAD",
    is_private: bool = False,
    resume: bool = False,
    attachments: list[tuple[str, bytes]] | None = None,
    message_id: int | None = None,
) -> Iterator[Event]:
    """Execute a Claude Code task inside an ephemeral Modal sandbox.

    This is a Modal **generator function**: callers invoke it via
    ``.remote_gen(...)`` and receive an iterator of event dicts as
    Claude Code progresses. A terminal ``DoneEvent`` carries the final
    assistant text and run stats. A structured CLI error or nonzero
    subprocess exit produces a terminal ``ErrorEvent``.

    Discord enforces owner authorization. The protocol version only prevents
    pre-owner-gate dispatchers from using this deployment during an upgrade.
    """
    import re
    import tempfile

    if type(dispatcher_version) is not int or dispatcher_version != 2:
        yield {"type": "error", "message": "Upgrade the Discord dispatcher before sending tasks."}
        return
    credential = _credential()
    if not credential:
        yield {
            "type": "error",
            "message": "[authentication_failed] " + _FAILURES["authentication_failed"],
        }
        return

    # Legacy paths still identify the same thread. Never let RPC arguments
    # select the old credential directory or some other arbitrary cwd.
    if workspace_path is not None:
        match = re.fullmatch(r"/vol/workspaces/([1-9][0-9]{0,19})", workspace_path)
        if not match or (thread_id is not None and str(thread_id) != match[1]):
            raise ValueError("Invalid sandbox workspace.")
        thread_id = int(match[1])
    if type(thread_id) is not int or not 0 < thread_id < 10**20:
        raise ValueError("Invalid Discord thread ID.")
    if message_id is not None and (type(message_id) is not int or message_id <= 0):
        raise ValueError("Invalid Discord message ID.")

    if (repo_url is not None and not repo_url) or (is_private and repo_url is None):
        yield {"type": "error", "message": _THREAD_CONFLICT}
        return
    bound = repo_url is not None
    volume.reload()
    if _scope_conflict(thread_id, bound=bound) or (
        bound and _history_target(thread_id, bound=True) is None
    ):
        yield {"type": "error", "message": _THREAD_CONFLICT}
        return

    if bound:
        provisioned = provision_workspace.remote(
            dispatcher_version=dispatcher_version,
            thread_id=thread_id,
            repo_url=repo_url,
            ref=ref,
            is_private=is_private,
        )
        if not provisioned:
            yield {"type": "error", "message": "Private repository requires the github-pat secret."}
            return
        if provisioned != f"/vol/workspaces/{thread_id}":
            raise ValueError("Unexpected provisioned workspace.")

        # Recheck after the provisioner's commit, before uploading any files.
        volume.reload()
        if _scope_conflict(thread_id, bound=True):
            yield {"type": "error", "message": _THREAD_CONFLICT}
            return

    history = _history_target(thread_id, bound=bound)
    if history is None:
        yield {"type": "error", "message": _THREAD_CONFLICT}
        return
    history.mkdir(mode=0o700, exist_ok=True)
    namespace = "workspaces" if bound else "unbound"
    workspace = _volume_directory(namespace, str(thread_id))
    workspace_path = str(workspace)

    # ── Materialize Discord attachments onto the workspace ───
    # Claude Code only sees what's in the prompt and on disk, so any files
    # the user attached have to be written into the workspace and then
    # referenced explicitly in the prompt. We scope each message's files
    # under _attachments/<message_id>/ so repeated uploads in the same
    # thread can't collide on filename.
    attachment_lines: list[str] = []
    if attachments:
        bucket = str(message_id) if message_id is not None else "latest"
        att_dir = _volume_directory(namespace, str(thread_id), "_attachments", bucket)
        for raw_name, data in attachments:
            safe = re.sub(r"[^A-Za-z0-9._-]", "_", raw_name).strip(".") or "file"
            path = os.path.join(att_dir, safe)
            # Replace existing links rather than writing through them.
            with tempfile.NamedTemporaryFile(dir=att_dir, delete=False) as upload:
                upload.write(data)
            os.replace(upload.name, path)
            rel = os.path.relpath(path, workspace_path)
            attachment_lines.append(f"- {rel} ({len(data)} bytes)")

    if attachment_lines:
        prompt = (
            f"{prompt}\n\n"
            "[The user attached the following files to this message. "
            "Read them from the workspace before responding:]\n" + "\n".join(attachment_lines)
        )

    with tempfile.TemporaryDirectory(prefix="delulu-") as home:
        env = _cli_environment(Path(home), workspace, history, credential)
        yield from _run_cli(session_id, prompt, workspace_path, resume, env)


def _run_cli(
    session_id: str, prompt: str, workspace_path: str, resume: bool, env: dict[str, str]
) -> Iterator[Event]:
    import json
    import subprocess
    import tempfile
    import threading

    # Restricted mode confines file tools and ignores repository settings.
    # Give the model only file tools, with no shell or external MCP servers.
    cmd = [
        "claude",
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--restricted",
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--tools",
        "Read,Glob,Grep,Edit,Write",
        "--permission-mode",
        "acceptEdits",
        "--disallowedTools",
        "mcp__*",
        "Read(//proc/**)",
        "Read(//vol/claude-home/**)",
        "Edit(./.git)",
        "Edit(./.git/**)",
        "Edit(./.claude/**)",
        "Edit(./.mcp.json)",
    ]
    # Bare mode does not accept a setup-token. It is suitable for API keys.
    if "ANTHROPIC_API_KEY" in env:
        cmd.append("--bare")
    if resume:
        cmd.append("--continue")

    logger.info(
        "sandbox.exec",
        session_id=session_id,
        resume=resume,
        workspace=workspace_path,
    )

    # Keep arbitrary Discord input out of argv and CLI option parsing.
    with tempfile.TemporaryFile() as source:
        source.write(prompt.encode())
        source.seek(0)
        proc = subprocess.Popen(
            cmd,
            stdin=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            cwd=workspace_path,
            env=env,
            bufsize=1,
        )

    # Belt-and-suspenders wall clock kill. Modal's function-level timeout
    # (300s) is the real ceiling; this matches the old subprocess.run
    # timeout=280 so we surface a clean ErrorEvent before Modal reaps us.
    killer = threading.Timer(280.0, proc.kill)
    killer.daemon = True
    killer.start()

    tool_names_by_id: dict[str, str] = {}
    final_text = ""
    num_turns = 0
    duration_ms = 0

    # Drain stderr concurrently so the subprocess never blocks trying to write
    # to a full pipe while we're still reading stdout.  Without this, verbose
    # Claude Code output (~64 KB+ on stderr) can deadlock the generator until
    # the 280 s kill timer fires.
    secret = env.get("ANTHROPIC_API_KEY") or env["CLAUDE_CODE_OAUTH_TOKEN"]
    failure = None
    stderr_hint = None
    had_stderr = False
    malformed = 0

    def _drain_stderr() -> None:
        nonlocal stderr_hint, had_stderr
        if proc.stderr is not None:
            while chunk := proc.stderr.read(4096):
                had_stderr = True
                stderr_hint = stderr_hint or _failure_hint(chunk)

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if secret in raw_line:
                failure = "process_error"
                continue
            line = raw_line.strip()
            if not line:
                continue
            # A successful result must be the last non-empty record.
            if final_text:
                failure = "process_error"
                continue
            try:
                parsed = json.loads(line)
            except (ValueError, RecursionError):
                malformed += 1
                continue
            if not isinstance(parsed, dict):
                malformed += 1
                continue

            # Drain the stream after a fatal error without emitting a later success.
            if hint := _stream_failure(parsed):
                if failure in (None, "api_error", "error_during_execution"):
                    failure = hint
            if failure:
                continue

            kind = parsed.get("type")
            if kind == "result":
                result = parsed.get("result")
                if (
                    parsed.get("subtype") != "success"
                    or not isinstance(result, str)
                    or not result.strip()
                ):
                    failure = "process_error"
                    continue
                final_text = result
                try:
                    num_turns = int(parsed.get("num_turns") or 0)
                except (TypeError, ValueError, OverflowError):
                    num_turns = 0
                try:
                    duration_ms = int(parsed.get("duration_ms") or 0)
                except (TypeError, ValueError, OverflowError):
                    duration_ms = 0
                continue

            if kind == "system":
                continue

            yield from _flatten_stream_event(parsed, tool_names_by_id)  # type: ignore[misc]

        returncode = proc.wait()
        stderr_thread.join()
    finally:
        killer.cancel()
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        # Retain workspace edits and session history even on early cancellation.
        volume.commit()

    if malformed:
        logger.warning("sandbox.stream_json.malformed", count=malformed)
    if returncode != 0 or failure or not final_text:
        reason = failure or stderr_hint or "process_error"
        logger.warning(
            "sandbox.claude_failed",
            session_id=session_id,
            returncode=returncode,
            reason=reason,
            had_stderr=had_stderr,
        )
        status = f"exited with code {returncode}" if returncode else "reported a failure"
        yield {
            "type": "error",
            "message": f"[{reason}] Claude Code {status}. {_FAILURES[reason]}",
        }
        return

    yield {
        "type": "done",
        "final_text": final_text,
        "num_turns": num_turns,
        "duration_ms": duration_ms,
    }
