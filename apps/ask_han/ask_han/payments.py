"""Optional post-answer tip link (Stripe hosted Payment Link).

The link comes only from ASK_HAN_TIP_URL. Anything missing or invalid disables
tipping (returns None). No customer data is read, built into, or sent to Stripe.
"""

from __future__ import annotations

import os
import re
from urllib.parse import urlsplit

TIP_URL_ENV = "ASK_HAN_TIP_URL"
_HOST = "buy.stripe.com"
# Payment Link paths look like /abc123 or /test_abc123 (optionally /<locale>/...).
_PATH_RE = re.compile(r"^/[A-Za-z0-9_]+(/[A-Za-z0-9_]+)?$")


def validate_tip_url(raw: str | None) -> str | None:
    """Return the cleaned URL if it is a safe buy.stripe.com link, else None."""
    if not raw:
        return None
    url = raw.strip()
    if not url.isascii() or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or parts.hostname != _HOST:
        return None
    if parts.username or parts.password or port not in (None, 443):
        return None
    # No query/fragment: blocks prefilled_email and other personal data.
    if parts.query or parts.fragment or "?" in url or "#" in url:
        return None
    if not _PATH_RE.match(parts.path):
        return None
    return f"https://{_HOST}{parts.path}"


def tip_url() -> str | None:
    """Tip link from ASK_HAN_TIP_URL, or None when unset/invalid (disabled)."""
    return validate_tip_url(os.environ.get(TIP_URL_ENV))
