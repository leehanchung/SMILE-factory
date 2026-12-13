"""Keep additional agy and legacy client trace revisions outside the rebuildable search index.

The ordinary collector already saves transcript_full.jsonl (or its short
fallback). Here, preserve the underlying conversations and other event streams.
No files are removed when a source disappears or gets shorter.
"""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import time
from compression import zstd
from contextlib import closing
from pathlib import Path

_DB = "agy-archive.sqlite3"
_RESERVE = 3_000_000_000
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_ID = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
_WRAPPER = r"\d{8}-\d{6}(?:-\d+)?\.jsonl"
# Keys match exactly one path component. Leaves are regular files only. Don't
# crawl user uploads, arbitrary artifacts, terminal state, account or auth data.
_CLIENT = {
    r"history\.jsonl": None,
    "log": {r"cli-\d{8}_\d{6}\.log": None},
    "conversations": {_ID + r"\.(db|pb)": None},
    "brain": {
        _ID: {
            r"(task|implementation_plan|walkthrough)\.md": None,
            r"\.system_generated": {
                "logs": {r"transcript\.jsonl": None},
                "steps": {r"\d+": {r"(output\.txt|content\.md)": None}},
                "tasks": {r"task-\d+\.log": None},
                "messages": {_ID + r"\.json": None, "undelivered": {_ID: None}},
                "subagents": {_ID + r"\.json": None},
            },
        }
    },
}
_HOME = {
    r"\.gemini": {"antigravity(-cli)?": _CLIENT},
    r"\.codex": {r"history\.jsonl": None},
    r"\.codeium": {"windsurf": {"cascade": {_ID + r"\.pb": None}}},
    r"\.claude": {r"history\.jsonl": None, "agy-logs": {_WRAPPER: None}},
}
_TEMP = {"agy-logs": {_WRAPPER: None}, "agy-stream-" + _WRAPPER: None}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS chunks (
    sha256 TEXT PRIMARY KEY, compressed BLOB NOT NULL
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS revisions (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, captured_ns INTEGER NOT NULL,
    signature TEXT NOT NULL, blocks TEXT NOT NULL, wal_blocks TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS history ON revisions(path, id DESC);
"""


def _walk(path, fd, rules):
    """Pin parent directories so a concurrent symlink swap can't redirect reads."""
    with os.scandir(fd) as entries:
        for entry in entries:
            for pattern, children in rules.items():
                if not re.fullmatch(pattern, entry.name):
                    continue
                if children is None:
                    yield path / entry.name, fd
                    break
                try:
                    child = os.open(entry.name, _DIRECTORY, dir_fd=fd)
                except OSError:
                    break
                try:
                    if os.fstat(child).st_uid == os.getuid():
                        yield from _walk(path / entry.name, child, children)
                finally:
                    os.close(child)
                break


def _roots(home):
    yield home, _HOME
    # Never consult a real temp directory when scanning a synthetic home.
    if home == Path.home():
        for root in {Path("/private/tmp"), Path(tempfile.gettempdir()).resolve()}:
            yield root, _TEMP


def _sources(home):
    for root, rules in _roots(home):
        try:
            fd = os.open(root, _DIRECTORY)
        except FileNotFoundError:
            continue
        try:
            if os.fstat(fd).st_uid == os.getuid() or root == Path("/private/tmp"):
                yield from _walk(root, fd, rules)
        finally:
            os.close(fd)


def _signature(folder, name):
    info = os.stat(name, dir_fd=folder, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
        raise PermissionError("Expected an owned regular trace file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _pair(folder, path):
    # A SQLite WAL holds committed changes not necessarily in the main file.
    # Pair it with the exact database revision. The SHM file is transient.
    main = _signature(folder, path.name)
    wal = None
    if path.suffix == ".db":
        try:
            wal = _signature(folder, path.name + "-wal")
        except FileNotFoundError:
            pass
    return main, wal


def _capture(conn, folder, name, signature, block_size):
    if not signature:
        return []
    blocks = []
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != signature[:2] or info.st_uid != os.getuid():
            raise OSError("Source changed before capture")
        remaining = signature[2]
        while remaining:
            chunk = source.read(min(remaining, block_size))
            if not chunk:
                raise OSError("Source truncated during capture")
            remaining -= len(chunk)
            key = hashlib.sha256(chunk).hexdigest()
            if not conn.execute("SELECT 1 FROM chunks WHERE sha256=?", (key,)).fetchone():
                conn.execute(
                    "INSERT INTO chunks VALUES (?,?)", (key, zstd.compress(chunk, level=2))
                )
            blocks.append(key)
    return blocks


def _record(conn, folder, path, data):
    main, wal = _pair(folder, path)
    signature = json.dumps((main, wal))
    last = conn.execute(
        "SELECT signature FROM revisions WHERE path=? ORDER BY id DESC LIMIT 1", (str(path),)
    ).fetchone()
    if last and last[0] == signature:
        return "agy_skipped"
    binary = path.suffix in (".db", ".pb")
    size = main[2] + (wal[2] if wal else 0)
    if (
        size > (128 if binary else 32) * 1024**2
        or shutil.disk_usage(data).free < _RESERVE + size * 2
    ):
        return "agy_deferred"
    # Reuse unchanged blocks across appends, rewrites and even different files.
    blocks = _capture(conn, folder, path.name, main, 128 * 1024 if binary else 16 * 1024)
    journal = _capture(conn, folder, path.name + "-wal", wal, 128 * 1024)
    if (main, wal) != _pair(folder, path):
        raise OSError("Source changed while being archived")
    conn.execute(
        "INSERT INTO revisions(path,captured_ns,signature,blocks,wal_blocks) VALUES (?,?,?,?,?)",
        (str(path), time.time_ns(), signature, json.dumps(blocks), json.dumps(journal)),
    )
    return "agy_copied"


def _archive_path(data):
    db = data / _DB
    for suffix in ("", "-shm", "-wal", "-journal"):
        path = data / (_DB + suffix)
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_mode & 0o077
        ):
            raise PermissionError("Expected a private archive file")
    return db


def sync(data: Path, home: Path) -> dict[str, int]:
    """Record stable, changed agy files. Run under the collector's scan lock."""
    from .store import prepare

    prepare(data)
    db = _archive_path(data)
    if not db.exists():
        db.touch(mode=0o600, exist_ok=False)
    counts = {"agy_files": 0, "agy_copied": 0, "agy_skipped": 0, "agy_deferred": 0}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(_SCHEMA)
        for path, folder in _sources(home):
            counts["agy_files"] += 1
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            conn.execute("SAVEPOINT trace")
            try:
                counts[_record(conn, folder, path, data)] += 1
            except OSError:
                conn.execute("ROLLBACK TO trace")
                counts["agy_deferred"] += 1
            finally:
                conn.execute("RELEASE trace")
            if counts["agy_files"] % 32 == 0:
                conn.commit()
        conn.commit()
        counts["agy_revisions"], counts["agy_stored"] = conn.execute(
            "SELECT count(*), count(DISTINCT path) FROM revisions"
        ).fetchone()
        counts["agy_bytes"] = (
            conn.execute("PRAGMA page_count").fetchone()[0]
            * conn.execute("PRAGMA page_size").fetchone()[0]
        )
    return counts


def read_revision(data: Path, revision: int, *, wal: bool = False) -> bytes:
    """Recover exact bytes by revisions.id, optionally the paired SQLite WAL."""
    db = _archive_path(data)
    with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute(
            "SELECT blocks,wal_blocks FROM revisions WHERE id=?", (revision,)
        ).fetchone()
        if row is None:
            raise KeyError(revision)
        result = bytearray()
        for key in json.loads(row[int(wal)]):
            block = conn.execute("SELECT compressed FROM chunks WHERE sha256=?", (key,)).fetchone()
            if not block:
                raise OSError("Missing archived chunk")
            raw = zstd.decompress(block[0])
            if hashlib.sha256(raw).hexdigest() != key:
                raise OSError("Corrupt archived chunk")
            result.extend(raw)
        return bytes(result)
