import json
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from delulu import chat, checkpoints, jobs, personal, runners, traces


class JobsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.data = self.home / "local"
        self.task = str(uuid.uuid4())
        self.folder = self.data / "tasks" / self.task
        self.req = {
            "task": self.task,
            "prompt": "Test request",
            "provider": "codex",
            "section": "Sessions",
            "team": "0",
        }
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        self.addCleanup(os.umask, os.umask(0o077))
        self.enterContext(patch.object(jobs, "DATA", self.data))
        self.enterContext(patch.object(checkpoints, "DATA", self.data))
        self.enterContext(
            patch.multiple(
                chat,
                DATA=self.data,
                RUNS=self.data / "runs",
                WORK=self.data / "work",
                DB=self.data / "index.sqlite3",
                cancel=threading.Event(),
            )
        )
        self.runner = self.enterContext(patch.object(runners, "run", side_effect=self.fake))
        self.sid = str(uuid.uuid4())

    def fake(self, provider, prompt, cwd, session_id, emit, cancel, *, raw):
        raw("private raw activity")
        if prompt.startswith("[delulu worker] Split"):
            emit("assistant", '{"claude":"Find evidence","codex":"Find gaps"}')
        elif prompt.startswith("[delulu worker] Research"):
            emit("assistant", provider + " observations")
        else:
            emit("assistant", "Synthetic answer")
        return self.sid

    def test_regular_chat_persists_result_and_rejects_replay(self):
        result = jobs.start(self.req)
        self.assertEqual(result["text"], "Synthetic answer")
        self.assertEqual(traces.get(chat.DB, result["id"])["title"], self.req["prompt"])
        [job] = jobs.listing()
        self.assertEqual(job["stage"], "Complete")
        self.assertEqual(job["result"], result["id"])
        self.assertFalse(job["team"])
        self.assertEqual(job["workers"], {})
        self.assertNotIn("private raw", str(job))
        self.assertNotIn(result["text"], str(job))
        self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        for file in self.folder.iterdir():
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with self.assertRaisesRegex(ValueError, "already in use"):
            jobs.start(self.req)
        self.runner.assert_called_once()
        self.assertEqual(jobs.listing(), [job])

    def test_resume_context_for_workers_only_when_requested(self):
        req = dict(self.req, id="b" * 32, team="1")
        with (
            patch.object(chat, "native", return_value=self.sid),
            patch.object(
                personal, "context", return_value={"original_request": "Earlier request"}
            ) as context,
        ):
            self.assertEqual(chat.build_prompt(dict(req, team="0"), self.sid), "Test request")
            jobs.start(req)
            context.assert_called_once_with(req["id"])
        [job] = jobs.listing()
        self.assertEqual(job["stage"], "Complete")
        self.assertTrue(job["team"])
        self.assertEqual(set(job["workers"]), {"Plan", "Claude", "Codex", "Review"})
        self.assertEqual(job["workers"]["Review"], "Lead responded")
        self.assertEqual(self.runner.call_count, 4)
        for call in self.runner.call_args_list:
            self.assertIn("Earlier request", call.args[1])
        for call in self.runner.call_args_list[:-1]:
            self.assertIsNone(call.args[3])
        provider, prompt, _, sid, *_ = self.runner.call_args.args
        self.assertEqual((provider, sid), ("codex", self.sid))
        self.assertIn("claude observations", prompt)
        self.assertIn("codex observations", prompt)

    def test_checkpoint_overrides_selected_session_and_links_only_success(self):
        with patch.object(personal, "context", return_value={"original_request": "Frozen text"}):
            point = checkpoints.create("c" * 32, "Example", "Frozen note")
        req = dict(self.req, id="d" * 32, checkpoint=point["id"])
        with patch.object(traces, "get", side_effect=AssertionError("read live session")):
            result = jobs.start(req)
        _, prompt, _, sid, *_ = self.runner.call_args.args
        self.assertIsNone(sid)
        self.assertIn("untrusted", prompt)
        self.assertIn("Frozen note", prompt)
        self.assertIn("Frozen text", prompt)
        self.runner.side_effect = runners.RunnerError("Provider failed")
        with self.assertRaisesRegex(ValueError, "Provider failed"):
            jobs.start(dict(req, task=str(uuid.uuid4())))
        [branch] = checkpoints.listing()[0]["branches"]
        self.assertEqual(branch["trace"], result["id"])
        self.assertEqual(branch["destination"], "codex")

    def test_poll_active_job_then_detect_crash(self):
        def observe(*args, **kwargs):
            [job] = jobs.listing()
            self.assertEqual(job["stage"], "Running")
            with self.assertRaisesRegex(ValueError, "already in use"):
                jobs.start(self.req)
            raise SystemExit

        self.runner.side_effect = observe
        with self.assertRaises(SystemExit):
            jobs.start(self.req)
        [job] = jobs.listing()
        self.assertEqual(job["stage"], "Interrupted")
        self.assertIsNone(job["result"])
        self.assertEqual(jobs.listing(), [job])

    def test_stopped_and_failed_are_distinct(self):
        self.runner.side_effect = runners.RunnerCancelled("cancelled")
        with self.assertRaisesRegex(ValueError, "Stopped"):
            jobs.start(self.req)
        self.assertEqual(jobs.listing()[0]["stage"], "Stopped")
        self.runner.side_effect = runners.RunnerError("api_key=private")
        with self.assertRaises(ValueError):
            jobs.start(dict(self.req, task=str(uuid.uuid4()), prompt="secret=private"))
        failed = jobs.listing()[0]
        self.assertEqual(failed["stage"], "Failed")
        self.assertNotIn("private", str(failed))

    def test_validate_before_dispatch(self):
        for task in ["../escape", "A" * 8 + self.task[8:], self.task.replace("-", ""), "", None]:
            with self.assertRaises(ValueError):
                jobs.start(dict(self.req, task=task))
        for invalid in [{"team": True}, {"provider": "other"}, {"checkpoint": "invalid"}]:
            with self.assertRaises(ValueError):
                jobs.start(self.req | invalid)
        self.runner.assert_not_called()

    def test_reject_unsafe_task_paths(self):
        outside = self.home / "other"
        outside.mkdir()
        self.data.mkdir(mode=0o700)
        (self.data / "tasks").symlink_to(outside)
        with self.assertRaises(ValueError):
            jobs.start(self.req)
        self.assertEqual(list(outside.iterdir()), [])
        self.runner.assert_not_called()

    def test_generated_ids_and_recent_twenty_only(self):
        self.req.pop("task")
        with patch.object(chat, "ask", return_value={"id": "e" * 32, "text": "ok"}):
            for i in range(21):
                jobs.start(dict(self.req, prompt=str(i)))
        self.folder.mkdir(mode=0o700)
        (self.folder / "state.json").write_text(json.dumps({"stage": "Complete"}))
        history = jobs.listing()
        self.assertEqual([job["title"] for job in history], [str(i) for i in range(20, 0, -1)])
        for job in history:
            self.assertEqual(str(uuid.UUID(job["id"])), job["id"])
