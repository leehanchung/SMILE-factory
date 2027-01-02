#!/usr/bin/env bash
# Local validation of infra/ (no network, no root, touches nothing outside a temp dir).
# Run from apps/ask_han:  infra/validate.sh
# Uses tools when installed (shellcheck, caddy, nft, visudo, systemd-analyze, uv, sqlite3);
# reports SKIP only when an optional host-only tool is absent.
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
d=infra
fail=0
ok() { echo "PASS $1"; }
bad() { echo "FAIL $1"; fail=1; }
skip() { echo "SKIP $1 (tool not installed)"; }
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# Octal file mode on GNU or BSD stat. Probe GNU syntax first (BSD rejects -c); never fall back
# from `stat -f` because GNU stat -f prints filesystem status to stdout before failing on %Lp.
file_mode() {
	if stat -c %a / >/dev/null 2>&1; then
		stat -c %a "$1"
	else
		stat -f %Lp "$1"
	fi
}

# 1. Bash syntax + shellcheck across all scripts
scripts=("$d"/bin/*.sh "$d"/preflight.sh "$d"/smoke-outside.sh "$d"/validate.sh)
for f in "${scripts[@]}"; do
	if bash -n "$f"; then
		ok "bash -n $f"
	else
		bad "bash -n $f"
	fi
done
if command -v shellcheck >/dev/null; then
	if shellcheck -S warning "${scripts[@]}"; then
		ok "shellcheck"
	else
		bad "shellcheck"
	fi
else
	skip "shellcheck"
fi

# 2. Systemd units, sudoers, authorized_keys, env defaults, CLI contract, Caddy site-only, RUNBOOK paths
python3 -I - "$d" <<'PY' || fail=1
import pathlib
import re
import sys

d = pathlib.Path(sys.argv[1])
src = pathlib.Path("ask_han/server.py").read_text()
ok = True


def chk(cond: bool, msg: str) -> None:
    global ok
    print(("PASS " if cond else "FAIL ") + msg)
    ok &= bool(cond)


# Systemd unit checks
expected_bin = "/opt/ask-han/current/.venv/bin/ask-han"
expected_db = "/var/lib/ask-han/ask_han.sqlite3"

for f in sorted((d / "systemd").glob("*.service")) + sorted((d / "systemd").glob("*.timer")):
    sec = None
    keys: dict[tuple[str | None, str], list[str]] = {}
    for ln in f.read_text().splitlines():
        if not ln.strip() or ln.startswith("#"):
            continue
        m = re.fullmatch(r"\[(\w+)\]", ln)
        if m:
            sec = m[1]
            continue
        if not ("=" in ln and sec):
            chk(False, f"{f.name}: '{ln[:40]}' is key=value inside a section")
            continue
        k, _, v = ln.partition("=")
        keys.setdefault((sec, k), []).append(v)
    if f.suffix == ".timer":
        chk(("Timer", "OnCalendar") in keys or ("Timer", "OnUnitInactiveSec") in keys, f"{f.name} has a trigger")
    else:
        execs = keys.get(("Service", "ExecStart"), [])
        chk(len(execs) == 1 and execs[0].startswith("/opt/ask-han/current/"), f"{f.name} ExecStart uses /opt/ask-han/current/")
        if execs and "ask-han " in execs[0]:
            chk(
                execs[0].index("--db") < max(execs[0].find(c) for c in (" serve", " purge", " mail-once", " owner")),
                f"{f.name}: --db before subcommand",
            )
        chk(keys.get(("Service", "WorkingDirectory")) == ["/opt/ask-han/current"], f"{f.name} WorkingDirectory=/opt/ask-han/current")
        chk(keys.get(("Service", "User")) == ["ask-han"], f"{f.name} runs as ask-han")
        if f.name == "ask-han.service":
            chk("--host 127.0.0.1" in execs[0], "ask-han.service binds 127.0.0.1 loopback only")
            chk(keys.get(("Service", "IPAddressDeny")) == ["any"], "ask-han.service sets IPAddressDeny=any")
            chk(keys.get(("Service", "IPAddressAllow")) == ["localhost"], "ask-han.service sets IPAddressAllow=localhost")

# Exact owner command consistency between sudoers and authorized_keys
owner_cmd = f"{expected_bin} --db {expected_db} owner"
sudoers_txt = (d / "sudoers-ask-han-owner").read_text()
authkeys_txt = (d / "owner-authorized_keys.example").read_text()
chk(f"NOPASSWD: {owner_cmd}" in sudoers_txt, "sudoers-ask-han-owner matches release current owner command")
chk(f'command="/usr/bin/sudo -n -u ask-han {owner_cmd}"' in authkeys_txt, "owner-authorized_keys.example matches sudoers exact command")
chk("restrict,command=" in authkeys_txt, "owner-authorized_keys.example enforces SSH restrict")

# CLI flags and subcommands in server.py
for flag in ("--db", "--host", "--port", "--days", "--include-pending"):
    chk(f'"{flag}"' in src, f"server.py defines {flag}")
for sub in ("serve", "owner", "purge", "mail-once"):
    chk(f'"{sub}"' in src, f"server.py defines subcommand {sub}")

# Env var contract + mail & payments disabled by default
pub_env = (d / "ask-han.env.example").read_text()
mail_env = (d / "mail.env.example").read_text()
chk(not re.search(r"^\s*ASK_HAN_TIP_URL\s*=", pub_env, re.M), "payments (ASK_HAN_TIP_URL) disabled by default in ask-han.env.example")
chk(not re.search(r"^\s*#?\s*ASK_HAN_(MAIL|SMTP|IMAP)_", pub_env, re.M), "no mail vars in public ask-han.env.example")
chk("CHANGE_ME_" in mail_env, "mail.env.example uses synthetic placeholder secrets")

envs = set(re.findall(r"^#?(ASK_HAN_[A-Z_]+|FORWARDED_ALLOW_IPS)=", pub_env + "\n" + mail_env, re.M))
code = (
    src
    + pathlib.Path("ask_han/store.py").read_text()
    + pathlib.Path("ask_han/mail.py").read_text()
    + pathlib.Path("ask_han/payments.py").read_text()
)
for e in sorted(envs):
    chk(e in code or e in {"ASK_HAN_TIP_URL", "FORWARDED_ALLOW_IPS"}, f"env {e} is read by code")

# Site-only Caddy snippet structural checks (no global block, streaming/proxy safety)
site_caddy = (d / "caddy/ask-han.caddy").read_text()
site_nocomment = "\n".join(ln for ln in site_caddy.splitlines() if ln.strip() and not ln.strip().startswith("#"))
chk(not site_nocomment.lstrip().startswith("{"), "caddy/ask-han.caddy has NO global options block (site-only)")
chk(site_nocomment.lstrip().startswith("ask.example.com {"), "caddy/ask-han.caddy starts with site block")
chk(site_nocomment.count("{") == site_nocomment.count("}"), "caddy/ask-han.caddy braces are balanced")
chk("flush_interval -1" in site_nocomment, "caddy/ask-han.caddy keeps streaming unbuffered")
chk("max_size 32KB" in site_nocomment, "caddy/ask-han.caddy enforces 32KB body cap")
chk("reverse_proxy 127.0.0.1:8000" in site_nocomment, "caddy/ask-han.caddy proxies to loopback 127.0.0.1:8000")
chk("header_up X-Forwarded-For {remote_host}" in site_nocomment, "caddy/ask-han.caddy overwrites X-Forwarded-For")
chk("response_header_timeout 150s" in site_nocomment, "caddy/ask-han.caddy response_header_timeout > 120s")
chk(not re.search(r"^\s*encode\b", site_nocomment, re.M), "caddy/ask-han.caddy does not enable encode")
chk(not re.search(r"^\s*trusted_proxies\b", site_nocomment, re.M), "caddy/ask-han.caddy does not set trusted_proxies")

# Check reference infra/Caddyfile imports conf.d/*.caddy and does not hardcode a site block
ref_caddy = (d / "Caddyfile").read_text()
chk("import /etc/caddy/conf.d/*.caddy" in ref_caddy, "infra/Caddyfile imports /etc/caddy/conf.d/*.caddy")

# Check all infra/ paths referenced in RUNBOOK.md exist
runbook = (d / "RUNBOOK.md").read_text()
refs = sorted(set(re.findall(r"(?<![A-Za-z0-9_.-])infra/[A-Za-z0-9_./-]+", runbook)))
for ref in refs:
    if ref.endswith("/") or "*" in ref or "{" in ref or "..." in ref:
        continue
    chk(pathlib.Path(ref).exists(), f"RUNBOOK reference exists: {ref}")
chk("math.ceil(days)" in runbook, "RUNBOOK documents math.ceil(days) analytics purge")
chk("not yet in the tree" not in runbook, "RUNBOOK removed stale analytics gap note")

sys.exit(0 if ok else 1)
PY

# 3. Non-clobbering site-only Caddy integration simulation (preserves existing sites byte-for-byte)
mkdir -p "$tmp/caddy/conf.d"
cat >"$tmp/caddy/Caddyfile" <<'EOF'
{
	email ops@other.example.org
}

other.example.org {
	respond "existing site untouched" 200
}
EOF
cp "$tmp/caddy/Caddyfile" "$tmp/caddy/Caddyfile.orig"
sed 's/ask\.example\.com/ask.synthetic.test/g' "$d/caddy/ask-han.caddy" >"$tmp/caddy/conf.d/ask-han.caddy"
if ! grep -Eq '^[[:space:]]*import[[:space:]]+.*conf\.d/\*\.caddy' "$tmp/caddy/Caddyfile"; then
	printf '\nimport %s/caddy/conf.d/*.caddy\n' "$tmp" >>"$tmp/caddy/Caddyfile"
fi
if head -n "$(wc -l <"$tmp/caddy/Caddyfile.orig")" "$tmp/caddy/Caddyfile" | diff -u "$tmp/caddy/Caddyfile.orig" - >/dev/null \
	&& grep -q 'other.example.org' "$tmp/caddy/Caddyfile" \
	&& grep -q 'ask.synthetic.test' "$tmp/caddy/conf.d/ask-han.caddy"; then
	ok "site-only Caddy integration preserves existing sites without clobbering"
else
	bad "site-only Caddy integration clobbered existing Caddyfile"
fi

if command -v caddy >/dev/null; then
	# Strip access log output file path so caddy validate doesn't need /var/log/caddy permissions
	python3 -I - "$tmp/caddy/conf.d/ask-han.caddy" <<'PY'
import re, sys
p = sys.argv[1]
t = open(p).read()
t = re.sub(r"\tlog \{.*?\n\t\}\n", "", t, flags=re.S)
open(p, "w").write(t)
PY
	if caddy validate --config "$tmp/caddy/Caddyfile" --adapter caddyfile >/dev/null 2>&1; then
		ok "caddy validate combined multi-site config"
	else
		bad "caddy validate combined multi-site config"
	fi
else
	skip "caddy"
fi

# 4. Repeatable read-only host preflight script tests (synthetic fixtures, zero host changes)
mkdir -p "$tmp/pf/bin" "$tmp/pf/etc/caddy/conf.d" "$tmp/pf/etc/ask-han" "$tmp/pf/var/lib/ask-han" "$tmp/pf/var/backups/ask-han" "$tmp/pf/var/log/caddy"
chmod 750 "$tmp/pf/etc/ask-han"
chmod 700 "$tmp/pf/var/lib/ask-han" "$tmp/pf/var/backups/ask-han"
cat >"$tmp/pf/os-release" <<'EOF'
ID=ubuntu
VERSION_ID="24.04"
PRETTY_NAME="Ubuntu 24.04.1 LTS"
EOF
cat >"$tmp/pf/etc/caddy/Caddyfile" <<'EOF'
{
	email ops@other.example.org
}
other.example.org {
	respond "ok" 200
}
import /etc/caddy/conf.d/*.caddy
EOF
cat >"$tmp/pf/sshd_config" <<'EOF'
PermitRootLogin prohibit-password
EOF
# Synthetic env files with sentinel secret strings to prove preflight NEVER leaks secrets
cat >"$tmp/pf/etc/ask-han/ask-han.env" <<'EOF'
ASK_HAN_DB=/var/lib/ask-han/ask_han.sqlite3
ASK_HAN_ALLOWED_HOSTS=ask.synthetic.test
ASK_HAN_TRUST_PROXY=1
FORWARDED_ALLOW_IPS=127.0.0.1
#ASK_HAN_TIP_URL=
EOF
chmod 640 "$tmp/pf/etc/ask-han/ask-han.env"
cat >"$tmp/pf/etc/ask-han/mail.env" <<'EOF'
ASK_HAN_MAIL_SECRET=SYNTHETIC_SENTINEL_NEVER_PRINT_999999999999
ASK_HAN_MAIL_PASSWORD=SYNTHETIC_PASS_NEVER_PRINT_888888888888
EOF
chmod 600 "$tmp/pf/etc/ask-han/mail.env"
# Minimal fake caddy + nft shims in temp PATH so preflight runs cleanly on macOS
cat >"$tmp/pf/bin/caddy" <<'EOF'
#!/usr/bin/env bash
echo "v2.8.4 h1:synthetic"
EOF
cat >"$tmp/pf/bin/nft" <<'EOF'
#!/usr/bin/env bash
echo "nftables v1.0.9 (synthetic)"
EOF
chmod +x "$tmp/pf/bin/caddy" "$tmp/pf/bin/nft"

PF_ENV=(
	PATH="$tmp/pf/bin:$PATH"
	PREFLIGHT_OS_RELEASE="$tmp/pf/os-release"
	PREFLIGHT_CADDYFILE="$tmp/pf/etc/caddy/Caddyfile"
	PREFLIGHT_CADDY_DIR="$tmp/pf/etc/caddy"
	PREFLIGHT_CADDY_LOG_DIR="$tmp/pf/var/log/caddy"
	PREFLIGHT_ETC_DIR="$tmp/pf/etc/ask-han"
	PREFLIGHT_VAR_LIB="$tmp/pf/var/lib/ask-han"
	PREFLIGHT_BACKUP_DIR="$tmp/pf/var/backups/ask-han"
	PREFLIGHT_OPT_DIR="$tmp/pf/opt/ask-han"
	PREFLIGHT_SSHD_CONFIG="$tmp/pf/sshd_config"
	PREFLIGHT_SUDOERS_FILE="$tmp/pf/nonexistent-sudoers"
	PREFLIGHT_SKIP_SYSTEMD_CHECK=1
)
SS_CLEAN=$'State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\nLISTEN 0      4096   *:80               *:*               users:(("caddy",pid=101,fd=6))\nLISTEN 0      4096   *:443              *:*               users:(("caddy",pid=101,fd=7))'
SS_EXISTING_ASKHAN=$'State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\nLISTEN 0      4096   127.0.0.1:8000     0.0.0.0:*         users:(("ask-han",pid=202,fd=5))\nLISTEN 0      4096   *:80               *:*               users:(("caddy",pid=101,fd=6))\nLISTEN 0      4096   *:443              *:*               users:(("caddy",pid=101,fd=7))'
SS_PORT8000_CONFLICT=$'State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\nLISTEN 0      4096   0.0.0.0:8000       0.0.0.0:*         users:(("node",pid=303,fd=5))\nLISTEN 0      4096   *:80               *:*               users:(("caddy",pid=101,fd=6))\nLISTEN 0      4096   *:443              *:*               users:(("caddy",pid=101,fd=7))'
SS_PORT443_NGINX=$'State  Recv-Q Send-Q Local Address:Port Peer Address:Port Process\nLISTEN 0      4096   0.0.0.0:443        0.0.0.0:*         users:(("nginx",pid=404,fd=6))'

pf_out="$(env "${PF_ENV[@]}" PREFLIGHT_SS_OUTPUT="$SS_CLEAN" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" 2>&1)"
pf_rc=$?
if [ "$pf_rc" -eq 0 ] && ! grep -q 'SYNTHETIC_SENTINEL_NEVER_PRINT\|SYNTHETIC_PASS_NEVER_PRINT' <<<"$pf_out"; then
	ok "preflight clean Ubuntu+Caddy passes and leaks no secrets"
else
	bad "preflight clean Ubuntu+Caddy (rc=$pf_rc)"
fi

if env "${PF_ENV[@]}" PREFLIGHT_SS_OUTPUT="$SS_EXISTING_ASKHAN" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" >/dev/null 2>&1; then
	ok "preflight repeatable with existing loopback ask-han on 127.0.0.1:8000"
else
	bad "preflight repeatable with existing loopback ask-han"
fi

if ! env "${PF_ENV[@]}" PREFLIGHT_SS_OUTPUT="$SS_PORT8000_CONFLICT" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" >/dev/null 2>&1; then
	ok "preflight detects non-loopback/foreign port 8000 conflict"
else
	bad "preflight missed port 8000 conflict"
fi

if ! env "${PF_ENV[@]}" PREFLIGHT_SS_OUTPUT="$SS_PORT443_NGINX" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" >/dev/null 2>&1; then
	ok "preflight detects port 443 nginx conflict"
else
	bad "preflight missed port 443 nginx conflict"
fi

# Verify global Caddy write timeout triggers WARN
cat >"$tmp/pf/etc/caddy/Caddyfile.write" <<'EOF'
{
	servers {
		timeouts {
			write 30s
		}
	}
}
import /etc/caddy/conf.d/*.caddy
EOF
pf_warn="$(env "${PF_ENV[@]}" PREFLIGHT_CADDYFILE="$tmp/pf/etc/caddy/Caddyfile.write" PREFLIGHT_SS_OUTPUT="$SS_CLEAN" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" 2>&1)"
if grep -q 'WARN.*write' <<<"$pf_warn"; then
	ok "preflight warns on global Caddy write timeout"
else
	bad "preflight did not warn on global Caddy write timeout"
fi

# Verify Ubuntu sshd_config.d drop-ins trigger WARN (both Include/drop-in presence and AllowUsers in drop-in)
mkdir -p "$tmp/pf/sshd_dropin/sshd_config.d"
cat >"$tmp/pf/sshd_dropin/sshd_config" <<'EOF'
Include /etc/ssh/sshd_config.d/*.conf
PermitRootLogin prohibit-password
EOF
cat >"$tmp/pf/sshd_dropin/sshd_config.d/50-cloud-init.conf" <<'EOF'
PasswordAuthentication no
EOF
pf_sshd_dropin="$(env "${PF_ENV[@]}" PREFLIGHT_SSHD_CONFIG="$tmp/pf/sshd_dropin/sshd_config" PREFLIGHT_SSHD_CONFIG_DIR="$tmp/pf/sshd_dropin/sshd_config.d" PREFLIGHT_SS_OUTPUT="$SS_CLEAN" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" 2>&1)"
if grep -q 'WARN.*sshd_config\.d' <<<"$pf_sshd_dropin"; then
	ok "preflight warns about Ubuntu sshd_config.d drop-ins"
else
	bad "preflight did not warn about Ubuntu sshd_config.d drop-ins"
fi

cat >"$tmp/pf/sshd_dropin/sshd_config.d/99-restrict.conf" <<'EOF'
AllowUsers ubuntu
EOF
pf_sshd_allow="$(env "${PF_ENV[@]}" PREFLIGHT_SSHD_CONFIG="$tmp/pf/sshd_dropin/sshd_config" PREFLIGHT_SSHD_CONFIG_DIR="$tmp/pf/sshd_dropin/sshd_config.d" PREFLIGHT_SS_OUTPUT="$SS_CLEAN" "$d/preflight.sh" --host ask.synthetic.test --python "$(command -v python3)" 2>&1)"
if grep -q 'WARN.*AllowUsers/AllowGroups without askowner' <<<"$pf_sshd_allow"; then
	ok "preflight detects AllowUsers restriction inside sshd_config.d drop-in"
else
	bad "preflight missed AllowUsers restriction inside sshd_config.d drop-in"
fi

# Verify Python < 3.11 fails preflight
cat >"$tmp/pf/bin/old-python3" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "--version" ]; then echo "Python 3.10.12"; exit 0; fi
if [[ "$*" == *"version_info >="* ]]; then exit 1; fi
if [[ "$*" == *"version_info.major"* ]]; then echo "3.10.12"; exit 0; fi
echo "/usr/bin/python3.10"
EOF
chmod +x "$tmp/pf/bin/old-python3"
if ! env "${PF_ENV[@]}" PREFLIGHT_SS_OUTPUT="$SS_CLEAN" "$d/preflight.sh" --python "$tmp/pf/bin/old-python3" >/dev/null 2>&1; then
	ok "preflight rejects Python < 3.11"
else
	bad "preflight accepted Python < 3.11"
fi

# 5. Clean release (`uv sync --frozen --no-dev`), upgrade, rollback, prune in temp root (zero host changes)
if command -v uv >/dev/null && command -v rsync >/dev/null; then
	rel_py=""
	if [ -f .venv/pyvenv.cfg ]; then
		cfg_home="$(awk -F' = ' '/^home = /{print $2; exit}' .venv/pyvenv.cfg)"
		if [ -n "$cfg_home" ] && [ -x "$cfg_home/python3" ]; then
			rel_py="$cfg_home/python3"
		fi
	fi
	rel_py="${rel_py:-$(command -v python3)}"
	rel_root="$tmp/opt/ask-han"
	if "$d/bin/ask-han-release.sh" --root "$rel_root" --python "$rel_py" --offline --skip-systemd deploy . rel-001 >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$rel_root/current")")" = "rel-001" ] \
		&& "$rel_root/current/.venv/bin/ask-han" --help >/dev/null 2>&1; then
		ok "clean release deploy (uv sync --frozen --no-dev) + CLI check"
	else
		bad "clean release deploy (uv sync --frozen --no-dev)"
	fi
	if "$d/bin/ask-han-release.sh" --root "$rel_root" --python "$rel_py" --offline --skip-systemd deploy . rel-002 >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$rel_root/current")")" = "rel-002" ] \
		&& [ "$(basename "$(readlink "$rel_root/previous")")" = "rel-001" ]; then
		ok "upgrade cutover switches current -> rel-002 and records previous -> rel-001"
	else
		bad "upgrade cutover"
	fi
	if "$d/bin/ask-han-release.sh" --root "$rel_root" --python "$rel_py" --skip-systemd rollback >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$rel_root/current")")" = "rel-001" ] \
		&& "$rel_root/current/.venv/bin/ask-han" --help >/dev/null 2>&1; then
		ok "rollback restores current -> rel-001 and CLI works"
	else
		bad "rollback"
	fi
	# Prune keeping 1 must preserve BOTH current (rel-001) and previous (rel-002)
	mkdir -p "$rel_root/releases/rel-000"
	"$d/bin/ask-han-release.sh" --root "$rel_root" --python "$rel_py" --skip-systemd prune --keep 1 >/dev/null 2>&1
	if [ ! -d "$rel_root/releases/rel-000" ] && [ -d "$rel_root/releases/rel-001" ] && [ -d "$rel_root/releases/rel-002" ]; then
		ok "prune removes stale release while preserving current and previous"
	else
		bad "prune safety check"
	fi
	# Check permissions on release dir: readable/executable by group/other, non-writable by group/other
	rel_mode="$(file_mode "$rel_root/releases/rel-001")"
	if [ "$rel_mode" = "755" ]; then
		ok "release dir permissions are 755 (read-only to ask-han)"
	else
		bad "release dir permissions (got $rel_mode, want 755)"
	fi

	# Failed-activation rollback regression (temp shims only; no live systemd or network)
	fail_root="$tmp/opt/ask-han-fail"
	mkdir -p "$tmp/rel-shims" "$tmp/rel-systemd/run" "$tmp/rel-systemd/units"
	cat >"$tmp/rel-shims/systemctl" <<'EOF'
#!/usr/bin/env bash
case "${1:-}" in
	list-unit-files)
		echo "ask-han.service enabled"
		exit 0
		;;
	daemon-reload|restart)
		exit 0
		;;
	is-active)
		cur="$(readlink "${ASK_HAN_TEST_ROOT}/current" 2>/dev/null || true)"
		case "$(basename "$cur")" in
			*-bad) exit 1 ;;
			*) exit 0 ;;
		esac
		;;
	*)
		exit 0
		;;
esac
EOF
	cat >"$tmp/rel-shims/curl" <<'EOF'
#!/usr/bin/env bash
echo '{"jsonrpc":"2.0","id":1,"result":{"serverInfo":{"name":"ask_han","version":"0"}}}'
EOF
	chmod +x "$tmp/rel-shims/systemctl" "$tmp/rel-shims/curl"
	REL_ENV=(
		PATH="$tmp/rel-shims:$PATH"
		ASK_HAN_TEST_ROOT="$fail_root"
		ASK_HAN_SYSTEMD_RUN_DIR="$tmp/rel-systemd/run"
		ASK_HAN_SYSTEMD_UNIT_DIR="$tmp/rel-systemd/units"
	)

	# Case 1: Only rel-001 active (no prior previous); rel-002-bad fails activation.
	# Auto-rollback restores current -> rel-001, removes previous, and subsequent rollback MUST fail safely.
	if env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" --offline deploy . rel-001 >/dev/null 2>&1 \
		&& ! env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" --offline deploy . rel-002-bad >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$fail_root/current")")" = "rel-001" ] \
		&& [ ! -e "$fail_root/previous" ] && [ ! -L "$fail_root/previous" ]; then
		ok "failed activation with no prior previous restores current and clears previous"
	else
		bad "failed activation with no prior previous"
	fi
	if ! env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" rollback >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$fail_root/current")")" = "rel-001" ]; then
		ok "rollback after failed activation with no prior previous fails safely (never selects failed rel-002-bad)"
	else
		bad "rollback after failed activation with no prior previous auto-selected wrong release"
	fi

	# Case 2: rel-002 deployed cleanly (current -> rel-002, previous -> rel-001); rel-003-bad fails activation.
	# Auto-rollback restores current -> rel-002 and preserves previous -> rel-001; rollback selects rel-001 (never rel-003-bad).
	if env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" --offline deploy . rel-002 >/dev/null 2>&1 \
		&& ! env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" --offline deploy . rel-003-bad >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$fail_root/current")")" = "rel-002" ] \
		&& [ "$(basename "$(readlink "$fail_root/previous")")" = "rel-001" ]; then
		ok "failed activation with prior known-good previous restores current -> rel-002 and preserves previous -> rel-001"
	else
		bad "failed activation with prior known-good previous"
	fi
	if env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" rollback >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$fail_root/current")")" = "rel-001" ]; then
		ok "rollback after failed activation selects preserved known-good rel-001 (never failed rel-003-bad)"
	else
		bad "rollback after failed activation failed to select preserved known-good rel-001"
	fi

	# Case 3: With previous absent and newer release dirs present, rollback must fail safely (no newest-dir fallback).
	rm -f "$fail_root/previous"
	if ! env "${REL_ENV[@]}" "$d/bin/ask-han-release.sh" --root "$fail_root" --python "$rel_py" rollback >/dev/null 2>&1 \
		&& [ "$(basename "$(readlink "$fail_root/current")")" = "rel-001" ]; then
		ok "rollback with missing previous pointer fails safely instead of falling back to newest directory"
	else
		bad "rollback fell back to newest directory when previous was missing"
	fi

	# Relative --root must be normalized: `current` may not dangle (ln -s resolves against its parent dir)
	srcdir="$PWD"
	mkdir -p "$tmp/relwd"
	if (cd "$tmp/relwd" && "$srcdir/$d/bin/ask-han-release.sh" --root relative-install --python "$rel_py" --offline --skip-systemd deploy "$srcdir" rel-001 >/dev/null 2>&1) \
		&& [ -x "$tmp/relwd/relative-install/current/.venv/bin/ask-han" ]; then
		ok "relative --root deploy creates a resolvable current symlink"
	else
		bad "relative --root deploy leaves current dangling"
	fi

	# Upgrade must keep an operator-added --include-pending on the installed purge unit
	pend_root="$tmp/opt/ask-han-pending"
	rm -f "$tmp/rel-systemd/units/"*
	sed '/^ExecStart=.* purge /s/$/ --include-pending/' "$d/systemd/ask-han-purge.service" >"$tmp/rel-systemd/units/ask-han-purge.service"
	if env "${REL_ENV[@]}" ASK_HAN_TEST_ROOT="$pend_root" "$d/bin/ask-han-release.sh" --root "$pend_root" --python "$rel_py" --offline deploy . rel-001 >/dev/null 2>&1 \
		&& [ "$(grep -c -- '^ExecStart=.*--include-pending' "$tmp/rel-systemd/units/ask-han-purge.service")" = 1 ] \
		&& grep -q '^ExecStart=.* purge --days 30 --include-pending$' "$tmp/rel-systemd/units/ask-han-purge.service"; then
		ok "upgrade preserves --include-pending on installed purge unit"
	else
		bad "upgrade dropped --include-pending from installed purge unit"
	fi
else
	skip "uv/rsync release test"
fi

# 5b. mode helper must survive GNU stat, where `stat -f` prints filesystem info before failing
mkdir -p "$tmp/gnu-stat"
cat >"$tmp/gnu-stat/stat" <<'EOF'
#!/usr/bin/env bash
case "$1" in
	-c) echo 600 ;;
	-f) echo "  File: \"$3\"  ID: 0 Namelen: 255 Type: ext2/ext3"; exit 1 ;;
	*) exit 1 ;;
esac
EOF
chmod +x "$tmp/gnu-stat/stat"
if [ "$(PATH="$tmp/gnu-stat:$PATH" bash -c "$(declare -f file_mode); file_mode /x")" = 600 ]; then
	ok "file_mode reads a clean mode under GNU stat"
else
	bad "file_mode under GNU stat returned extra output"
fi

# 6. Backup script against a real Store-created DB (+ .analytics), WAL, restore + integrity + permissions
if command -v sqlite3 >/dev/null; then
	mkdir -p "$tmp/data"
	python3 -I - "$tmp/data/ask_han.sqlite3" <<'PY' || bad "create temp DB"
import sqlite3, sys
sys.path.insert(0, ".")
from ask_han.store import Store
s = Store(sys.argv[1]); s.create("synthetic question?", "client-a")
a = sqlite3.connect(sys.argv[1] + ".analytics"); a.execute("create table e(x)"); a.execute("insert into e values(1)"); a.commit()
PY
	if ASK_HAN_DB="$tmp/data/ask_han.sqlite3" BACKUP_DIR="$tmp/bk" "$d/bin/ask-han-backup.sh" >/dev/null; then
		ok "backup script runs"
	else
		bad "backup script runs"
	fi
	for lbl in questions analytics; do
		f="$(find "$tmp/bk" -maxdepth 1 -name "$lbl-*.sqlite3.gz" 2>/dev/null | head -1)"
		if [ -n "$f" ] && gunzip -c "$f" >"$tmp/r.db" && [ "$(sqlite3 "$tmp/r.db" 'pragma integrity_check')" = ok ]; then
			fmode="$(file_mode "$f")"
			if [ "$fmode" = "600" ]; then
				ok "restore $lbl backup (integrity ok, mode 600)"
			else
				bad "backup $lbl mode is $fmode (want 600)"
			fi
		else
			bad "restore $lbl backup"
		fi
	done
	mode="$(file_mode "$tmp/bk")"
	if [ "$mode" = 700 ] && [ "$(find "$tmp/bk" -type f | wc -l)" -ge 2 ]; then
		ok "backup dir mode 700 and files present"
	else
		bad "backup dir mode 700 and files present (mode=$mode)"
	fi
else
	skip "sqlite3"
fi

# 7. Host-specific static validators when installed
if command -v nft >/dev/null; then
	if nft -c -f "$d/nftables-edge.nft"; then
		ok "nft -c"
	else
		bad "nft -c"
	fi
else
	skip "nft"
fi
if command -v visudo >/dev/null; then
	if visudo -cf "$d/sudoers-ask-han-owner" >/dev/null; then
		ok "visudo"
	else
		bad "visudo"
	fi
else
	skip "visudo"
fi
if command -v systemd-analyze >/dev/null; then
	for u in "$d"/systemd/*.service "$d"/systemd/*.timer; do
		if systemd-analyze verify --man=no "$u" 2>&1 | grep -v 'ask-han.env\|mail.env\|/opt/ask-han\|/etc/ask-han' | grep -q .; then
			bad "systemd-analyze $u"
		else
			ok "systemd-analyze $u"
		fi
	done
else
	skip "systemd-analyze"
fi

exit "$fail"
