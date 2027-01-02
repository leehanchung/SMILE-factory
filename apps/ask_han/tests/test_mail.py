from email.message import EmailMessage
from typing import ClassVar

import pytest

from ask_han import mail
from ask_han.store import Store as RealStore

SECRET = "s" * 40
CFG = mail.MailConfig(
    owner="Owner <owner@example.com>",
    secret=SECRET,
    mailbox_user="bot@example.com",
    mailbox_password="pw",
    smtp_host="smtp",
    imap_host="imap",
)


class Store:
    def __init__(self, pending):
        self.pending, self.sent, self.answers = pending, [], {}

    def pending_mail(self):
        return [p for p in self.pending if p[0] not in self.sent]

    def mark_sent(self, id):
        self.sent.append(id)

    def answer(self, id, answer):
        if id in self.answers:
            return False
        self.answers[id] = answer
        return True


class FakeSMTP:
    outbox: ClassVar[list] = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, u, p):
        pass

    def send_message(self, m):
        FakeSMTP.outbox.append(m)


class FakeIMAP:
    messages: ClassVar[dict] = {}
    seen: ClassVar[set] = set()

    def __init__(self, *a, **k):
        pass

    def login(self, u, p):
        pass

    def select(self, b):
        pass

    def logout(self):
        pass

    def search(self, c, q):
        return "OK", [b" ".join(str(k).encode() for k in self.messages if k not in self.seen)]

    def fetch(self, num, what):
        raw = self.messages[int(num)]
        if "SIZE" in what:
            return "OK", [b"1 (RFC822.SIZE %d)" % len(raw)]
        return "OK", [(b"1", raw), b")"]

    def store(self, num, op, flag):
        self.seen.add(int(num))


def reply(qid, body, sender="owner@example.com", tag=None):
    m = EmailMessage()
    m["From"] = sender
    m["Subject"] = "Re: " + (tag or mail.make_tag(SECRET, qid)) + " Question"
    m.set_content(body)
    return m.as_bytes()


@pytest.fixture(autouse=True)
def reset():
    FakeSMTP.outbox = []
    FakeIMAP.messages, FakeIMAP.seen = {}, set()


def run(store):
    return mail.run_once(store, CFG, smtp_factory=FakeSMTP, imap_factory=FakeIMAP)


def test_send_marks_and_tags():
    s = Store([("q1", "What now?")])
    assert run(s)["sent"] == 1 and s.sent == ["q1"]
    m = FakeSMTP.outbox[0]
    assert mail.parse_tag(SECRET, m["Subject"]) == "q1"
    assert m["To"] == CFG.owner


def test_valid_reply_answers_and_strips_quotes():
    FakeIMAP.messages[1] = reply("q1", "Do X.\n\nOn Mon, A wrote:\n> secret quoted\n-- \nsig")
    s = Store([])
    assert run(s)["answered"] == 1
    assert s.answers == {"q1": "Do X."}


def test_first_reply_wins():
    FakeIMAP.messages[1] = reply("q1", "first")
    FakeIMAP.messages[2] = reply("q1", "second")
    s = Store([])
    run(s)
    assert s.answers == {"q1": "first"}


def test_rejects_wrong_sender_and_forged_token():
    FakeIMAP.messages[1] = reply("q1", "evil", sender="x@evil.com")
    FakeIMAP.messages[2] = reply("q1", "evil", tag="[ask-han:cTE." + "0" * 32 + "]")
    s = Store([])
    r = run(s)
    assert s.answers == {} and r["ignored"] == 2 and FakeIMAP.seen == {1, 2}


def test_junk_does_not_starve_valid_reply():
    n = mail.MAX_MESSAGES_PER_RUN
    for i in range(1, n + 1):
        FakeIMAP.messages[i] = reply("q1", "junk", sender="x@evil.com")
    FakeIMAP.messages[n + 1] = reply("q1", "real")
    s = Store([])
    run(s)
    assert s.answers == {}
    assert run(s)["answered"] == 1 and s.answers == {"q1": "real"}


@pytest.mark.parametrize(
    "hdr",
    [("Auto-Submitted", "auto-replied"), ("X-Autoreply", "yes"), ("Precedence", "auto_reply")],
)
def test_automatic_replies_ignored(hdr):
    m = EmailMessage()
    m["From"] = "owner@example.com"
    m["Subject"] = "Re: " + mail.make_tag(SECRET, "q1")
    m[hdr[0]] = hdr[1]
    m.set_content("I am on vacation")
    FakeIMAP.messages[1] = m.as_bytes()
    s = Store([])
    assert run(s)["ignored"] == 1 and s.answers == {}


def test_exchange_suppress_header_on_normal_reply_is_accepted():
    m = EmailMessage()
    m["From"] = "owner@example.com"
    m["Subject"] = "Re: " + mail.make_tag(SECRET, "q1")
    m["X-Auto-Response-Suppress"] = "DR, RN, NRN, OOF, AutoReply"
    m.set_content("Do Y.")
    FakeIMAP.messages[1] = m.as_bytes()
    s = Store([])
    assert run(s)["answered"] == 1 and s.answers == {"q1": "Do Y."}


def test_exchange_out_of_office_with_suppress_header_still_ignored():
    m = EmailMessage()
    m["From"] = "owner@example.com"
    m["Subject"] = "Automatic reply: " + mail.make_tag(SECRET, "q1")
    m["X-Auto-Response-Suppress"] = "All"
    m["Auto-Submitted"] = "auto-replied"
    m.set_content("away")
    FakeIMAP.messages[1] = m.as_bytes()
    s = Store([])
    assert run(s)["ignored"] == 1 and s.answers == {}


def test_automatic_subject_ignored():
    m = EmailMessage()
    m["From"] = "owner@example.com"
    m["Subject"] = "Automatic reply: " + mail.make_tag(SECRET, "q1")
    m.set_content("away")
    FakeIMAP.messages[1] = m.as_bytes()
    s = Store([])
    assert run(s)["ignored"] == 1 and s.answers == {}


def test_smtp_failure_does_not_block_inbound_replies():
    class BrokenSMTP(FakeSMTP):
        def __enter__(self):
            raise OSError("smtp down")

    FakeIMAP.messages[1] = reply("q1", "still works")
    s = Store([("q2", "pending?")])
    with pytest.raises(OSError):
        mail.run_once(s, CFG, smtp_factory=BrokenSMTP, imap_factory=FakeIMAP)
    assert s.answers == {"q1": "still works"} and s.sent == []


def test_unparseable_mime_is_quarantined_and_does_not_block_valid_reply(monkeypatch):
    real = mail.email.message_from_bytes

    def boom(raw, *a, **k):
        if b"BOOM" in raw:
            raise RecursionError
        return real(raw, *a, **k)

    monkeypatch.setattr(mail.email, "message_from_bytes", boom)
    FakeIMAP.messages[1] = reply("q1", "BOOM")
    FakeIMAP.messages[2] = reply("q2", "fine")
    s = Store([])
    r = run(s)
    assert r["ignored"] == 1 and r["answered"] == 1
    assert s.answers == {"q2": "fine"} and FakeIMAP.seen == {1, 2}


def test_hex128_id_roundtrip():
    qid = "0123456789abcdef" * 2
    assert mail.parse_tag(SECRET, mail.make_tag(SECRET, qid)) == qid


def test_tls_context_verifies():
    import ssl

    ctx = mail._tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_smtp_and_imap_get_verified_context():
    import ssl

    seen = {}

    class S(FakeSMTP):
        def __init__(self, *a, **k):
            seen["smtp"] = k.get("context")

    class Imap(FakeIMAP):
        def __init__(self, *a, **k):
            seen["imap"] = k.get("ssl_context")

    mail.run_once(Store([("q1", "?")]), CFG, smtp_factory=S, imap_factory=Imap)
    for ctx in seen.values():
        assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_config_validation():
    bad = mail.MailConfig(owner="nope", secret=SECRET, mailbox_user="u")
    with pytest.raises(mail.ConfigError):
        bad.validate()
    with pytest.raises(mail.ConfigError):
        mail.MailConfig.from_env({})


def test_reply_via_fake_mail_answers_real_store_and_tip_url(tmp_path, monkeypatch):
    """End to end: real Store -> mailed question -> owner reply -> receipt answered + tip_url."""
    from ask_han import server

    monkeypatch.setenv("ASK_HAN_TIP_URL", "https://buy.stripe.com/test_abc123")
    store = RealStore(tmp_path / "q.sqlite3")
    receipt = store.create("Should I ship it?", "client-1")

    # real pending_mail/mark_sent
    assert run(store)["sent"] == 1
    assert store.pending_mail() == []
    qid = mail.parse_tag(SECRET, FakeSMTP.outbox[0]["Subject"])
    assert qid is not None
    assert server._result(store.get_by_receipt(receipt)) == {"status": "pending", "note": server.PENDING_NOTE}

    FakeIMAP.messages[1] = reply(qid, "Yes, ship it.\n\nOn Mon, Bot wrote:\n> Should I ship it?")
    FakeIMAP.messages[2] = reply(qid, "second reply loses")
    assert run(store) == {"sent": 0, "answered": 1, "ignored": 1}

    assert server._result(store.get_by_receipt(receipt)) == {
        "status": "answered",
        "answer": "Yes, ship it.",
        "tip_url": "https://buy.stripe.com/test_abc123",
    }


def test_strip_reply_variants():
    assert mail.strip_reply("Yes\n\nFrom: a@b.c\nSent: x") == "Yes"
    assert mail.strip_reply("Yes\nSent from my iPhone") == "Yes"
    assert mail.strip_reply("Yes\n-----Original Message-----\nq") == "Yes"
