import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_review as policy


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.slug = "codex-code-reviewer"
        self.root = {
            "author": {"login": self.slug, "__typename": "Bot"},
            "pullRequestReview": {"body": "**Claude review**\n\nFinding"},
        }
        self.thread = {
            "isResolved": False,
            "comments": {"totalCount": 1, "nodes": [self.root]},
        }
        self.verdict = {
            "event": "APPROVE",
            "body": "Checked fix",
            "comments": [],
            "resolved": ["a"],
        }
        self.prior = {"a": self.root}
        self.receipt = {
            "state": "APPROVED",
            "user": {"login": self.slug + "[bot]"},
            "commit_id": "head",
            "html_url": "review",
        }
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        (self.folder / "anchors.json").write_text("{}")
        (self.folder / "prior.json").write_text(json.dumps(self.prior))
        (self.folder / "verdict.json").write_text(json.dumps(self.verdict))
        self.summary = self.folder / "summary.md"
        env = patch.dict(
            os.environ,
            GITHUB_STEP_SUMMARY=str(self.summary),
            APP_SLUG=self.slug,
            AGENT="Claude",
            HEAD_SHA="head",
            PR="1",
            GITHUB_REPOSITORY="org/repo",
        )
        env.start()
        self.addCleanup(env.stop)

    def test_only_own_unanswered_findings(self):
        self.assertTrue(policy.eligible(self.thread, "Claude", self.slug))
        self.assertFalse(policy.eligible(self.thread, "Codex", self.slug))
        self.assertFalse(policy.eligible(self.thread, "Claude", "another"))
        for author in [None, {"login": self.slug, "__typename": "User"}]:
            self.assertFalse(
                policy.eligible(
                    {
                        "isResolved": False,
                        "comments": {
                            "totalCount": 1,
                            "nodes": [dict(self.root, author=author)],
                        },
                    },
                    "Claude",
                    self.slug,
                )
            )
        self.thread["comments"]["totalCount"] = 2
        self.assertFalse(policy.eligible(self.thread, "Claude", self.slug))

    def test_diff_anchors(self):
        diff = "--- a/x\n+++ /dev/null\n@@ -4 +0,0 @@\n-gone\ndiff --git a/y b/y\n--- a/y\n+++ b/y\n@@ -2,2 +2,2 @@\n same\n-old\n+new"
        prompt, anchors = policy.numbered_diff(diff)
        self.assertIn("[3] +new", prompt)
        self.assertEqual(anchors["1"], {"path": "x", "side": "LEFT", "line": 4})
        self.assertEqual(anchors["3"], {"path": "y", "side": "RIGHT", "line": 3})

    def test_new_findings_need_threads(self):
        with self.assertRaises(ValueError):
            policy.validate(dict(self.verdict, event="COMMENT"), self.prior)

    def test_summary_only_comment_is_rejected(self):
        # An uncertain COMMENT with no finding and nothing left open is invalid.
        for prior, resolved in (({}, []), (self.prior, ["a"])):
            with self.subTest(prior=prior), self.assertRaises(ValueError):
                policy.validate(
                    dict(self.verdict, event="COMMENT", resolved=resolved), prior
                )

    def test_comment_for_unfixed_prior_finding(self):
        verdict = dict(self.verdict, event="COMMENT", resolved=[])
        self.assertEqual(policy.validate(verdict, self.prior), set())

    def test_prompt_ties_comment_to_findings(self):
        with (
            patch.object(policy, "snapshot", return_value={}),
            patch.object(policy.subprocess, "check_output", return_value=b"diff"),
            patch.dict(os.environ, BASE_SHA="base"),
        ):
            policy.prepare(self.folder)
        prompt = " ".join((self.folder / "prompt.txt").read_text().split())
        self.assertIn("Return COMMENT only when comments holds at least one", prompt)
        self.assertIn("Never return COMMENT with a summary alone", prompt)
        self.assertNotIn("the review is incomplete", prompt)

    @patch.object(policy, "snapshot")
    @patch.object(policy, "gh")
    def test_rejected_verdict_is_summarized(self, gh, snapshot):
        verdict = dict(self.verdict, event="COMMENT", body="Not sure about X")
        (self.folder / "verdict.json").write_text(json.dumps(verdict))
        (self.folder / "prior.json").write_text("{}")
        with self.assertRaises(ValueError):
            policy.publish(self.folder)
        self.assertIn("Not sure about X", self.summary.read_text())
        gh.assert_not_called()
        snapshot.assert_not_called()

    def test_invalid_approvals(self):
        for changes in (
            {"resolved": []},
            {"resolved": ["b"]},
            {"comments": [{}]},
            {"body": ""},
            {"event": "PENDING"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                policy.validate(dict(self.verdict, **changes), self.prior)

    @patch.object(policy, "snapshot")
    @patch.object(policy, "gh")
    def test_requires_current_approval_before_resolving(self, gh, snapshot):
        snapshot.return_value = self.prior
        for changes in (
            {"state": "COMMENTED"},
            {"state": "PENDING"},
            {"commit_id": "old"},
            {"user": {"login": "other[bot]"}},
        ):
            gh.reset_mock()
            gh.return_value = dict(self.receipt, **changes)
            with self.assertRaises(RuntimeError):
                policy.publish(self.folder)
            gh.assert_called_once()

    @patch.object(policy, "snapshot")
    @patch.object(policy, "gh")
    def test_changed_discussion(self, gh, snapshot):
        snapshot.side_effect = [self.prior, {}]
        gh.return_value = self.receipt
        with self.assertRaises(RuntimeError):
            policy.publish(self.folder)
        gh.assert_called_once()

    @patch.object(policy, "snapshot")
    @patch.object(policy, "gh")
    def test_approved(self, gh, snapshot):
        snapshot.return_value = self.prior
        gh.side_effect = [
            self.receipt,
            {"data": {"resolveReviewThread": {"thread": {"isResolved": True}}}},
        ]
        policy.publish(self.folder)
        self.assertIn("Checked fix", self.summary.read_text())
        self.assertEqual(gh.call_args_list[0].kwargs["data"]["commit_id"], "head")
        self.assertEqual(gh.call_args.args[-1], "id=a")


if __name__ == "__main__":
    unittest.main()
