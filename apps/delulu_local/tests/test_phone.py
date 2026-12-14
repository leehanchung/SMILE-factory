"""Exercise the real PTY with fake CLIs. Never register a remote device."""

import os
import select
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

_SETUP = """import sys
from delulu import chat,phone
from pathlib import Path
chat.configure=lambda:None
chat.WORK=Path(sys.argv[1]).parent
phone.command=lambda *a:([sys.executable,'-u',sys.argv[1]],None)
phone.connect('test')
"""


class PhoneTest(unittest.TestCase):
    def launch(self, script):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        fixture = self.folder / "fixture.py"
        fixture.write_text(script)
        self.proc = self.enterContext(
            subprocess.Popen(
                [sys.executable, "-B", "-c", _SETUP, str(fixture)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
            )
        )
        self.addCleanup(self.stop)

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def until(self, word):
        seen = b""
        for _ in range(10):
            if not select.select([self.proc.stdout], [], [], 3)[0]:
                break
            data = os.read(self.proc.stdout.fileno(), 65536)
            if not data:
                break
            seen += data
            if word in seen:
                return seen
        self.fail("Expected provider output")

    def test_manual_confirmation_and_stop(self):
        self.launch("""import time
print('confirm?',flush=True)
input()
print('confirmed',flush=True)
time.sleep(20)
""")
        self.assertNotIn(b"confirmed", self.until(b"confirm?"))
        self.proc.stdin.write(b"enter\n")
        self.proc.stdin.flush()
        self.until(b"confirmed")
        self.proc.terminate()
        self.assertEqual(self.proc.wait(timeout=5), 0)

    def test_keys_and_provider_exit(self):
        self.launch("""import os, tty
tty.setraw(0)
print('ready', flush=True)
data = b''.join(os.read(0,1) for _ in range(8))
print(data.hex(), flush=True)
""")
        self.until(b"ready")
        for chunk in [b"ignored\nu", b"p\ndown\nescape\nenter\n"]:
            self.proc.stdin.write(chunk)
            self.proc.stdin.flush()
        self.until(b"1b5b411b5b421b0d")
        self.assertEqual(self.proc.wait(timeout=5), 0)

    def test_app_stdin_eof_stops_provider(self):
        self.launch("""import time
print('ready', flush=True)
time.sleep(20)
""")
        self.until(b"ready")
        self.proc.stdin.close()
        self.assertEqual(self.proc.wait(timeout=5), 0)

    def test_provider_exit_cleans_up_stubborn_child_holding_pty(self):
        self.launch("""import os, signal, time
from pathlib import Path
if os.fork() == 0:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path('pid').write_text(str(os.getpid()))
    print('child running', flush=True)
    time.sleep(20)
else:
    input()
""")
        self.until(b"child running")
        pid = int((self.folder / "pid").read_text())
        self.proc.stdin.write(b"enter\n")
        self.proc.stdin.flush()
        self.assertEqual(self.proc.wait(timeout=5), 0)
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.02)
        self.fail("A provider child survived the end of the session")
