"""Recover an archived artifact to a fresh private directory, leaving clients untouched."""

import argparse
import json
import os
import re
import shutil
import sqlite3
import tempfile
from compression import zstd
from contextlib import closing
from pathlib import Path

from . import retention
from .locations import trace_root
from .store import DATA, atomic, prepare, verify_archive


def _target(data):
    path = data / "recovered"
    prepare(data)
    prepare(path)
    return Path(tempfile.mkdtemp(dir=path))


def revisions(data, query):
    data = trace_root(data)
    db = data / "agy-archive.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(
            """SELECT id,path,captured_ns FROM revisions
            WHERE instr(path,?) ORDER BY id DESC LIMIT 100""",
            (query,),
        ).fetchall()


def revision(data, number):
    data = trace_root(data)
    db = data / "agy-archive.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT path FROM revisions WHERE id=?", (number,)).fetchone()
    if not row:
        raise ValueError("Unknown revision")
    name = Path(row[0]).name
    if not name or name in (".", ".."):
        raise ValueError("Invalid archived filename")
    body = retention.read_revision(data, number)
    wal = retention.read_revision(data, number, wal=True)
    dest = _target(data) / name
    atomic(dest, body)
    if wal:
        atomic(dest.with_name(name + "-wal"), wal)
    return dest


def transcript(data, key):
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Expected a transcript ID")
    data = trace_root(data)
    source = data / "archive" / (key + ".jsonl.zst")
    if not source.is_file() or source.is_symlink():
        raise ValueError("Transcript not found")
    dest = _target(data) / (key + ".jsonl")
    with (
        zstd.open(source, "rb") as src,
        os.fdopen(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out,
    ):
        shutil.copyfileobj(src, out)
    return dest


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--find", metavar="FILE_OR_SESSION")
    options.add_argument("--revision", type=int)
    options.add_argument("--transcript", metavar="ID")
    options.add_argument(
        "--verify",
        action="store_true",
        help="Check main archive frames and compare available source bytes",
    )
    options.add_argument(
        "--repair",
        action="store_true",
        help="Verify and rebuild bad copies from matching sources, retaining old bytes",
    )
    args = parser.parse_args()
    if args.verify or args.repair:
        counts = verify_archive(DATA, repair=args.repair)
        print(json.dumps(counts))
        if counts["unresolved"] or counts["invalid_source"]:
            raise SystemExit(1)
    elif args.find is not None:
        for number, path, _timestamp in revisions(DATA, args.find):
            print(number, path)
    elif args.revision is not None:
        print(revision(DATA, args.revision))
    else:
        print(transcript(DATA, args.transcript))


if __name__ == "__main__":
    main()
