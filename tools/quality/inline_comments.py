"""Check added source lines in the Git index or a branch against its merge base."""

import argparse
import io
import os
import re
import subprocess
import sys
import tokenize
from functools import cache
from pathlib import PurePosixPath

import tree_sitter_bash
import tree_sitter_javascript
import tree_sitter_swift
import tree_sitter_typescript
from tree_sitter import Language, Parser, Query, QueryCursor

GRAMMARS = {
    "swift": tree_sitter_swift.language,
    "sh": tree_sitter_bash.language,
    "bash": tree_sitter_bash.language,
    **dict.fromkeys(("js", "jsx", "cjs", "mjs"), tree_sitter_javascript.language),
    **dict.fromkeys(("ts", "mts", "cts"), tree_sitter_typescript.language_typescript),
    "tsx": tree_sitter_typescript.language_tsx,
}
DIRECTIVE = re.compile(
    r"#\s*(?:noqa(?:\s*:\s*[A-Z]+\d+(?:,\s*[A-Z]+\d+)*)?"
    r"|type:\s*ignore(?:\[[\w, -]+\])?|pragma:\s*no (?:cover|branch)"
    r"|fmt:\s*skip|isort:\s*skip)(?:\s+-\s+.+)?\s*",
    re.IGNORECASE,
)
HUNK = re.compile(rb"^@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
DIFF = (
    "diff",
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--diff-algorithm=myers",
)


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)


def changes(revisions):
    raw = git(
        *DIFF,
        "--raw",
        "-z",
        "--no-abbrev",
        "-M",
        "--diff-filter=ACMRT",
        *revisions,
        "--",
    )
    fields = iter(raw.rstrip(b"\0").split(b"\0")) if raw else ()
    for header in fields:
        _, mode, old, new, status = header.decode("ascii").split()
        path = next(fields)
        if status.startswith(("R", "C")):
            path = next(fields)
        suffix = PurePosixPath(os.fsdecode(path)).suffix.lower().lstrip(".")
        if mode.startswith("100") and (suffix in GRAMMARS or suffix in {"py", "pyi"}):
            yield os.fsdecode(path), suffix, old, new


def added_lines(old, new):
    if not old.strip("0"):
        return None
    patch = git(*DIFF, "--unified=0", "--text", old, new)
    lines = set()
    for start, count in HUNK.findall(patch):
        lines.update(range(int(start), int(start) + int(count or 1)))
    return lines


@cache
def parser_for(suffix):
    language = Language(GRAMMARS[suffix]())
    query = "(comment) @comment"
    if suffix == "swift":
        query += " (multiline_comment) @comment"
    return Parser(language), Query(language, query)


def comments(body, suffix):
    if suffix in {"py", "pyi"}:
        for token in tokenize.tokenize(io.BytesIO(body).readline):
            if (
                token.type == tokenize.COMMENT
                and token.line[: token.start[1]].strip()
                and not DIRECTIVE.fullmatch(token.string)
            ):
                yield token.start[0]
        return

    parser, query = parser_for(suffix)
    tree = parser.parse(body)
    nodes = QueryCursor(query).captures(tree.root_node).get("comment", ())
    for node in nodes:
        row, column = node.start_point
        prefix = body[node.start_byte - column : node.start_byte].strip()
        if prefix == b"{" and node.parent.type == "jsx_expression":
            continue
        if prefix:
            yield row + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--base")
    args = parser.parse_args()
    revisions = ("--cached",)
    if args.base == "":
        parser.error("base revision must not be empty")
    base = args.base or os.environ.get("PRE_COMMIT_FROM_REF")
    if base:
        head = "HEAD" if args.base else os.environ["PRE_COMMIT_TO_REF"]
        start = git("merge-base", "--", base, head).decode().strip()
        revisions = (start, head)
    failed = False
    for path, suffix, old, new in changes(revisions):
        added = added_lines(old, new)
        if added == set():
            continue
        try:
            issues = set(comments(git("cat-file", "blob", new), suffix))
        except (tokenize.TokenError, SyntaxError, UnicodeError, LookupError):
            print(f"{path}: cannot parse source for inline comments", file=sys.stderr)
            failed = True
            continue
        for number in sorted(issues if added is None else issues & added):
            print(
                f"{path}:{number}: inline comment. Clarify the code or explain why above it."
            )
            failed = True
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (subprocess.CalledProcessError, KeyError):
        sys.exit(
            "Cannot compare Git snapshots. Check the base revision and fetch history."
        )
