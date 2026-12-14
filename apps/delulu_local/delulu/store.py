"""Private, rebuildable search index and a separate durable transcript collection."""

from __future__ import annotations

import fcntl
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

from . import extras, locations, retention, traces
from .locations import trace_root

DATA = locations.APP_SUPPORT
DB = DATA / "traces.sqlite3"
VAULT = locations.NOTES
CHIEF = locations.PROJECT


def prepare(data: Path) -> None:
    # The collection must already exist. Only create its children, one level at a time.
    if data.is_relative_to(locations.TRACES):
        if data == trace_root(locations.APP_SUPPORT):
            return
        data.mkdir(mode=0o700, exist_ok=True)
    else:
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
    locations.require_private(data)


def atomic(path: Path, body: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
        finally:
            Path(f.name).unlink(missing_ok=True)


def _preserve_previous(old, new):
    if not old.exists():
        return
    # Compare decompressed bytes. Only pure appends can discard the old container.
    with zstd.open(old, "rb") as before, zstd.open(new, "rb") as after:
        while chunk := before.read(256 * 1024):
            if chunk != after.read(len(chunk)):
                os.link(old, old.with_name(f"{old.stem}.{time.time_ns()}.zst"))
                return


_BAD_STREAM = (OSError, EOFError, zstd.ZstdError)


def _digest(path, *, compressed=True, limit=None):
    """Read through the frame terminator, including for a zero-byte payload."""
    h = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as raw:
        info = os.fstat(raw.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise PermissionError("Expected an owned regular file")
        if compressed:
            with zstd.open(raw, "rb") as reader:
                while block := reader.read(256 * 1024):
                    h.update(block)
        else:
            while limit:
                block = raw.read(min(limit, 256 * 1024))
                if not block:
                    raise EOFError("Original shortened")
                h.update(block)
                limit -= len(block)
    return h.digest()


def _mirror(path: Path, dest: Path, signature: tuple, *, repair_digest=None) -> None:
    # For append-only JSONL, capture exactly the indexed prefix even when
    # another turn arrives between the scan and the copy.
    inode, size, mtime = signature
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:

        def check():
            st = os.fstat(src.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_ino != inode:
                raise OSError("Source changed")
            if (st.st_size, st.st_mtime_ns) != (size, mtime) and not (
                path.suffix == ".jsonl" and st.st_size > size
            ):
                raise OSError("Source changed")
            return traces._checkpoint(src, size)

        initial = check()
        src.seek(0)
        with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
            try:
                if path.suffix in (".zst", ".zstd"):
                    shutil.copyfileobj(src, tmp, length=256 * 1024)
                elif not size:
                    # Closing an unwritten ZstdFile otherwise produces no frame.
                    tmp.write(zstd.compress(b""))
                else:
                    with zstd.open(tmp, "wb", level=2) as output:
                        remaining = size
                        while remaining:
                            part = src.read(min(remaining, 256 * 1024))
                            if not part:
                                raise OSError("Truncated during capture")
                            output.write(part)
                            remaining -= len(part)
                if check() != initial:
                    raise OSError("Source changed during copy")
                tmp.flush()
                os.fsync(tmp.fileno())
                # Already-compressed inputs can end halfway through a live frame.
                if path.suffix in (".zst", ".zstd") or repair_digest is not None:
                    captured = _digest(Path(tmp.name))
                    if repair_digest is not None and captured != repair_digest:
                        raise OSError("Replacement disagrees with verified original")
                if dest.is_symlink():
                    raise PermissionError("Unexpected archive symlink")
                if repair_digest is None:
                    _preserve_previous(dest, tmp.name)
                else:
                    # Recheck the original by name in case it vanished or rotated
                    # while the open descriptor still pointed at the old file.
                    if _source_state(path, signature) not in ("verified", "prefix"):
                        raise OSError("Original no longer available")
                    if dest.exists():
                        os.link(dest, dest.with_name(f"{dest.stem}.{time.time_ns()}.invalid.zst"))
                os.replace(tmp.name, dest)
            finally:
                Path(tmp.name).unlink(missing_ok=True)


def archive(db: Path) -> dict:
    # Never evict a copy just because a client rotated or removed its original.
    folder = trace_root(db.parent.absolute()) / "archive"
    prepare(folder)
    catalog = traces.archive_catalog(folder.parent)
    if not catalog.exists():
        catalog.touch(mode=0o600, exist_ok=False)
    copied = deferred = 0
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("ATTACH DATABASE ? AS retained", (str(catalog),))
        conn.execute("""CREATE TABLE IF NOT EXISTS retained.copies(
            id TEXT PRIMARY KEY, path TEXT, inode INTEGER, size INTEGER, mtime INTEGER,
            provider TEXT)""")
        # Upgrade existing copies while the old index still has their original paths.
        if conn.execute("SELECT 1 FROM main.sqlite_master WHERE name='copies'").fetchone():
            conn.execute(
                """INSERT OR IGNORE INTO retained.copies
                SELECT c.id,c.path,c.inode,c.size,c.mtime,t.provider
                FROM main.copies c LEFT JOIN traces t USING(id)
                WHERE c.path != ? || c.id || '.jsonl.zst'""",
                (str(folder) + "/",),
            )
        existing = {key for key, _ in traces.archive_files(folder)}
        rows = [
            r[:6]
            for r in conn.execute("""SELECT t.id,t.path,t.inode,t.size,t.mtime,t.provider,
            c.id IS NULL OR t.size!=c.size OR t.mtime!=c.mtime OR t.inode!=c.inode OR t.path!=c.path
            FROM traces t LEFT JOIN retained.copies c ON t.id=c.id
            WHERE NOT EXISTS (SELECT 1 FROM bronze_refs b WHERE b.id=t.id)""")
            if (r[6] or r[0] not in existing) and Path(r[1]) != folder / f"{r[0]}.jsonl.zst"
        ]
        for key, name, inode, size, mtime, provider in rows:
            if shutil.disk_usage(folder).free < 2_000_000_000 + size:
                deferred = len(rows) - copied
                break
            try:
                _mirror(Path(name), folder / f"{key}.jsonl.zst", (inode, size, mtime))
            except OSError, EOFError, zstd.ZstdError:
                deferred += 1
                continue
            conn.execute(
                "INSERT OR REPLACE INTO retained.copies VALUES (?,?,?,?,?,?)",
                (key, name, inode, size, mtime, provider),
            )
            copied += 1
            if copied % 64 == 0:
                conn.commit()
        conn.commit()
        existing.update(row[0] for row in conn.execute("SELECT id FROM retained.copies"))
        stored = len(existing)
    return {"copied": copied, "deferred": deferred, "stored": stored}


def _source_state(path, signature):
    inode, size, mtime = signature
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_ino != inode:
        return "changed"
    if (info.st_size, info.st_mtime_ns) == (size, mtime):
        return "verified"
    if path.suffix == ".jsonl" and info.st_size > size:
        return "prefix"
    return "changed"


def _audit_one(path, dest, signature, repair):
    """Return result and whether the original could be compared."""
    if dest.is_symlink():
        return "unresolved"
    try:
        archived = _digest(dest)
    except _BAD_STREAM:
        archived = None
    if path is None or path == dest:
        return "archive_only" if archived is not None else "unresolved"
    try:
        state = _source_state(path, signature)
        if state == "changed":
            return "changed" if archived is not None else "unresolved"
        expected = _digest(path, compressed=path.suffix in (".zst", ".zstd"), limit=signature[1])
        if _source_state(path, signature) != state:
            return "changed" if archived is not None else "unresolved"
    except FileNotFoundError:
        return "archive_only" if archived is not None else "unresolved"
    except _BAD_STREAM:
        return "invalid_source" if archived is not None else "unresolved"
    if expected == archived:
        return state
    if repair and shutil.disk_usage(dest.parent).free > 2_000_000_000 + signature[1]:
        try:
            _mirror(path, dest, signature, repair_digest=expected)
        except _BAD_STREAM:
            return "unresolved"
        return "repaired"
    return "unresolved"


def verify_archive(data: Path, *, repair=False) -> dict:
    """Verify primary copies against their recorded source snapshots under the scan lock.

    A readable orphan is reported separately: absent source bytes cannot be
    independently verified. Never replace it with a new or different source.
    """
    data = data.absolute()
    db = data / "traces.sqlite3"
    folder = trace_root(db.parent) / "archive"
    if any(p.is_symlink() for p in (data, db, folder, data / "scan.lock")):
        raise PermissionError("Unexpected link in archive")
    counts = {
        "checked": 0,
        "verified": 0,
        "prefix": 0,
        "archive_only": 0,
        "changed": 0,
        "invalid_source": 0,
        "unresolved": 0,
        "repaired": 0,
        "unresolved_ids": [],
    }
    with (data / "scan.lock").open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Older collectors recorded source signatures in the search index.
        sources = {}
        for catalog in (traces.archive_catalog(folder.parent), db):
            with traces.archive_reader(catalog) as conn:
                if conn is not None:
                    sources = {
                        key: (Path(name), (inode, size, mtime))
                        for key, name, inode, size, mtime in conn.execute(
                            "SELECT id,path,inode,size,mtime FROM copies"
                        )
                    }
                    break
        # Legacy copies may have no source signature. Check their frames only.
        for key, _ in traces.archive_files(folder):
            sources.setdefault(key, (None, None))
        for key, (path, signature) in sources.items():
            if not re.fullmatch("[a-f0-9]{32}", key):
                raise ValueError("Invalid archive ID")
            dest = folder / f"{key}.jsonl.zst"
            result = _audit_one(path, dest, signature, repair)
            counts["checked"] += 1
            counts[result] += 1
            if result == "unresolved":
                counts["unresolved_ids"].append(key)
    return counts


def collect(data=DATA, home=None) -> dict:
    prepare(data)
    with (data / "scan.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"scanning": True}
        db = data / "traces.sqlite3"
        added = extras.sync(trace_root(data), home or Path.home())
        counts = traces.scan(db, home or Path.home())
        counts.update(added)
        counts.update(archive(db))
        counts.update(retention.sync(trace_root(data), home or Path.home()))
        counts["checked"] = time.time()
        atomic(data / "index.json", json.dumps(counts).encode())
        return counts


if __name__ == "__main__":
    os.umask(0o077)
    print(collect())
