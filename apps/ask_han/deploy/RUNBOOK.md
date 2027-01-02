# ask-han deployment runbook (single existing DigitalOcean Ubuntu Droplet)

Deployment path for running the current Python FastMCP (`fastmcp` v3) `ask-han` server on a **single existing DigitalOcean Ubuntu Droplet** (Ubuntu 24.04 LTS recommended, system `python3` is 3.12; Ubuntu 22.04 requires installing Python 3.11+ explicitly).

Design defaults enforced by these templates:
- **Public loopback only**: `ask-han serve` binds `127.0.0.1:8000` only; Caddy terminates TLS at the edge.
- **Non-clobbering site-only Caddy integration**: drops a single site snippet into `/etc/caddy/conf.d/ask-han.caddy` and never overwrites an existing `/etc/caddy/Caddyfile` or other hosted sites.
- **Clean versioned releases**: staged under `/opt/ask-han/releases/<id>` with `uv sync --frozen --no-dev --no-python-downloads`, verified as `ask-han`, and activated via an atomic `/opt/ask-han/current` symlink with one-command rollback.
- **Private operator via SSH**: `askowner` forced-command `ssh -T` -> exact-match `sudo -n -u ask-han` -> stdio `owner` server on the same SQLite DB.
- **Mail and payments disabled by default**: `ask-han-mail.timer` is not enabled and `ASK_HAN_TIP_URL` is unset in the base deployment.
- **Backup and retention**: nightly `sqlite3 .backup` (questions + `.analytics`, 14-day retention) and daily `ask-han purge --days 30`.

Templates only; replace `ask.example.com` with a hostname on a domain you control.

## On-Droplet layout and permissions

| Path | Owner & Mode | Purpose |
| --- | --- | --- |
| `/opt/ask-han/` | `root:root 0755` | Release root (`releases/`, atomic `current` and `previous` symlinks) |
| `/opt/ask-han/releases/<id>/` | `root:root 0755` (files `0644`, scripts `0755`) | Immutable release source + `.venv` (read-only to `ask-han`) |
| `/opt/ask-han/current` | symlink -> `/opt/ask-han/releases/<id>` | Active release referenced by systemd, sudoers, and `authorized_keys` |
| `/var/lib/ask-han/` | `ask-han:ask-han 0700` | Persistent SQLite directory (`ask_han.sqlite3` + `.analytics`, both `0600`) |
| `/etc/ask-han/` | `root:ask-han 0750` | Config directory |
| `/etc/ask-han/ask-han.env` | `root:ask-han 0640` | Public server config (no secrets, no mail vars, tip URL unset by default) |
| `/etc/ask-han/mail.env` | `root:root 0600` | Optional mail secrets (only if mail bridge is explicitly enabled) |
| `/var/backups/ask-han/` | `ask-han:ask-han 0700` | Gzipped SQLite backups (`0600`), 14-day retention |
| `/etc/caddy/conf.d/ask-han.caddy` | `root:root 0644` | Site-only Caddy snippet (no global options block) |
| `/var/log/caddy/ask-han.access.log` | `caddy:adm` (dir `0750`) | Site access log |
| `/etc/sudoers.d/ask-han-owner` | `root:root 0440` | Exact-match sudoers rule for `askowner` -> `ask-han` |
| `/home/askowner/.ssh/authorized_keys` | `askowner:askowner 0600` (dir `0700`) | Forced-command SSH key for private owner stdio access |

---

## 1. Host preflight (repeatable, read-only, no secrets)

Run `deploy/preflight.sh` **before** changing anything on the Droplet (and again before future upgrades). It creates/modifies nothing, touches no services, and never prints secret values.

From your workstation (no files copied to the Droplet yet):

```bash
ssh root@YOUR_DROPLET 'bash -s -- --host ask.example.com --app-port 8000' < apps/ask_han/deploy/preflight.sh
```

What preflight checks:
- Ubuntu version and active `systemd`.
- System Python `>= 3.11` (and that its real path is not under `/root/`).
- `uv`, `sqlite3`, `gzip`, `rsync`, `curl`, `sudo`, `visudo`, `caddy`, and firewall tools (`nft`/`ufw`).
- **Port conflicts**: verifies `127.0.0.1:8000` is free (or already owned by `ask-han` on loopback), fails if bound on a non-loopback address or by another service, and verifies ports `80`/`443` are owned by `caddy` or free (fails if `nginx`/`apache2`/etc. holds them).
- **Existing Caddyfile safety**: detects an existing `/etc/caddy/Caddyfile`, checks for `import` directives, checks for duplicate host definitions, warns if a global `write` timeout could cut off 120 s `wait_for_answer` streams, and warns if `trusted_proxies` is set globally.
- Disk space on `/opt` and `/var`, existing account/path permissions, `sshd` `AllowUsers`/`AllowGroups`, and confirms mail/payments remain disabled by default.

Resolve every `FAIL` before proceeding. If port `8000` is taken on this Droplet, pick a free loopback port (e.g. `8010`) and update `--port`, `ask-han.caddy`, and `nftables-edge.nft` consistently.

---

## 2. DNS and GitHub Pages blog

1. At your DNS provider (or DigitalOcean Networking -> Domains), add an `A` record (and `AAAA` if the Droplet has IPv6) for `ask` pointing to the Droplet's public IP. **DNS-only, no CDN proxy** (see [Proxy and host handling](#proxy-and-host-handling-what-the-code-does)). Add a `CAA` record: `0 issue "letsencrypt.org"`.
2. Do not point `ask` at `leehanchung.github.io` and do not leave a dangling GitHub Pages CNAME for it (subdomain takeover). The blog stays on GitHub Pages; only the MCP endpoint lives on the Droplet.
3. Blog repo (`leehanchung.github.io`):
   - Add to `_config.yml`: `ask_han_mcp_url: https://ask.example.com/mcp`
   - Copy `apps/ask_han/blog/ask-han.md` to `ask-han/index.md` (see `blog/INSTALL.md`).
   - Run `bundle exec jekyll build` and confirm the URL appears in all three connection snippets.
   - Publish the blog change **only after Section 11 passes**.

---

## 3. Droplet bootstrap and first clean release

### 3.1 Install missing prerequisites (as root on the Droplet)

Install only what preflight reported missing (do not overwrite an existing Caddy config):

```bash
apt-get update
apt-get install -y sqlite3 gzip rsync curl sudo caddy python3 nftables
```

Install `uv` into a path visible to non-login root shells (`/usr/local/bin/uv`):

```bash
curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh
uv --version
```

> **Python permissions note**: Always build the venv against a world-readable system Python (`--python /usr/bin/python3` on Ubuntu 24.04) with `--no-python-downloads`. A uv-managed Python downloaded under `/root/.local/share/uv/python/` cannot be traversed by the unprivileged `ask-han` user. On Ubuntu 22.04 (system Python 3.10), install a system `python3.11` or `python3.12` package (e.g. under `/usr/bin/python3.12`) and pass `--python /usr/bin/python3.12`.

### 3.2 Stage source from your workstation FIRST

Always copy the app source to a staging directory on the Droplet **before** running `install` commands that reference `deploy/...` files:

```bash
# Run from your workstation inside the repo root:
rsync -a --delete \
  --exclude .venv --exclude .git --exclude __pycache__ \
  --exclude .pytest_cache --exclude .ruff_cache --exclude '*.sqlite3*' \
  apps/ask_han/ root@YOUR_DROPLET:/tmp/ask-han-src/
```

### 3.3 Create service user, directories, and first clean release (as root on the Droplet)

```bash
# 1. Create the unprivileged ask-han system user from the staged sysusers definition
install -m 0644 -o root -g root /tmp/ask-han-src/deploy/systemd/ask-han.sysusers /etc/sysusers.d/ask-han.conf
systemd-sysusers

# 2. Create directories with explicit ownership and permissions
install -d -m 0755 -o root -g root /opt/ask-han /opt/ask-han/releases
install -d -m 0750 -o root -g ask-han /etc/ask-han
install -d -m 0700 -o ask-han -g ask-han /var/lib/ask-han /var/backups/ask-han
install -d -m 0750 -o caddy -g adm /var/log/caddy

# 3. Stage clean release, run `uv sync --frozen --no-dev --no-python-downloads`, normalize perms,
#    verify CLI execution as `ask-han`, and flip /opt/ask-han/current atomically
bash /tmp/ask-han-src/deploy/bin/ask-han-release.sh deploy /tmp/ask-han-src

# 4. Remove temporary staging directory
rm -rf /tmp/ask-han-src

# 5. Confirm active symlink and execution as ask-han
/opt/ask-han/current/deploy/bin/ask-han-release.sh status
sudo -n -u ask-han /opt/ask-han/current/.venv/bin/ask-han --help
```

---

## 4. Public service (loopback only; mail & payments disabled)

Run as root on the Droplet. All paths use `/opt/ask-han/current/deploy/...`:

```bash
# Create env file only if it does not already exist (never clobber on re-runs)
if [ ! -f /etc/ask-han/ask-han.env ]; then
  install -m 0640 -o root -g ask-han /opt/ask-han/current/deploy/ask-han.env.example /etc/ask-han/ask-han.env
fi
$EDITOR /etc/ask-han/ask-han.env   # set ASK_HAN_ALLOWED_HOSTS=REAL_HOST; leave ASK_HAN_TIP_URL commented out

install -m 0644 -o root -g root /opt/ask-han/current/deploy/systemd/ask-han.service /etc/systemd/system/ask-han.service
systemctl daemon-reload
systemctl enable --now ask-han.service
journalctl -u ask-han -n 30 --no-pager
```

Verify loopback-only bind and MCP initialize response:

```bash
ss -ltnp | grep ':8000'   # must show 127.0.0.1:8000 only (never 0.0.0.0 or [::])
curl -sS -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"check","version":"0"}}}' \
  http://127.0.0.1:8000/mcp
```

The unit runs **one process**. Do not add workers or a second instance: wait-slot counters are per process.

---

## 5. Site-only Caddy integration (without clobbering other sites)

This Droplet may already serve other sites in `/etc/caddy/Caddyfile`. **Never overwrite `/etc/caddy/Caddyfile`.**

1. Install the **site-only** snippet into `/etc/caddy/conf.d/ask-han.caddy` (it contains no global `{ ... }` options block):

```bash
REAL_HOST="ask.example.com"   # replace with your actual hostname

install -d -m 0755 -o root -g root /etc/caddy/conf.d
sed "s/ask\.example\.com/${REAL_HOST}/g" \
  /opt/ask-han/current/deploy/caddy/ask-han.caddy \
  > /etc/caddy/conf.d/ask-han.caddy
chown root:root /etc/caddy/conf.d/ask-han.caddy
chmod 0644 /etc/caddy/conf.d/ask-han.caddy
```

2. Wire `/etc/caddy/conf.d/*.caddy` into `/etc/caddy/Caddyfile` **without clobbering existing sites**:

```bash
if [ -f /etc/caddy/Caddyfile ]; then
  # Back up existing Caddyfile before touching it
  cp -a /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak.$(date -u +%Y%m%dT%H%M%SZ)"
  if ! grep -Eq '^[[:space:]]*import[[:space:]]+/etc/caddy/conf\.d/\*\.caddy' /etc/caddy/Caddyfile; then
    printf '\n# Added for ask-han site snippet\nimport /etc/caddy/conf.d/*.caddy\n' >> /etc/caddy/Caddyfile
  fi
else
  # Fresh Droplet with no existing Caddyfile only:
  install -m 0644 -o root -g root /opt/ask-han/current/deploy/Caddyfile /etc/caddy/Caddyfile
  $EDITOR /etc/caddy/Caddyfile   # set your ACME email
fi
```

3. If you already had a global `{ servers { timeouts { ... } } }` block in `/etc/caddy/Caddyfile`, confirm it does **not** set a `write` timeout shorter than `150s` (`wait_for_answer` streams up to 120 s) and does **not** enable global `trusted_proxies` without updating the proxy-IP trust model.
4. Validate the combined multi-site config before reloading:

```bash
caddy validate --config /etc/caddy/Caddyfile
systemctl enable --now caddy
systemctl reload caddy
```

What the site snippet enforces: only `/mcp` is proxied to `127.0.0.1:8000`, everything else returns `404`; request bodies over `32KB` return `413`; `flush_interval -1` and no `encode` keep SSE streaming unbuffered; `response_header_timeout 150s` exceeds the 120 s max wait; `header_up X-Forwarded-For {remote_host}` overwrites client-supplied headers with the real peer address.

---

## 6. Private operator access via SSH (`ssh -T`, stdio, same DB)

The owner server must run as `ask-han`: the DB and its `-wal`/`-shm` files are `0600`, so any other user would fail or silently open a separate empty DB.

```bash
# /bin/sh (dash): avoids interactive .bashrc output corrupting MCP stdio JSON-RPC
id -u askowner >/dev/null 2>&1 || useradd --system --create-home --shell /bin/sh askowner
passwd -l askowner

install -d -m 0700 -o askowner -g askowner /home/askowner/.ssh
if [ ! -f /home/askowner/.ssh/authorized_keys ]; then
  install -m 0600 -o askowner -g askowner \
    /opt/ask-han/current/deploy/owner-authorized_keys.example \
    /home/askowner/.ssh/authorized_keys
fi
$EDITOR /home/askowner/.ssh/authorized_keys   # replace placeholder with your real SSH public key

install -m 0440 -o root -g root \
  /opt/ask-han/current/deploy/sudoers-ask-han-owner \
  /etc/sudoers.d/ask-han-owner
visudo -cf /etc/sudoers.d/ask-han-owner
```

If `/etc/ssh/sshd_config` (or `/etc/ssh/sshd_config.d/*.conf`) sets `AllowUsers` or `AllowGroups`, add `askowner` there and reload `sshd` (`sshd -t && systemctl reload ssh`).

The `authorized_keys` line uses `restrict,command=...`, so client-supplied commands, PTYs, and port/agent forwarding are disabled and only `/opt/ask-han/current/.venv/bin/ask-han --db /var/lib/ask-han/ask_han.sqlite3 owner` can execute via exact-match `sudo`.

Client config on Han's workstation (Claude Code `~/.claude.json` or `.mcp.json`):

```json
{
  "mcpServers": {
    "ask-han-owner": {
      "command": "ssh",
      "args": ["-T", "-o", "BatchMode=yes", "askowner@ask.example.com"]
    }
  }
}
```

Test from your workstation: `ssh -T askowner@ask.example.com </dev/null` should exit cleanly with no stray banner/MOTD output on stdout. Keep per-call tool approval on for `answer_question` (see `../README.md`, "Owner tools and prompt injection").

---

## 7. Backups and retention

```bash
install -m 0644 -o root -g root \
  /opt/ask-han/current/deploy/systemd/ask-han-backup.service \
  /opt/ask-han/current/deploy/systemd/ask-han-backup.timer \
  /opt/ask-han/current/deploy/systemd/ask-han-purge.service \
  /opt/ask-han/current/deploy/systemd/ask-han-purge.timer \
  /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ask-han-backup.timer ask-han-purge.timer

# Trigger one immediate backup and verify permissions + integrity
systemctl start ask-han-backup.service
ls -la /var/backups/ask-han
```

- **Backup**: `/opt/ask-han/current/deploy/bin/ask-han-backup.sh` runs `sqlite3 .backup` (consistent under WAL with a live writer), verifies `PRAGMA integrity_check`, gzips with `0600` permissions inside `0700` `/var/backups/ask-han`, backs up both `ask_han.sqlite3` and `ask_han.sqlite3.analytics`, and prunes files older than `BACKUP_KEEP_DAYS=14`. Never `cp` live SQLite files.
- **Restore**: stop `ask-han.service`, `gunzip -c /var/backups/ask-han/questions-<stamp>.sqlite3.gz > /var/lib/ask-han/ask_han.sqlite3`, remove stale `-wal`/`-shm` files, `chown ask-han:ask-han /var/lib/ask-han/ask_han.sqlite3`, `chmod 600 /var/lib/ask-han/ask_han.sqlite3`, start `ask-han.service`. Always test restore into a temp directory first.
- **Retention**: `ask-han purge --days 30` runs daily at 03:17 UTC (+ up to 10 min jitter). In the current code (`ask_han/server.py`), it deletes answered questions older than `30` days **and** analytics events older than `math.ceil(days)` days. Add `--include-pending` to `ask-han-purge.service` if unanswered questions should also expire. Keep `BACKUP_KEEP_DAYS` (`14`) `<=` purge `--days` (`30`) so deleted questions do not outlive the purge window in backups.
- Backups hold plaintext questions; copy off-host only to encrypted storage you control.

---

## 8. Clean upgrade and rollback

### Upgrade

1. Run read-only preflight first:
   ```bash
   ssh root@YOUR_DROPLET 'bash -s -- --host ask.example.com' < apps/ask_han/deploy/preflight.sh
   ```
2. Optional safety snapshot before any schema/major change:
   ```bash
   ssh root@YOUR_DROPLET 'systemctl start ask-han-backup.service'
   ```
3. Stage the new release source from your workstation:
   ```bash
   rsync -a --delete \
     --exclude .venv --exclude .git --exclude __pycache__ \
     --exclude .pytest_cache --exclude .ruff_cache --exclude '*.sqlite3*' \
     apps/ask_han/ root@YOUR_DROPLET:/tmp/ask-han-src/
   ```
4. Build, verify as `ask-han`, switch `/opt/ask-han/current`, restart `ask-han.service`, and verify loopback MCP health (auto-rolls back to `previous` if the health check fails):
   ```bash
   ssh root@YOUR_DROPLET '
     bash /tmp/ask-han-src/deploy/bin/ask-han-release.sh deploy /tmp/ask-han-src &&
     rm -rf /tmp/ask-han-src &&
     /opt/ask-han/current/deploy/bin/ask-han-release.sh prune --keep 5
   '
   ```
   If `deploy/caddy/ask-han.caddy` changed in the release, diff it against `/etc/caddy/conf.d/ask-han.caddy`, update only that site file, and run `caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy`.
5. Run outside smoke check: `apps/ask_han/deploy/smoke-outside.sh REAL_HOST`.

### Rollback

One-command rollback to the previous release (flips `/opt/ask-han/current` back to `/opt/ask-han/previous`, syncs core units if needed, restarts `ask-han.service`, and verifies loopback health):

```bash
ssh root@YOUR_DROPLET '/opt/ask-han/current/deploy/bin/ask-han-release.sh rollback'
```

Or roll back to a specific earlier release ID shown by `status`:

```bash
ssh root@YOUR_DROPLET '/opt/ask-han/current/deploy/bin/ask-han-release.sh status'
ssh root@YOUR_DROPLET '/opt/ask-han/current/deploy/bin/ask-han-release.sh rollback <release-id>'
```

Note: SQLite data in `/var/lib/ask-han/` is untouched by code rollback. If an upgrade ever introduced an incompatible schema change, stop `ask-han.service`, restore the pre-upgrade backup from `/var/backups/ask-han/`, then roll back the release.

---

## 9. Optional features (disabled by default)

Both **email bridge** and **payments/tip link** stay **disabled by default**. Only enable them explicitly when needed.

### Optional email bridge (isolated secrets)

```bash
install -m 0600 -o root -g root /opt/ask-han/current/deploy/mail.env.example /etc/ask-han/mail.env
$EDITOR /etc/ask-han/mail.env   # dedicated mailbox only, see ../MAIL.md
install -m 0644 -o root -g root \
  /opt/ask-han/current/deploy/systemd/ask-han-mail.service \
  /opt/ask-han/current/deploy/systemd/ask-han-mail.timer \
  /etc/systemd/system/
systemctl daemon-reload
systemctl start ask-han-mail.service && journalctl -u ask-han-mail -n 20 --no-pager   # one manual pass first
systemctl enable --now ask-han-mail.timer
```

Isolation: `/etc/ask-han/mail.env` is `root:root 0600` and loaded only by `ask-han-mail.service`; `ask-han.service` never sees it. `Type=oneshot` + `OnUnitInactiveSec=2min` prevents overlapping runs. Do not run any second scheduler for the same mailbox.

### Optional tip link (payments)

Disabled by default (`ASK_HAN_TIP_URL` unset). To enable later, add a valid `https://buy.stripe.com/...` URL (no query/fragment) to `ASK_HAN_TIP_URL` in `/etc/ask-han/ask-han.env` (see `../PAYMENTS.md`) and run `systemctl restart ask-han.service`.

---

## 10. Edge abuse protection

The app caps per-client (`5/h`, `10` pending), global (`100/h`, `200` pending), and concurrent waits (`50` total, `5/client`). Add edge protection without clobbering existing Droplet firewall rules:

1. **DigitalOcean Cloud Firewall**: attach a firewall allowing inbound TCP `22` (restricted to your admin IP/CIDR), `80`, and `443` only. Never expose port `8000`.
2. **Additive nftables flood guard**: `/opt/ask-han/current/deploy/nftables-edge.nft` defines its own `table inet ask_han_edge` (touches no other tables/rules) with a per-source new-connection rate limit on `80`/`443` and an explicit non-loopback drop on `8000`:
   ```bash
   nft -c -f /opt/ask-han/current/deploy/nftables-edge.nft
   install -d -m 0755 /etc/nftables.d
   install -m 0644 /opt/ask-han/current/deploy/nftables-edge.nft /etc/nftables.d/ask-han-edge.nft
   # Add `include "/etc/nftables.d/*.nft"` to /etc/nftables.conf if not already present, then:
   systemctl reload nftables
   nft list table inet ask_han_edge
   ```
3. **Monitoring**: watch `journalctl -u ask-han`, `/var/log/caddy/ask-han.access.log`, and pending count:
   ```bash
   sudo -n -u ask-han sqlite3 -readonly /var/lib/ask-han/ask_han.sqlite3 \
     "SELECT COUNT(*) FROM questions WHERE answer IS NULL;"
   ```

---

## 11. Outside smoke checks

From a machine that is **not** the Droplet:

```bash
apps/ask_han/deploy/smoke-outside.sh REAL_HOST
```

It checks (read-only, creates no questions): DNS resolution, valid TLS cert, HTTP -> HTTPS redirect, `/` returns `404`, MCP `initialize` returns `serverInfo` through Caddy, `> 32KB` body returns `413`, forged `Host` gets no MCP answer, backend port `8000` is closed externally, and spoofed `X-Forwarded-For` still returns `200`.

Manual end-to-end check (creates one real test question):
1. Connect an MCP client to `https://REAL_HOST/mcp`, call `ask_han`, view it via the SSH owner tool (`ask-han-owner`), answer it, and retrieve it via `check_answer`.
2. Confirm per-client rate limiting uses the real client IP: submit 6 questions from one IP and expect `rate_limited` on the 6th (`ASK_HAN_MAX_PER_CLIENT_HOUR=5`), then submit 1 from another network and expect `pending`. If the second network is also rate-limited, `X-Forwarded-For` / `ASK_HAN_TRUST_PROXY` is misconfigured. Delete test rows afterwards.

---

## Proxy and host handling: what the code does

- `ASK_HAN_ALLOWED_HOSTS` is required for any public hostname. `build_public_app` always turns on FastMCP Host/Origin (DNS-rebinding) protection and always allows `127.0.0.1:*` and `localhost:*`. Entries must be bare hostnames (no scheme/port). Allowed `Origin` is `https://<host>` only; requests without `Origin` (agents) are allowed.
- Caddy forwards the original `Host` header by default, so the Caddy site hostname in `/etc/caddy/conf.d/ask-han.caddy` and `ASK_HAN_ALLOWED_HOSTS` must match exactly.
- `ASK_HAN_TRUST_PROXY=1` makes the app read the **last** `X-Forwarded-For` entry and configures uvicorn to trust forwarded headers only from `FORWARDED_ALLOW_IPS` (`127.0.0.1`). This matches Caddy's `header_up X-Forwarded-For {remote_host}` when Caddy is the sole proxy (no CDN in front and no global `trusted_proxies`).
- Behind a CDN (Cloudflare, etc.), the last `X-Forwarded-For` entry is the CDN IP, collapsing all callers into shared rate-limit buckets. Do not enable a CDN proxy without changing the app's client-IP extraction.
- Anything on the Droplet that can connect to `127.0.0.1:8000` can spoof `X-Forwarded-For`; keep port `8000` loopback-only and avoid untrusted local tenants on the same Droplet.
- Client IP is stored only as an unsalted SHA-256 in `ask_han.sqlite3` for rate limiting and is never written to `.analytics`.

---

## Validation scope and known gaps

- **Validated locally (without touching host state)** via `apps/ask_han/deploy/validate.sh`:
  - Shell syntax (`bash -n`) and static analysis (`shellcheck -S warning`) on all scripts in `deploy/`.
  - Systemd unit structure, CLI flag/subcommand contracts against `ask_han/server.py`, env-var coverage against `ask_han/*.py`, sudoers syntax (`visudo -cf`), exact path agreement across systemd/sudoers/`authorized_keys`, RUNBOOK `deploy/` path existence, and default-disabled mail/payments checks.
  - Site-only Caddy snippet non-clobber check (verifies no global block and preserves an existing multi-site Caddyfile byte-for-byte).
  - Read-only `deploy/preflight.sh` tested against synthetic host fixtures (clean Ubuntu+Caddy, port 8000 conflict, port 443 nginx conflict, existing loopback `ask-han` repeatability, Python <3.11, global Caddy `write` timeout warning, and zero secret leakage).
  - Clean release staging (`uv sync --frozen --no-dev --offline`), upgrade, atomic `current`/`previous` cutover, rollback, prune, and permission checks via `deploy/bin/ask-han-release.sh` in an isolated temp root.
  - Consistent online SQLite backup (`ask-han-backup.sh`) + restore + `PRAGMA integrity_check` + `0700`/`0600` permissions for both `questions` and `.analytics` databases.
- **Not executed against a live DigitalOcean Droplet**:
  - Live Caddy ACME/TLS issuance, live `systemd` unit activation/hardening, live `nftables` kernel ruleset load, and live SSH `askowner` login must be verified during real rollout using Sections 1, 5, 6, 10, and 11.
- The purge unit couples question and analytics retention to the same `--days` (analytics rounds up via `math.ceil(days)`); splitting them would require a code change.
- Ubuntu distro `caddy` and `uv` package versions are not pinned here.
