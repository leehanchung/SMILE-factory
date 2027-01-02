import importlib.util
import os
import pathlib
import unittest
from unittest import mock

_p = pathlib.Path(__file__).resolve().parents[1] / "ask_han" / "payments.py"
_spec = importlib.util.spec_from_file_location("ask_han_payments", _p)
payments = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(payments)

GOOD = "https://buy.stripe.com/test_abc123"


def _tip(value):
    env = {} if value is None else {"ASK_HAN_TIP_URL": value}
    with mock.patch.dict(os.environ, env, clear=True):
        return payments.tip_url()


class TipUrlTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(_tip(GOOD), GOOD)
        self.assertEqual(_tip(f"  {GOOD}\n"), GOOD)
        self.assertEqual(_tip("https://buy.stripe.com:443/abc"), "https://buy.stripe.com/abc")

    def test_host_case_normalized(self):
        self.assertEqual(_tip("https://BUY.STRIPE.COM/abc"), "https://buy.stripe.com/abc")

    def test_disabled_when_missing_or_empty(self):
        self.assertIsNone(_tip(None))
        self.assertIsNone(_tip(""))
        self.assertIsNone(_tip("   "))

    def test_rejects_invalid(self):
        bad = [
            "http://buy.stripe.com/abc",
            "https://stripe.com/abc",
            "https://buy.stripe.com.evil.com/abc",
            "https://evil.com/buy.stripe.com/abc",
            "https://user@buy.stripe.com/abc",
            "https://buy.stripe.com@evil.com/abc",
            "https://buy.stripe.com:8443/abc",
            "https://buy.stripe.com/",
            "https://buy.stripe.com",
            "https://buy.stripe.com/abc?prefilled_email=a@b.com",
            "https://buy.stripe.com/abc#x",
            "https://buy.stripe.com/a b",
            "https://buy.stripe.com/../x",
            "javascript:alert(1)",
            "https://buy.stripe.com/abc\nX: y",
            "https://buy.stripe.com/abс",
        ]
        for u in bad:
            with self.subTest(u=u):
                self.assertIsNone(_tip(u))


if __name__ == "__main__":
    unittest.main()
