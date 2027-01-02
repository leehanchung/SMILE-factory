#!/usr/bin/env bash
# Clean release manager for ask-han on a single Ubuntu Droplet:
#   - stages a clean release under <root>/releases/<release-id> (excluding .venv/.git/caches)
#   - builds .venv in-place with `uv sync --frozen --no-dev --no-python-downloads`
#   - enforces root-owned read-only permissions (0755/0644) readable by `ask-han`
#   - atomically switches <root>/current (recording <root>/previous)
#   - optionally refreshes installed systemd units (never enabling mail), restarts ask-han,
#     probes loopback MCP health, and auto-rolls back on failure
#   - supports explicit `rollback`, `status`, and `prune`
#
# Usage:
#   ask-han-release.sh [options] deploy <source-dir> [release-id]
#   ask-han-release.sh [options] rollback [release-id]
#   ask-han-release.sh [options] status
#   ask-han-release.sh [options] prune [--keep N]
#
# Options:
#   --root DIR          Install root (default: /opt/ask-han)
#   --python PATH       System Python >=3.11 for uv sync (default: /usr/bin/python3)
#   --port PORT         Loopback port for post-restart health check (default: 8000)
#   --keep N            Releases to keep on prune (default: 5)
#   --offline           Pass --offline to `uv sync`
#   --skip-systemd      Do not touch systemd units or restart services
#   --no-auto-rollback  Do not auto-rollback if post-restart health check fails
#   --dry-run           Print planned actions without changing files
set -euo pipefail
umask 022

ROOT="/opt/ask-han"
PYTHON_BIN="/usr/bin/python3"
APP_PORT="8000"
KEEP="5"
OFFLINE=0
SKIP_SYSTEMD=0
AUTO_ROLLBACK=1
DRY_RUN=0
SYSTEMD_RUN_DIR="${ASK_HAN_SYSTEMD_RUN_DIR:-/run/systemd/system}"
SYSTEMD_UNIT_DIR="${ASK_HAN_SYSTEMD_UNIT_DIR:-/etc/systemd/system}"

die() { echo "ERROR: $*" >&2; exit 1; }
log() { echo "[ask-han-release] $*"; }

usage() {
	sed -n '10,28p' "$0" | sed 's/^# \{0,1\}//'
	exit "${1:-0}"
}

while [ $# -gt 0 ]; do
	case "$1" in
		--root) ROOT="${2:?--root requires a path}"; shift 2 ;;
		--python) PYTHON_BIN="${2:?--python requires a path}"; shift 2 ;;
		--port) APP_PORT="${2:?--port requires a port}"; shift 2 ;;
		--keep) KEEP="${2:?--keep requires a count}"; shift 2 ;;
		--offline) OFFLINE=1; shift ;;
		--skip-systemd) SKIP_SYSTEMD=1; shift ;;
		--no-auto-rollback) AUTO_ROLLBACK=0; shift ;;
		--dry-run) DRY_RUN=1; shift ;;
		-h | --help) usage 0 ;;
		--) shift; break ;;
		-*) die "unknown option: $1" ;;
		*) break ;;
	esac
done

CMD="${1:-}"
[ -n "$CMD" ] || usage 1
shift

# Symlink targets resolve relative to the link's parent, so the root must be absolute.
case "$ROOT" in
	/*) ;;
	*) ROOT="$PWD/$ROOT" ;;
esac
while [ "${#ROOT}" -gt 1 ] && [ "${ROOT%/}" != "$ROOT" ]; do ROOT="${ROOT%/}"; done

case "$APP_PORT" in
	"" | *[!0-9]*) die "invalid port: $APP_PORT" ;;
esac
case "$KEEP" in
	"" | *[!0-9]*) die "invalid keep count: $KEEP" ;;
esac

find_uv() {
	local cand
	if cand="$(command -v uv 2>/dev/null)"; then
		printf '%s\n' "$cand"
		return 0
	fi
	for cand in /usr/local/bin/uv /usr/bin/uv /root/.local/bin/uv; do
		if [ -x "$cand" ]; then
			printf '%s\n' "$cand"
			return 0
		fi
	done
	return 1
}

resolve_link() {
	local p="$1"
	[ -L "$p" ] || return 1
	"$PYTHON_BIN" -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$p"
}

# $1 = target dir, $2 = link path
atomic_symlink() {
	local target="$1" link="$2" tmp="${2}.tmp.$$"
	rm -f "$tmp"
	ln -s "$target" "$tmp"
	if mv -Tf "$tmp" "$link" 2>/dev/null; then
		return 0
	fi
	"$PYTHON_BIN" -I -c 'import os, sys; os.replace(sys.argv[1], sys.argv[2])' "$tmp" "$link"
}

check_python() {
	[ -x "$PYTHON_BIN" ] || die "python binary not found or not executable: $PYTHON_BIN"
	local real_py
	real_py="$("$PYTHON_BIN" -I -c 'import os, sys; print(os.path.realpath(sys.executable))')"
	if [ "$(id -u)" -eq 0 ]; then
		case "$real_py" in
			/root/*) die "python interpreter lives under /root ($real_py), which ask-han cannot read; use system /usr/bin/python3" ;;
		esac
	fi
	"$PYTHON_BIN" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
		|| die "python >= 3.11 required, found: $("$PYTHON_BIN" --version 2>&1)"
}

# $1 = release dir
verify_release_bin() {
	local rel_dir="$1"
	local bin="$rel_dir/.venv/bin/ask-han"
	[ -x "$bin" ] || die "missing executable: $bin"
	"$bin" --help >/dev/null || die "CLI check failed for $bin"
	if [ "$(id -u)" -eq 0 ] && id -u ask-han >/dev/null 2>&1; then
		sudo -n -u ask-han "$bin" --help >/dev/null \
			|| die "ask-han user cannot execute $bin (check permissions on $rel_dir and $PYTHON_BIN)"
	fi
}

# $1 = release dir; only updates already-installed core units, never enables mail
sync_installed_units() {
	local rel_dir="$1" changed=0 unit src dst staged
	if [ "$SKIP_SYSTEMD" -eq 1 ] || ! command -v systemctl >/dev/null 2>&1 || [ ! -d "$SYSTEMD_RUN_DIR" ]; then
		return 0
	fi
	for unit in ask-han.service ask-han-backup.service ask-han-backup.timer ask-han-purge.service ask-han-purge.timer; do
		src="$rel_dir/infra/systemd/$unit"
		dst="$SYSTEMD_UNIT_DIR/$unit"
		[ -f "$src" ] && [ -f "$dst" ] || continue
		staged="$(mktemp)"
		cp "$src" "$staged"
		# Keep the operator's --include-pending purge setting (RUNBOOK retention section).
		if [ "$unit" = ask-han-purge.service ] \
			&& grep -Eq '^ExecStart=.* purge( .*)? --include-pending( |$)' "$dst" \
			&& ! grep -Eq '^ExecStart=.* --include-pending( |$)' "$staged"; then
			sed -i.bak '/^ExecStart=.* purge /s/$/ --include-pending/' "$staged"
			rm -f "$staged.bak"
		fi
		if ! cmp -s "$staged" "$dst"; then
			log "updating installed systemd unit $dst"
			if [ "$(id -u)" -eq 0 ]; then
				install -m 0644 -o root -g root "$staged" "$dst"
			else
				install -m 0644 "$staged" "$dst"
			fi
			changed=1
		fi
		rm -f "$staged"
	done
	if [ "$changed" -eq 1 ]; then
		systemctl daemon-reload
	fi
}

probe_loopback_health() {
	local url="http://127.0.0.1:${APP_PORT}/mcp"
	local payload='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"release-check","version":"0"}}}'
	local i out
	for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
		out="$(curl -sS --max-time 3 \
			-H 'Content-Type: application/json' \
			-H 'Accept: application/json, text/event-stream' \
			-H "Host: 127.0.0.1:${APP_PORT}" \
			-d "$payload" "$url" 2>/dev/null || true)"
		if grep -q '"serverInfo"' <<<"$out"; then
			log "loopback health check passed on 127.0.0.1:${APP_PORT}/mcp (attempt $i)"
			return 0
		fi
		sleep 1
	done
	echo "ERROR: loopback health check failed on 127.0.0.1:${APP_PORT}/mcp" >&2
	return 1
}

restart_and_verify() {
	if [ "$SKIP_SYSTEMD" -eq 1 ]; then
		log "skipping systemd restart (--skip-systemd)"
		return 0
	fi
	if ! command -v systemctl >/dev/null 2>&1 || [ ! -d "$SYSTEMD_RUN_DIR" ]; then
		log "systemd not active; skipping service restart"
		return 0
	fi
	if ! systemctl list-unit-files ask-han.service 2>/dev/null | grep -q '^ask-han\.service'; then
		log "ask-han.service is not installed yet; skipping restart (install unit per RUNBOOK)"
		return 0
	fi
	log "restarting ask-han.service"
	systemctl restart ask-han.service
	systemctl is-active --quiet ask-han.service || {
		echo "ERROR: ask-han.service failed to stay active" >&2
		return 1
	}
	probe_loopback_health
}

cmd_deploy() {
	local src="${1:?usage: ask-han-release.sh deploy <source-dir> [release-id]}"
	local rel_id="${2:-$(date -u +%Y%m%dT%H%M%SZ)}"
	case "$rel_id" in
		"" | *[!A-Za-z0-9._-]* | .* | *..*) die "invalid release id: $rel_id" ;;
	esac
	[ -d "$src" ] || die "source directory not found: $src"
	[ -f "$src/pyproject.toml" ] && [ -f "$src/uv.lock" ] && [ -f "$src/ask_han/server.py" ] \
		|| die "source directory does not look like apps/ask_han: $src"

	check_python
	local uv_bin
	uv_bin="$(find_uv)" || die "uv not found in PATH, /usr/local/bin, or /root/.local/bin"

	local rel_dir="$ROOT/releases/$rel_id"
	[ ! -e "$rel_dir" ] || die "release already exists: $rel_dir"

	local prev_target="" prior_prev_target=""
	if prev_target="$(resolve_link "$ROOT/current" 2>/dev/null)"; then
		:
	else
		prev_target=""
	fi
	if prior_prev_target="$(resolve_link "$ROOT/previous" 2>/dev/null)"; then
		:
	else
		prior_prev_target=""
	fi

	if [ "$DRY_RUN" -eq 1 ]; then
		log "[dry-run] would stage $src -> $rel_dir"
		log "[dry-run] would run: $uv_bin sync --frozen --no-dev --no-python-downloads --python $PYTHON_BIN$([ "$OFFLINE" -eq 1 ] && printf ' --offline')"
		log "[dry-run] would normalize permissions and verify ask-han --help"
		log "[dry-run] would switch $ROOT/current -> $rel_dir (previous: ${prev_target:-none})"
		return 0
	fi

	mkdir -p "$ROOT/releases"
	chmod 755 "$ROOT" "$ROOT/releases"
	mkdir -p "$rel_dir"

	log "staging source into $rel_dir"
	rsync -a --delete \
		--exclude '.venv/' \
		--exclude '.git/' \
		--exclude '__pycache__/' \
		--exclude '.pytest_cache/' \
		--exclude '.ruff_cache/' \
		--exclude '*.pyc' \
		--exclude '*.sqlite3*' \
		"$src/" "$rel_dir/"

	local uv_args=(sync --frozen --no-dev --no-python-downloads --python "$PYTHON_BIN")
	if [ "$OFFLINE" -eq 1 ]; then
		uv_args+=(--offline)
	fi

	log "building venv with: $uv_bin ${uv_args[*]}"
	(
		cd "$rel_dir"
		"$uv_bin" "${uv_args[@]}"
	)

	# Enforce clean read-only permissions for service user ask-han.
	chmod -R u=rwX,go=rX,go-w "$rel_dir"
	for f in "$rel_dir"/infra/bin/*.sh "$rel_dir"/infra/preflight.sh "$rel_dir"/infra/smoke-outside.sh "$rel_dir"/infra/validate.sh; do
		[ -f "$f" ] && chmod 0755 "$f"
	done
	if [ "$(id -u)" -eq 0 ]; then
		chown -R root:root "$rel_dir"
	fi

	log "verifying staged release CLI"
	verify_release_bin "$rel_dir"

	if [ -n "$prev_target" ] && [ -d "$prev_target" ]; then
		atomic_symlink "$prev_target" "$ROOT/previous"
	fi
	atomic_symlink "$rel_dir" "$ROOT/current"
	log "activated $ROOT/current -> $rel_dir"

	sync_installed_units "$rel_dir"
	if ! restart_and_verify; then
		if [ "$AUTO_ROLLBACK" -eq 1 ] && [ -n "$prev_target" ] && [ -d "$prev_target" ]; then
			log "post-deploy check failed; auto-rolling back to $prev_target"
			atomic_symlink "$prev_target" "$ROOT/current"
			if [ -n "$prior_prev_target" ] && [ -d "$prior_prev_target" ] && [ "$prior_prev_target" != "$prev_target" ]; then
				atomic_symlink "$prior_prev_target" "$ROOT/previous"
			else
				rm -f "$ROOT/previous"
			fi
			sync_installed_units "$prev_target"
			restart_and_verify || true
		fi
		die "deployment of $rel_id failed verification"
	fi
	log "release $rel_id deployed successfully"
}

cmd_rollback() {
	check_python
	local requested="${1:-}" target="" cur_target=""
	cur_target="$(resolve_link "$ROOT/current" 2>/dev/null || true)"

	if [ -n "$requested" ]; then
		case "$requested" in
			"" | *[!A-Za-z0-9._-]* | .* | *..*) die "invalid release id: $requested" ;;
		esac
		target="$ROOT/releases/$requested"
		[ -d "$target" ] || die "release not found: $target"
	elif target="$(resolve_link "$ROOT/previous" 2>/dev/null)" && [ -d "$target" ] && [ "$target" != "$cur_target" ]; then
		:
	else
		die "no previous release available to roll back to (pass an explicit release-id from 'status')"
	fi

	target="$("$PYTHON_BIN" -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$target")"
	[ "$target" != "$cur_target" ] || die "target release is already active: $target"

	if [ "$DRY_RUN" -eq 1 ]; then
		log "[dry-run] would roll back $ROOT/current -> $target (from ${cur_target:-none})"
		return 0
	fi

	log "verifying rollback target $target"
	verify_release_bin "$target"

	if [ -n "$cur_target" ] && [ -d "$cur_target" ]; then
		atomic_symlink "$cur_target" "$ROOT/previous"
	fi
	atomic_symlink "$target" "$ROOT/current"
	log "rolled back $ROOT/current -> $target"

	sync_installed_units "$target"
	restart_and_verify || die "service failed health check after rollback to $target"
	log "rollback to $(basename "$target") succeeded"
}

cmd_status() {
	check_python
	local cur prev
	cur="$(resolve_link "$ROOT/current" 2>/dev/null || echo "(none)")"
	prev="$(resolve_link "$ROOT/previous" 2>/dev/null || echo "(none)")"
	echo "root:     $ROOT"
	echo "current:  $cur"
	echo "previous: $prev"
	echo "releases:"
	if [ -d "$ROOT/releases" ]; then
		find "$ROOT/releases" -mindepth 1 -maxdepth 1 -type d | sort -r | sed 's/^/  /'
	fi
}

cmd_prune() {
	check_python
	while [ $# -gt 0 ]; do
		case "$1" in
			--keep) KEEP="${2:?--keep requires a count}"; shift 2 ;;
			*) die "unknown prune arg: $1" ;;
		esac
	done
	case "$KEEP" in
		"" | *[!0-9]*) die "invalid keep count: $KEEP" ;;
	esac
	[ -d "$ROOT/releases" ] || return 0
	local cur prev idx=0 rel real_rel
	cur="$(resolve_link "$ROOT/current" 2>/dev/null || true)"
	prev="$(resolve_link "$ROOT/previous" 2>/dev/null || true)"
	while IFS= read -r rel; do
		[ -n "$rel" ] || continue
		idx=$((idx + 1))
		real_rel="$("$PYTHON_BIN" -I -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$rel")"
		if [ "$idx" -le "$KEEP" ] || [ "$real_rel" = "$cur" ] || [ "$real_rel" = "$prev" ]; then
			continue
		fi
		if [ "$DRY_RUN" -eq 1 ]; then
			log "[dry-run] would prune $rel"
		else
			log "pruning old release $rel"
			rm -rf "$rel"
		fi
	done < <(find "$ROOT/releases" -mindepth 1 -maxdepth 1 -type d | sort -r)
}

case "$CMD" in
	deploy) cmd_deploy "$@" ;;
	rollback) cmd_rollback "$@" ;;
	status) cmd_status "$@" ;;
	prune) cmd_prune "$@" ;;
	*) die "unknown command: $CMD (expected deploy|rollback|status|prune)" ;;
esac
