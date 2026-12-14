"""Fast, safe, read-only Obsidian vault search and note reading.

Stdlib-only implementation designed for a phone-accessible local personal agent.
Never follows symlinks, never traverses hidden directories or files, and bounds
all resource usage (file counts, directory depth, bytes scanned, snippet length,
result count, and read length).
"""

from __future__ import annotations

import codecs
import errno
import heapq
import io
import os
import pathlib
import re
import stat
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain

__all__ = [
    "MAX_LIMIT",
    "MAX_READ_CHARS",
    "MAX_SNIPPET_CHARS",
    "read",
    "search",
]

# Publicly observable bounds
MAX_READ_CHARS: int = 32_000
MAX_LIMIT: int = 100
MAX_SNIPPET_CHARS: int = 240

# Internal resource and safety bounds
_MAX_DEPTH: int = 32
_MAX_DIRS_SCANNED: int = 10_000
_MAX_FILES_SCANNED: int = 50_000
_MAX_PATH_CHARS: int = 4_096
_MAX_QUERY_CHARS: int = 512
_MAX_QUERY_TOKENS: int = 16
_SEARCH_CHUNK_BYTES: int = 64 * 1024
_MAX_TOTAL_SEARCH_BYTES: int = 128 * 1024 * 1024

# Exact upper bound on points that Phase 2 (_score_content) can add:
# phrase (120) + all-tokens (80) + combined-tokens (60) + heading (30) + freq (25)
_MAX_CONTENT_BONUS: int = 315

_WHITESPACE_RE = re.compile(r"\s+")
_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n.*?\r?\n---[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)

_SYMLINK_ERRNOS: frozenset[int] = frozenset(
    err for err in (errno.ELOOP, getattr(errno, "EMLINK", None)) if err is not None
)

_SUPPORTS_SAFE_DIR_FD: bool = (
    os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_DIRECTORY")
)


@dataclass(slots=True)
class _HeapItem:
    """Min-heap wrapper where smaller means worse (evicted first)."""

    score: int
    path: str
    title: str
    snippet: str

    def __lt__(self, other: _HeapItem) -> bool:
        if self.score != other.score:
            return self.score < other.score
        return self.path > other.path


def _coerce_root(root: pathlib.Path) -> pathlib.Path:
    if isinstance(root, pathlib.Path):
        return root
    if isinstance(root, str):
        if not root:
            raise ValueError("Vault root path cannot be empty")
        return pathlib.Path(root)
    if isinstance(root, os.PathLike):
        return pathlib.Path(root)
    raise ValueError("root must be a pathlib.Path")


def _validate_and_open_root(root_path: pathlib.Path) -> int:
    try:
        st = os.lstat(root_path)
    except FileNotFoundError:
        raise FileNotFoundError(f"Vault root does not exist: {root_path}") from None
    except OSError as exc:
        raise ValueError(f"Invalid vault root: {root_path}") from exc

    if stat.S_ISLNK(st.st_mode):
        raise ValueError("Vault root must not be a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError("Vault root must be a directory")

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    if hasattr(os, "O_CLOEXEC"):
        flags |= os.O_CLOEXEC

    try:
        fd = os.open(root_path, flags)
    except FileNotFoundError:
        raise FileNotFoundError(f"Vault root does not exist: {root_path}") from None
    except OSError as exc:
        if exc.errno in _SYMLINK_ERRNOS:
            raise ValueError("Vault root must not be a symlink") from exc
        if exc.errno == errno.ENOTDIR:
            raise ValueError("Vault root must be a directory") from exc
        raise

    try:
        fd_st = os.fstat(fd)
        if not stat.S_ISDIR(fd_st.st_mode):
            raise ValueError("Vault root must be a directory")
    except Exception:
        os.close(fd)
        raise

    return fd


def _validate_root_fallback(root_path: pathlib.Path) -> pathlib.Path:
    try:
        st = os.lstat(root_path)
    except FileNotFoundError:
        raise FileNotFoundError(f"Vault root does not exist: {root_path}") from None
    except OSError as exc:
        raise ValueError(f"Invalid vault root: {root_path}") from exc

    if stat.S_ISLNK(st.st_mode):
        raise ValueError("Vault root must not be a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise ValueError("Vault root must be a directory")

    return root_path.resolve(strict=True)


def _validate_relative_md_path(path: str) -> tuple[str, ...]:
    if not isinstance(path, str):
        raise TypeError("path must be a string")
    if not path or len(path) > _MAX_PATH_CHARS:
        raise ValueError("Invalid note path")
    if "\x00" in path or "\\" in path:
        raise ValueError("Invalid characters in note path")
    if path.startswith("/") or (len(path) >= 2 and path[1] == ":" and path[0].isalpha()):
        raise ValueError("Note path must be relative")

    parts = path.split("/")
    if len(parts) > _MAX_DEPTH + 1:
        raise ValueError("Note path exceeds maximum directory depth")

    for part in parts:
        if not part or part in (".", ".."):
            raise ValueError("Path traversal or empty segment is not allowed")
        if part.startswith("."):
            raise ValueError("Hidden files and directories are not allowed")

    if not parts[-1].lower().endswith(".md"):
        raise ValueError("Only markdown (.md) files are allowed")

    return tuple(parts)


def _open_safe_file_at(root_fd: int, parts: tuple[str, ...]) -> int:
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    file_flags = os.O_RDONLY | os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        file_flags |= os.O_NONBLOCK
    if hasattr(os, "O_CLOEXEC"):
        dir_flags |= os.O_CLOEXEC
        file_flags |= os.O_CLOEXEC

    cur_fd = root_fd
    opened_intermediate: list[int] = []
    try:
        for dirname in parts[:-1]:
            try:
                next_fd = os.open(dirname, dir_flags, dir_fd=cur_fd)
            except FileNotFoundError:
                raise FileNotFoundError("/".join(parts)) from None
            except OSError as exc:
                if exc.errno in _SYMLINK_ERRNOS:
                    raise ValueError("Symlinks are not allowed") from exc
                if exc.errno == errno.ENOTDIR:
                    try:
                        st = os.stat(dirname, dir_fd=cur_fd, follow_symlinks=False)
                        if stat.S_ISLNK(st.st_mode):
                            raise ValueError("Symlinks are not allowed") from exc
                    except OSError:
                        pass
                    raise FileNotFoundError("/".join(parts)) from None
                raise
            if cur_fd != root_fd:
                os.close(cur_fd)
                opened_intermediate.pop()
            opened_intermediate.append(next_fd)
            cur_fd = next_fd

        try:
            file_fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
        except FileNotFoundError:
            raise FileNotFoundError("/".join(parts)) from None
        except OSError as exc:
            if exc.errno in _SYMLINK_ERRNOS:
                raise ValueError("Symlinks are not allowed") from exc
            raise
    finally:
        for fd in opened_intermediate:
            try:
                os.close(fd)
            except OSError:
                pass

    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Target path is not a regular file")
    except Exception:
        os.close(file_fd)
        raise

    return file_fd


def _open_safe_file_fallback(root_path: pathlib.Path, parts: tuple[str, ...]) -> int:
    root_real = _validate_root_fallback(root_path)
    current = root_real
    last_idx = len(parts) - 1

    for idx, part in enumerate(parts):
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            raise FileNotFoundError("/".join(parts)) from None
        except OSError as exc:
            raise ValueError(f"Invalid path: {'/'.join(parts)}") from exc

        if stat.S_ISLNK(st.st_mode):
            raise ValueError("Symlinks are not allowed")
        if idx == last_idx:
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("Target path is not a regular file")
        elif not stat.S_ISDIR(st.st_mode):
            raise FileNotFoundError("/".join(parts))

    target_real = current.resolve(strict=True)
    if not target_real.is_relative_to(root_real):
        raise ValueError("Path escapes vault root")

    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    if hasattr(os, "O_NONBLOCK"):
        flags |= os.O_NONBLOCK

    file_fd = os.open(target_real, flags)
    try:
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("Target path is not a regular file")
    except Exception:
        os.close(file_fd)
        raise

    return file_fd


def _read_text_bounded(file_fd: int, max_chars: int) -> str:
    try:
        raw_file = os.fdopen(file_fd, "rb", closefd=True)
    except Exception:
        os.close(file_fd)
        raise

    with (
        raw_file,
        io.TextIOWrapper(
            raw_file,
            encoding="utf-8",
            errors="replace",
            newline=None,
        ) as text_file,
    ):
        return text_file.read(max_chars)


@dataclass(slots=True)
class _SearchBudget:
    remaining: int

    def windows(self, fd: int, overlap: int) -> Iterator[tuple[str, int, int]]:
        """Keep enough context for a split phrase and its snippet, without rereading bytes."""
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        carry = ""
        prefix = 0
        remaining = min(self.remaining, os.fstat(fd).st_size)
        while remaining:
            raw = os.read(fd, min(remaining, _SEARCH_CHUNK_BYTES))
            remaining -= len(raw)
            self.remaining -= len(raw)
            final = not raw or not remaining
            text = carry + decoder.decode(raw, final=final)
            if not text.isascii():
                text = unicodedata.normalize("NFC", text)
            if final:
                yield text, prefix, len(text)
                break
            # Defer the tail so combining characters can compose across reads.
            end = len(text) - MAX_SNIPPET_CHARS
            if end <= prefix:
                carry = text
                continue
            yield text, prefix, end
            prefix = min(end, overlap)
            carry = text[end - prefix :]


def _normalize_text(text: str) -> str:
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFC", text).casefold()


def _score_title_and_path(
    norm_title: str,
    norm_path: str,
    norm_phrase: str,
    unique_tokens: tuple[str, ...],
) -> tuple[int, int, int]:
    score = 0
    num_tokens = len(unique_tokens)

    if norm_title == norm_phrase:
        score += 1000
    elif norm_title.startswith(norm_phrase):
        score += 700
    elif norm_phrase in norm_title:
        score += 500

    title_hits = 0
    boundary_hits = 0
    for tok in unique_tokens:
        idx = norm_title.find(tok)
        if idx != -1:
            title_hits += 1
            if idx == 0 or not norm_title[idx - 1].isalnum():
                boundary_hits += 1

    if title_hits == num_tokens:
        score += 400
    elif title_hits > 0:
        score += (250 * title_hits) // num_tokens

    score += min(60, boundary_hits * 20)

    path_hits = 0
    for tok in unique_tokens:
        if tok in norm_path:
            path_hits += 1

    if path_hits > title_hits:
        if path_hits == num_tokens:
            score += 150
        else:
            score += (80 * path_hits) // num_tokens

    return score, title_hits, path_hits


def _score_content(
    windows: Iterator[tuple[str, int, int]],
    norm_phrase: str,
    unique_tokens: tuple[str, ...],
    *,
    title_hits: int,
    path_hits: int,
    norm_path: str,
) -> tuple[int, str, str]:
    """Aggregate hits across windows, retaining only the best snippet source."""
    hits: set[str] = set()
    occurrences = 0
    heading = False
    best_text = best_term = ""
    for text, prefix, end in windows:
        if not best_text and (title_hits or path_hits):
            best_text = text
        # Keep lookahead available for snippets, but score each byte range once.
        folded = text[:end].casefold()
        # A token spanning the join counts once, as does one wholly in the overlap.
        counted = len(text[:prefix].casefold())
        matches = []
        for token in unique_tokens:
            start = max(0, counted - len(token) + 1)
            if folded.find(token, start) < 0:
                continue
            hits.add(token)
            matches.append(token)
            if occurrences < 13:
                occurrences += folded.count(token, start)
        if not matches:
            continue
        if best_term != norm_phrase:
            if norm_phrase in folded:
                best_text, best_term = text, norm_phrase
            elif not best_term:
                best_text, best_term = text, matches[0]
        if not heading and "#" in folded and len(hits) == len(unique_tokens):
            heading = any(
                line.lstrip(" ").startswith("#") and all(tok in line for tok in unique_tokens)
                for line in folded.splitlines()
            )

    if not hits:
        return 0, best_text, ""
    score = 120 if best_term == norm_phrase else 0
    score += 80 if len(hits) == len(unique_tokens) else (40 * len(hits)) // len(unique_tokens)
    if path_hits < len(unique_tokens) and all(
        tok in hits or tok in norm_path for tok in unique_tokens
    ):
        score += 60
    if heading:
        score += 30
    return score + min(25, occurrences * 2), best_text, best_term


def _strip_frontmatter(content: str) -> str:
    if not content.startswith("---"):
        return content
    match = _FRONTMATTER_RE.match(content[:2048])
    if match is not None:
        remainder = content[match.end() :].lstrip()
        if remainder:
            return remainder
    return content


def _match_start(text: str, term: str) -> int:
    """Map a casefolded match back to the original text, including expansions like ß."""
    folded = text.casefold()
    position = folded.index(term)
    if len(folded) == len(text):
        return position
    offset = 0
    for index, char in enumerate(text):
        offset += len(char.casefold())
        if offset > position:
            return index
    return len(text)


def _format_window_snippet(
    text: str, start: int, end: int, *, match: int = 0, match_end: int = 0
) -> str:
    n = len(text)
    win_start = max(0, start)
    win_end = min(n, end)

    if win_start > 0:
        ws_idx = -1
        lookahead_limit = min(match, win_start + 20)
        for i in range(win_start, lookahead_limit):
            if text[i].isspace():
                ws_idx = i
                break
        if ws_idx != -1 and ws_idx + 1 < win_end:
            win_start = ws_idx + 1

    has_prefix = win_start > 0
    has_suffix = win_end < n

    collapsed = _WHITESPACE_RE.sub(" ", text[win_start:win_end]).strip()
    if not collapsed:
        return ""

    prefix = "..." if has_prefix else ""
    if not has_suffix and len(prefix) + len(collapsed) <= MAX_SNIPPET_CHARS:
        return f"{prefix}{collapsed}"

    suffix = "..."
    max_body = MAX_SNIPPET_CHARS - len(prefix) - len(suffix)
    if len(collapsed) <= max_body:
        return f"{prefix}{collapsed}{suffix}"

    cut = collapsed[:max_body]
    last_space = cut.rfind(" ")
    if last_space > 0 and last_space >= max_body - 30 and last_space >= match_end - win_start:
        cut = cut[:last_space]
    return f"{prefix}{cut.rstrip()}{suffix}"


def _build_snippet(content: str, match_term: str) -> str:
    if not match_term:
        body = _strip_frontmatter(content)
        return _format_window_snippet(body, 0, MAX_SNIPPET_CHARS * 3)
    idx = _match_start(content, match_term)
    before = min(80, max(0, (MAX_SNIPPET_CHARS - len(match_term) - 6) // 2))
    return _format_window_snippet(
        content,
        idx - before,
        idx + len(match_term) + MAX_SNIPPET_CHARS,
        match=idx,
        match_end=idx + len(match_term),
    )


def _is_better(score: int, path: str, worst: _HeapItem) -> bool:
    if score != worst.score:
        return score > worst.score
    return path < worst.path


def _heap_push_bounded(heap: list[_HeapItem], item: _HeapItem, limit: int) -> None:
    if len(heap) < limit:
        heapq.heappush(heap, item)
    elif heap[0] < item:
        heapq.heapreplace(heap, item)


def search(
    root: pathlib.Path,
    query: str,
    limit: int = 20,
) -> list[dict[str, str]]:
    """Search markdown notes under an Obsidian vault root.

    Prefers title matches over content matches, never follows symlinks, skips
    hidden directories and files, and bounds resource usage and result sizes.
    """
    if not isinstance(query, str):
        raise TypeError("query must be a string")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if limit < 0:
        raise ValueError("limit must be non-negative")

    root_path = _coerce_root(root)
    if _SUPPORTS_SAFE_DIR_FD:
        root_fd = _validate_and_open_root(root_path)
    else:
        _validate_root_fallback(root_path)
        root_fd = -1

    try:
        effective_limit = min(limit, MAX_LIMIT)
        if effective_limit == 0:
            return []

        raw_query = query.strip()[:_MAX_QUERY_CHARS]
        if not raw_query:
            return []

        norm_query = _normalize_text(raw_query)
        raw_tokens = [tok for tok in norm_query.split() if tok][:_MAX_QUERY_TOKENS]
        if not raw_tokens:
            return []

        unique_tokens = tuple(dict.fromkeys(raw_tokens))
        norm_phrase = " ".join(raw_tokens)
        overlap = len(norm_phrase) + MAX_SNIPPET_CHARS

        # Phase 1: fast symlink-free, hidden-free directory walk + title/path scoring
        nonzero_candidates: list[tuple[int, str, str, tuple[str, ...], int, int, str]] = []
        zero_candidates: list[tuple[str, str, tuple[str, ...]]] = []

        stack: list[tuple[str, tuple[str, ...], int]] = [(os.fspath(root_path), (), 0)]
        dirs_scanned = 0
        files_scanned = 0

        while stack and dirs_scanned < _MAX_DIRS_SCANNED and files_scanned < _MAX_FILES_SCANNED:
            cur_dir, rel_prefix, depth = stack.pop()
            dirs_scanned += 1
            try:
                with os.scandir(cur_dir) as it:
                    entries = list(it)
            except OSError:
                continue

            subdirs: list[tuple[str, tuple[str, ...], int]] = []
            for entry in entries:
                name = entry.name
                if not name or name.startswith("."):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if depth < _MAX_DEPTH:
                            subdirs.append((entry.path, (*rel_prefix, name), depth + 1))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                except OSError:
                    continue

                if not name.lower().endswith(".md"):
                    continue

                files_scanned += 1
                parts = (*rel_prefix, name)
                rel_path = "/".join(parts)
                title = name[:-3]
                norm_title = _normalize_text(title)
                norm_path = _normalize_text(rel_path[:-3])

                tp_score, title_hits, path_hits = _score_title_and_path(
                    norm_title, norm_path, norm_phrase, unique_tokens
                )
                if tp_score > 0:
                    nonzero_candidates.append(
                        (
                            tp_score,
                            rel_path,
                            title,
                            parts,
                            title_hits,
                            path_hits,
                            norm_path,
                        )
                    )
                else:
                    zero_candidates.append((rel_path, title, parts))

                if files_scanned >= _MAX_FILES_SCANNED:
                    break

            if subdirs:
                subdirs.sort(key=lambda item: item[1], reverse=True)
                stack.extend(subdirs)

        # Phase 2: evaluate title/path hits first, then content-only hits if needed
        nonzero_candidates.sort(key=lambda item: (-item[0], item[1]))

        heap: list[_HeapItem] = []
        budget = _SearchBudget(_MAX_TOTAL_SEARCH_BYTES)

        def content_only():
            if len(heap) < effective_limit or _MAX_CONTENT_BONUS >= heap[0].score:
                zero_candidates.sort(key=lambda item: item[0])
                for path, title, parts in zero_candidates:
                    yield 0, path, title, parts, 0, 0, ""

        candidates = chain(nonzero_candidates, content_only())
        for base, path, title, parts, title_hits, path_hits, norm_path in candidates:
            if len(heap) >= effective_limit and base + _MAX_CONTENT_BONUS < heap[0].score:
                break
            if not budget.remaining and not base:
                break

            score = base
            content = term = ""
            if budget.remaining:
                try:
                    if _SUPPORTS_SAFE_DIR_FD:
                        fd = _open_safe_file_at(root_fd, parts)
                    else:
                        fd = _open_safe_file_fallback(root_path, parts)
                except OSError, ValueError:
                    continue
                try:
                    bonus, content, term = _score_content(
                        budget.windows(fd, overlap),
                        norm_phrase,
                        unique_tokens,
                        title_hits=title_hits,
                        path_hits=path_hits,
                        norm_path=norm_path,
                    )
                    score += bonus
                except OSError:
                    continue
                finally:
                    os.close(fd)

            if score and (len(heap) < effective_limit or _is_better(score, path, heap[0])):
                item = _HeapItem(score, path, title, _build_snippet(content, term))
                _heap_push_bounded(heap, item, effective_limit)

        heap.sort(reverse=True)
        return [
            {
                "path": item.path,
                "title": item.title,
                "snippet": item.snippet,
            }
            for item in heap
        ]
    finally:
        if root_fd >= 0:
            os.close(root_fd)


def read(root: pathlib.Path, path: str) -> str:
    """Safely read a markdown note from the vault, bounded to MAX_READ_CHARS."""
    parts = _validate_relative_md_path(path)
    root_path = _coerce_root(root)

    if _SUPPORTS_SAFE_DIR_FD:
        root_fd = _validate_and_open_root(root_path)
        try:
            file_fd = _open_safe_file_at(root_fd, parts)
        finally:
            os.close(root_fd)
    else:
        file_fd = _open_safe_file_fallback(root_path, parts)

    return _read_text_bounded(file_fd, MAX_READ_CHARS)
