"""Independent edge-case and stress tests for delulu.vault.

Stdlib-only test suite using TemporaryDirectory synthetic fixtures.
"""

from __future__ import annotations

import os
import pathlib
import stat
import tempfile
import time
import unittest
from unittest.mock import patch

from delulu import vault


def _write_text(root: pathlib.Path, rel: str, text: str) -> pathlib.Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def _write_bytes(root: pathlib.Path, rel: str, data: bytes) -> pathlib.Path:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


class TestRootAndPathSecurity(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault_sec_")
        self.root = pathlib.Path(self._tmp.name) / "vault"
        self.outside = pathlib.Path(self._tmp.name) / "outside"
        self.root.mkdir()
        self.outside.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_root_validation_errors(self) -> None:
        missing = self.root / "does_not_exist"
        with self.assertRaises(FileNotFoundError):
            vault.search(missing, "hello")
        with self.assertRaises(FileNotFoundError):
            vault.read(missing, "a.md")

        file_root = _write_text(self.root, "not_a_dir.md", "hi")
        with self.assertRaises(ValueError):
            vault.search(file_root, "hi")
        with self.assertRaises(ValueError):
            vault.read(file_root, "a.md")

        sym_root = pathlib.Path(self._tmp.name) / "sym_vault"
        os.symlink(self.root, sym_root)
        with self.assertRaises(ValueError):
            vault.search(sym_root, "hi")
        with self.assertRaises(ValueError):
            vault.read(sym_root, "a.md")
        # Trailing slash on symlinked root passed as str
        with self.assertRaises(ValueError):
            vault.search(f"{sym_root}/", "hi")  # type: ignore[arg-type]

        broken_root = pathlib.Path(self._tmp.name) / "broken_root"
        os.symlink(self.root / "nonexistent", broken_root)
        with self.assertRaises(ValueError):
            vault.search(broken_root, "hi")

        with self.assertRaises(ValueError):
            vault.search("", "hi")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            vault.search(123, "hi")  # type: ignore[arg-type]

        # str root to valid directory works
        _write_text(self.root, "ok.md", "needle")
        res = vault.search(str(self.root), "needle")  # type: ignore[arg-type]
        self.assertEqual([r["path"] for r in res], ["ok.md"])

    def test_read_rejects_traversal_and_invalid_paths(self) -> None:
        _write_text(self.outside, "secret.md", "top secret")
        _write_text(self.root, "sub/ok.md", "safe")
        _write_text(self.root, ".obsidian/hidden.md", "hidden")
        _write_text(self.root, ".hidden.md", "hidden")
        _write_text(self.root, "plain.txt", "not md")

        bad_value_paths = [
            "",
            "../outside/secret.md",
            "sub/../../outside/secret.md",
            "sub/../sub/ok.md",
            "/etc/passwd.md",
            str(self.root / "sub/ok.md"),
            "C:foo.md",
            "sub\\ok.md",
            "sub//ok.md",
            "./sub/ok.md",
            "sub/./ok.md",
            ".obsidian/hidden.md",
            ".hidden.md",
            ".md",
            "plain.txt",
            "sub/ok.md\x00.md",
            "a" * 4094 + ".md",  # 4097 chars > _MAX_PATH_CHARS (4096)
        ]
        for p in bad_value_paths:
            with self.subTest(path=p[:60]), self.assertRaises(ValueError):
                vault.read(self.root, p)

        for bad_type in (None, 42, b"sub/ok.md", pathlib.Path("sub/ok.md")):
            with self.subTest(bad_type=type(bad_type)), self.assertRaises(TypeError):
                vault.read(self.root, bad_type)  # type: ignore[arg-type]

    def test_symlinks_never_followed_in_search_or_read(self) -> None:
        secret = _write_text(self.outside, "secret.md", "unique_outside_token")
        secret_dir = self.outside / "secret_dir"
        secret_dir.mkdir()
        _write_text(secret_dir, "nested.md", "unique_outside_token")
        inside_real = _write_text(self.root, "real.md", "inside_token")

        os.symlink(secret, self.root / "link_outside.md")
        os.symlink(inside_real, self.root / "link_inside.md")
        os.symlink(secret_dir, self.root / "link_dir_outside")
        os.symlink(self.root, self.root / "loop_dir")
        os.symlink(self.root / "missing_target.md", self.root / "broken.md")

        # search must skip all symlinks and not infinite-loop
        self.assertEqual(vault.search(self.root, "unique_outside_token"), [])
        res = vault.search(self.root, "inside_token")
        self.assertEqual([r["path"] for r in res], ["real.md"])

        # read must reject all symlink paths
        for sym_rel in (
            "link_outside.md",
            "link_inside.md",
            "link_dir_outside/nested.md",
            "loop_dir/real.md",
            "broken.md",
        ):
            with self.subTest(sym_rel=sym_rel), self.assertRaises(ValueError):
                vault.read(self.root, sym_rel)

    def test_fifo_and_directory_ending_in_md_do_not_hang_or_read(self) -> None:
        # Directory named notes.md/
        (self.root / "folder.md").mkdir()
        _write_text(self.root, "folder.md/inside.md", "folder_md_hit")

        res = vault.search(self.root, "folder_md_hit")
        self.assertEqual([r["path"] for r in res], ["folder.md/inside.md"])
        with self.assertRaises(ValueError):
            vault.read(self.root, "folder.md")

        # Intermediate regular file in path
        _write_text(self.root, "reg.md", "body")
        with self.assertRaises(FileNotFoundError):
            vault.read(self.root, "reg.md/child.md")

        # Named pipe (FIFO) ending in .md
        if hasattr(os, "mkfifo"):
            fifo = self.root / "pipe.md"
            os.mkfifo(fifo)
            self.assertEqual(vault.search(self.root, "pipe"), [])
            with self.assertRaises(ValueError):
                vault.read(self.root, "pipe.md")

    def test_depth_boundary_32_vs_33(self) -> None:
        # Depth 32 (32 nested dirs + filename = 33 parts) is allowed
        deep32 = "/".join(f"d{i}" for i in range(32)) + "/ok32.md"
        _write_text(self.root, deep32, "depth32_marker")
        # Depth 33 (33 nested dirs + filename = 34 parts) exceeds _MAX_DEPTH
        deep33 = "/".join(f"d{i}" for i in range(33)) + "/too_deep33.md"
        _write_text(self.root, deep33, "depth33_marker")

        self.assertEqual(vault.read(self.root, deep32), "depth32_marker")
        with self.assertRaises(ValueError):
            vault.read(self.root, deep33)

        res32 = vault.search(self.root, "depth32_marker")
        self.assertEqual([r["path"] for r in res32], [deep32])
        res33 = vault.search(self.root, "depth33_marker")
        self.assertEqual(res33, [])

    def test_hidden_extensions_and_unreadable_entries(self) -> None:
        _write_text(self.root, ".obsidian/app.md", "secret_hidden_token")
        _write_text(self.root, "sub/.hidden.md", "secret_hidden_token")
        _write_text(self.root, "UPPER.MD", "uppercase_ext_token")
        _write_text(self.root, "Mixed.Md", "mixed_ext_token")
        _write_text(self.root, "note.txt", "txt_should_skip")

        self.assertEqual(vault.search(self.root, "secret_hidden_token"), [])
        self.assertEqual(vault.search(self.root, "txt_should_skip"), [])
        self.assertEqual(
            [r["path"] for r in vault.search(self.root, "uppercase_ext_token")],
            ["UPPER.MD"],
        )
        self.assertEqual(vault.read(self.root, "UPPER.MD"), "uppercase_ext_token")
        self.assertEqual(vault.read(self.root, "Mixed.Md"), "mixed_ext_token")

        # Unreadable file and directory skipped by search without raising
        locked_file = _write_text(self.root, "locked.md", "locked_secret_token")
        locked_dir = self.root / "locked_dir"
        locked_dir.mkdir()
        _write_text(self.root, "locked_dir/inner.md", "locked_dir_token")
        os.chmod(locked_file, 0)
        os.chmod(locked_dir, 0)
        try:
            # Skip assertion if running as root where chmod 0 is still readable
            if os.geteuid() != 0:
                self.assertEqual(vault.search(self.root, "locked_secret_token"), [])
                self.assertEqual(vault.search(self.root, "locked_dir_token"), [])
                with self.assertRaises(PermissionError):
                    vault.read(self.root, "locked.md")
        finally:
            os.chmod(locked_dir, stat.S_IRWXU)
            os.chmod(locked_file, stat.S_IRUSR | stat.S_IWUSR)

    def test_backslash_in_posix_filename_search_vs_read_mismatch(self) -> None:
        # On POSIX, backslash is a legal filename char.
        # search() returns it, while read() rejects '\' in _validate_relative_md_path.
        _write_text(self.root, "foo\\bar.md", "backslash_filename_token")
        res = vault.search(self.root, "backslash_filename_token")
        self.assertEqual([r["path"] for r in res], ["foo\\bar.md"])
        with self.assertRaises(ValueError):
            vault.read(self.root, res[0]["path"])


class TestNonAsciiAndUnicode(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault_unicode_")
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_multilingual_cjk_emoji_cyrillic_arabic(self) -> None:
        _write_text(self.root, "日本語/ノート.md", "# 東京旅行\n渋谷でラーメンを食べた 🍜")
        _write_text(self.root, "кириллица.md", "Привет мир и заметки")
        _write_text(self.root, "العربية.md", "ملاحظات أوبسيديان سريعة")
        _write_text(self.root, "emoji_🚀.md", "Launch sequence 🚀🔥✅")

        self.assertEqual(
            [r["path"] for r in vault.search(self.root, "ラーメン")],
            ["日本語/ノート.md"],
        )
        self.assertEqual(
            [r["path"] for r in vault.search(self.root, "привет")],
            ["кириллица.md"],
        )
        self.assertEqual(
            [r["path"] for r in vault.search(self.root, "أوبسيديان")],
            ["العربية.md"],
        )
        self.assertEqual(
            [r["path"] for r in vault.search(self.root, "🚀")],
            ["emoji_🚀.md"],
        )
        self.assertIn("🍜", vault.read(self.root, "日本語/ノート.md"))

    def test_nfc_vs_nfd_matching(self) -> None:
        # NFD in file content and filename, NFC in query (and vice versa)
        nfd_cafe = "Cafe\u0301"
        nfc_cafe = "Caf\u00e9"
        _write_text(self.root, f"{nfd_cafe}.md", f"Visit {nfd_cafe} in Zu\u0308rich")

        res_nfc = vault.search(self.root, nfc_cafe)
        self.assertEqual(len(res_nfc), 1)
        self.assertEqual(res_nfc[0]["title"], nfd_cafe)

        res_zurich = vault.search(self.root, "Zürich")
        self.assertEqual(len(res_zurich), 1)
        self.assertIn("Zürich", res_zurich[0]["snippet"])

    def test_casefold_expansion_strasse_and_snippet_drift(self) -> None:
        # Simple casefold: ß <-> ss
        _write_text(self.root, "berlin.md", "Walking on Friedrichstraße today.")
        _write_text(self.root, "ascii_note.md", "Walking on strasse today.")

        res_ascii_q = vault.search(self.root, "strasse")
        self.assertEqual(
            sorted(r["path"] for r in res_ascii_q),
            ["ascii_note.md", "berlin.md"],
        )
        res_eszett_q = vault.search(self.root, "straße")
        self.assertEqual(
            sorted(r["path"] for r in res_eszett_q),
            ["ascii_note.md", "berlin.md"],
        )

        # Edge case: linear offset approximation in _find_match_position drifts
        # when 1->2 casefold expansions (ß -> ss) are concentrated before the match.
        skewed = "ß" * 500 + " TARGETSTRASSE_ß " + "x" * 5000
        _write_text(self.root, "skewed.md", skewed)
        res_skew = vault.search(self.root, "targetstrasse_ss")
        self.assertEqual(len(res_skew), 1)
        snippet = res_skew[0]["snippet"]
        self.assertLessEqual(len(snippet), vault.MAX_SNIPPET_CHARS)
        self.assertIn("TARGETSTRASSE_ß", snippet)

    def test_invalid_utf8_and_multibyte_64k_boundary(self) -> None:
        # Invalid UTF-8 bytes in file
        _write_bytes(self.root, "corrupt.md", b"\xff\xfe valid_ascii_marker \x80\x81")
        text = vault.read(self.root, "corrupt.md")
        self.assertIn("\ufffd", text)
        self.assertIn("valid_ascii_marker", text)
        res = vault.search(self.root, "valid_ascii_marker")
        self.assertEqual([r["path"] for r in res], ["corrupt.md"])

        # A three-byte character crosses two 64 KiB reads.
        boundary_bytes = b"a" * 65535 + "龍".encode() + b" tail"
        _write_bytes(self.root, "boundary_utf8.md", boundary_bytes)
        res_dragon = vault.search(self.root, "龍")
        self.assertEqual([r["path"] for r in res_dragon], ["boundary_utf8.md"])
        self.assertIn("龍 tail", res_dragon[0]["snippet"])

    def test_read_bounded_with_multibyte_and_crlf(self) -> None:
        # 40,000 4-byte emojis -> read() must return exactly 32,000 chars (not bytes)
        emojis = "🚀" * 40_000
        _write_text(self.root, "emojis.md", emojis)
        out = vault.read(self.root, "emojis.md")
        self.assertEqual(len(out), vault.MAX_READ_CHARS)
        self.assertEqual(out, "🚀" * vault.MAX_READ_CHARS)

        # CRLF normalized to LF
        _write_bytes(self.root, "crlf.md", b"line1\r\nline2\r\n")
        self.assertEqual(vault.read(self.root, "crlf.md"), "line1\nline2\n")

    def test_unicode_whitespace_only_query(self) -> None:
        _write_text(self.root, "a.md", "hello")
        self.assertEqual(vault.search(self.root, "\u00a0\u2003\u3000\t\n"), [])


class TestLimitingAndRanking(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault_limit_")
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_limit_and_query_type_validation(self) -> None:
        _write_text(self.root, "a.md", "alpha")
        self.assertEqual(vault.search(self.root, "alpha", limit=0), [])
        self.assertEqual(vault.search(self.root, "   "), [])

        with self.assertRaises(ValueError):
            vault.search(self.root, "alpha", limit=-1)
        for bad_limit in (True, False, 1.5, "10", None):
            with self.subTest(bad_limit=bad_limit), self.assertRaises(TypeError):
                vault.search(self.root, "alpha", limit=bad_limit)  # type: ignore[arg-type]
        for bad_query in (None, 123, b"alpha", ["alpha"]):
            with self.subTest(bad_query=bad_query), self.assertRaises(TypeError):
                vault.search(self.root, bad_query)  # type: ignore[arg-type]

    def test_max_limit_clamping_and_tie_breaking(self) -> None:
        for i in range(130):
            _write_text(self.root, f"note_{i:03d}.md", "shared_content_term")

        res_default = vault.search(self.root, "shared_content_term")
        self.assertEqual(len(res_default), 20)

        res_over = vault.search(self.root, "shared_content_term", limit=500)
        self.assertEqual(len(res_over), vault.MAX_LIMIT)
        # All have equal score -> deterministic ascending path order
        paths = [r["path"] for r in res_over]
        self.assertEqual(paths, [f"note_{i:03d}.md" for i in range(vault.MAX_LIMIT)])

    def test_title_outranks_content_and_pruning_boundary(self) -> None:
        # Exact title match + no content hit (score >= 1420)
        _write_text(self.root, "quantum.md", "unrelated body text")
        # Content-only max possible score (315): phrase + all tokens + combined + heading + freq
        max_content = "# quantum\n" + ("quantum " * 20)
        _write_text(self.root, "z_content.md", max_content)
        # Partial path match (score 80 or 150) + max content
        _write_text(self.root, "quantum/sub.md", max_content)

        res = vault.search(self.root, "quantum", limit=2)
        self.assertEqual(len(res), 2)
        self.assertEqual(res[0]["path"], "quantum.md")
        self.assertEqual(res[1]["path"], "quantum/sub.md")

    def test_query_token_cap_16_and_512_char_cap(self) -> None:
        _write_text(self.root, "target.md", "unique_seventeenth_word")
        # 16 repeated tokens before the real word get sliced before deduplication!
        q_repeated = ("dup " * 16) + "unique_seventeenth_word"
        res_rep = vault.search(self.root, q_repeated)
        self.assertEqual(res_rep, [])

        # The second token starts at character 512, then at 513.
        q_long = ("a" * 510) + " unique_seventeenth_word"
        self.assertEqual([item["path"] for item in vault.search(self.root, q_long)], ["target.md"])
        self.assertEqual(vault.search(self.root, "a" + q_long), [])

    def test_snippet_length_never_exceeds_max_snippet_chars(self) -> None:
        cases = {
            "nospace_ascii.md": "X" * 1000 + " needle " + "Y" * 1000,
            "nospace_cjk.md": "漢" * 500 + "目標" + "字" * 500,
            "nospace_emoji.md": "🔥" * 300 + "🎯" + "🚀" * 300,
            "long_url.md": "See https://example.com/" + ("segment/" * 100) + "needle",
        }
        for fname, body in cases.items():
            _write_text(self.root, fname, body)

        for q in ("needle", "目標", "🎯"):
            res = vault.search(self.root, q)
            self.assertGreaterEqual(len(res), 1)
            for item in res:
                self.assertLessEqual(len(item["snippet"]), vault.MAX_SNIPPET_CHARS)
                self.assertGreater(len(item["snippet"]), 0)


class TestLongObsidianMarkdown(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault_obsidian_")
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_long_obsidian_note(self, target_kb: int, tail_marker: str) -> str:
        frontmatter = (
            "---\n"
            "title: Project Atlas Architecture\n"
            "tags: [architecture, obsidian, deep-dive]\n"
            "aliases: [Atlas Spec, PA-2026]\n"
            "---\n\n"
        )
        section = (
            "## Section Log\n"
            "> [!note] Sync Status\n"
            "> Linked to [[Daily/2026-01-01]] and [[Projects/Atlas|Atlas Hub]].\n\n"
            "| Metric | Value | Notes |\n"
            "| --- | --- | --- |\n"
            "| Latency | 12ms | #perf #benchmark |\n\n"
            "```python\n"
            "def process_chunk(data: bytes) -> int:\n"
            "    return len(data)\n"
            "```\n\n" + ("Lorem ipsum dolor sit amet, consectetur adipiscing elit. " * 10) + "\n\n"
        )
        chunks = [frontmatter, "# Early Marker: early_obsidian_needle\n\n"]
        size = sum(len(c) for c in chunks)
        target_bytes = target_kb * 1024
        while size < target_bytes:
            chunks.append(section)
            size += len(section)
        chunks.append(f"\n## Late Section\nFound only at tail: {tail_marker}\n")
        return "".join(chunks)

    def test_long_obsidian_note_late_match_and_32k_read_cap(self) -> None:
        note_text = self._make_long_obsidian_note(120, "late_tail_obsidian_needle")
        _write_text(self.root, "Atlas.md", note_text)

        # Early term (within 64 KiB) is found
        early = vault.search(self.root, "early_obsidian_needle")
        self.assertEqual([r["path"] for r in early], ["Atlas.md"])
        self.assertIn("early_obsidian_needle", early[0]["snippet"])
        self.assertLessEqual(len(early[0]["snippet"]), vault.MAX_SNIPPET_CHARS)

        late = vault.search(self.root, "late_tail_obsidian_needle")
        self.assertEqual([r["path"] for r in late], ["Atlas.md"])
        self.assertIn("Found only at tail: late_tail_obsidian_needle", late[0]["snippet"])
        self.assertLessEqual(len(late[0]["snippet"]), vault.MAX_SNIPPET_CHARS)

        # read() caps at MAX_READ_CHARS (32,000 chars)
        content = vault.read(self.root, "Atlas.md")
        self.assertEqual(len(content), vault.MAX_READ_CHARS)
        self.assertTrue(content.startswith("---\ntitle: Project Atlas Architecture"))

    def test_cross_window_phrase_and_terms_in_distant_sections(self) -> None:
        padding = "x" * (65536 - vault.MAX_SNIPPET_CHARS - 7)
        _write_text(self.root, "a.md", "northern")
        _write_text(self.root, "b.md", "northern " + padding * 3 + " lights")
        _write_text(self.root, "c.md", padding + " northern lights in Iceland")
        results = vault.search(self.root, "northern lights")
        self.assertEqual([r["path"] for r in results], ["c.md", "b.md", "a.md"])
        self.assertIn("northern lights in Iceland", results[0]["snippet"])

    def test_match_has_right_context_at_end_of_window(self) -> None:
        prefix = "x" * (65536 - vault.MAX_SNIPPET_CHARS - len("needle"))
        _write_text(self.root, "daily.md", prefix + "needle context" + "x" * 5000)
        result = vault.search(self.root, "needle")
        self.assertIn("needle context", result[0]["snippet"])

    def test_late_title_and_content_match_with_split_unicode(self) -> None:
        _write_text(self.root, "Cafe.md", "x" * 65532 + "Cafe\u0301 afternoon")
        result = vault.search(self.root, "café")
        self.assertIn("Café afternoon", result[0]["snippet"])
        title = vault.search(self.root, "Cafe afternoon")
        self.assertIn("afternoon", title[0]["snippet"])

    def test_total_budget_shared_by_title_and_content_windows(self) -> None:
        _write_text(self.root, "marker.md", "x" * 65536 + " marker")
        _write_text(self.root, "second.md", "marker outside budget")
        _write_text(self.root, "third.md", "marker")
        with patch.object(vault, "_MAX_TOTAL_SEARCH_BYTES", 65536 + 7 + 5):
            results = vault.search(self.root, "marker")
        self.assertEqual([r["path"] for r in results], ["marker.md"])
        self.assertIn("marker", results[0]["snippet"])

    def test_frontmatter_stripping_edge_cases(self) -> None:
        # 1. Normal frontmatter (<2048 chars) is stripped for title-only match
        _write_text(
            self.root,
            "ShortFM.md",
            "---\ntitle: Short\ntags: [a, b]\n---\nActual body content here.",
        )
        res_short = vault.search(self.root, "ShortFM")
        self.assertEqual(len(res_short), 1)
        self.assertEqual(res_short[0]["snippet"], "Actual body content here.")

        # 2. Long Obsidian frontmatter (>2048 chars) is NOT stripped by _strip_frontmatter
        long_aliases = "\n".join(f"  - alias_{i:04d}_long_name" for i in range(120))
        long_fm = f"---\naliases:\n{long_aliases}\n---\nReal body after long frontmatter."
        self.assertGreater(long_fm.index("Real body"), 2048)
        _write_text(self.root, "LongFM.md", long_fm)
        res_long = vault.search(self.root, "LongFM")
        self.assertEqual(len(res_long), 1)
        self.assertTrue(res_long[0]["snippet"].startswith("--- aliases:"))

        # 3. Empty frontmatter '---\n---\nBody' is NOT stripped (regex requires 2 newlines)
        _write_text(self.root, "EmptyFM.md", "---\n---\nBody after empty fm.")
        res_empty = vault.search(self.root, "EmptyFM")
        self.assertEqual(len(res_empty), 1)
        self.assertTrue(res_empty[0]["snippet"].startswith("--- ---"))

        # 4. Leading whitespace > 720 chars produces empty snippet on title-only match
        _write_text(self.root, "LeadSpace.md", (" " * 800) + "Hidden after spaces")
        res_ws = vault.search(self.root, "LeadSpace")
        self.assertEqual(len(res_ws), 1)
        self.assertEqual(res_ws[0]["snippet"], "")


class TestPerformance(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="vault_perf_")
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_synthetic_vault_performance_and_long_files(self) -> None:
        # Build 1,000 short notes + 40 long (~200 KiB) Obsidian notes (~8 MiB total)
        for i in range(1000):
            folder = f"folder_{i % 20:02d}"
            _write_text(
                self.root,
                f"{folder}/note_{i:04d}.md",
                f"---\ntags: [t{i % 10}]\n---\n# Note {i}\nBody text for note {i} with [[Link {i}]].\n",
            )

        long_block = "## Entry\n- [[Daily/2026]] some obsidian markdown text with #tag.\n" * 3000
        for j in range(40):
            extra = "\nSpecial perf_tail_match here\n" if j == 39 else ""
            _write_text(
                self.root,
                f"long/big_{j:02d}.md",
                f"---\ntitle: Big {j}\n---\n{long_block}{extra}",
            )

        # 1. Title-match search (pruning fast path)
        t0 = time.perf_counter()
        res_title = vault.search(self.root, "note_0500", limit=10)
        dt_title = time.perf_counter() - t0
        self.assertEqual(res_title[0]["path"], "folder_00/note_0500.md")
        self.assertLess(dt_title, 2.0, f"Title search too slow: {dt_title:.3f}s")

        # 2. Content-only search across all 1,040 files
        t0 = time.perf_counter()
        res_content = vault.search(self.root, "perf_tail_match", limit=10)
        dt_content = time.perf_counter() - t0
        self.assertEqual([r["path"] for r in res_content], ["long/big_39.md"])
        self.assertIn("Special perf_tail_match here", res_content[0]["snippet"])
        self.assertLess(dt_content, 5.0, f"Content search too slow: {dt_content:.3f}s")

        # 3. Non-ASCII miss across all 1,040 files
        t0 = time.perf_counter()
        res_nonascii = vault.search(self.root, "存在しないキーワード", limit=10)
        dt_nonascii = time.perf_counter() - t0
        self.assertEqual(res_nonascii, [])
        self.assertLess(dt_nonascii, 5.0, f"Non-ASCII miss too slow: {dt_nonascii:.3f}s")

        # 4. Bounded read on 200 KiB+ note
        t0 = time.perf_counter()
        text = vault.read(self.root, "long/big_00.md")
        dt_read = time.perf_counter() - t0
        self.assertEqual(len(text), vault.MAX_READ_CHARS)
        self.assertLess(dt_read, 0.5, f"Bounded read too slow: {dt_read:.3f}s")


if __name__ == "__main__":
    unittest.main()
