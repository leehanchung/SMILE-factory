# Email bridge

`ask_han/mail.py` emails each pending question to the owner and ingests the owner's reply as the answer. Stdlib only: SMTP and IMAP over TLS with explicit certificate and hostname verification (`CERT_REQUIRED`, `check_hostname`, TLS 1.2+); there is no insecure fallback. Schedule `uv run ask-han mail-once` externally (cron/launchd/Modal schedule, every 1–5 minutes). Each run calls `run_once(store)`.

**Run exactly one scheduler, and never let runs overlap.** `run_once` has no lock: two concurrent runs can send the same question twice or race on the mailbox. Use a single cron/launchd/Modal schedule whose next run starts only after the previous one exits (for example `flock -n /tmp/ask-han-mail.lock uv run ask-han mail-once`, or Modal `max_containers=1`). Every network call has a 30 s timeout, so a run is bounded.

## Dedicated mailbox setup

1. Create a **dedicated** mailbox (not the owner's personal one) with an app password and IMAP enabled. The bridge reads every UNSEEN message in INBOX, so anything else in it is exposed to the process.
2. Set env vars: `ASK_HAN_MAIL_OWNER` (owner address, required), `ASK_HAN_MAIL_SECRET` (at least 32 random chars, e.g. `openssl rand -hex 32`), `ASK_HAN_MAIL_USER`, `ASK_HAN_MAIL_PASSWORD`, `ASK_HAN_SMTP_HOST`, `ASK_HAN_IMAP_HOST`. Optional: `ASK_HAN_SMTP_PORT` (465 implicit TLS by default; other ports use STARTTLS), `ASK_HAN_IMAP_PORT` (993), `ASK_HAN_MAIL_FROM`.
3. Keep the secret out of git. Rotating it invalidates outstanding tokens, so those questions need re-sending.

## How it works

- Out: `store.pending_mail()` gives one email per question, subject `[ask-han:<ref>.<token>] Question for you`. `store.mark_sent(id)` is called only after SMTP accepts the message.
- Token: first 128 bits of HMAC-SHA256(secret, id), compared in constant time. `<ref>` is the base64url of the opaque id, visible only to the owner.
- In: UNSEEN messages are fetched with `BODY.PEEK`. A message is accepted only if the From address equals the owner **and** the subject token verifies. Accepted mails are marked `\Seen`. Rejected mail (wrong sender, bad token, oversize, or automatic) is also marked `\Seen` so it cannot fill the 50-message window and starve valid replies behind it; it is never logged or echoed. Messages whose fetch fails are left unseen and retried.
- Automatic replies are never answers: mail with `Auto-Submitted` other than `no`, `X-Autoreply`/`X-Autorespond`, `Precedence: auto_reply|bulk|junk|list`, or an "Automatic reply"/"Out of office" subject (vacation responders) is ignored. `X-Auto-Response-Suppress` alone is not a signal (Exchange/Outlook add it to normal mail).
- Cleaning: first `text/plain` part only (no HTML, no attachments). Text is cut at quoted lines (`>`), `On … wrote:`, `Original Message`, `From:` headers, `-- ` signature delimiters and "Sent from my…", and capped at 4000 chars. Empty results are ignored.
- `store.answer(id, text)` must be atomic. The first reply wins and later ones are ignored.

## Limits

- The From header is forgeable, so the secret token is the real authentication. Anyone who sees the subject (the mail provider, anyone the owner forwards to) can answer. Prefer a provider that enforces DMARC.
- Questions and answers sit in mail providers in plaintext. Do not ask for secrets.
- At most 50 messages per run and 256 KiB per message. Larger mails are ignored. Because rejected mail is marked seen, a backlog drains 50 per run.
- Question ids are opaque; 128-bit hex ids (32 chars) are supported.
- Stripping is heuristic. Unusual clients may leave quoted text or a signature in the answer, so reply above the quote.
- A failed send is retried next run because the question stays pending. Delivery is confirmed only up to SMTP acceptance.
- Editing the subject token breaks the reply.
