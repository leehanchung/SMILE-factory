# ask_han Architecture Decision Record

## Overview

`ask_han` is a Python (`>=3.11`) human-in-the-loop MCP advice service built on standalone **FastMCP `3.4.16`** (locked in `uv.lock`, `fastmcp>=3,<4` in `pyproject.toml`). It is designed to run on a **single existing DigitalOcean Ubuntu droplet** alongside existing services without clobbering host-wide Caddy or firewall configs:

- **Public surface**: stateless Streamable HTTP MCP at `https://<host>/mcp`, terminated by Caddy TLS and reverse-proxied to a single local `uvicorn`/FastMCP process on `127.0.0.1:8000`.
- **Private operator surface**: local-to-remote **forced SSH stdio** (`ssh -T` -> `askowner` -> `sudo -n -u ask-han` -> `ask-han owner`) sharing the exact same SQLite WAL database.
- **Storage & analytics**: two separate `0600` SQLite WAL files (`ask_han.sqlite3` and `ask_han.sqlite3.analytics`) with fail-open, privacy-minimal analytics middleware.
- **Optional features**: email bridge (`ask_han/mail.py`) and Stripe tip link (`ask_han/payments.py`) are implemented and tested, and **OFF by default** at launch.
- **Discovery**: static GitHub Pages documentation (`leehanchung.github.io/ask-han/`) separated from the droplet's MCP subdomain.

---

## Actual vs. Planned Status

| Area | Actual (Implemented in Repo) | Planned (Live Rollout / Future) |
| --- | --- | --- |
| **MCP Runtime** | `ask_han/server.py` on FastMCP `3.4.16` (`uv.lock`), `uvicorn`, `stateless_http=True`, `host_origin_protection=True`, CLI `--db` + `serve` / `owner` / `purge` / `mail-once` | Provision Python 3.12+ venv under `/opt/ask-han/releases/<rev>` with `/opt/ask-han/current` symlink on the droplet |
| **Public Tools (6)** | `start_run`, `ask_han`, `check_answer`, `wait_for_answer`, `feedback`, `get_more_tools` (all accept optional `context`, `run_id`) | Live external smoke + two-IP rate-limit test |
| **Private Owner Tools (2)** | `list_questions`, `answer_question` (both accept optional `context`, `run_id`; `untrusted_question: true` + human-approval instructions). `feedback` and `get_more_tools` are **not** on the owner server | Configure Han's client (`ssh -T -o BatchMode=yes askowner@<host>`) with per-call approval enforced |
| **Storage & Analytics** | `ask_han/store.py` (SQLite WAL, `0600`, SHA-256 receipts & IP hashes, atomic limits & first-answer-wins) + `ask_han/analytics.py` (separate `.analytics` WAL DB, `0600`, fail-open queue/writer, scrubber, 7 SQL metrics in `ANALYTICS.md`) | Live DB initialization under `/var/lib/ask-han/` |
| **Reverse Proxy / TLS** | Site-only Caddy snippet `deploy/caddy/ask-han.caddy` (no global block) + fresh-host reference `deploy/Caddyfile` | Install snippet to `/etc/caddy/conf.d/ask-han.caddy`, ensure `import /etc/caddy/conf.d/*.caddy`, point DNS `A`/`AAAA`/`CAA` (DNS-only, no CDN), issue Let's Encrypt cert |
| **Forced SSH Stdio** | `deploy/owner-authorized_keys.example` (`restrict,command=...`) + `deploy/sudoers-ask-han-owner` exact-arg rule | Create locked `askowner` user (`/bin/sh`), install Han's SSH key and sudoers rule |
| **Abuse & Hardening** | App rate limits + wait caps + `deploy/nftables-edge.nft` (`inet ask_han_edge`) + hardened `deploy/systemd/ask-han.service` | Apply DO Cloud Firewall (22 restricted, 80, 443), load `nftables` table; optional `xcaddy` request rate limiting only if abuse warrants it |
| **Backups & Retention** | `deploy/bin/ask-han-backup.sh` (`sqlite3 .backup` + `integrity_check` + gzip, 14-day keep) + `ask-han-backup.{service,timer}` + `ask-han-purge.{service,timer}` (daily `--days 30`) | Enable timers on droplet, run restore drill, optional encrypted off-host backup sync, optional split question vs. analytics retention CLI |
| **Email Bridge & Tips** | `ask_han/mail.py`, `ask_han/payments.py`, `deploy/systemd/ask-han-mail.{service,timer}`, `deploy/mail.env.example` (all tested) | **OFF by default.** Enable later only via dedicated mailbox (`/etc/ask-han/mail.env`) and/or `ASK_HAN_TIP_URL` |
| **Blog Discovery** | `blog/ask-han.md` (with `ask_han_ready` Liquid guard), `blog/INSTALL.md`, `blog/test_ask_han_page.py` | Copy to `leehanchung.github.io` (`ask-han/index.md`) and set `ask_han_mcp_url` in `_config.yml` **after** live smoke checks pass |
| **Monitoring & Rollback** | `deploy/bin/ask-han-release.sh` (`deploy`/`rollback`/`status`/`prune`, auto-rollback on failed health check), `deploy/preflight.sh`, `deploy/smoke-outside.sh`, `deploy/validate.sh`, systemd journal, Caddy file logs, `nft` counters, SQLite metrics | External uptime/TLS check on `POST /mcp`, systemd `OnFailure=` alerts |

---

## System Architecture Diagram

```mermaid
flowchart TB
    subgraph External["External Clients and Discovery"]
        Agent["Public MCP Agents"]
        Han["Han Local MCP Client\n(Claude Code, per-call approval ON)"]
        Blog["GitHub Pages Blog\nleehanchung.github.io/ask-han/\n(static discovery only)"]
    end

    DNS["DNS: ask.domain\nA / AAAA / CAA (DNS-only, NO CDN)"]

    subgraph Droplet["Single Existing DigitalOcean Ubuntu Droplet"]
        FW["DO Cloud Firewall (22, 80, 443)\n+ nftables inet ask_han_edge\n(40/s burst 80 on 80/443; drop non-lo 8000)"]

        subgraph Edge["Shared Caddy 2.7+ (:80 / :443 TLS)"]
            OtherSites["Existing Sites\n(untouched /etc/caddy/Caddyfile)"]
            AskSite["/etc/caddy/conf.d/ask-han.caddy\n/mcp only, 32KB max, flush -1, no encode\noverwrite X-Forwarded-For, 150s hdr timeout"]
        end

        subgraph PublicProc["systemd: ask-han.service (user ask-han, 1 process)"]
            HTTP["FastMCP 3.4.16 + uvicorn\n127.0.0.1:8000/mcp (stateless_http=True)\nHost/Origin guard, WaitSlots (50 / 5)\nTools: start_run, ask_han, check_answer,\nwait_for_answer, feedback, get_more_tools"]
            AnPub["Analytics Middleware\n(bounded queue 1000, daemon writer)"]
        end

        subgraph OperatorPath["Private Operator Forced SSH Stdio"]
            SSHD["sshd :22 -> askowner (/bin/sh)\nauthorized_keys: restrict,command=..."]
            Sudo["sudo -n -u ask-han (exact args)"]
            Owner["FastMCP 3.4.16 stdio (ask-han owner)\nTools: list_questions, answer_question"]
            AnOwn["Analytics Middleware"]
        end

        subgraph Data["/var/lib/ask-han/ (0700 ask-han:ask-han)"]
            QDB[("ask_han.sqlite3\nWAL, 0600\nquestions, SHA-256 receipts & client_hash")]
            ADB[("ask_han.sqlite3.analytics\nWAL, 0600\nevents, separate HMAC key")]
        end

        subgraph Timers["Local systemd Timers (user ask-han)"]
            Backup["ask-han-backup.timer (02:41)\nsqlite3 .backup + integrity_check -> gzip (14d)"]
            Purge["ask-han-purge.timer (03:17)\npurge --days 30 (answered + ceil analytics)"]
            Mail["ask-han-mail.timer (OFF BY DEFAULT)\nroot:root 0600 mail.env, SMTP/IMAP TLS"]
        end

        Backups[("/var/backups/ask-han/\n0700, gzipped snapshots")]
    end

    Agent -. "discovers URL" .-> Blog
    Agent -- "HTTPS POST /mcp" --> DNS --> FW --> AskSite
    AskSite -- "HTTP 127.0.0.1:8000" --> HTTP
    HTTP --> AnPub
    HTTP -- "WAL R/W" --> QDB
    AnPub -- "fail-open async WAL" --> ADB

    Han -- "ssh -T BatchMode=yes" --> FW --> SSHD --> Sudo --> Owner
    Owner --> AnOwn
    Owner -- "WAL R/W" --> QDB
    AnOwn -- "fail-open async WAL" --> ADB

    Backup --> QDB
    Backup --> ADB
    Backup --> Backups
    Purge --> QDB
    Purge --> ADB
    Mail -. "disabled" .-> QDB
```

---

## Core Architecture Decisions

### 1. Public Streamable HTTP & Shared Caddy TLS

- **Single process on loopback**: `ask-han serve` runs one `uvicorn` worker bound to `127.0.0.1:8000` (`ask-han.service`). Adding workers would duplicate in-memory `_WaitSlots` counters (`ASK_HAN_MAX_WAITERS=50`, `ASK_HAN_MAX_WAITERS_PER_CLIENT=5`) and increase SQLite write contention.
- **Stateless Streamable HTTP**: `build_public_app()` serves `/mcp` with `stateless_http=True` and `host_origin_protection=True`. `ASK_HAN_ALLOWED_HOSTS` must contain the bare public hostname (no scheme or port); loopback hosts are always allowed, and browser `Origin` is restricted to `https://<host>` (plus loopback). Requests with no `Origin` (non-browser agents) pass.
- **Coexistence on an existing droplet**: Use the site-only snippet `deploy/caddy/ask-han.caddy` in `/etc/caddy/conf.d/ask-han.caddy` and `import /etc/caddy/conf.d/*.caddy` from `/etc/caddy/Caddyfile` rather than replacing the host's global Caddyfile. Check the existing global `servers.timeouts` block to ensure no `write` timeout is `< 150s`.
- **Streaming & proxy fidelity**:
  - Caddy sets `flush_interval -1`, omits `encode` (compression buffers SSE progress chunks), sets `response_header_timeout 150s` (`> 120s` max wait), enforces `request_body { max_size 32KB }`, and returns `404` on all non-`/mcp` paths.
  - `ASK_HAN_TRUST_PROXY=1` with `FORWARDED_ALLOW_IPS=127.0.0.1` instructs `server.py` to read the **last** `X-Forwarded-For` entry. Caddy explicitly sets `header_up X-Forwarded-For {remote_host}` and strips `Forwarded` with **no** `trusted_proxies`.
  - **No CDN in front**: placing Cloudflare or another proxy ahead of Caddy collapses all callers onto CDN edge IPs under the single-proxy model, starving legitimate users on the 5/hour per-client cap. Supporting a CDN requires an explicit code change.
- **Bounded waits & durable polling**: `wait_for_answer` waits up to `ASK_HAN_WAIT_SECONDS` (default 50s, hard cap 120s), polls SQLite every `ASK_HAN_POLL_SECONDS` (1s), emits standard MCP `notifications/progress` (`"Waiting for Han to answer..."` and `"Han answered."` when a `progressToken` is supplied), and degrades immediately to `pending` if wait slots are full. Receipts stay valid across timeouts, disconnects, and server restarts; `check_answer(receipt)` is the non-blocking recovery path.

### 2. Private Operator Forced SSH Stdio

- **No public admin endpoint**: Han never exposes owner tools over HTTP. Instead, Han's local MCP client spawns `ssh -T -o BatchMode=yes askowner@<host>`.
- **Privilege & command confinement**:
  - Dedicated locked system account `askowner` with `/bin/sh` (prevents shell profile output from corrupting JSON-RPC stdio).
  - `~askowner/.ssh/authorized_keys` enforces `restrict,command="/usr/bin/sudo -n -u ask-han /opt/ask-han/current/.venv/bin/ask-han --db /var/lib/ask-han/ask_han.sqlite3 owner"` (disables PTY, port/agent/X11 forwarding, and arbitrary commands).
  - `/etc/sudoers.d/ask-han-owner` permits only that exact command as `ask-han` (`NOPASSWD`, `!lecture`). `/opt/ask-han` and `/opt/ask-han/current` stay root-owned and non-writable by non-root users.
- **Owner tool surface (2 tools only)**: `list_questions` and `answer_question` (both accept optional `context`/`run_id` and pass through `Analytics`). `feedback` and `get_more_tools` exist only on the public server.
- **Prompt-injection boundary**: Anonymous questions are attacker-controlled text. `list_questions` tags every row `untrusted_question: true` and both tool descriptions warn the model, but **human per-call approval** (never allowlisting `answer_question`, running in an isolated client session without unapproved shell/file tools) is the actual security control.

### 3. SQLite WAL Storage & Separate Fail-Open Analytics

- **Questions DB (`/var/lib/ask-han/ask_han.sqlite3`)**:
  - Local disk only (never NFS/network FS), created `0600` under `umask 0077` (tightening `-wal`/`-shm`), `PRAGMA journal_mode=WAL`, `busy_timeout=30000`.
  - `create()` uses `BEGIN IMMEDIATE` to serialize global/per-client limit checks and insertion atomically.
  - Receipts are 256-bit `token_urlsafe(32)` bearer tokens stored only as SHA-256 (`receipt_hash`); owner tools never see receipts. Question IDs are random 128-bit hex strings (`secrets.token_hex(16)`). Client IPs are stored only as unsalted SHA-256 (`client_hash`) for rate limiting.
  - `answer()` executes `UPDATE ... WHERE id=? AND answer IS NULL` so the first answer wins atomically.
- **Analytics DB (`/var/lib/ask-han/ask_han.sqlite3.analytics`)**:
  - Separate `0600` SQLite WAL database (`synchronous=NORMAL`, `busy_timeout=5000`) with its own random 256-bit HMAC key stored in `meta`, so analytics hashes (`run_id`, `args_sig`) cannot be joined back to the questions DB.
  - Attached as a FastMCP v3 `Middleware` to both public and owner servers. Uses a bounded queue (`1000` events) drained by one daemon writer thread; **fails open** on queue overflow, write error, or open failure (logs a rate-limited `WARNING` on `ask_han.analytics`, never fails or slows a tool call; flushes on `close()`).
  - Records tool name, timestamp, latency, outcome (`ok`/`empty`/`error`/`cancelled`), `error_class` (never error messages), `is_poll`, hashed `run_id`/`args_sig`, and best-effort sanitized/truncated `context` (300 chars) and `feedback`/`get_more_tools` `description` (1000 chars). Never reads questions, answers, receipts, or client IPs. Supports the 7 SQL metrics in `ANALYTICS.md`.

### 4. Abuse Controls & Residual Risks

Defense in depth across five layers:

1. **DO Cloud Firewall** *(planned)*: allow only TCP `22` (restricted to Han's IP/VPN), `80`, and `443`.
2. **Host `nftables`** (`deploy/nftables-edge.nft`): additive `inet ask_han_edge` table limits new TCP connections on `80`/`443` to `40/s` (burst `80`) per IPv4/IPv6 source and explicitly drops non-loopback traffic to `8000`.
3. **Caddy Edge** (`deploy/caddy/ask-han.caddy`): `/mcp`-only routing (`404` elsewhere), `32KB` body limit (`413`), header/body/idle timeouts, `16KB` max headers, strict hostname matching.
4. **Application Layer** (`ask_han/server.py`, `ask_han/store.py`): Host/Origin DNS-rebinding guard; input validation (`<=2000` char question, `<=10000` char answer, no NUL bytes); transactional caps (`200` global pending, `100/hr` global, `10` pending/client, `5/hr`/client); in-process wait caps (`50` global, `5`/client).
5. **systemd Sandbox** (`deploy/systemd/ask-han.service`): `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `IPAddressDeny=any` + `IPAddressAllow=localhost`, `ReadWritePaths=/var/lib/ask-han`, `MemoryMax=512M`, `TasksMax=256`, `LimitNOFILE=4096`.

**Residual risks**:
- Distributed/rotating IPs can still saturate the global `200`-pending / `100/hr` inbox caps; pending slots free only when answered or purged with `--include-pending`.
- Distro `caddy` lacks an HTTP request-rate-limit plugin (`mholt/caddy-ratelimit` requires `xcaddy` if needed later).
- Any local process on the droplet that can reach `127.0.0.1:8000` can spoof `X-Forwarded-For`; keep untrusted local tenants off the host.

### 5. Retention & Backups

- **Purge** (`deploy/systemd/ask-han-purge.{service,timer}`, daily `03:17` + up to 10m jitter): runs `ask-han --db /var/lib/ask-han/ask_han.sqlite3 purge --days 30`.
  - Deletes **answered** questions older than 30 days (unanswered rows are preserved unless `--include-pending` is added) and runs `PRAGMA wal_checkpoint(TRUNCATE)`.
  - Deletes analytics events older than `math.ceil(days)` whole days (fractional `--days` rounds up, never down to `0`).
- **Backups** (`deploy/systemd/ask-han-backup.{service,timer}`, nightly `02:41` + up to 10m jitter, `deploy/bin/ask-han-backup.sh`):
  - Uses online `sqlite3 ".backup"` (safe under live WAL writers; never `cp`), validates each snapshot with `PRAGMA integrity_check`, gzips to `/var/backups/ask-han/` (`0700`), backs up both questions and `.analytics`, and prunes backups older than `BACKUP_KEEP_DAYS=14`.
  - **Invariant**: `BACKUP_KEEP_DAYS` (14) `<=` purge window (30) so deleted questions do not persist indefinitely in backups.
- **Known limits**: Deleted rows can remain in free SQLite pages until a `VACUUM`; question and analytics retention share one `--days` parameter in the CLI; backups contain plaintext questions and must only be copied off-host to encrypted storage.

### 6. Optional Email Bridge & Stripe Tips (OFF by Default)

Both integrations are implemented and unit-tested, and **remain disabled at launch**:

- **Email bridge (`ask_han/mail.py`, `MAIL.md`)**: OFF because `ask-han-mail.timer` is not enabled and `/etc/ask-han/mail.env` is not created. If enabled later: requires a dedicated mailbox, verified TLS 1.2+ SMTP/IMAP (`CERT_REQUIRED`, `check_hostname`), 128-bit HMAC subject tags + owner `From` check + auto-responder filtering, root-only `0600` `/etc/ask-han/mail.env` (never loaded by `ask-han.service`), and non-overlapping execution (`Type=oneshot` + `OnUnitInactiveSec=2min`). Tradeoff: plaintext questions/answers transit the mail provider.
- **Stripe tip link (`ask_han/payments.py`, `PAYMENTS.md`)**: OFF because `ASK_HAN_TIP_URL` is unset. If enabled later: strict allowlist accepts only `https://buy.stripe.com/<id>` (no query strings, fragments, userinfo, or non-443 ports), returns `tip_url` only when status is `answered`, never gates answers, and stores zero payment data.

### 7. Blog Discovery

- The blog stays on GitHub Pages (`leehanchung.github.io`, no custom `CNAME` today); the droplet hosts only `https://ask.<domain>/mcp`. Never point `ask.<domain>` at GitHub Pages (prevents subdomain takeover).
- `blog/ask-han.md` uses a Liquid gate (`site.ask_han_mcp_url` starting with `https://`) so an unconfigured site renders `"Setup is unavailable"` with zero placeholder URLs. It documents all 6 public tools, polling recovery, agent instructions, analytics disclosure, and no price/SLA (enforced by `blog/test_ask_han_page.py`).
- Publish the blog page (`ask-han/index.md` + `_config.yml`) **only after** live droplet smoke and E2E checks pass.

---

## Release Readiness Checklist

### Local / CI Gates (Implemented in Repo)
- [ ] Unit & integration suite passes: `make check` (`ruff` lint/format + `pytest` across `tests/test_server.py`, `tests/test_analytics.py`, `tests/test_mail.py`, `tests/test_payments.py`).
- [ ] Blog page contract checks pass: `python3 blog/test_ask_han_page.py`.
- [ ] Static deployment template checks pass: `deploy/validate.sh` (bash syntax, systemd unit CLI/env contract, SQLite WAL backup + restore integrity).

### Pre-Launch Droplet Gates (Planned)
- [ ] **DNS & TLS**: `A`/`AAAA` (DNS-only, no CDN) + `CAA` (`letsencrypt.org`) for `ask.<domain>`; Caddy obtains valid cert without disrupting existing sites on the droplet.
- [ ] **Host isolation**: DO Cloud Firewall allows only 22 (restricted), 80, 443; `nft -c -f deploy/nftables-edge.nft` passes and loads cleanly; `ss -ltnp` confirms `:8000` binds `127.0.0.1` only.
- [ ] **Runtime & secrets**: `/opt/ask-han/current` root-owned; `ask-han.env` (`0640 root:ask-han`) sets exact `ASK_HAN_ALLOWED_HOSTS` and `ASK_HAN_TRUST_PROXY=1`; `ASK_HAN_TIP_URL` unset; `ask-han-mail.timer` disabled; no `/etc/ask-han/mail.env`.
- [ ] **Outside-in smoke**: `deploy/smoke-outside.sh ask.<domain>` passes all 8 checks (DNS/TLS, HTTP->HTTPS, `/` 404, MCP `initialize`, 32 KB -> 413, forged `Host`, port 8000 closed, spoofed `XFF`).
- [ ] **End-to-end & IP limit proof**: Submit a real question via MCP, inspect/answer via `ssh -T askowner@ask.<domain>` with human approval, retrieve via `wait_for_answer`/`check_answer`, verify 6th question/hour from IP A hits `rate_limited` while IP B succeeds, then clean up test rows.
- [ ] **Backup, restore & purge drill**: Run `ask-han-backup.service`, restore both `.sqlite3.gz` files into a temp dir and verify `PRAGMA integrity_check = ok`, enable `ask-han-backup.timer` and `ask-han-purge.timer`, confirm `ask-han-purge.service` runs cleanly.
- [ ] **Rollback rehearsal**: Confirm `/opt/ask-han/current/deploy/bin/ask-han-release.sh rollback` restores the prior release and passes loopback health checks in seconds.
- [ ] **Publish discovery**: Only after all gates pass, copy `blog/ask-han.md` to `ask-han/index.md` in `leehanchung.github.io`, set `ask_han_mcp_url`, verify `bundle exec jekyll build`, and deploy blog.

---

## Monitoring & Operational Signals

| Signal | Mechanism | Status | What to Watch / Action |
| --- | --- | --- | --- |
| **Service health & restarts** | `systemctl status ask-han`, `journalctl -u ask-han` | Actual (host) | Unexpected restarts, OOM (`MemoryMax=512M`), uncaught errors |
| **Analytics drops** | `journalctl -u ask-han \| grep "analytics"` (`ask_han.analytics` `WARNING`) | Actual (host) | Non-zero `analytics dropped` or `analytics disabled` -> check disk/locks/load |
| **Edge traffic & errors** | `/var/log/caddy/ask-han.access.log` (50 MiB × 7d roll) | Actual (host) | Spikes in `413`, `421`/`403` (Host/Origin mismatch), `502`/`504` (backend down/timeout) |
| **Edge flood drops** | `nft list table inet ask_han_edge` | Actual (host) | Sustained counter growth -> identify source IPs, tighten firewall or add `xcaddy` ratelimit |
| **Queue depth & disk** | `sqlite3 -readonly /var/lib/ask-han/ask_han.sqlite3 "SELECT count(*) FROM questions WHERE answer IS NULL"`, `ls -lh /var/lib/ask-han/` | Actual (host) | Pending approaching `200` (inbox DoS) or oversized `-wal` file |
| **Timers** | `systemctl list-timers 'ask-han*'` | Actual (host) | Missed nightly backup or daily purge runs |
| **Agent UX metrics** | 7 SQL queries in `ANALYTICS.md` against `ask_han.sqlite3.analytics` | Actual (host) | Elevated error/empty/retry rates, gap requests, feedback |
| **External uptime & TLS** | Synthetic HTTPS `POST /mcp` (`initialize`) every 1–5 min + cert expiry check | **Planned** | Page/notify Han on consecutive failures or cert `< 14d` |
| **Failure alerting** | systemd `OnFailure=` webhook/mail alert + disk threshold alert | **Planned** | Immediate notification on unit crash or backup failure |

---

## Rollback & Failure Recovery

### Atomic Release & Code Rollback
- **Layout & Deploy**: Use `deploy/bin/ask-han-release.sh deploy <source-dir> [release-id]` to stage an immutable release under `/opt/ask-han/releases/<release-id>/`, build its `.venv` with `uv sync --frozen --no-dev --no-python-downloads --python /usr/bin/python3`, enforce `0755`/`0644` permissions, verify the `ask-han` CLI, atomically repoint `/opt/ask-han/current` (recording `/opt/ask-han/previous`), sync core systemd units, restart `ask-han.service`, and probe loopback `/mcp` health (auto-rolling back to the prior release and preserving the prior known-good `previous` pointer on failure). All systemd units, `sudoers`, and `authorized_keys` target `/opt/ask-han/current`.
- **Rollback & Lifecycle**: Run `/opt/ask-han/current/deploy/bin/ask-han-release.sh rollback` (restores `/opt/ask-han/previous` only—never falls back to the newest directory—or fails safely if no prior known-good pointer exists) or `rollback <release-id>` (from `status`), then verify with `deploy/smoke-outside.sh`. Use `prune --keep N` to clean older releases while preserving `current` and `previous`.
- **Schema rule**: Keep SQLite schema changes strictly additive/backward-compatible so rolling back code never requires downgrading the database.

### Caddy Isolation & Emergency Kill Switch
- Always validate before reloading: `caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy`.
- To disable `ask_han` immediately without touching other sites on the droplet: move `/etc/caddy/conf.d/ask-han.caddy` aside and `systemctl reload caddy` (or `systemctl stop ask-han`).

### Failure Modes & Recovery Procedures

| Failure Mode | Impact | Recovery |
| --- | --- | --- |
| **Process crash / OOM** | Brief `/mcp` `502`; active `wait_for_answer` calls drop | systemd restarts in 3s (`Restart=on-failure`). Receipts remain durable; clients recover via `check_answer(receipt)`. Inspect `journalctl -u ask-han`. |
| **Wait timeout / client disconnect** | Caller misses progress or answer response | No data loss. Client retries `check_answer(receipt)` or `wait_for_answer(receipt)`. |
| **SQLite corruption or accidental delete** | Errors on `/mcp` and `owner` | **RPO**: up to 24h (nightly backup). **RTO**: ~5 min. Stop `ask-han` (and mail timer if enabled); move broken DB + `-wal`/`-shm` aside; `gunzip -c /var/backups/ask-han/questions-<latest>.sqlite3.gz > /var/lib/ask-han/ask_han.sqlite3` (repeat for `.analytics` if needed); remove stale `-wal`/`-shm`; `chown ask-han:ask-han` + `chmod 600`; verify `PRAGMA integrity_check`; start `ask-han`. |
| **Analytics DB failure / queue full** | Analytics rows dropped; MCP tools unaffected | Middleware fails open automatically. Fix disk/permissions, restart `ask-han` if disabled; worst case rotate/remove `.analytics` (recreated cleanly on restart). |
| **Disk full / WAL growth** | SQLite writes fail | Free space, prune old backups/logs, run `ask-han purge --days N` (triggers `PRAGMA wal_checkpoint(TRUNCATE)`), and `VACUUM` during a brief stop if needed. |
| **Inbox DoS (global 200 pending full)** | Legitimate callers get `rate_limited` | Check `nft` & Caddy logs, block abusive IPs at firewall, inspect pending rows via `list_questions` or `sqlite3`, remove spam rows (or `purge --include-pending`), and review rate caps. |
| **Host/Origin or proxy misconfig** | Public `/mcp` returns `403`/`421` or all users share one 5/hr cap | Verify Caddy site hostname matches `ASK_HAN_ALLOWED_HOSTS` exactly, `ASK_HAN_TRUST_PROXY=1`, `FORWARDED_ALLOW_IPS=127.0.0.1`, `header_up X-Forwarded-For {remote_host}`, and no CDN sits in front. |
| **SSH owner lockout** | Han cannot answer via stdio | Log in via normal admin SSH (not `askowner`), check `/etc/sudoers.d/ask-han-owner` (`visudo -cf`), `~askowner/.ssh/authorized_keys` perms (`0700`/`0600`), and `sshd` `AllowUsers`/`AllowGroups`. |
