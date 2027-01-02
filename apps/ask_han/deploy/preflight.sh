#!/usr/bin/env bash
# Repeatable, strictly read-only host preflight for deploying ask-han on an existing Ubuntu Droplet.
# Checks OS/systemd, prerequisites (Python >=3.11, uv, sqlite3, caddy, rsync, curl, sudo/visudo),
# port conflicts (loopback app port and 80/443), existing Caddyfile integration (non-clobber),
# accounts/permissions/disk space, sshd restrictions, and default-disabled optional features.
#
# Safety guarantees:
#   - Creates, modifies, and deletes NOTHING on the host.
#   - Starts, stops, or reloads NO services.
#   - Reads and prints NO secret values (never prints .env contents, keys, or DB data).
#
# Usage:
#   deploy/preflight.sh [--host ask.example.com] [--app-port 8000] [--python /usr/bin/python3] \
#                       [--caddyfile /etc/caddy/Caddyfile] [--strict]
# Or remotely from a workstation:
#   ssh root@droplet 'bash -s -- --host ask.example.com' < apps/ask_han/deploy/preflight.sh
set -uo pipefail

TARGET_HOST=""
APP_PORT="8000"
PYTHON_BIN="${PREFLIGHT_PYTHON:-/usr/bin/python3}"
CADDYFILE="${PREFLIGHT_CADDYFILE:-/etc/caddy/Caddyfile}"
CADDY_DIR="${PREFLIGHT_CADDY_DIR:-/etc/caddy}"
CADDY_LOG_DIR="${PREFLIGHT_CADDY_LOG_DIR:-/var/log/caddy}"
ETC_DIR="${PREFLIGHT_ETC_DIR:-/etc/ask-han}"
VAR_LIB_DIR="${PREFLIGHT_VAR_LIB:-/var/lib/ask-han}"
BACKUP_DIR="${PREFLIGHT_BACKUP_DIR:-/var/backups/ask-han}"
OPT_DIR="${PREFLIGHT_OPT_DIR:-/opt/ask-han}"
OS_RELEASE="${PREFLIGHT_OS_RELEASE:-/etc/os-release}"
SSHD_CONFIG="${PREFLIGHT_SSHD_CONFIG:-/etc/ssh/sshd_config}"
SSHD_CONFIG_DIR="${PREFLIGHT_SSHD_CONFIG_DIR:-$(dirname "$SSHD_CONFIG")/sshd_config.d}"
SUDOERS_FILE="${PREFLIGHT_SUDOERS_FILE:-/etc/sudoers.d/ask-han-owner}"
STRICT=0

PASS_N=0
WARN_N=0
FAIL_N=0

pass() { printf 'PASS  %s\n' "$1"; PASS_N=$((PASS_N + 1)); }
warn() { printf 'WARN  %s\n' "$1"; WARN_N=$((WARN_N + 1)); }
fail() { printf 'FAIL  %s\n' "$1"; FAIL_N=$((FAIL_N + 1)); }
info() { printf 'INFO  %s\n' "$1"; }

usage() {
	sed -n '11,16p' "$0" | sed 's/^# \{0,1\}//'
	exit "${1:-0}"
}

while [ $# -gt 0 ]; do
	case "$1" in
		--host) TARGET_HOST="${2:?--host requires a hostname}"; shift 2 ;;
		--app-port) APP_PORT="${2:?--app-port requires a port}"; shift 2 ;;
		--python) PYTHON_BIN="${2:?--python requires a path}"; shift 2 ;;
		--caddyfile) CADDYFILE="${2:?--caddyfile requires a path}"; CADDY_DIR="$(dirname "$CADDYFILE")"; shift 2 ;;
		--strict) STRICT=1; shift ;;
		-h | --help) usage 0 ;;
		*) echo "Unknown option: $1" >&2; usage 1 ;;
	esac
done

case "$APP_PORT" in
	"" | *[!0-9]*) echo "Invalid --app-port: $APP_PORT" >&2; exit 2 ;;
esac

echo "=== ask-han host preflight (read-only, no secrets) ==="
[ -n "$TARGET_HOST" ] && info "target host: $TARGET_HOST"
info "app loopback port: 127.0.0.1:$APP_PORT"

# 1. OS and systemd
if [ -r "$OS_RELEASE" ]; then
	os_id="$(awk -F= '/^ID=/{gsub(/"/,"",$2); print $2; exit}' "$OS_RELEASE")"
	os_ver="$(awk -F= '/^VERSION_ID=/{gsub(/"/,"",$2); print $2; exit}' "$OS_RELEASE")"
	os_pretty="$(awk -F= '/^PRETTY_NAME=/{gsub(/"/,"",$2); print $2; exit}' "$OS_RELEASE")"
	if [ "$os_id" = "ubuntu" ]; then
		pass "OS is Ubuntu ($os_pretty)"
		case "$os_ver" in
			24.* | 25.* | 26.*) : ;;
			22.*) warn "Ubuntu $os_ver default python3 may be 3.10; ensure Python >=3.11 is installed" ;;
			*) warn "Ubuntu version $os_ver is older than tested 24.04" ;;
		esac
	else
		warn "OS is ${os_pretty:-$os_id} (runbook targets Ubuntu 24.04)"
	fi
else
	fail "cannot read $OS_RELEASE (expected Linux/Ubuntu host)"
fi

if [ "${PREFLIGHT_SKIP_SYSTEMD_CHECK:-0}" = "1" ]; then
	info "systemd check skipped (synthetic mode)"
elif [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then
	pass "systemd is active"
else
	fail "systemd is not active (/run/systemd/system missing or systemctl not found)"
fi

# 2. Python >= 3.11
if [ ! -x "$PYTHON_BIN" ] && [ "$PYTHON_BIN" = "/usr/bin/python3" ]; then
	PYTHON_BIN="$(command -v python3 2>/dev/null || echo /usr/bin/python3)"
fi
PY_HELPER=""
if [ -x "$PYTHON_BIN" ]; then
	PY_HELPER="$PYTHON_BIN"
	py_ver="$("$PYTHON_BIN" -I -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}")' 2>/dev/null || echo unknown)"
	py_real="$("$PYTHON_BIN" -I -c 'import os, sys; print(os.path.realpath(sys.executable))' 2>/dev/null || echo "$PYTHON_BIN")"
	if "$PYTHON_BIN" -I -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
		pass "Python $py_ver at $PYTHON_BIN satisfies >=3.11"
	else
		fail "Python $py_ver at $PYTHON_BIN is < 3.11 (install python3.11+ or pass --python)"
	fi
	case "$py_real" in
		/root/*) fail "Python realpath ($py_real) is under /root and unreadable by ask-han" ;;
	esac
else
	fail "Python binary not found at $PYTHON_BIN"
fi

# 3. uv
uv_bin=""
if uv_bin="$(command -v uv 2>/dev/null)"; then
	pass "uv installed: $uv_bin ($("$uv_bin" --version 2>/dev/null || echo unknown))"
else
	for cand in /usr/local/bin/uv /usr/bin/uv /root/.local/bin/uv; do
		if [ -x "$cand" ]; then
			uv_bin="$cand"
			break
		fi
	done
	if [ -n "$uv_bin" ]; then
		warn "uv found at $uv_bin (not in current PATH; symlink to /usr/local/bin/uv for clean root runs)"
	else
		fail "uv is not installed (needed for 'uv sync --frozen --no-dev')"
	fi
fi

# 4. Required host packages & tools
for tool in sqlite3 gzip rsync curl sudo visudo; do
	if command -v "$tool" >/dev/null 2>&1; then
		pass "tool available: $tool"
	else
		fail "missing required tool: $tool"
	fi
done

if command -v caddy >/dev/null 2>&1; then
	caddy_ver="$(caddy version 2>/dev/null | head -n 1 || echo unknown)"
	pass "caddy installed: $caddy_ver"
else
	fail "caddy is not installed (required for TLS and streaming reverse proxy)"
fi

if command -v nft >/dev/null 2>&1; then
	pass "nftables CLI available (nft)"
elif command -v ufw >/dev/null 2>&1; then
	info "ufw installed (nft not installed; pair DigitalOcean Cloud Firewall with host rules)"
else
	warn "neither nft nor ufw found (rely on DigitalOcean Cloud Firewall or install nftables)"
fi

# 5. Port conflicts (loopback app port, 80, 443)
ss_raw=""
ss_source=""
if [ -n "${PREFLIGHT_SS_OUTPUT:-}" ]; then
	ss_raw="$PREFLIGHT_SS_OUTPUT"
	ss_source="synthetic"
elif command -v ss >/dev/null 2>&1; then
	ss_raw="$(ss -ltnp 2>/dev/null || ss -ltn 2>/dev/null || true)"
	ss_source="ss"
else
	warn "ss not available; cannot inspect listening TCP ports"
fi

if [ -n "$ss_source" ] && [ -n "$PY_HELPER" ]; then
	port_report="$(
		SS_RAW="$ss_raw" APP_PORT="$APP_PORT" "$PY_HELPER" -I - <<'PY'
import os, re, sys

raw = os.environ.get("SS_RAW", "")
app_port = int(os.environ["APP_PORT"])
entries = {app_port: [], 80: [], 443: []}
seen_proc_col = False

for line in raw.splitlines():
    s = line.strip()
    if not s or s.startswith("State") or s.startswith("Netid"):
        continue
    parts = s.split()
    if len(parts) < 4:
        continue
    # ss -ltn[p] columns: State Recv-Q Send-Q Local_Address:Port Peer_Address:Port [Process]
    local = parts[3]
    proc = " ".join(parts[5:]) if len(parts) > 5 else ""
    if "users:(" in proc:
        seen_proc_col = True
    m = re.match(r"^(.*):(\d+)$", local)
    if not m:
        continue
    addr, port = m.group(1), int(m.group(2))
    if port in entries:
        procs = sorted(set(re.findall(r'"([^"]+)"', proc)))
        entries[port].append((addr, procs))

def is_loopback(addr: str) -> bool:
    a = addr.strip("[]")
    return a in ("127.0.0.1", "::1") or a.startswith("127.")

# Check app port
app_list = entries[app_port]
if not app_list:
    print(f"PASS|port {app_port} is free (ready for ask-han loopback bind)")
else:
    non_lo = [(a, p) for a, p in app_list if not is_loopback(a)]
    if non_lo:
        desc = ", ".join(f"{a}:{app_port} ({'/'.join(p) or 'unknown'})" for a, p in non_lo)
        print(f"FAIL|port {app_port} is bound on non-loopback address: {desc}")
    else:
        allowed_names = {"ask-han", "uvicorn", "python", "python3"}
        all_procs = [name for _, ps in app_list for name in ps]
        if not all_procs:
            print(f"WARN|port {app_port} is bound on loopback (process unknown; run as root to confirm it is ask-han)")
        elif all(any(n.startswith(pfx) for pfx in allowed_names) for n in all_procs):
            print(f"PASS|port {app_port} bound on loopback by existing ask-han/python process ({', '.join(sorted(set(all_procs)))})")
        else:
            print(f"FAIL|port {app_port} on loopback is occupied by another process: {', '.join(sorted(set(all_procs)))} (pick a free port)")

# Check 80 and 443
for ep in (80, 443):
    el = entries[ep]
    if not el:
        print(f"PASS|port {ep} is free (Caddy can bind)")
        continue
    all_procs = sorted({name for _, ps in el for name in ps})
    if not all_procs:
        print(f"WARN|port {ep} is in use (process unknown; run as root to verify it is caddy)")
    elif all(n == "caddy" for n in all_procs):
        print(f"PASS|port {ep} is owned by caddy (ready for site-only snippet)")
    else:
        print(f"FAIL|port {ep} conflict: owned by {', '.join(all_procs)} (expected caddy or free)")
PY
	)"
	while IFS='|' read -r lvl msg; do
		[ -n "$lvl" ] || continue
		case "$lvl" in
			PASS) pass "$msg" ;;
			WARN) warn "$msg" ;;
			FAIL) fail "$msg" ;;
			*) info "$msg" ;;
		esac
	done <<<"$port_report"
fi

# 6. Existing Caddy configuration inspection (read-only, non-clobber)
if [ -f "$CADDYFILE" ]; then
	if [ -r "$CADDYFILE" ]; then
		info "existing Caddyfile detected at $CADDYFILE (use site-only snippet; NEVER overwrite)"
		if grep -Eq '^[[:space:]]*import[[:space:]]+' "$CADDYFILE"; then
			imports="$(grep -E '^[[:space:]]*import[[:space:]]+' "$CADDYFILE" | tr '\n' '; ')"
			pass "existing Caddyfile has import directive(s): ${imports%; }"
		else
			warn "existing Caddyfile has no 'import' directive yet; append 'import /etc/caddy/conf.d/*.caddy' rather than overwriting"
		fi
		# Check for global write timeout or trusted_proxies (strip comments first)
		caddy_nocomments="$(sed 's/#.*$//' "$CADDYFILE")"
		if grep -Eq '^[[:space:]]*write[[:space:]]+[0-9]+' <<<"$caddy_nocomments"; then
			warn "existing Caddyfile sets a 'write' timeout; verify it is >=150s or unset (wait_for_answer streams up to 120s)"
		else
			pass "existing Caddyfile does not set a restrictive global write timeout"
		fi
		if grep -Eq '^[[:space:]]*trusted_proxies[[:space:]]+' <<<"$caddy_nocomments"; then
			warn "existing Caddyfile configures trusted_proxies; review X-Forwarded-For trust model in RUNBOOK"
		fi
		if [ -n "$TARGET_HOST" ] && [ "$TARGET_HOST" != "ask.example.com" ]; then
			# Search non-comment lines in Caddyfile and conf.d / sites-enabled for target host
			host_hits=0
			for cf in "$CADDYFILE" "$CADDY_DIR"/conf.d/*.caddy "$CADDY_DIR"/sites-enabled/*; do
				[ -f "$cf" ] && [ -r "$cf" ] || continue
				if sed 's/#.*$//' "$cf" | grep -Fq "$TARGET_HOST"; then
					info "target host '$TARGET_HOST' already referenced in $cf"
					host_hits=$((host_hits + 1))
				fi
			done
			if [ "$host_hits" -gt 1 ]; then
				warn "target host '$TARGET_HOST' appears in $host_hits Caddy files (risk of duplicate site block)"
			fi
		fi
	else
		warn "existing Caddyfile at $CADDYFILE is not readable by current user"
	fi
else
	info "no Caddyfile at $CADDYFILE yet (fresh Caddy setup)"
fi

if [ -d "$CADDY_LOG_DIR" ]; then
	pass "Caddy log dir exists: $CADDY_LOG_DIR"
else
	warn "Caddy log dir $CADDY_LOG_DIR does not exist yet (create owned by caddy before enabling site log)"
fi

# 7. Disk space on /opt and /var
for check_dir in /opt /var; do
	[ -d "$check_dir" ] || continue
	avail_kb="$(df -Pk "$check_dir" 2>/dev/null | awk 'NR==2 {print $4}')"
	if [ -n "$avail_kb" ]; then
		if [ "$avail_kb" -lt 262144 ]; then
			fail "low disk space on $check_dir: $((avail_kb / 1024)) MB free (<256 MB)"
		elif [ "$avail_kb" -lt 1048576 ]; then
			warn "modest disk space on $check_dir: $((avail_kb / 1024)) MB free (<1 GB)"
		else
			pass "disk space on $check_dir: $((avail_kb / 1024)) MB free"
		fi
	fi
done

# 8. Existing accounts, permissions, sshd, and safe defaults (NO SECRET VALUES READ/PRINTED)
file_mode() {
	stat -c '%a' "$1" 2>/dev/null || stat -f '%Lp' "$1" 2>/dev/null || echo ""
}

if id -u ask-han >/dev/null 2>&1; then
	pass "service user 'ask-han' exists"
else
	info "service user 'ask-han' not created yet (created via ask-han.sysusers in bootstrap)"
fi

if id -u askowner >/dev/null 2>&1; then
	pass "operator SSH user 'askowner' exists"
else
	info "operator SSH user 'askowner' not created yet (created in RUNBOOK private operator section)"
fi

# $1=path $2=expected_mode $3=label
check_perm_if_exists() {
	local p="$1" want="$2" lbl="$3" got
	[ -e "$p" ] || return 0
	got="$(file_mode "$p")"
	if [ "$got" = "$want" ]; then
		pass "$lbl mode is $got ($p)"
	else
		warn "$lbl mode is ${got:-unknown}, expected $want ($p)"
	fi
}

check_perm_if_exists "$VAR_LIB_DIR" "700" "data dir"
check_perm_if_exists "$BACKUP_DIR" "700" "backup dir"
check_perm_if_exists "$ETC_DIR" "750" "config dir"
check_perm_if_exists "$ETC_DIR/ask-han.env" "640" "public env file"
check_perm_if_exists "$ETC_DIR/mail.env" "600" "mail env file"
check_perm_if_exists "$SUDOERS_FILE" "440" "sudoers rule"

if [ -L "$OPT_DIR/current" ]; then
	info "current release symlink: $OPT_DIR/current -> $(readlink "$OPT_DIR/current" 2>/dev/null || echo '?')"
fi

# Check sshd AllowUsers/AllowGroups across main config and Ubuntu sshd_config.d drop-ins (read-only, no secrets)
if [ -r "$SSHD_CONFIG" ]; then
	sshd_files=("$SSHD_CONFIG")
	sshd_dropin_count=0
	sshd_dropin_unreadable=0
	if [ -d "$SSHD_CONFIG_DIR" ]; then
		shopt -s nullglob
		for sshd_cf in "$SSHD_CONFIG_DIR"/*.conf; do
			[ -f "$sshd_cf" ] || continue
			sshd_dropin_count=$((sshd_dropin_count + 1))
			if [ -r "$sshd_cf" ]; then
				sshd_files+=("$sshd_cf")
			else
				sshd_dropin_unreadable=$((sshd_dropin_unreadable + 1))
			fi
		done
		shopt -u nullglob
	fi
	sshd_has_include=0
	if grep -Eiq '^[[:space:]]*Include[[:space:]]+.*sshd_config\.d' "$SSHD_CONFIG" 2>/dev/null; then
		sshd_has_include=1
	fi

	allow_lines="$(grep -Eih '^[[:space:]]*(AllowUsers|AllowGroups)[[:space:]]+' "${sshd_files[@]}" 2>/dev/null || true)"
	if [ -n "$allow_lines" ]; then
		if grep -Ewq 'askowner' <<<"$allow_lines"; then
			pass "sshd AllowUsers/AllowGroups includes askowner"
		else
			warn "sshd sets AllowUsers/AllowGroups without askowner (checked $SSHD_CONFIG and $SSHD_CONFIG_DIR/*.conf); add askowner before testing SSH operator access"
		fi
	else
		pass "sshd does not restrict AllowUsers/AllowGroups in readable sshd config ($SSHD_CONFIG)"
	fi

	if [ "$sshd_dropin_unreadable" -gt 0 ]; then
		warn "Ubuntu sshd_config.d has $sshd_dropin_unreadable unreadable drop-in(s) under $SSHD_CONFIG_DIR; verify effective AllowUsers/AllowGroups with 'sshd -T' for askowner"
	elif [ "$sshd_dropin_count" -gt 0 ] || [ "$sshd_has_include" -eq 1 ]; then
		warn "Ubuntu sshd_config.d drop-ins active ($SSHD_CONFIG_DIR: $sshd_dropin_count file(s)); verify effective sshd rules (AllowUsers/AllowGroups/Match) with 'sshd -T' before testing askowner SSH access"
	fi
fi

# Default-disabled check for payments and mail (boolean only; NEVER prints values)
if [ -r "$ETC_DIR/ask-han.env" ]; then
	if grep -Eq '^[[:space:]]*ASK_HAN_TIP_URL[[:space:]]*=[[:space:]]*[^#[:space:]]' "$ETC_DIR/ask-han.env"; then
		info "payments: ASK_HAN_TIP_URL is configured (value redacted)"
	else
		pass "payments disabled (ASK_HAN_TIP_URL unset in ask-han.env)"
	fi
	if grep -Eq '^[[:space:]]*ASK_HAN_(MAIL|SMTP|IMAP)_' "$ETC_DIR/ask-han.env"; then
		fail "mail variables found in $ETC_DIR/ask-han.env (keep mail secrets strictly in mail.env)"
	else
		pass "no mail variables in public ask-han.env"
	fi
else
	pass "payments disabled by default (no ask-han.env configured yet)"
fi

if [ "${PREFLIGHT_SKIP_SYSTEMD_CHECK:-0}" != "1" ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
	if systemctl is-enabled --quiet ask-han-mail.timer 2>/dev/null; then
		info "email bridge timer (ask-han-mail.timer) is enabled"
	else
		pass "email bridge disabled by default (ask-han-mail.timer not enabled)"
	fi
else
	pass "email bridge disabled by default"
fi

echo "=== summary: PASS=$PASS_N WARN=$WARN_N FAIL=$FAIL_N ==="
if [ "$FAIL_N" -gt 0 ]; then
	exit 1
fi
if [ "$STRICT" -eq 1 ] && [ "$WARN_N" -gt 0 ]; then
	exit 1
fi
exit 0
