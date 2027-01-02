"""Email bridge: mail questions to the owner, accept answers by reply.

Stdlib only (smtplib/imaplib over TLS). Run via ``ask-han mail-once`` on a
schedule; each call is one bounded send+receive pass.

Trust model: a reply counts only if (1) the subject carries a valid per-question
HMAC token derived from a secret that never leaves the server, and (2) the
From address equals the configured owner. See MAIL.md.
"""

from __future__ import annotations

import base64
import binascii
import email
import email.policy
import hashlib
import hmac
import imaplib
import logging
import os
import re
import smtplib
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Protocol

log = logging.getLogger("ask_han.mail")

MAX_MESSAGE_BYTES = 256 * 1024
MAX_ANSWER_CHARS = 4000
MAX_QUESTION_CHARS = 8000
MAX_MESSAGES_PER_RUN = 50
MIN_SECRET_LEN = 32
TOKEN_RE = re.compile(r"\[ask-han:([A-Za-z0-9_-]{1,256})\.([0-9a-f]{32})\]")


def _tls_context() -> ssl.SSLContext:
    """Verified TLS: CA chain and hostname are checked; never relaxed."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def _is_automatic(msg: email.message.Message) -> bool:
    """Vacation/auto-responder or bulk mail: never treat as the owner's advice."""
    auto = str(msg.get("Auto-Submitted", "no")).strip().lower()
    if auto != "no":
        return True
    # X-Auto-Response-Suppress is deliberately NOT a signal: Exchange/Outlook add it
    # to ordinary user-written mail. Real Exchange auto-replies are still caught by
    # Auto-Submitted, Precedence or the "Automatic reply" subject below.
    if msg.get("X-Autoreply") or msg.get("X-Autorespond"):
        return True
    if str(msg.get("Precedence", "")).strip().lower() in {"auto_reply", "bulk", "junk", "list"}:
        return True
    subject = str(msg.get("Subject", "")).lower()
    subject = re.sub(r"^(re|aw|fwd?):\s*", "", subject.strip())
    return subject.startswith(("automatic reply", "auto-reply", "autoreply", "out of office"))


class MailStore(Protocol):
    def pending_mail(self) -> list[tuple[str, str]]: ...
    def mark_sent(self, id: str) -> None: ...
    def answer(self, id: str, answer: str) -> bool: ...


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class MailConfig:
    owner: str
    secret: str
    mailbox_user: str
    mailbox_password: str = ""
    smtp_host: str = ""
    # 465 = implicit TLS; other ports use STARTTLS
    smtp_port: int = 465
    imap_host: str = ""
    imap_port: int = 993
    from_addr: str = ""

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> MailConfig:
        e = os.environ if env is None else env

        def need(k: str) -> str:
            v = e.get(k, "").strip()
            if not v:
                raise ConfigError(f"missing required env var {k}")
            return v

        user = need("ASK_HAN_MAIL_USER")
        return cls(
            owner=need("ASK_HAN_MAIL_OWNER"),
            secret=need("ASK_HAN_MAIL_SECRET"),
            mailbox_user=user,
            mailbox_password=need("ASK_HAN_MAIL_PASSWORD"),
            smtp_host=need("ASK_HAN_SMTP_HOST"),
            smtp_port=int(e.get("ASK_HAN_SMTP_PORT", "465")),
            imap_host=need("ASK_HAN_IMAP_HOST"),
            imap_port=int(e.get("ASK_HAN_IMAP_PORT", "993")),
            from_addr=e.get("ASK_HAN_MAIL_FROM", "").strip() or user,
        )

    def validate(self) -> None:
        if "@" not in parseaddr(self.owner)[1]:
            raise ConfigError("owner address is not a valid email address")
        if len(self.secret) < MIN_SECRET_LEN:
            raise ConfigError(f"secret must be at least {MIN_SECRET_LEN} characters")


# --- tokens -----------------------------------------------------------------


def _mac(secret: str, qid: str) -> str:
    d = hmac.new(secret.encode(), b"ask-han-v1:" + qid.encode(), hashlib.sha256)
    return d.hexdigest()[:32]


def make_tag(secret: str, qid: str) -> str:
    ref = base64.urlsafe_b64encode(qid.encode()).decode().rstrip("=")
    return f"[ask-han:{ref}.{_mac(secret, qid)}]"


def parse_tag(secret: str, subject: str) -> str | None:
    """Return the question id if the subject holds a valid token, else None."""
    for m in TOKEN_RE.finditer(subject or ""):
        ref, mac = m.groups()
        try:
            qid = base64.urlsafe_b64decode(ref + "=" * (-len(ref) % 4)).decode()
        except (binascii.Error, UnicodeDecodeError):
            continue
        if hmac.compare_digest(mac, _mac(secret, qid)):
            return qid
    return None


# --- reply cleaning ---------------------------------------------------------

_QUOTE_STARTS = (
    re.compile(r"^On .{0,300}wrote:\s*$", re.IGNORECASE),
    re.compile(r"^-{2,}\s*(Original Message|Forwarded message)\s*-{2,}", re.IGNORECASE),
    re.compile(r"^_{5,}\s*$"),
    re.compile(r"^(From|De|Von):\s.+"),
    re.compile(r"^\s*Sent from my ", re.IGNORECASE),
    re.compile(r"^\s*Get Outlook for ", re.IGNORECASE),
    # signature delimiter
    re.compile(r"^-- ?$"),
)


def strip_reply(text: str) -> str:
    """Keep only the new text: drop quoted history, signature and trailers."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    for i, line in enumerate(lines):
        if line.startswith(">") or any(p.match(line) for p in _QUOTE_STARTS):
            break
        # "On <date> <name>\n<email> wrote:" wrapped across two lines
        if line.startswith("On ") and i + 1 < len(lines) and lines[i + 1].rstrip().endswith("wrote:"):
            break
        out.append(line)
    return "\n".join(out).strip()[:MAX_ANSWER_CHARS]


def _decode(part: email.message.Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    return payload.decode(part.get_content_charset() or "utf-8", errors="replace")


def _plain_body(msg: email.message.Message) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                return _decode(part)
        return ""
    return _decode(msg) if msg.get_content_type() == "text/plain" else ""


# --- send / receive ---------------------------------------------------------


def _send(cfg: MailConfig, smtp_factory: Callable, items: list[tuple[str, str]], store: MailStore) -> int:
    if not items:
        return 0
    ctx = _tls_context()
    sent = 0
    implicit = cfg.smtp_port == 465
    if implicit:
        smtp = smtp_factory(cfg.smtp_host, cfg.smtp_port, context=ctx, timeout=30)
    else:
        smtp = smtp_factory(cfg.smtp_host, cfg.smtp_port, timeout=30)
    with smtp:
        if not implicit:
            smtp.starttls(context=ctx)
        smtp.login(cfg.mailbox_user, cfg.mailbox_password)
        for qid, question in items:
            msg = EmailMessage()
            msg["From"] = cfg.from_addr
            msg["To"] = cfg.owner
            msg["Subject"] = f"{make_tag(cfg.secret, qid)} Question for you"
            msg["Auto-Submitted"] = "auto-generated"
            msg.set_content(
                question[:MAX_QUESTION_CHARS]
                + "\n\n---\nReply to this email with your answer above any quoted text."
                " Keep the subject line unchanged. Only the first reply counts."
            )
            try:
                smtp.send_message(msg)
            except smtplib.SMTPException as exc:
                log.warning("send failed for one question: %s", type(exc).__name__)
                continue
            store.mark_sent(qid)
            sent += 1
    return sent


def _receive(cfg: MailConfig, imap_factory: Callable, store: MailStore) -> tuple[int, int]:
    """Return (answered, ignored)."""
    answered = ignored = 0
    imap = imap_factory(cfg.imap_host, cfg.imap_port, ssl_context=_tls_context(), timeout=30)
    try:
        imap.login(cfg.mailbox_user, cfg.mailbox_password)
        imap.select("INBOX")
        typ, data = imap.search(None, "UNSEEN")
        if typ != "OK" or not data or not data[0]:
            return 0, 0
        owner = parseaddr(cfg.owner)[1].lower()
        for num in data[0].split()[:MAX_MESSAGES_PER_RUN]:
            typ, meta = imap.fetch(num, "(RFC822.SIZE)")
            blob = b" ".join(x if isinstance(x, bytes) else x[0] for x in meta or [])
            m = re.search(rb"RFC822\.SIZE (\d+)", blob)
            if typ != "OK" or not m:
                # transient fetch problem: retry next run
                ignored += 1
                continue
            if int(m.group(1)) > MAX_MESSAGE_BYTES:
                ignored += 1
                imap.store(num, "+FLAGS", "\\Seen")
                continue
            # PEEK: does not set \Seen
            typ, parts = imap.fetch(num, "(BODY.PEEK[])")
            raw = next((p[1] for p in parts or [] if isinstance(p, tuple)), None)
            if typ != "OK" or raw is None:
                ignored += 1
                continue
            try:
                msg = email.message_from_bytes(raw, policy=email.policy.default)
                sender = parseaddr(str(msg.get("From", "")))[1].lower()
                qid = parse_tag(cfg.secret, str(msg.get("Subject", "")))
                automatic = _is_automatic(msg)
            except Exception as exc:  # noqa: BLE001 - hostile MIME must not wedge the run
                log.warning("unparseable message quarantined: %s", type(exc).__name__)
                ignored += 1
                imap.store(num, "+FLAGS", "\\Seen")
                continue
            if sender != owner or qid is None or automatic:
                # Mark seen so junk cannot occupy the per-run window forever and
                # starve valid replies behind it. Never logged or echoed.
                ignored += 1
                imap.store(num, "+FLAGS", "\\Seen")
                continue
            try:
                text = strip_reply(_plain_body(msg))
            except Exception as exc:  # noqa: BLE001 - see above
                log.warning("unreadable body quarantined: %s", type(exc).__name__)
                ignored += 1
                imap.store(num, "+FLAGS", "\\Seen")
                continue
            if text:
                if store.answer(qid, text):
                    answered += 1
                else:
                    ignored += 1
            imap.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            imap.logout()
        except Exception as exc:  # noqa: BLE001 - best-effort close
            log.debug("imap logout failed: %s", type(exc).__name__)
    return answered, ignored


def run_once(
    store: MailStore,
    config: MailConfig | None = None,
    *,
    smtp_factory: Callable = smtplib.SMTP_SSL,
    imap_factory: Callable = imaplib.IMAP4_SSL,
) -> dict[str, int]:
    """One pass: mail out pending questions, then ingest owner replies."""
    cfg = config or MailConfig.from_env()
    cfg.validate()
    if cfg.smtp_port != 465 and smtp_factory is smtplib.SMTP_SSL:
        smtp_factory = smtplib.SMTP
    send_error: Exception | None = None
    sent = 0
    try:
        sent = _send(cfg, smtp_factory, store.pending_mail(), store)
    except Exception as exc:  # noqa: BLE001 - inbound must still run; re-raised below
        log.warning("outbound mail failed: %s", type(exc).__name__)
        send_error = exc
    answered, ignored = _receive(cfg, imap_factory, store)
    if send_error is not None:
        raise send_error
    return {"sent": sent, "answered": answered, "ignored": ignored}
