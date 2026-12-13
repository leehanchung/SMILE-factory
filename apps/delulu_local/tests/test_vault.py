"""Unit tests for delulu.vault using synthetic temporary data only."""

from __future__ import annotations

import os
import pathlib
import tempfile
import unittest

from delulu.vault import MAX_LIMIT, MAX_READ_CHARS, MAX_SNIPPET_CHARS, read, search


def _write_note(root: pathlib.Path, rel_path: str, content: str) -> pathlib.Path:
    target = root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return target


class TestVaultSearchAndRead(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self._tmp.name)
        self.vault = self.base / "vault"
        self.vault.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_search_returns_expected_dict_shape_and_reads_note(self) -> None:
        _write_note(
            self.vault,
            "work/Project Alpha.md",
            "Kickoff notes for Project Alpha roadmap.",
        )

        results = search(self.vault, "Project Alpha")
        self.assertEqual(len(results), 1)
        item = results[0]
        self.assertEqual(set(item.keys()), {"path", "title", "snippet"})
        self.assertEqual(item["path"], "work/Project Alpha.md")
        self.assertEqual(item["title"], "Project Alpha")
        self.assertIn("Project Alpha", item["snippet"])
        self.assertEqual(
            read(self.vault, item["path"]),
            "Kickoff notes for Project Alpha roadmap.",
        )

    def test_search_prefers_titles_over_content(self) -> None:
        _write_note(
            self.vault,
            "notes/Budget.md",
            "Short summary.",
        )
        _write_note(
            self.vault,
            "notes/Budget 2026.md",
            "Annual figures.",
        )
        _write_note(
            self.vault,
            "notes/Team Budget Plan.md",
            "Planning doc.",
        )
        _write_note(
            self.vault,
            "notes/Random Log.md",
            ("budget " * 40) + "\n# budget heading\nMore budget mentions.",
        )

        results = search(self.vault, "budget", limit=10)
        paths = [r["path"] for r in results]
        self.assertEqual(
            paths,
            [
                "notes/Budget.md",
                "notes/Budget 2026.md",
                "notes/Team Budget Plan.md",
                "notes/Random Log.md",
            ],
        )

    def test_search_finds_content_only_and_multi_token_matches(self) -> None:
        _write_note(
            self.vault,
            "journal/2026-03-01.md",
            "Discussed quarterly budget review with finance team.",
        )
        _write_note(
            self.vault,
            "journal/2026-03-02.md",
            "Only mentioned quarterly goals here.",
        )
        _write_note(
            self.vault,
            "journal/2026-03-03.md",
            "Completely unrelated grocery list.",
        )

        results = search(self.vault, "quarterly budget")
        self.assertEqual(
            [r["path"] for r in results],
            ["journal/2026-03-01.md", "journal/2026-03-02.md"],
        )
        self.assertIn("quarterly budget", results[0]["snippet"].lower())

    def test_search_frontmatter_skipped_for_title_only_lead_snippet(self) -> None:
        _write_note(
            self.vault,
            "Roadmap.md",
            "---\ntags: [planning, q2]\nowner: alice\n---\n\nFirst real paragraph here.",
        )

        results = search(self.vault, "Roadmap")
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["snippet"], "First real paragraph here.")

        # Frontmatter fields remain searchable as content
        tag_results = search(self.vault, "planning")
        self.assertEqual([r["path"] for r in tag_results], ["Roadmap.md"])

    def test_search_empty_query_and_limits(self) -> None:
        for i in range(5):
            _write_note(self.vault, f"note_{i}.md", f"common keyword {i}")

        self.assertEqual(search(self.vault, ""), [])
        self.assertEqual(search(self.vault, "   \t\n "), [])
        self.assertEqual(search(self.vault, "common", limit=0), [])
        self.assertEqual(len(search(self.vault, "common", limit=2)), 2)

        with self.assertRaises(ValueError):
            search(self.vault, "common", limit=-1)
        with self.assertRaises(TypeError):
            search(self.vault, "common", limit=True)  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            search(self.vault, 123)  # type: ignore[arg-type]

    def test_search_caps_limit_and_snippet_size(self) -> None:
        long_body = ("word " * 120) + "targetphrase" + (" tail" * 120)
        for i in range(MAX_LIMIT + 15):
            _write_note(self.vault, f"item_{i:03d}.md", long_body)

        results = search(self.vault, "targetphrase", limit=MAX_LIMIT + 50)
        self.assertEqual(len(results), MAX_LIMIT)
        for item in results:
            self.assertLessEqual(len(item["snippet"]), MAX_SNIPPET_CHARS)
            self.assertIn("targetphrase", item["snippet"])

    def test_unicode_filenames_content_and_nfc_nfd(self) -> None:
        _write_note(
            self.vault,
            "travel/東京旅行.md",
            "新宿と渋谷のプラン",
        )
        _write_note(
            self.vault,
            "ideas/🚀 Launch Plan.md",
            "Checklist for launch day.",
        )
        # Decomposed NFD e + combining acute accent in filename and content
        nfd_name = "Cafe\u0301 Notes.md"
        _write_note(
            self.vault,
            nfd_name,
            "Best espresso at Cafe\u0301 Central and Hauptstraße.",
        )

        jp_results = search(self.vault, "東京")
        self.assertEqual([r["path"] for r in jp_results], ["travel/東京旅行.md"])
        self.assertEqual(read(self.vault, jp_results[0]["path"]), "新宿と渋谷のプラン")

        emoji_results = search(self.vault, "🚀")
        self.assertEqual([r["path"] for r in emoji_results], ["ideas/🚀 Launch Plan.md"])

        # Search using precomposed NFC 'café' against NFD filename/content
        cafe_results = search(self.vault, "caf\u00e9")
        self.assertEqual(len(cafe_results), 1)
        self.assertIn("espresso", read(self.vault, cafe_results[0]["path"]))

        # Casefold 'ß' -> 'ss'
        ss_results = search(self.vault, "hauptstrasse")
        self.assertEqual(len(ss_results), 1)

    def test_ignores_hidden_directories_hidden_files_and_non_md(self) -> None:
        _write_note(self.vault, ".obsidian/secret.md", "needle inside obsidian")
        _write_note(self.vault, ".git/info.md", "needle inside git")
        _write_note(self.vault, "sub/.hidden/note.md", "needle inside hidden sub")
        _write_note(self.vault, ".dotnote.md", "needle inside hidden file")
        (self.vault / "plain.txt").write_text("needle inside txt", encoding="utf-8")
        (self.vault / "folder.md").mkdir()
        _write_note(self.vault, "visible.md", "needle inside visible note")

        results = search(self.vault, "needle")
        self.assertEqual([r["path"] for r in results], ["visible.md"])

        for forbidden in (
            ".obsidian/secret.md",
            ".git/info.md",
            "sub/.hidden/note.md",
            ".dotnote.md",
            ".md",
            "plain.txt",
            "folder.md",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {forbidden}"):
                read(self.vault, forbidden)

    def test_rejects_path_traversal_and_invalid_paths(self) -> None:
        _write_note(self.outside, "secret.md", "outside secret")
        _write_note(self.vault, "sub/ok.md", "inside")

        for bad_path in (
            "",
            "../outside/secret.md",
            "sub/../../outside/secret.md",
            "./sub/ok.md",
            "/etc/passwd",
            "/sub/ok.md",
            "sub//ok.md",
            "sub\\ok.md",
            "sub/ok.md/",
            "sub/ok.md\x00",
            "C:/sub/ok.md",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad_path!r}"):
                read(self.vault, bad_path)

        with self.assertRaises(FileNotFoundError):
            read(self.vault, "does/not/exist.md")

        with self.assertRaises(FileNotFoundError):
            search(self.base / "missing_vault", "test")

        not_a_dir = self.base / "file.md"
        not_a_dir.write_text("hi", encoding="utf-8")
        with self.assertRaises(ValueError):
            search(not_a_dir, "hi")
        with self.assertRaises(ValueError):
            read(not_a_dir, "hi.md")

    def test_never_follows_symlinks(self) -> None:
        outside_note = _write_note(self.outside, "secret.md", "topsecret symlink payload")
        inside_note = _write_note(self.vault, "real.md", "topsecret real note")

        try:
            os.symlink(outside_note, self.vault / "escape.md")
            os.symlink(inside_note, self.vault / "alias.md")
            os.symlink(self.outside, self.vault / "linked_dir")
            os.symlink(self.vault, self.vault / "cycle_dir")
            os.symlink(self.outside / "missing.md", self.vault / "dangling.md")
            symlink_root = self.base / "vault_link"
            os.symlink(self.vault, symlink_root)
        except OSError:
            self.skipTest("Symlinks not supported in this environment")

        results = search(self.vault, "topsecret")
        self.assertEqual([r["path"] for r in results], ["real.md"])

        for sym_path in (
            "escape.md",
            "alias.md",
            "linked_dir/secret.md",
            "cycle_dir/real.md",
            "dangling.md",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject symlink {sym_path}"):
                read(self.vault, sym_path)

        with self.assertRaises(ValueError):
            search(symlink_root, "topsecret")
        with self.assertRaises(ValueError):
            read(symlink_root, "real.md")

    def test_rejects_fifo_without_blocking(self) -> None:
        if not hasattr(os, "mkfifo"):
            self.skipTest("mkfifo not available on this platform")

        fifo_path = self.vault / "pipe.md"
        os.mkfifo(fifo_path)
        _write_note(self.vault, "normal.md", "pipe keyword")

        results = search(self.vault, "pipe")
        self.assertEqual([r["path"] for r in results], ["normal.md"])

        with self.assertRaises(ValueError):
            read(self.vault, "pipe.md")

    def test_read_bounded_to_32k_chars_and_handles_invalid_utf8(self) -> None:
        large_text = ("a" * 20_000) + ("🚀" * 15_000) + ("z" * 5_000)
        _write_note(self.vault, "huge.md", large_text)

        content = read(self.vault, "huge.md")
        self.assertEqual(len(content), MAX_READ_CHARS)
        self.assertLessEqual(len(content), 32_768)
        self.assertEqual(content, large_text[:MAX_READ_CHARS])

        raw_bad = self.vault / "bad_utf8.md"
        raw_bad.write_bytes(b"hello \xff\xfe world")
        decoded = read(self.vault, "bad_utf8.md")
        self.assertIn("hello", decoded)
        self.assertIn("world", decoded)

    def test_scale_ten_thousand_plus_notes(self) -> None:
        total_notes = 10_200
        buckets = 100
        for b in range(buckets):
            (self.vault / f"b{b:02d}").mkdir()

        for i in range(total_notes):
            folder = f"b{i % buckets:02d}"
            file_path = self.vault / folder / f"note_{i:05d}.md"
            with open(file_path, "w", encoding="utf-8") as fh:
                if i == 10_198:
                    fh.write("Contains unique_body_needle_xyz in synthetic scale vault.")
                else:
                    fh.write(f"Synthetic note number {i}.")

        _write_note(
            self.vault,
            "b99/Special Target Title.md",
            "Regular body text.",
        )

        title_hits = search(self.vault, "Special Target Title", limit=5)
        self.assertGreaterEqual(len(title_hits), 1)
        self.assertEqual(title_hits[0]["path"], "b99/Special Target Title.md")

        body_hits = search(self.vault, "unique_body_needle_xyz", limit=5)
        self.assertEqual(
            [r["path"] for r in body_hits],
            [f"b{10_198 % buckets:02d}/note_10198.md"],
        )
        self.assertIn("unique_body_needle_xyz", body_hits[0]["snippet"])


if __name__ == "__main__":
    unittest.main()
