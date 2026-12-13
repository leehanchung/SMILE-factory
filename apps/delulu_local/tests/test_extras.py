import json
import sqlite3
import stat
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from delulu import extras

MS = 1735689600000


class ExtrasTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "data"
        self.apps = self.home / "Library/Application Support"

    def sync(self):
        return extras.sync(self.data, self.home)

    def exported(self, provider):
        (path,) = (self.data / "extras" / provider).glob("*.jsonl")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertNotIn("secret", path.read_text())
        return path, [json.loads(s) for s in path.read_text().splitlines()]

    def test_cursor_headers_in_order_no_thoughts_or_unrelated_keys(self):
        db = self.apps / "Cursor/User/globalStorage/state.vscdb"
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE cursorDiskKV(key TEXT PRIMARY KEY,value TEXT)")
            data = {
                "composerData:one": {
                    "composerId": "one",
                    "createdAt": MS,
                    "fullConversationHeadersOnly": [
                        {"bubbleId": b} for b in ("u", "h", "a", "empty")
                    ],
                },
                "bubbleId:one:a": {"type": 2, "text": "answer", "allThinkingBlocks": ["secret"]},
                "bubbleId:one:h": {"type": 2, "text": "secret", "isThought": True},
                "bubbleId:one:u": {
                    "type": 1,
                    "text": "question",
                    "timingInfo": {"clientStartTime": 5},
                },
                "other": {"type": 1, "text": "secret"},
            }
            conn.executemany(
                "INSERT INTO cursorDiskKV VALUES (?,?)",
                [(k, json.dumps(v)) for k, v in data.items()]
                + [("composerData:null", None), ("bubbleId:one:empty", None)],
            )
            conn.commit()
        before = db.read_bytes()
        self.assertEqual(self.sync(), {"extra_files": 1, "extra_errors": 0})
        path, rows = self.exported("cursor")
        self.assertEqual([r["type"] for r in rows], ["user", "assistant"])
        self.assertTrue(rows[0]["timestamp"].startswith("2025-01-01"))
        ino = path.stat().st_ino
        self.assertEqual(self.sync()["extra_files"], 1)
        self.assertEqual(path.stat().st_ino, ino)
        self.assertEqual(db.read_bytes(), before)

    def test_workspace_nonempty_chats_and_symlinks(self):
        for app in ("Code", "Cursor"):
            folder = self.apps / app / "User/workspaceStorage/key/chatSessions"
            folder.mkdir(parents=True)
            (folder / "one.json").write_text(
                json.dumps(
                    {
                        "sessionId": "one",
                        "requests": [
                            {
                                "timestamp": MS,
                                "message": {"text": "question"},
                                "response": [
                                    {"kind": "thinking", "value": "secret"},
                                    {"kind": "toolInvocation", "value": "secret"},
                                    {"value": "answer"},
                                ],
                            }
                        ],
                    }
                )
            )
            (folder / "empty.json").write_text('{"requests":[]}')
            (folder / "bad.json").write_text("{")
            (folder / "other.json").symlink_to(folder / "one.json")
        self.assertEqual(self.sync()["extra_files"], 2)
        for provider in ("cursor", "vscode"):
            _, rows = self.exported(provider)
            self.assertEqual([r["message"]["content"] for r in rows], ["question", "answer"])

    def test_codex_projects_only_missing_rollouts(self):
        root = self.home / ".codex"
        root.mkdir()
        sessions = [f"12345678-1234-1234-1234-{i:012d}" for i in range(3)]
        for i, folder in enumerate(("sessions/2025", "archived_sessions")):
            (root / folder).mkdir(parents=True)
            (root / folder / f"rollout-{sessions[i]}.jsonl{'.zst' if i else ''}").touch()
        with closing(sqlite3.connect(root / "thread_history_1.sqlite")) as conn:
            conn.execute(
                "CREATE TABLE thread_items(thread_id,rollout_ordinal,item_type,created_at_ms,item_json)"
            )
            for session in sessions:
                for n, (kind, body) in enumerate(
                    [
                        ("userMessage", {"content": [{"type": "text", "text": "question"}]}),
                        ("reasoning", {"text": "secret"}),
                        ("agentMessage", {"text": "secret", "phase": "analysis"}),
                        ("agentMessage", {"text": "answer"}),
                    ]
                ):
                    conn.execute(
                        "INSERT INTO thread_items VALUES (?,?,?,?,?)",
                        (session, n, kind, MS, json.dumps(body)),
                    )
            conn.commit()
        self.assertEqual(self.sync(), {"extra_files": 1, "extra_errors": 0})
        _, rows = self.exported("codex")
        self.assertEqual([r["sessionId"] for r in rows], [sessions[2]] * 2)
        self.assertEqual([r["message"]["content"] for r in rows], ["question", "answer"])
