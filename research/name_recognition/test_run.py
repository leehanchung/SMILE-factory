"""Offline tests for run.py. No network: every HTTP call is a mock."""

import contextlib
import io
import json
import tempfile
import unittest
import urllib.request
from collections import Counter
from pathlib import Path

import run

KEY = "sk-test-SECRET-123"


def ok_post(calls=None, fail_at=None, echo_key=False):
    def fake(req):
        calls.append(req)
        if fail_at is not None and len(calls) == fail_at:
            return 500, '{"error": {"message": "boom"}}'
        text = req["body"].get("input") or "x"
        return 200, json.dumps(
            {
                "id": f"r{len(calls)}",
                "echo": KEY if echo_key else text,
                "usage": {"total_tokens": 7},
            }
        )

    return fake


class RunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = self._tmp.name

    def go(self, *extra, provider="openai", model="m-1", env=None, post_fn=None):
        argv = ["--provider", provider, "--model", model, "--log-dir", self.dir, *extra]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = run.main(argv, env={} if env is None else env, post_fn=post_fn)
        return rc, out.getvalue(), err.getvalue()

    def records(self, provider="openai", model="m-1"):
        p = run.log_path(self.dir, provider, model)
        return [json.loads(line) for line in p.read_text().splitlines()]

    def test_plan_is_balanced_seeded_and_shuffled(self):
        a, b = run.plan(), run.plan()
        self.assertEqual(a, b)
        self.assertEqual(len(a), 20)
        self.assertEqual(Counter(t["prompt"] for t in a), {p: 10 for p in run.PROMPTS})
        self.assertEqual([t["index"] for t in a], list(range(20)))
        self.assertNotEqual(
            [t["trial_id"] for t in a], sorted(t["trial_id"] for t in a)
        )
        self.assertNotEqual(
            [t["trial_id"] for t in a], [t["trial_id"] for t in run.plan(1)]
        )

    def test_requests_have_no_tools_context_or_url_secrets(self):
        for prov in run.KEY_ENV:
            r = run.build_request(prov, "m-1", "Who is Han Lee?", KEY)
            body = json.dumps(r["body"])
            self.assertNotIn("tools", r["body"])
            self.assertNotIn("system", body)
            self.assertNotIn("instructions", r["body"])
            self.assertNotIn(KEY, r["url"] + body)
            self.assertTrue(r["url"].startswith("https://"))
            self.assertNotIn(KEY, json.dumps(run.sanitize(r)))
        g = run.build_request("google", "gemini-x", "q", KEY)
        self.assertTrue(g["url"].endswith("/models/gemini-x:generateContent"))
        self.assertEqual(
            run.build_request("anthropic", "m", "q", KEY, 9)["body"]["max_tokens"], 9
        )
        self.assertEqual(
            run.build_request("openai", "m", "q", KEY)["body"]["input"], "q"
        )

    def test_bad_model_rejected(self):
        for bad in ("../x", "a/b", "a:b", "", "-x"):
            with self.assertRaises(ValueError):
                run.build_request("google", bad, "q", KEY)
        calls = []
        rc, _, _err = self.go(
            "--execute",
            model="a/b",
            env={"OPENAI_API_KEY": KEY},
            post_fn=ok_post(calls),
        )
        self.assertEqual((rc, calls), (2, []))

    def test_dry_run_default_makes_no_calls_or_files(self):
        calls = []
        rc, out, _ = self.go(post_fn=ok_post(calls))
        self.assertEqual(rc, 0)
        self.assertEqual(calls, [])
        self.assertIn("DRY RUN", out)
        self.assertIn("20 of 20", out)
        self.assertEqual(list(Path(self.dir).iterdir()), [])

    def test_execute_requires_key(self):
        calls = []
        rc, _, err = self.go("--execute", post_fn=ok_post(calls))
        self.assertEqual((rc, calls), (2, []))
        self.assertIn("OPENAI_API_KEY", err)

    def test_google_accepts_either_env_name(self):
        calls = []
        rc, *_ = self.go(
            "--execute",
            provider="google",
            env={"GOOGLE_API_KEY": KEY},
            post_fn=ok_post(calls),
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 20)
        self.assertEqual(calls[0]["headers"]["x-goog-api-key"], KEY)

    def test_execute_logs_every_trial_sanitized_with_full_response(self):
        calls = []
        rc, *_ = self.go(
            "--execute", env={"OPENAI_API_KEY": KEY}, post_fn=ok_post(calls)
        )
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 20)
        recs = self.records()
        self.assertEqual(
            [r["trial_id"] for r in recs], [t["trial_id"] for t in run.plan()]
        )
        raw = run.log_path(self.dir, "openai", "m-1").read_text()
        self.assertNotIn(KEY, raw)
        self.assertEqual(recs[0]["request"]["headers"]["Authorization"], "[REDACTED]")
        self.assertEqual(recs[0]["response"]["usage"], {"total_tokens": 7})
        self.assertEqual(recs[0]["response"]["echo"], recs[0]["prompt"])
        self.assertEqual(
            Counter(r["prompt"] for r in recs), {p: 10 for p in run.PROMPTS}
        )

    def test_key_echoed_in_response_is_scrubbed(self):
        rc, *_ = self.go(
            "--execute", env={"OPENAI_API_KEY": KEY}, post_fn=ok_post([], echo_key=True)
        )
        self.assertEqual(rc, 0)
        self.assertNotIn(KEY, run.log_path(self.dir, "openai", "m-1").read_text())

    def test_error_stops_and_resume_continues(self):
        env = {"OPENAI_API_KEY": KEY}
        calls = []
        rc, _, err = self.go("--execute", env=env, post_fn=ok_post(calls, fail_at=4))
        self.assertEqual(rc, 1)
        self.assertEqual(len(calls), 4)
        self.assertEqual(len(self.records()), 3)
        self.assertNotIn(KEY, err)
        calls2 = []
        rc, out, _ = self.go("--execute", env=env, post_fn=ok_post(calls2))
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls2), 17)
        ids = [r["trial_id"] for r in self.records()]
        self.assertEqual(ids, [t["trial_id"] for t in run.plan()])
        rc, out, _ = self.go(env=env)
        self.assertIn("0 of 20", out)

    def test_network_exception_and_bad_json_stop(self):
        env = {"OPENAI_API_KEY": KEY}

        def boom(req):
            raise OSError("down")

        rc, _, err = self.go("--execute", env=env, post_fn=boom)
        self.assertEqual(rc, 1)
        self.assertIn("down", err)
        rc, *_ = self.go("--execute", env=env, post_fn=lambda r: (200, "<html>"))
        self.assertEqual(rc, 1)
        self.assertFalse(run.log_path(self.dir, "openai", "m-1").exists())

    def test_resume_mismatched_plan(self):
        calls = []
        self.go("--execute", env={"OPENAI_API_KEY": KEY}, post_fn=ok_post(calls))
        for option in ("--seed", "--max-tokens"):
            with self.assertRaises(SystemExit):
                self.go(option, "123")
        self.assertEqual(len(calls), 20)

    def test_corrupt_log_aborts(self):
        p = run.log_path(self.dir, "openai", "m-1")
        p.write_text('{"trial_id": "p0-r0"}\n{"trial_id"')
        with self.assertRaises(SystemExit):
            self.go("--execute", env={"OPENAI_API_KEY": KEY}, post_fn=ok_post([]))

    def test_opener_has_no_proxies_and_no_redirects(self):
        handlers = run.OPENER.handlers
        proxies = [h for h in handlers if isinstance(h, urllib.request.ProxyHandler)]
        self.assertTrue(all(not h.proxies for h in proxies))
        redirects = [
            h for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler)
        ]
        self.assertTrue(
            redirects
            and all(
                h.redirect_request(None, None, 302, "", {}, "http://x") is None
                for h in redirects
            )
        )
        with self.assertRaises(ValueError):
            run.post({"url": "http://insecure.example", "headers": {}, "body": {}})


if __name__ == "__main__":
    unittest.main()
