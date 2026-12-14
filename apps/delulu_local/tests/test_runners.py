"""Tests for delulu.runners (stdlib unittest only; no real CLIs or Ollama required)."""

from __future__ import annotations

import json
import os
import pathlib
import string
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from unittest import mock

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from delulu import runners

ORIGINAL_OLLAMA_URL = runners.OLLAMA_URL
FAKE_SECRET = "sk-ant-api03-" + "Z" * 40

CLAUDE_FIXTURE = [
    {
        "type": "system",
        "subtype": "init",
        "session_id": "c1a2b3c4-0000-4000-8000-000000000001",
        "cwd": "/tmp/x",
        "tools": [],
        "mcp_servers": [],
    },
    {
        "type": "assistant",
        "session_id": "c1a2b3c4-0000-4000-8000-000000000001",
        "message": {
            "content": [
                {"type": "thinking", "thinking": "private chain of thought"},
                {"type": "text", "text": "Hello"},
                {
                    "type": "tool_use",
                    "id": "t1",
                    "name": "Read",
                    "input": {"file_path": "/etc/secret"},
                },
            ]
        },
    },
    {
        "type": "user",
        "session_id": "c1a2b3c4-0000-4000-8000-000000000001",
        "message": {
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "t1",
                    "content": "TOOL OUTPUT " + FAKE_SECRET,
                }
            ]
        },
    },
    {
        "type": "assistant",
        "session_id": "c1a2b3c4-0000-4000-8000-000000000001",
        "message": {"content": [{"type": "text", "text": "World"}]},
    },
    {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "Hello\n\nWorld",
        "session_id": "c1a2b3c4-0000-4000-8000-000000000001",
    },
]

CODEX_FIXTURE = [
    {"type": "thread.started", "thread_id": "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000"},
    {"type": "turn.started"},
    {
        "type": "item.completed",
        "item": {"id": "item_0", "type": "reasoning", "text": "secret reasoning"},
    },
    {
        "type": "item.started",
        "item": {
            "id": "item_1",
            "type": "command_execution",
            "command": "cat ~/.ssh/id_rsa",
            "status": "in_progress",
        },
    },
    {
        "type": "item.completed",
        "item": {
            "id": "item_1",
            "type": "command_execution",
            "command": "cat ~/.ssh/id_rsa",
            "aggregated_output": "PRIVATE KEY " + FAKE_SECRET,
            "exit_code": 0,
            "status": "completed",
        },
    },
    {"type": "item.completed", "item": {"id": "item_2", "type": "agent_message", "text": "Done."}},
    {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}},
]

FAKE_CLI = textwrap.dedent(
    """
    import json, os, sys, time
    data = sys.stdin.read()
    with open(os.environ["FAKE_RECORD"], "w") as f:
        json.dump({"argv": sys.argv[1:], "stdin": data, "cwd": os.getcwd(), "pid": os.getpid()}, f)
    if os.environ.get("FAKE_ORPHAN"):
        import signal
        parent = os.getpid()
        if os.fork():
            os._exit(0)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        while os.getppid() == parent:
            time.sleep(0.01)
    fixture = os.environ.get("FAKE_FIXTURE")
    if fixture:
        with open(fixture) as f:
            for line in f:
                sys.stdout.write(line)
                sys.stdout.flush()
    if os.environ.get("FAKE_ORPHAN") == "stderr":
        os.close(sys.stdout.fileno())
    err = os.environ.get("FAKE_STDERR")
    if err:
        sys.stderr.write(err)
        sys.stderr.flush()
    time.sleep(float(os.environ.get("FAKE_SLEEP", "0")))
    sys.exit(int(os.environ.get("FAKE_EXIT", "0")))
    """
)

FORBIDDEN_FLAGS = (
    "--dangerously-skip-permissions",
    "--dangerously-bypass-approvals-and-sandbox",
    "--full-auto",
    "--yolo",
    "danger-full-access",
    "workspace-write",
    "bypassPermissions",
    "--allow-dangerously-skip-permissions",
)


def feed_all(parser, events):
    out = []
    for ev in events:
        out.extend(parser.feed(ev))
    return out


class Recorder:
    def __init__(self, cancel_on=None, cancel=None):
        self.events: list[tuple[str, str]] = []
        self.raw: list[str] = []
        self._cancel_on = cancel_on
        self._cancel = cancel

    def emit(self, kind, text):
        self.events.append((kind, text))
        if self._cancel_on == kind and self._cancel is not None:
            self._cancel.set()

    def raw_line(self, line):
        self.raw.append(line)

    def joined(self):
        return "".join(t for k, t in self.events if k == "assistant")

    def all_text(self):
        return json.dumps(self.events)


class ClaudeParserTests(unittest.TestCase):
    def test_stream_emits_text_status_session_only(self):
        p = runners.ClaudeParser()
        out = feed_all(p, CLAUDE_FIXTURE)
        sid = "c1a2b3c4-0000-4000-8000-000000000001"
        self.assertEqual(out[0], ("session", sid))
        self.assertEqual([e for e in out if e[0] == "session"], [("session", sid)])
        self.assertEqual("".join(t for k, t in out if k == "assistant"), "Hello\n\nWorld")
        self.assertIn(("status", "Using tool: Read"), out)
        self.assertIn(("status", "Thinking"), out)
        dumped = json.dumps(out)
        self.assertNotIn("TOOL OUTPUT", dumped)
        self.assertNotIn("/etc/secret", dumped)
        self.assertNotIn("chain of thought", dumped)
        self.assertNotIn(FAKE_SECRET, dumped)
        self.assertFalse(p.fatal)
        self.assertEqual(p.session_id, sid)

    def test_result_used_when_no_text_blocks(self):
        p = runners.ClaudeParser()
        out = feed_all(
            p,
            [
                {
                    "type": "result",
                    "subtype": "success",
                    "result": "Only result",
                    "session_id": "abc-1",
                }
            ],
        )
        self.assertEqual(out, [("session", "abc-1"), ("assistant", "Only result")])

    def test_error_result_is_fatal_and_redacted(self):
        p = runners.ClaudeParser()
        feed_all(
            p,
            [
                {
                    "type": "result",
                    "subtype": "error_during_execution",
                    "is_error": True,
                    "result": f"bad api_key={FAKE_SECRET}",
                }
            ],
        )
        self.assertTrue(p.fatal)
        self.assertNotIn(FAKE_SECRET, p.error)
        self.assertIn(runners.REDACTED, p.error)

    def test_api_failure_markers_suppress_later_content(self):
        for record in (
            {"type": "assistant", "isApiErrorMessage": True},
            {"type": "assistant", "is_error": True},
            {"type": "assistant", "error": "private detail"},
            {"type": "error", "error": {"message": "private detail"}},
        ):
            with self.subTest(record=record):
                p = runners.ClaudeParser()
                out = feed_all(p, [record, *CLAUDE_FIXTURE[1:]])
                self.assertTrue(p.fatal)
                self.assertEqual(p.error, "API error")
                self.assertFalse(any(kind == "assistant" for kind, _ in out))

    def test_invalid_session_id_ignored(self):
        p = runners.ClaudeParser()
        out = p.feed({"type": "system", "subtype": "init", "session_id": "--evil"})
        self.assertNotIn("session", [k for k, _ in out])

    def test_tool_name_sanitized(self):
        p = runners.ClaudeParser()
        out = p.feed(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Bash; rm -rf /\n" + "x" * 200, "input": {}}
                    ]
                },
            }
        )
        kind, text = out[0]
        self.assertEqual(kind, "status")
        self.assertNotIn(" ", text[len("Using tool: ") :])
        self.assertLessEqual(len(text), len("Using tool: ") + 64)


class CodexParserTests(unittest.TestCase):
    def test_stream_hides_commands_outputs_reasoning(self):
        p = runners.CodexParser()
        out = feed_all(p, CODEX_FIXTURE)
        self.assertEqual(out[0], ("session", "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000"))
        self.assertIn(("status", "Running a command"), out)
        self.assertEqual([t for k, t in out if k == "assistant"], ["Done."])
        dumped = json.dumps(out)
        for leaked in ("id_rsa", "PRIVATE KEY", "secret reasoning", FAKE_SECRET):
            self.assertNotIn(leaked, dumped)
        self.assertFalse(p.fatal)

    def test_turn_failed_is_fatal(self):
        p = runners.CodexParser()
        feed_all(
            p,
            [
                {"type": "error", "message": "stream disconnected"},
                {"type": "turn.failed", "error": {"message": f"401 Bearer {FAKE_SECRET}"}},
            ],
        )
        self.assertTrue(p.fatal)
        self.assertNotIn(FAKE_SECRET, p.error)

    def test_plain_error_event_not_fatal(self):
        p = runners.CodexParser()
        p.feed({"type": "error", "message": "Reconnecting... 1/5"})
        self.assertFalse(p.fatal)
        self.assertEqual(p.error, "Reconnecting... 1/5")

    def test_legacy_format(self):
        p = runners.CodexParser()
        out = feed_all(
            p,
            [
                {
                    "id": "0",
                    "msg": {"type": "session_configured", "session_id": "legacy-1", "model": "x"},
                },
                {
                    "id": "1",
                    "msg": {"type": "exec_command_begin", "command": ["cat", "secret.txt"]},
                },
                {"id": "1", "msg": {"type": "exec_command_end", "stdout": "SECRET CONTENT"}},
                {"id": "1", "msg": {"type": "agent_message", "message": "Hi"}},
            ],
        )
        self.assertEqual(
            out, [("session", "legacy-1"), ("status", "Running a command"), ("assistant", "Hi")]
        )


class ArgvTests(unittest.TestCase):
    def test_claude_new(self):
        args = runners.claude_args(None, None)
        self.assertEqual(args[:4], ["-p", "--verbose", "--output-format", "stream-json"])
        for flag in ("--restricted", "--strict-mcp-config"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(args[args.index("--permission-prompts") + 1], "none")
        self.assertNotIn("--resume", args)

    def test_claude_resume_and_model(self):
        args = runners.claude_args("sess-1", "sonnet")
        self.assertEqual(args[args.index("--resume") + 1], "sess-1")
        self.assertEqual(args[args.index("--model") + 1], "sonnet")

    def test_codex_new(self):
        args = runners.codex_args(None, None)
        self.assertEqual(
            args[:6],
            ["exec", "--json", "-s", "read-only", "--ignore-user-config", "--skip-git-repo-check"],
        )
        self.assertEqual(args[-1], "-")

    def test_codex_resume_and_model(self):
        args = runners.codex_args("thread-1", "gpt-5")
        self.assertEqual(
            args[:6],
            ["exec", "--json", "-s", "read-only", "--ignore-user-config", "--skip-git-repo-check"],
        )
        self.assertEqual(args[-3:], ["resume", "thread-1", "-"])
        self.assertEqual(args[args.index("-m") + 1], "gpt-5")

    def test_no_bypass_flags(self):
        for args in (
            runners.claude_args(None, None),
            runners.claude_args("s", "m"),
            runners.codex_args(None, None),
            runners.codex_args("s", "m"),
        ):
            for flag in FORBIDDEN_FLAGS:
                self.assertNotIn(flag, args)

    def test_flag_injection_rejected(self):
        cancel = threading.Event()
        with self.assertRaises(runners.RunnerError):
            runners.run(
                "claude",
                "hi",
                pathlib.Path("."),
                "--dangerously-skip-permissions",
                lambda k, t: None,
                cancel,
            )
        with self.assertRaises(runners.RunnerError):
            runners.run(
                "codex", "hi", pathlib.Path("."), None, lambda k, t: None, cancel, model="--yolo"
            )

    def test_unknown_provider_and_empty_prompt(self):
        cancel = threading.Event()
        with self.assertRaises(runners.RunnerError):
            runners.run("bash", "hi", pathlib.Path("."), None, lambda k, t: None, cancel)
        with self.assertRaises(runners.RunnerError):
            runners.run("claude", "   ", pathlib.Path("."), None, lambda k, t: None, cancel)

    def test_missing_cwd(self):
        with self.assertRaises(runners.RunnerError):
            runners.run(
                "claude",
                "hi",
                pathlib.Path("/nonexistent/delulu/dir"),
                None,
                lambda k, t: None,
                threading.Event(),
            )

    def test_missing_executable(self):
        with self.assertRaises(runners.RunnerError) as ctx:
            runners._resolve_command("delulu-definitely-not-a-real-cli")
        self.assertIn("not found", str(ctx.exception))


class RedactTests(unittest.TestCase):
    def test_patterns(self):
        cases = [
            FAKE_SECRET,
            "ghp_" + "a" * 36,
            "AKIA" + string.ascii_uppercase[:16],
            "Authorization: Bearer abcdefghijklmnop",
            "password=hunter22",
            '"api_key": "abc123xyz"',
        ]
        for case in cases:
            with self.subTest(case=case):
                out = runners.redact(f"error: {case} end")
                self.assertIn(runners.REDACTED, out)
                self.assertNotIn(case.split()[-1].split("=")[-1].strip('"'), out)

    def test_env_secret_values(self):
        with mock.patch.dict(os.environ, {"MY_SERVICE_TOKEN": "plainvalue1234"}):
            self.assertNotIn("plainvalue1234", runners.redact("got plainvalue1234 back"))

    def test_uuid_kept(self):
        sid = "c1a2b3c4-0000-4000-8000-000000000001"
        self.assertEqual(runners.redact(sid), sid)


class FakeCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = pathlib.Path(self.tmp.name)
        self.script = self.dir / "fake_cli.py"
        self.script.write_text(FAKE_CLI)
        self.record = self.dir / "record.json"
        self.workdir = self.dir / "work"
        self.workdir.mkdir()
        self.cancel = threading.Event()
        patcher = mock.patch.object(
            runners,
            "_resolve_command",
            lambda name: [sys.executable, "-I", str(self.script)],
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def env(self, fixture=None, **extra):
        env = {"FAKE_RECORD": str(self.record)}
        if fixture is not None:
            path = self.dir / "fixture.jsonl"
            path.write_text(
                "".join((json.dumps(e) if not isinstance(e, str) else e) + "\n" for e in fixture)
            )
            env["FAKE_FIXTURE"] = str(path)
        env.update({k: str(v) for k, v in extra.items()})
        return mock.patch.dict(os.environ, env)

    def recorded(self):
        return json.loads(self.record.read_text())

    def test_claude_new_session(self):
        rec = Recorder()
        fixture = ["not json noise"] + CLAUDE_FIXTURE
        with self.env(fixture):
            sid = runners.run(
                "claude",
                "What's up?\n--not-a-flag",
                self.workdir,
                None,
                rec.emit,
                self.cancel,
                raw=rec.raw_line,
            )
        self.assertEqual(sid, "c1a2b3c4-0000-4000-8000-000000000001")
        self.assertEqual(rec.joined(), "Hello\n\nWorld")
        self.assertIn(("session", sid), rec.events)
        self.assertEqual(rec.events[0], ("status", "Starting Claude"))
        self.assertNotIn(FAKE_SECRET, rec.all_text())
        self.assertEqual(len(rec.raw), len(fixture))
        self.assertIn(FAKE_SECRET, "".join(rec.raw))
        r = self.recorded()
        self.assertEqual(r["argv"], runners.claude_args(None, None))
        self.assertEqual(r["stdin"], "What's up?\n--not-a-flag")
        self.assertEqual(pathlib.Path(r["cwd"]).resolve(), self.workdir.resolve())

    def test_claude_resume_does_not_reemit_same_session(self):
        rec = Recorder()
        sid = "c1a2b3c4-0000-4000-8000-000000000001"
        with self.env(CLAUDE_FIXTURE):
            out = runners.run(
                "claude", "again", self.workdir, sid, rec.emit, self.cancel, model="opus"
            )
        self.assertEqual(out, sid)
        self.assertNotIn("session", [k for k, _ in rec.events])
        argv = self.recorded()["argv"]
        self.assertEqual(argv[argv.index("--resume") + 1], sid)
        self.assertEqual(argv[argv.index("--model") + 1], "opus")

    def test_codex_resume(self):
        rec = Recorder()
        with self.env(CODEX_FIXTURE):
            out = runners.run(
                "codex",
                "continue",
                self.workdir,
                "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000",
                rec.emit,
                self.cancel,
            )
        self.assertEqual(out, "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000")
        self.assertEqual(rec.joined(), "Done.")
        r = self.recorded()
        self.assertEqual(r["argv"][-3:], ["resume", "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000", "-"])
        self.assertEqual(r["stdin"], "continue")
        self.assertNotIn("id_rsa", rec.all_text())

    def test_codex_new_emits_session(self):
        rec = Recorder()
        with self.env(CODEX_FIXTURE):
            out = runners.run("codex", "hi", self.workdir, None, rec.emit, self.cancel)
        self.assertEqual(out, "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000")
        self.assertIn(("session", out), rec.events)
        self.assertEqual(self.recorded()["argv"][-1], "-")

    def test_nonzero_exit_redacts_stderr(self):
        rec = Recorder()
        with (
            self.env([], FAKE_EXIT=3, FAKE_STDERR=f"boom\nauth failed with key {FAKE_SECRET}\n"),
            self.assertRaises(runners.RunnerError) as ctx,
        ):
            runners.run("codex", "hi", self.workdir, None, rec.emit, self.cancel)
        msg = str(ctx.exception)
        self.assertIn("status 3", msg)
        self.assertNotIn(FAKE_SECRET, msg)
        self.assertIn(runners.REDACTED, msg)

    def test_claude_error_result_raises(self):
        rec = Recorder()
        fixture = [
            {"type": "result", "subtype": "error_max_turns", "is_error": True, "session_id": "s-9"}
        ]
        with self.env(fixture), self.assertRaises(runners.RunnerError) as ctx:
            runners.run("claude", "hi", self.workdir, None, rec.emit, self.cancel)
        self.assertEqual(ctx.exception.session_id, "s-9")
        self.assertIn("error_max_turns", str(ctx.exception))

    def test_claude_api_failure_never_becomes_an_answer(self):
        failure = {
            "type": "assistant",
            "session_id": "s-9",
            "isApiErrorMessage": True,
            "error": "authentication_failed",
            "message": {"content": [{"type": "text", "text": f"OAuth expired {FAKE_SECRET}"}]},
        }
        success = {"type": "result", "subtype": "success", "result": "fallback"}
        for tail in ([], [success]):
            with self.subTest(tail=tail):
                rec = Recorder()
                with self.env([failure, *tail]), self.assertRaises(runners.RunnerError) as ctx:
                    runners.run("claude", "hi", self.workdir, None, rec.emit, self.cancel)
                self.assertEqual(ctx.exception.session_id, "s-9")
                self.assertIn("authentication_failed", str(ctx.exception))
                self.assertNotIn(FAKE_SECRET, str(ctx.exception))
                self.assertEqual(rec.joined(), "")

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_watchdog_kills_orphan_holding_pipes(self):
        for pipe, error in (
            ("stdout", runners.RunnerTimeout),
            ("stderr", runners.RunnerTimeout),
            ("stdout", runners.RunnerCancelled),
        ):
            with self.subTest(pipe=pipe, error=error):
                stop = error is runners.RunnerCancelled
                rec = Recorder(cancel_on="session" if stop else None, cancel=self.cancel)
                start = time.monotonic()
                with (
                    self.env(CODEX_FIXTURE[:1], FAKE_ORPHAN=pipe, FAKE_SLEEP=5),
                    mock.patch.object(runners, "IDLE_TIMEOUT_S", 0.5),
                    mock.patch.object(runners, "KILL_GRACE_S", 0.1),
                    self.assertRaises(error) as ctx,
                ):
                    runners.run("codex", "hi", self.workdir, None, rec.emit, self.cancel)
                self.assertEqual(ctx.exception.session_id, CODEX_FIXTURE[0]["thread_id"])
                self.assertLess(time.monotonic() - start, 3)

    def test_cancel_kills_process(self):
        rec = Recorder(cancel_on="session", cancel=self.cancel)
        start = time.monotonic()
        with (
            self.env(CODEX_FIXTURE[:1], FAKE_SLEEP=30),
            self.assertRaises(runners.RunnerCancelled) as ctx,
        ):
            runners.run("codex", "hi", self.workdir, None, rec.emit, self.cancel)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(ctx.exception.session_id, "0199aaaa-bbbb-7ccc-8ddd-eeeeffff0000")
        with self.assertRaises(ProcessLookupError):
            os.kill(self.recorded()["pid"], 0)

    def test_precancelled(self):
        self.cancel.set()
        with self.env([]), self.assertRaises(runners.RunnerCancelled):
            runners.run("claude", "hi", self.workdir, None, lambda k, t: None, self.cancel)

    def test_idle_timeout(self):
        with mock.patch.object(runners, "IDLE_TIMEOUT_S", 0.5), self.env([], FAKE_SLEEP=30):
            start = time.monotonic()
            with self.assertRaises(runners.RunnerTimeout):
                runners.run("claude", "hi", self.workdir, None, lambda k, t: None, self.cancel)
        self.assertLess(time.monotonic() - start, 10)

    def test_emit_exception_cleans_up(self):
        def bad_emit(kind, text):
            if kind == "session":
                raise RuntimeError("client went away")

        with self.env(CODEX_FIXTURE[:1], FAKE_SLEEP=30), self.assertRaises(RuntimeError):
            runners.run("codex", "hi", self.workdir, None, bad_emit, self.cancel)
        with self.assertRaises(ProcessLookupError):
            os.kill(self.recorded()["pid"], 0)


class _OllamaHandler(BaseHTTPRequestHandler):
    requests: ClassVar[list] = []
    mode = "ok"

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length))
        type(self).requests.append({"path": self.path, "body": body})
        if self.mode == "missing":
            data = json.dumps({"error": f"model 'nope' not found {FAKE_SECRET}"}).encode()
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        chunks = [
            {"message": {"role": "assistant", "content": "", "thinking": "hmm"}, "done": False},
            {"message": {"role": "assistant", "content": "Hel"}, "done": False},
            {"message": {"role": "assistant", "content": "lo"}, "done": False},
            {"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 3},
        ]
        try:
            for i, chunk in enumerate(chunks):
                if self.mode == "slow" and i == 2:
                    time.sleep(3)
                self.wfile.write((json.dumps(chunk) + "\n").encode())
                self.wfile.flush()
        except BrokenPipeError, ConnectionResetError:
            pass


class OllamaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _OllamaHandler)
        cls.server.daemon_threads = True
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/api/chat"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _OllamaHandler.requests = []
        _OllamaHandler.mode = "ok"
        p = mock.patch.object(runners, "OLLAMA_URL", self.url)
        p.start()
        self.addCleanup(p.stop)
        self.cancel = threading.Event()

    def test_default_url_is_loopback_fixed_port(self):
        self.assertEqual(ORIGINAL_OLLAMA_URL, "http://127.0.0.1:11434/api/chat")

    def test_new_then_resume(self):
        rec = Recorder()
        with mock.patch.dict(
            os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}
        ):
            sid = runners.run(
                "ollama",
                "hi",
                pathlib.Path("."),
                None,
                rec.emit,
                self.cancel,
                model="llama3.2",
                raw=rec.raw_line,
            )
        self.assertTrue(sid.startswith("ollama-"))
        self.assertEqual(rec.joined(), "Hello")
        self.assertIn(("session", sid), rec.events)
        self.assertIn(("status", "Thinking"), rec.events)
        self.assertNotIn("hmm", rec.all_text())
        self.assertEqual(len(rec.raw), 4)
        req = _OllamaHandler.requests[0]
        self.assertEqual(req["path"], "/api/chat")
        self.assertEqual(req["body"]["model"], "llama3.2")
        self.assertTrue(req["body"]["stream"])
        self.assertEqual(req["body"]["messages"], [{"role": "user", "content": "hi"}])

        rec2 = Recorder()
        sid2 = runners.run(
            "ollama", "again", pathlib.Path("."), sid, rec2.emit, self.cancel, model="llama3.2"
        )
        self.assertEqual(sid2, sid)
        self.assertNotIn("session", [k for k, _ in rec2.events])
        self.assertEqual(
            _OllamaHandler.requests[1]["body"]["messages"],
            [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "Hello"},
                {"role": "user", "content": "again"},
            ],
        )

    def test_unknown_session(self):
        with self.assertRaises(runners.RunnerError):
            runners.run(
                "ollama",
                "hi",
                pathlib.Path("."),
                "ollama-missing",
                lambda k, t: None,
                self.cancel,
                model="llama3.2",
            )

    def test_model_required(self):
        with self.assertRaises(runners.RunnerError):
            runners.run("ollama", "hi", pathlib.Path("."), None, lambda k, t: None, self.cancel)

    def test_http_error_redacted(self):
        _OllamaHandler.mode = "missing"
        with self.assertRaises(runners.RunnerError) as ctx:
            runners.run(
                "ollama",
                "hi",
                pathlib.Path("."),
                None,
                lambda k, t: None,
                self.cancel,
                model="nope",
            )
        msg = str(ctx.exception)
        self.assertIn("404", msg)
        self.assertIn("not found", msg)
        self.assertNotIn(FAKE_SECRET, msg)

    def test_unreachable(self):
        with (
            mock.patch.object(runners, "OLLAMA_URL", "http://127.0.0.1:9/api/chat"),
            self.assertRaises(runners.RunnerError) as ctx,
        ):
            runners.run(
                "ollama",
                "hi",
                pathlib.Path("."),
                None,
                lambda k, t: None,
                self.cancel,
                model="llama3.2",
            )
        self.assertIn("Could not reach Ollama", str(ctx.exception))

    def test_cancel_mid_stream_does_not_store_session(self):
        _OllamaHandler.mode = "slow"
        before = set(runners._OLLAMA_SESSIONS)
        rec = Recorder(cancel_on="assistant", cancel=self.cancel)
        start = time.monotonic()
        with self.assertRaises(runners.RunnerCancelled):
            runners.run(
                "ollama", "hi", pathlib.Path("."), None, rec.emit, self.cancel, model="llama3.2"
            )
        self.assertLess(time.monotonic() - start, 2.5)
        self.assertEqual(set(runners._OLLAMA_SESSIONS), before)


if __name__ == "__main__":
    unittest.main()
