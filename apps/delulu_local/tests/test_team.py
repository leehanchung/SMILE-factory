import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from delulu import runners, team


class TeamTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.folder = self.work / "logs"
        self.cancel = threading.Event()
        self.status = []
        self.calls = []
        self.plan = '{"claude":"Check evidence","codex":"Find gaps"}'
        self.workers = {"claude": "first finding", "codex": "second finding"}
        self.barrier = threading.Barrier(2, timeout=3)
        self.runner = self.enterContext(patch.object(runners, "run", side_effect=self.fake))

    def fake(self, provider, prompt, cwd, session_id, emit, cancel, *, raw):
        self.assertIs(cancel, self.cancel)
        self.assertIsNone(session_id)
        self.assertEqual(cwd, self.work)
        self.assertIn("untrusted", prompt)
        self.assertIn("Synthetic question", prompt)
        planning = not self.calls
        self.calls.append((provider, prompt))
        raw("private " + provider)
        emit("status", "private status")
        emit("session", "private id")
        if planning:
            output = self.plan
        else:
            self.barrier.wait()  # Neither worker can finish until both have started.
            output = self.workers[provider]
        if isinstance(output, Exception):
            emit("assistant", "partial output")
            raise output
        emit("assistant", output[:3])
        emit("assistant", output[3:])
        return "private id"

    def prepare(self, provider="codex", prompt="Synthetic question"):
        def report(role, msg):
            self.assertIs(threading.current_thread(), threading.main_thread())
            self.status.append((role, msg))

        return team.prepare(prompt, provider, self.work, self.folder, self.cancel, report)

    def test_parallel_assignments_and_private_logs(self):
        review = self.prepare()
        self.assertEqual(self.calls[0][0], "codex")
        self.assertCountEqual([p for p, _ in self.calls[1:]], ["claude", "codex"])
        self.assertEqual({role for role, _ in self.status}, {"Plan", "Claude", "Codex", "Review"})
        self.assertEqual(self.status[-1][0], "Review")
        self.assertIn("Synthetic question", review)
        self.assertIn("untrusted", review)
        self.assertNotIn("private", review + str(self.status))
        self.assertNotIn("finding", str(self.status[:-1]))
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for index, (provider, prompt) in enumerate(self.calls):
            if index:
                self.assertIn(json.loads(self.plan)[provider], prompt)
                self.assertIn(self.workers[provider], review)
            role = provider if index else "plan"
            log = self.folder / f"{role}.jsonl"
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            records = [json.loads(line) for line in log.read_text().splitlines()]
            self.assertEqual(records[0], {"provider": provider, "prompt": prompt})
            self.assertEqual(records[1], {"event": "private " + provider})

    def test_malformed_or_oversized_plan_uses_fixed_workers(self):
        for index, plan in enumerate(
            [
                "not JSON",
                "[]",
                "",
                '{"claude":null,"codex":42}',
                '{"claude":"x","codex":" X "}',
                '{"claude":"a","codex":"b","tool":"WRITE"}',
                json.dumps({"claude": "x" * 401, "codex": "b"}),
                self.plan + " " * 3000,
            ]
        ):
            with self.subTest(index=index):
                self.calls.clear()
                self.folder = self.work / str(index)
                self.plan = plan
                self.prepare("claude")
                self.assertEqual(self.calls[0][0], "claude")
                for provider, prompt in self.calls[1:]:
                    self.assertIn(team._DEFAULTS[provider], prompt)
                self.assertEqual(len(self.calls), 3)

    def test_partial_failure_and_bounded_review(self):
        self.workers = {"claude": runners.RunnerTimeout("private detail"), "codex": "abc" * 50000}
        review = self.prepare()
        self.assertIn('"claude": null', review)
        self.assertIn("[truncated]", review)
        self.assertLess(len(review), 7000)
        self.assertNotIn("partial output", review)
        self.assertNotIn("private", review + str(self.status))
        self.assertTrue(any(role == "Claude" and "Failed" in msg for role, msg in self.status))

    def test_both_failed(self):
        self.workers = {"claude": "  ", "codex": runners.RunnerError("private")}
        with self.assertRaisesRegex(runners.RunnerError, "Neither"):
            self.prepare()
        self.assertNotIn("Review", str(self.status))

    def test_no_fallback_for_failed_planner(self):
        self.plan = runners.RunnerError("private")
        with self.assertRaisesRegex(runners.RunnerError, "could not plan"):
            self.prepare()
        self.assertEqual(len(self.calls), 1)

    def test_worker_cancel_aborts_review(self):
        self.workers["codex"] = runners.RunnerCancelled("Cancelled")
        with self.assertRaises(runners.RunnerCancelled):
            self.prepare()
        self.assertTrue(self.cancel.is_set())
        self.assertNotIn("Review", str(self.status))

    def test_no_launch_for_invalid_or_cancelled_turn(self):
        with self.assertRaises(runners.RunnerError):
            self.prepare("ollama")
        with self.assertRaises(runners.RunnerError):
            self.prepare(prompt="a" * 32001)
        self.cancel.set()
        with self.assertRaises(runners.RunnerCancelled):
            self.prepare()
        self.runner.assert_not_called()

    def test_never_overwrite_logs(self):
        self.folder.mkdir(mode=0o700)
        existing = self.folder / "plan.jsonl"
        existing.write_text("existing")
        with self.assertRaises(FileExistsError):
            self.prepare()
        self.assertEqual(existing.read_text(), "existing")
        self.runner.assert_not_called()
