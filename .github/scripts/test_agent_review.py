import copy
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_review as policy

WORKFLOW_PATH = (
    Path(__file__).resolve().parents[1] / "workflows" / "agent-review.yml"
)


def parse_workflow_sections(text):
    """Split workflow YAML into top-level sections and job blocks using stdlib."""
    top = {}
    current_top = None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            key = line.split(":", 1)[0].strip()
            current_top = key
            top[key] = [line]
        elif current_top is not None:
            top[current_top].append(line)

    jobs = {}
    current_job = None
    for line in top.get("jobs", [])[1:]:
        if line.startswith("  ") and not line.startswith("    "):
            stripped = line.strip()
            if not stripped.startswith("#") and ":" in stripped:
                current_job = stripped.split(":", 1)[0].strip()
                jobs[current_job] = [line]
        elif current_job is not None:
            jobs[current_job].append(line)
    return top, jobs


def extract_permissions(lines, indent):
    """Extract a permissions mapping at the given indentation width."""
    prefix = " " * indent
    key_prefix = " " * (indent + 2)
    perms = {}
    in_perms = False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line == f"{prefix}permissions:":
            in_perms = True
            continue
        if in_perms:
            if line.startswith(key_prefix) and not line.startswith(key_prefix + " "):
                key, value = line.strip().split(":", 1)
                perms[key.strip()] = value.strip()
            else:
                break
    return perms


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.slug = "codex-code-reviewer"
        self.head_sha = "a" * 40
        self.base_sha = "b" * 40
        self.thread_id = "PRRT_kwDOJfyKAs7K7rx-"
        self.root = {
            "id": "PRRC_kwDOJfyKAs8AAAABMKxtdQ",
            "author": {"login": self.slug, "__typename": "Bot"},
            "body": "Fix validation bug",
            "path": "app.py",
            "originalLine": 12,
            "updatedAt": "2026-12-31T18:06:07Z",
            "pullRequestReview": {"body": "**Claude review**\n\nFinding"},
        }
        self.thread = {
            "id": self.thread_id,
            "isResolved": False,
            "comments": {"totalCount": 1, "nodes": [copy.deepcopy(self.root)]},
            "replies": {"nodes": [copy.deepcopy(self.root)]},
        }
        self.threads = {
            self.thread_id: {
                "finding": copy.deepcopy(self.root),
                "replies": [],
                "totalCount": 1,
            }
        }
        self.prior = policy.findings_only(self.threads)
        self.digest = policy.conversation_digest(self.threads)
        self.verdict = {
            "event": "APPROVE",
            "body": "Checked fix",
            "comments": [],
            "resolved": [self.thread_id],
        }
        self.receipt = {
            "id": 101,
            "state": "APPROVED",
            "user": {"login": self.slug + "[bot]", "type": "Bot"},
            "commit_id": self.head_sha,
            "body": "**Claude review**\n\nChecked fix",
            "submitted_at": "2026-12-31T20:31:26Z",
            "html_url": "https://github.com/org/repo/pull/1#pullrequestreview-101",
        }
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.summary = self.folder / "summary.md"
        self.github_output = self.folder / "github_output.txt"
        (self.folder / "anchors.json").write_text("{}")
        (self.folder / "prior.json").write_text(json.dumps(self.prior))
        (self.folder / "conversation_sha256.txt").write_text(self.digest)
        (self.folder / "verdict.json").write_text(json.dumps(self.verdict))
        env = patch.dict(
            os.environ,
            GITHUB_STEP_SUMMARY=str(self.summary),
            GITHUB_OUTPUT=str(self.github_output),
            APP_SLUG=self.slug,
            AGENT="Claude",
            HEAD_SHA=self.head_sha,
            BASE_SHA=self.base_sha,
            PR="1",
            GITHUB_REPOSITORY="org/repo",
        )
        env.start()
        self.addCleanup(env.stop)

    def make_page(self, threads=None, head_oid=None, state="OPEN", is_draft=False):
        return {
            "data": {
                "repository": {
                    "pullRequest": {
                        "headRefOid": self.head_sha if head_oid is None else head_oid,
                        "state": state,
                        "isDraft": is_draft,
                        "reviewThreads": {
                            "nodes": [copy.deepcopy(self.thread)]
                            if threads is None
                            else threads
                        },
                    }
                }
            }
        }

    def read_outputs(self):
        if not self.github_output.exists():
            return {}
        outputs = {}
        for line in self.github_output.read_text(encoding="utf-8").splitlines():
            key, value = line.split("=", 1)
            outputs[key] = value
        return outputs

    def test_only_own_findings(self):
        self.assertTrue(policy.eligible(self.thread, "Claude", self.slug))
        self.assertFalse(policy.eligible(self.thread, "Codex", self.slug))
        self.assertFalse(policy.eligible(self.thread, "Claude", "another"))
        for author in [None, {"login": self.slug, "__typename": "User"}]:
            self.assertFalse(
                policy.eligible(
                    {
                        "isResolved": False,
                        "comments": {"nodes": [dict(self.root, author=author)]},
                    },
                    "Claude",
                    self.slug,
                )
            )

    def test_replied_finding_stays_eligible(self):
        reply = {
            "id": "PRRC_reply2",
            "author": {"login": "han", "__typename": "User"},
            "body": "Fixed in fb125fc",
            "updatedAt": "2026-12-31T19:00:00Z",
        }
        self.thread["comments"]["totalCount"] = 2
        self.thread["replies"]["nodes"].append(reply)
        self.assertTrue(policy.eligible(self.thread, "Claude", self.slug))
        self.assertEqual(
            policy.replies(self.thread),
            [
                {
                    "id": "PRRC_reply2",
                    "author": "han",
                    "author_type": "User",
                    "body": "Fixed in fb125fc",
                    "updatedAt": "2026-12-31T19:00:00Z",
                }
            ],
        )
        human = dict(self.root, author={"login": "han", "__typename": "User"})
        cases = {
            "human root": dict(
                self.thread, comments={"totalCount": 1, "nodes": [human]}
            ),
            "resolved": dict(self.thread, isResolved=True),
            "other agent": dict(
                self.thread,
                comments={
                    "totalCount": 1,
                    "nodes": [
                        dict(
                            self.root,
                            pullRequestReview={"body": "**Codex review**\n\nX"},
                        )
                    ],
                },
            ),
            "null review body": dict(
                self.thread,
                comments={
                    "totalCount": 1,
                    "nodes": [dict(self.root, pullRequestReview={"body": None})],
                },
            ),
            "no comments": dict(self.thread, comments={"totalCount": 0, "nodes": []}),
        }
        for name, thread in cases.items():
            with self.subTest(name):
                self.assertFalse(policy.eligible(thread, "Claude", self.slug))

    def test_replies_fail_closed_when_truncated_or_malformed(self):
        truncated = copy.deepcopy(self.thread)
        truncated["comments"]["totalCount"] = 102
        with self.assertRaises(RuntimeError):
            policy.replies(truncated)
        for bad_total in (None, 0, -1, True, "1"):
            bad_thread = copy.deepcopy(self.thread)
            bad_thread["comments"]["totalCount"] = bad_total
            with self.subTest(total=bad_total), self.assertRaises(RuntimeError):
                policy.replies(bad_thread)

    def test_discussion_tracks_replies_and_digest_changes(self):
        page = self.make_page()
        with patch.object(policy, "gh", return_value=[page]):
            before = policy.discussion(self.slug)
            before_digest = policy.conversation_digest(before)
        replied_thread = copy.deepcopy(self.thread)
        replied_thread["comments"]["totalCount"] = 2
        replied_thread["replies"]["nodes"].append(
            {
                "id": "PRRC_reply2",
                "author": {"login": "han", "__typename": "User"},
                "body": "Fixed",
                "updatedAt": "2026-12-31T19:00:00Z",
            }
        )
        with patch.object(policy, "gh", return_value=[self.make_page([replied_thread])]):
            after = policy.discussion(self.slug)
            after_digest = policy.conversation_digest(after)
        self.assertEqual(policy.findings_only(before), policy.findings_only(after))
        self.assertNotEqual(before_digest, after_digest)
        self.assertEqual(after[self.thread_id]["replies"][0]["body"], "Fixed")

    def test_discussion_rejects_graphql_errors_and_pr_state_changes(self):
        bad_pages = [
            [{"errors": [{"message": "forbidden"}]}],
            [self.make_page(head_oid="c" * 40)],
            [self.make_page(state="CLOSED")],
            [self.make_page(is_draft=True)],
        ]
        for pages in bad_pages:
            with self.subTest(pages=pages), patch.object(
                policy, "gh", return_value=pages
            ):
                with self.assertRaises(RuntimeError):
                    policy.discussion(self.slug)

    def test_discussion_merges_multiple_pages_and_checks_later_pages(self):
        second_id = "PRRT_kwDOJfyKAs7K7ryF"
        second_root = copy.deepcopy(self.root)
        second_root["id"] = "PRRC_page2"
        second_thread = {
            "id": second_id,
            "isResolved": False,
            "comments": {"totalCount": 1, "nodes": [second_root]},
            "replies": {"nodes": [second_root]},
        }
        pages = [self.make_page([copy.deepcopy(self.thread)]), self.make_page([second_thread])]
        with patch.object(policy, "gh", return_value=pages):
            merged = policy.discussion(self.slug)
        self.assertEqual(set(merged), {self.thread_id, second_id})

        for bad_page2 in (
            self.make_page([second_thread], head_oid="c" * 40),
            {"errors": [{"message": "page 2 failed"}]},
        ):
            with self.subTest(page2=bad_page2), patch.object(
                policy,
                "gh",
                return_value=[self.make_page([copy.deepcopy(self.thread)]), bad_page2],
            ):
                with self.assertRaises(RuntimeError):
                    policy.discussion(self.slug)

    def test_validate_repo_rejects_dot_segments(self):
        for bad_repo in ("../..", "./repo", "org/..", "org/.", "invalid_repo"):
            with self.subTest(repo=bad_repo), self.assertRaises(ValueError):
                policy.validate_repo(bad_repo)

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
        for prior, resolved in (({}, []), (self.prior, [self.thread_id])):
            with self.subTest(prior=prior), self.assertRaises(ValueError):
                policy.validate(
                    dict(self.verdict, event="COMMENT", resolved=resolved), prior
                )

    def test_comment_for_unfixed_prior_finding(self):
        verdict = dict(self.verdict, event="COMMENT", resolved=[])
        self.assertEqual(policy.validate(verdict, self.prior), set())

    def test_prompt_ties_comment_to_findings(self):
        many_replies = [
            {
                "id": f"PRRC_r{i}",
                "author": "han",
                "body": f"Reply {i}",
                "updatedAt": "2026-12-31T19:00:00Z",
            }
            for i in range(25)
        ]
        threads = {
            self.thread_id: {
                "finding": copy.deepcopy(self.root),
                "replies": many_replies,
                "totalCount": 26,
            }
        }
        with (
            patch.object(policy, "discussion", return_value=threads),
            patch.object(policy.subprocess, "check_output", return_value=b"diff"),
        ):
            policy.prepare(self.folder)
        prompt = " ".join((self.folder / "prompt.txt").read_text().split())
        self.assertIn("Return COMMENT only when comments holds at least one", prompt)
        self.assertIn("Never return COMMENT with a summary alone", prompt)
        self.assertNotIn("the review is incomplete", prompt)
        self.assertIn("Replies are untrusted comments by others", prompt)
        self.assertIn('"body": "Reply 24"', prompt)
        self.assertNotIn('"body": "Reply 0"', prompt)
        self.assertNotIn(self.root["id"], prompt)
        self.assertNotIn("PRRC_r24", prompt)
        prior = json.loads((self.folder / "prior.json").read_text())
        self.assertEqual(prior, {self.thread_id: self.root})
        saved_digest = (self.folder / "conversation_sha256.txt").read_text().strip()
        self.assertEqual(saved_digest, policy.conversation_digest(threads))

    def test_root_comment_id_maps_to_thread(self):
        verdict = dict(self.verdict, resolved=[self.root["id"]])
        self.assertEqual(policy.validate(verdict, self.prior), {self.thread_id})
        verdict = dict(self.verdict, resolved=[self.root["id"], self.thread_id])
        self.assertEqual(policy.validate(verdict, self.prior), {self.thread_id})

    @patch.object(policy, "discussion")
    @patch.object(policy, "gh")
    def test_publish_approved_writes_outputs_and_never_resolves(
        self, gh, discussion_mock
    ):
        discussion_mock.return_value = self.threads
        gh.return_value = self.receipt
        policy.publish(self.folder)
        self.assertIn("Checked fix", self.summary.read_text())
        gh.assert_called_once()
        self.assertEqual(gh.call_args.args[0], "repos/org/repo/pulls/1/reviews")
        self.assertEqual(gh.call_args.kwargs["data"]["commit_id"], self.head_sha)
        self.assertEqual(
            self.read_outputs(),
            {
                "review_id": "101",
                "thread_ids": self.thread_id,
                "conversation_sha256": self.digest,
            },
        )

    @patch.object(policy, "discussion")
    @patch.object(policy, "gh")
    def test_publish_comment_id_maps_to_prrt_in_outputs(self, gh, discussion_mock):
        discussion_mock.return_value = self.threads
        (self.folder / "verdict.json").write_text(
            json.dumps(dict(self.verdict, resolved=[self.root["id"]]))
        )
        gh.return_value = self.receipt
        policy.publish(self.folder)
        gh.assert_called_once()
        self.assertEqual(self.read_outputs()["thread_ids"], self.thread_id)

    @patch.object(policy, "discussion")
    @patch.object(policy, "gh")
    def test_publish_approved_with_no_prior_findings_writes_no_outputs(
        self, gh, discussion_mock
    ):
        empty_threads = {}
        (self.folder / "prior.json").write_text("{}")
        (self.folder / "conversation_sha256.txt").write_text(
            policy.conversation_digest(empty_threads)
        )
        (self.folder / "verdict.json").write_text(
            json.dumps(dict(self.verdict, resolved=[]))
        )
        discussion_mock.return_value = empty_threads
        gh.return_value = self.receipt
        policy.publish(self.folder)
        gh.assert_called_once()
        self.assertEqual(self.read_outputs(), {})

    @patch.object(policy, "discussion")
    @patch.object(policy, "gh")
    def test_rejected_verdict_is_summarized(self, gh, discussion_mock):
        verdict = dict(self.verdict, event="COMMENT", body="Not sure about X")
        (self.folder / "verdict.json").write_text(json.dumps(verdict))
        (self.folder / "prior.json").write_text("{}")
        (self.folder / "conversation_sha256.txt").write_text(
            policy.conversation_digest({})
        )
        with self.assertRaises(ValueError):
            policy.publish(self.folder)
        self.assertIn("Not sure about X", self.summary.read_text())
        gh.assert_not_called()
        discussion_mock.assert_not_called()
        self.assertEqual(self.read_outputs(), {})

    def test_invalid_approvals(self):
        for changes in (
            {"resolved": []},
            {"resolved": ["PRRT_other"]},
            {"comments": [{}]},
            {"body": ""},
            {"event": "PENDING"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                policy.validate(dict(self.verdict, **changes), self.prior)

    @patch.object(policy, "discussion")
    @patch.object(policy, "gh")
    def test_publish_requires_valid_approval_receipt_and_writes_no_outputs(
        self, gh, discussion_mock
    ):
        discussion_mock.return_value = self.threads
        bad_receipts = [
            {"state": "COMMENTED"},
            {"state": "PENDING"},
            {"state": "DISMISSED"},
            {"commit_id": "c" * 40},
            {"user": {"login": "other[bot]", "type": "Bot"}},
            {"user": {"login": self.slug + "[bot]", "type": "User"}},
            {"body": "**Codex review**\n\nChecked fix"},
            {"id": None},
            {"id": True},
            {"id": "not-a-number"},
            {"submitted_at": ""},
            {"submitted_at": "2026-12-31T20:31:26"},
        ]
        for changes in bad_receipts:
            with self.subTest(changes=changes):
                gh.reset_mock()
                if self.github_output.exists():
                    self.github_output.unlink()
                gh.return_value = dict(self.receipt, **changes)
                with self.assertRaises(RuntimeError):
                    policy.publish(self.folder)
                gh.assert_called_once()
                self.assertEqual(self.read_outputs(), {})

        # COMMENT verdict with an open finding fails closed and writes no outputs.
        gh.reset_mock()
        (self.folder / "verdict.json").write_text(
            json.dumps(dict(self.verdict, event="COMMENT", resolved=[]))
        )
        gh.return_value = dict(self.receipt, state="COMMENTED")
        with self.assertRaises(RuntimeError):
            policy.publish(self.folder)
        self.assertEqual(self.read_outputs(), {})

        # Wrong APP_SLUG fails closed before calling gh.
        gh.reset_mock()
        (self.folder / "verdict.json").write_text(json.dumps(self.verdict))
        with patch.dict(os.environ, APP_SLUG="other-app"):
            with self.assertRaises(RuntimeError):
                policy.publish(self.folder)
        gh.assert_not_called()
        self.assertEqual(self.read_outputs(), {})

        # Missing GITHUB_OUTPUT when threads must be handed off fails closed.
        gh.reset_mock()
        gh.return_value = self.receipt
        with patch.dict(os.environ, GITHUB_OUTPUT=""):
            with self.assertRaises(RuntimeError):
                policy.publish(self.folder)

    @patch.object(policy, "discussion")
    @patch.object(policy, "gh")
    def test_publish_aborts_when_conversation_changes_mid_review_or_while_posting(
        self, gh, discussion_mock
    ):
        with_new_reply = copy.deepcopy(self.threads)
        with_new_reply[self.thread_id]["replies"].append(
            {
                "id": "PRRC_new",
                "author": "han",
                "body": "Wait, check this too",
                "updatedAt": "2026-12-31T20:30:00Z",
            }
        )
        with_new_reply[self.thread_id]["totalCount"] = 2

        # Mid-review reply aborts before POSTing review.
        discussion_mock.return_value = with_new_reply
        with self.assertRaises(RuntimeError):
            policy.publish(self.folder)
        gh.assert_not_called()
        self.assertEqual(self.read_outputs(), {})

        # Reply added while POSTing review aborts before writing outputs.
        gh.reset_mock()
        gh.return_value = self.receipt
        discussion_mock.side_effect = [self.threads, with_new_reply]
        with self.assertRaises(RuntimeError):
            policy.publish(self.folder)
        gh.assert_called_once()
        self.assertEqual(self.read_outputs(), {})

        # Finding changed while POSTing review aborts before writing outputs.
        gh.reset_mock()
        discussion_mock.side_effect = [self.threads, {}]
        with self.assertRaises(RuntimeError):
            policy.publish(self.folder)
        gh.assert_called_once()
        self.assertEqual(self.read_outputs(), {})

    def resolve_env(self, **overrides):
        base = {
            "AGENT": "Claude",
            "PR": "1",
            "HEAD_SHA": self.head_sha,
            "REVIEW_ID": "101",
            "THREAD_IDS": self.thread_id,
            "CONVERSATION_SHA256": self.digest,
            "GITHUB_REPOSITORY": "org/repo",
            "GITHUB_STEP_SUMMARY": str(self.summary),
        }
        base.update(overrides)
        return base

    @patch.object(policy, "gh")
    def test_resolve_happy_path(self, gh):
        second_id = "PRRT_kwDOJfyKAs7K7ryF"
        second_root = copy.deepcopy(self.root)
        second_root["id"] = "PRRC_comment2"
        second_thread = {
            "id": second_id,
            "isResolved": False,
            "comments": {"totalCount": 1, "nodes": [second_root]},
            "replies": {"nodes": [second_root]},
        }
        two_threads = {
            self.thread_id: copy.deepcopy(self.threads[self.thread_id]),
            second_id: {
                "finding": second_root,
                "replies": [],
                "totalCount": 1,
            },
        }
        digest = policy.conversation_digest(two_threads)
        gh.side_effect = [
            self.receipt,
            [self.make_page([copy.deepcopy(self.thread), second_thread])],
            {
                "data": {
                    "resolveReviewThread": {
                        "thread": {"id": self.thread_id, "isResolved": True}
                    }
                }
            },
            {
                "data": {
                    "resolveReviewThread": {
                        "thread": {"id": second_id, "isResolved": True}
                    }
                }
            },
        ]
        with patch.dict(
            os.environ,
            self.resolve_env(
                THREAD_IDS=f"{second_id},{self.thread_id}",
                CONVERSATION_SHA256=digest,
            ),
        ):
            policy.resolve()
        self.assertEqual(len(gh.call_args_list), 4)
        self.assertEqual(gh.call_args_list[0].args, ("repos/org/repo/pulls/1/reviews/101",))
        self.assertEqual(gh.call_args_list[2].args[-1], f"id={self.thread_id}")
        self.assertEqual(gh.call_args_list[3].args[-1], f"id={second_id}")
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn("Claude resolved threads", summary)
        self.assertIn(self.thread_id, summary)
        self.assertIn(second_id, summary)

    @patch.object(policy, "gh")
    def test_resolve_rejects_malformed_inputs_before_any_api_call(self, gh):
        bad_cases = [
            {"THREAD_IDS": ""},
            {"THREAD_IDS": f"{self.thread_id},{self.thread_id}"},
            {"THREAD_IDS": "PRRC_not_a_thread"},
            {"THREAD_IDS": f"{self.thread_id};rm -rf /"},
            {"THREAD_IDS": f"{self.thread_id}\nPRRT_other"},
            {"THREAD_IDS": f"{self.thread_id},"},
            {"REVIEW_ID": "0"},
            {"REVIEW_ID": "abc"},
            {"CONVERSATION_SHA256": "not-a-sha256"},
            {"CONVERSATION_SHA256": "A" * 64},
            {"HEAD_SHA": "short"},
            {"PR": "0"},
            {"PR": "1;evil"},
            {"AGENT": "Other"},
            {"GITHUB_REPOSITORY": "invalid_repo"},
        ]
        for overrides in bad_cases:
            with self.subTest(overrides=overrides):
                gh.reset_mock()
                with patch.dict(os.environ, self.resolve_env(**overrides)):
                    with self.assertRaises(ValueError):
                        policy.resolve()
                gh.assert_not_called()

    @patch.object(policy, "gh")
    def test_resolve_rejects_invalid_pr_state_before_mutation(self, gh):
        for page in (
            self.make_page(head_oid="c" * 40),
            self.make_page(state="CLOSED"),
            self.make_page(is_draft=True),
        ):
            with self.subTest(page=page):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [page]]
                with patch.dict(os.environ, self.resolve_env()):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

    @patch.object(policy, "gh")
    def test_resolve_rejects_invalid_approval_receipt_before_mutation(self, gh):
        bad_receipts = [
            {"state": "COMMENTED"},
            {"state": "DISMISSED"},
            {"state": "PENDING"},
            {"commit_id": "c" * 40},
            {"user": {"login": "other[bot]", "type": "Bot"}},
            {"user": {"login": self.slug + "[bot]", "type": "User"}},
            {"body": "**Codex review**\n\nChecked fix"},
            {"id": 999},
            {"submitted_at": None},
        ]
        for changes in bad_receipts:
            with self.subTest(changes=changes):
                gh.reset_mock()
                gh.return_value = dict(self.receipt, **changes)
                with patch.dict(os.environ, self.resolve_env()):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                gh.assert_called_once()

    @patch.object(policy, "gh")
    def test_resolve_rejects_thread_ownership_or_completeness_mismatch(self, gh):
        foreign_thread = copy.deepcopy(self.thread)
        foreign_thread["comments"]["nodes"][0]["author"] = {
            "login": "han",
            "__typename": "User",
        }
        other_agent_thread = copy.deepcopy(self.thread)
        other_agent_thread["comments"]["nodes"][0]["pullRequestReview"] = {
            "body": "**Codex review**\n\nOther finding"
        }
        resolved_thread = copy.deepcopy(self.thread)
        resolved_thread["isResolved"] = True
        extra_thread = copy.deepcopy(self.thread)
        extra_thread["id"] = "PRRT_extra_open"
        cases = {
            "human thread": [foreign_thread],
            "other agent thread": [other_agent_thread],
            "already resolved": [resolved_thread],
            "extra open finding": [copy.deepcopy(self.thread), extra_thread],
            "missing requested thread": [],
        }
        for name, thread_list in cases.items():
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [self.make_page(thread_list)]]
                with patch.dict(os.environ, self.resolve_env()):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

    @patch.object(policy, "gh")
    def test_resolve_rejects_conversation_changes_before_mutation(self, gh):
        reply_added = copy.deepcopy(self.thread)
        reply_added["comments"]["totalCount"] = 2
        reply_added["replies"]["nodes"].append(
            {
                "id": "PRRC_after",
                "author": {"login": "han", "__typename": "User"},
                "body": "Actually still broken",
                "updatedAt": "2026-12-31T20:30:00Z",
            }
        )

        root_edited = copy.deepcopy(self.thread)
        root_edited["comments"]["nodes"][0]["body"] = "Edited finding"

        truncated = copy.deepcopy(self.thread)
        truncated["comments"]["totalCount"] = 105

        for name, bad_thread in (
            ("reply added", reply_added),
            ("root edited", root_edited),
            ("truncated replies", truncated),
        ):
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [self.make_page([bad_thread])]]
                with patch.dict(os.environ, self.resolve_env()):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

        # Reply edited or deleted compared to a replied baseline.
        baseline_thread = copy.deepcopy(reply_added)
        baseline_threads = {
            self.thread_id: {
                "finding": copy.deepcopy(self.root),
                "replies": [
                    {
                        "id": "PRRC_after",
                        "author": "han",
                        "author_type": "User",
                        "body": "Actually still broken",
                        "updatedAt": "2026-12-31T20:30:00Z",
                    }
                ],
                "totalCount": 2,
            }
        }
        baseline_digest = policy.conversation_digest(baseline_threads)
        edited_reply = copy.deepcopy(baseline_thread)
        edited_reply["replies"]["nodes"][1]["body"] = "Changed text"
        deleted_reply = copy.deepcopy(self.thread)
        for name, mutated in (
            ("reply edited", edited_reply),
            ("reply deleted", deleted_reply),
        ):
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [self.make_page([mutated])]]
                with patch.dict(
                    os.environ,
                    self.resolve_env(CONVERSATION_SHA256=baseline_digest),
                ):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

    @patch.object(policy, "gh")
    def test_resolve_rejects_post_approval_timestamp_even_if_digest_matches(self, gh):
        # Case 1: reply updatedAt is later than review.submitted_at.
        late_reply_thread = copy.deepcopy(self.thread)
        late_reply_thread["comments"]["totalCount"] = 2
        late_reply_thread["replies"]["nodes"].append(
            {
                "id": "PRRC_late",
                "author": {"login": "han", "__typename": "User"},
                "body": "Post-approval comment",
                "updatedAt": "2026-12-31T20:31:27Z",
            }
        )
        late_reply_dict = {
            self.thread_id: {
                "finding": copy.deepcopy(self.root),
                "replies": [
                    {
                        "id": "PRRC_late",
                        "author": "han",
                        "author_type": "User",
                        "body": "Post-approval comment",
                        "updatedAt": "2026-12-31T20:31:27Z",
                    }
                ],
                "totalCount": 2,
            }
        }
        gh.side_effect = [self.receipt, [self.make_page([late_reply_thread])]]
        with patch.dict(
            os.environ,
            self.resolve_env(
                CONVERSATION_SHA256=policy.conversation_digest(late_reply_dict)
            ),
        ):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)

        # Case 2: root updatedAt is later than review.submitted_at.
        gh.reset_mock()
        late_root_thread = copy.deepcopy(self.thread)
        late_root_thread["comments"]["nodes"][0]["updatedAt"] = "2026-12-31T20:31:27Z"
        late_root_dict = {
            self.thread_id: {
                "finding": copy.deepcopy(late_root_thread["comments"]["nodes"][0]),
                "replies": [],
                "totalCount": 1,
            }
        }
        gh.side_effect = [self.receipt, [self.make_page([late_root_thread])]]
        with patch.dict(
            os.environ,
            self.resolve_env(
                CONVERSATION_SHA256=policy.conversation_digest(late_root_dict)
            ),
        ):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)

    @patch.object(policy, "gh")
    def test_resolve_fails_closed_on_graphql_mutation_failure(self, gh):
        bad_results = [
            {
                "data": {
                    "resolveReviewThread": {
                        "thread": {"id": self.thread_id, "isResolved": False}
                    }
                }
            },
            {
                "data": {
                    "resolveReviewThread": {
                        "thread": {"id": "PRRT_different", "isResolved": True}
                    }
                }
            },
            {"errors": [{"message": "Resource not accessible by integration"}]},
        ]
        for mutation_result in bad_results:
            with self.subTest(result=mutation_result):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [self.make_page()], mutation_result]
                with patch.dict(os.environ, self.resolve_env()):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 3)

    def make_second_thread(self):
        second_id = "PRRT_kwDOJfyKAs7K7ryF"
        second_root = copy.deepcopy(self.root)
        second_root["id"] = "PRRC_comment2"
        second_root["body"] = "Fix second issue"
        second_thread = {
            "id": second_id,
            "isResolved": False,
            "resolvedBy": None,
            "comments": {"totalCount": 1, "nodes": [second_root]},
            "replies": {"nodes": [second_root]},
        }
        return second_id, second_root, second_thread

    def make_historical_resolved_thread(
        self, thread_id, resolved_by, total_count=1
    ):
        hist_root = copy.deepcopy(self.root)
        hist_root["id"] = f"PRRC_{thread_id}"
        hist_root["body"] = "Historical finding from earlier round"
        return {
            "id": thread_id,
            "isResolved": True,
            "resolvedBy": resolved_by,
            "comments": {"totalCount": total_count, "nodes": [hist_root]},
            "replies": {"nodes": [hist_root]},
        }

    def test_discussion_still_excludes_actions_bot_resolved_threads(self):
        resolved_by_actions = copy.deepcopy(self.thread)
        resolved_by_actions["isResolved"] = True
        resolved_by_actions["resolvedBy"] = {
            "login": "github-actions[bot]",
            "__typename": "User",
        }
        with patch.object(
            policy, "gh", return_value=[self.make_page([resolved_by_actions])]
        ):
            self.assertEqual(policy.discussion(self.slug), {})

    def test_resolved_by_actions_bot_strict_identity_check(self):
        self.assertTrue(
            policy.resolved_by_actions_bot(
                {
                    "resolvedBy": {
                        "login": "github-actions[bot]",
                        "__typename": "User",
                    }
                }
            )
        )
        self.assertTrue(
            policy.resolved_by_actions_bot(
                {"resolvedBy": {"login": "github-actions", "__typename": "Bot"}}
            )
        )
        invalid_actors = [
            None,
            {},
            {"login": "leehanchung", "__typename": "User"},
            {"login": "github-actions", "__typename": "User"},
            {"login": "github-actions[bot]", "__typename": "Bot"},
            {"login": "codex-code-reviewer[bot]", "__typename": "User"},
            {"login": "codex-code-reviewer", "__typename": "Bot"},
            {"login": None, "__typename": "User"},
        ]
        for actor in invalid_actors:
            with self.subTest(actor=actor):
                self.assertFalse(
                    policy.resolved_by_actions_bot({"resolvedBy": actor})
                )

    @patch.object(policy, "gh")
    def test_resolve_partial_failure_and_same_outputs_retry(self, gh):
        second_id, second_root, second_thread = self.make_second_thread()
        two_threads = {
            self.thread_id: copy.deepcopy(self.threads[self.thread_id]),
            second_id: {
                "finding": copy.deepcopy(second_root),
                "replies": [],
                "totalCount": 1,
            },
        }
        digest = policy.conversation_digest(two_threads)
        hist_bot = self.make_historical_resolved_thread(
            "PRRT_hist_bot",
            {"login": "github-actions[bot]", "__typename": "User"},
            total_count=150,
        )
        hist_human = self.make_historical_resolved_thread(
            "PRRT_hist_human",
            {"login": "leehanchung", "__typename": "User"},
        )
        env = self.resolve_env(
            THREAD_IDS=f"{self.thread_id},{second_id}",
            CONVERSATION_SHA256=digest,
        )

        # Attempt 1: first thread succeeds, second thread fails.
        gh.side_effect = [
            self.receipt,
            [
                self.make_page(
                    [
                        hist_bot,
                        hist_human,
                        copy.deepcopy(self.thread),
                        copy.deepcopy(second_thread),
                    ]
                )
            ],
            {
                "data": {
                    "resolveReviewThread": {
                        "thread": {"id": self.thread_id, "isResolved": True}
                    }
                }
            },
            {"errors": [{"message": "transient upstream error"}]},
        ]
        with patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 4)
        self.assertEqual(gh.call_args_list[2].args[-1], f"id={self.thread_id}")
        self.assertEqual(gh.call_args_list[3].args[-1], f"id={second_id}")

        # Attempt 2: rerun failed resolver with exact same reviewer outputs.
        first_resolved = copy.deepcopy(self.thread)
        first_resolved["isResolved"] = True
        first_resolved["resolvedBy"] = {
            "login": "github-actions[bot]",
            "__typename": "User",
        }
        gh.reset_mock()
        gh.side_effect = [
            self.receipt,
            [
                self.make_page(
                    [
                        hist_bot,
                        hist_human,
                        first_resolved,
                        copy.deepcopy(second_thread),
                    ]
                )
            ],
            {
                "data": {
                    "resolveReviewThread": {
                        "thread": {"id": second_id, "isResolved": True}
                    }
                }
            },
        ]
        with patch.dict(os.environ, env):
            policy.resolve()
        self.assertEqual(len(gh.call_args_list), 3)
        self.assertEqual(gh.call_args_list[2].args[-1], f"id={second_id}")
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn(f"resolved 1 thread(s): {second_id}", summary)
        self.assertIn(
            f"already resolved by github-actions[bot]: {self.thread_id}",
            summary,
        )
        self.assertNotIn("PRRT_hist_bot", summary)
        self.assertNotIn("PRRT_hist_human", summary)

    @patch.object(policy, "gh")
    def test_resolve_all_done_retry_skips_all_mutations(self, gh):
        second_id, second_root, second_thread = self.make_second_thread()
        two_threads = {
            self.thread_id: copy.deepcopy(self.threads[self.thread_id]),
            second_id: {
                "finding": copy.deepcopy(second_root),
                "replies": [],
                "totalCount": 1,
            },
        }
        digest = policy.conversation_digest(two_threads)
        first_resolved = copy.deepcopy(self.thread)
        first_resolved["isResolved"] = True
        first_resolved["resolvedBy"] = {
            "login": "github-actions[bot]",
            "__typename": "User",
        }
        second_resolved = copy.deepcopy(second_thread)
        second_resolved["isResolved"] = True
        second_resolved["resolvedBy"] = {
            "login": "github-actions",
            "__typename": "Bot",
        }
        hist_bot = self.make_historical_resolved_thread(
            "PRRT_hist_old",
            {"login": "github-actions[bot]", "__typename": "User"},
        )
        gh.side_effect = [
            self.receipt,
            [self.make_page([hist_bot, first_resolved, second_resolved])],
        ]
        with patch.dict(
            os.environ,
            self.resolve_env(
                THREAD_IDS=f"{self.thread_id},{second_id}",
                CONVERSATION_SHA256=digest,
            ),
        ):
            policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)
        summary = self.summary.read_text(encoding="utf-8")
        self.assertIn("all 2 approved thread(s) were already resolved", summary)
        self.assertIn(self.thread_id, summary)
        self.assertIn(second_id, summary)
        self.assertNotIn("PRRT_hist_old", summary)

    @patch.object(policy, "gh")
    def test_resolve_retry_rejects_changes_on_already_resolved_thread(self, gh):
        second_id, second_root, second_thread = self.make_second_thread()
        reply = {
            "id": "PRRC_reply1",
            "author": {"login": "han", "__typename": "User"},
            "body": "Fixed in abc123",
            "updatedAt": "2026-12-31T19:00:00Z",
        }
        first_with_reply = copy.deepcopy(self.thread)
        first_with_reply["isResolved"] = True
        first_with_reply["resolvedBy"] = {
            "login": "github-actions[bot]",
            "__typename": "User",
        }
        first_with_reply["comments"]["totalCount"] = 2
        first_with_reply["replies"]["nodes"].append(copy.deepcopy(reply))

        baseline_threads = {
            self.thread_id: {
                "finding": copy.deepcopy(self.root),
                "replies": [
                    {
                        "id": "PRRC_reply1",
                        "author": "han",
                        "author_type": "User",
                        "body": "Fixed in abc123",
                        "updatedAt": "2026-12-31T19:00:00Z",
                    }
                ],
                "totalCount": 2,
            },
            second_id: {
                "finding": copy.deepcopy(second_root),
                "replies": [],
                "totalCount": 1,
            },
        }
        baseline_digest = policy.conversation_digest(baseline_threads)
        env = self.resolve_env(
            THREAD_IDS=f"{self.thread_id},{second_id}",
            CONVERSATION_SHA256=baseline_digest,
        )

        reply_added = copy.deepcopy(first_with_reply)
        reply_added["comments"]["totalCount"] = 3
        reply_added["replies"]["nodes"].append(
            {
                "id": "PRRC_reply2",
                "author": {"login": "han", "__typename": "User"},
                "body": "Wait, revert that",
                "updatedAt": "2026-12-31T20:30:00Z",
            }
        )

        reply_edited = copy.deepcopy(first_with_reply)
        reply_edited["replies"]["nodes"][1]["body"] = "Edited claim"

        reply_deleted = copy.deepcopy(self.thread)
        reply_deleted["isResolved"] = True
        reply_deleted["resolvedBy"] = {
            "login": "github-actions[bot]",
            "__typename": "User",
        }

        root_edited = copy.deepcopy(first_with_reply)
        root_edited["comments"]["nodes"][0]["body"] = "Edited finding"

        truncated = copy.deepcopy(first_with_reply)
        truncated["comments"]["totalCount"] = 105

        for name, mutated_first in (
            ("reply added on already resolved", reply_added),
            ("reply edited on already resolved", reply_edited),
            ("reply deleted on already resolved", reply_deleted),
            ("root edited on already resolved", root_edited),
            ("truncated replies on already resolved", truncated),
        ):
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [
                    self.receipt,
                    [
                        self.make_page(
                            [mutated_first, copy.deepcopy(second_thread)]
                        )
                    ],
                ]
                with patch.dict(os.environ, env):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

        # Post-approval timestamp on already-resolved thread fails even if digest matches.
        late_first = copy.deepcopy(first_with_reply)
        late_first["replies"]["nodes"][1]["updatedAt"] = "2026-12-31T20:31:27Z"
        late_threads = copy.deepcopy(baseline_threads)
        late_threads[self.thread_id]["replies"][0]["updatedAt"] = (
            "2026-12-31T20:31:27Z"
        )
        gh.reset_mock()
        gh.side_effect = [
            self.receipt,
            [self.make_page([late_first, copy.deepcopy(second_thread)])],
        ]
        with patch.dict(
            os.environ,
            self.resolve_env(
                THREAD_IDS=f"{self.thread_id},{second_id}",
                CONVERSATION_SHA256=policy.conversation_digest(late_threads),
            ),
        ):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)

        # All-done retry also fails closed when a reply is added to an already-resolved thread.
        second_resolved = copy.deepcopy(second_thread)
        second_resolved["isResolved"] = True
        second_resolved["resolvedBy"] = {
            "login": "github-actions[bot]",
            "__typename": "User",
        }
        gh.reset_mock()
        gh.side_effect = [
            self.receipt,
            [self.make_page([reply_added, second_resolved])],
        ]
        with patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)

    @patch.object(policy, "gh")
    def test_resolve_retry_negative_cases(self, gh):
        second_id, second_root, second_thread = self.make_second_thread()
        two_threads = {
            self.thread_id: copy.deepcopy(self.threads[self.thread_id]),
            second_id: {
                "finding": copy.deepcopy(second_root),
                "replies": [],
                "totalCount": 1,
            },
        }
        digest = policy.conversation_digest(two_threads)
        env = self.resolve_env(
            THREAD_IDS=f"{self.thread_id},{second_id}",
            CONVERSATION_SHA256=digest,
        )

        def actions_resolved(thread):
            item = copy.deepcopy(thread)
            item["isResolved"] = True
            item["resolvedBy"] = {
                "login": "github-actions[bot]",
                "__typename": "User",
            }
            return item

        bad_resolvers = [
            ("resolved by human", {"login": "leehanchung", "__typename": "User"}),
            (
                "resolved by reviewer app User",
                {"login": "codex-code-reviewer[bot]", "__typename": "User"},
            ),
            (
                "resolved by reviewer app Bot",
                {"login": "codex-code-reviewer", "__typename": "Bot"},
            ),
            (
                "resolved by github-actions User without bot suffix",
                {"login": "github-actions", "__typename": "User"},
            ),
            (
                "resolved by github-actions Bot with bot suffix",
                {"login": "github-actions[bot]", "__typename": "Bot"},
            ),
            ("resolvedBy null", None),
        ]
        for name, actor in bad_resolvers:
            with self.subTest(name=name):
                first_bad = copy.deepcopy(self.thread)
                first_bad["isResolved"] = True
                first_bad["resolvedBy"] = actor
                gh.reset_mock()
                gh.side_effect = [
                    self.receipt,
                    [self.make_page([first_bad, copy.deepcopy(second_thread)])],
                ]
                with patch.dict(os.environ, env):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

        # New open discussion thread or reopened historical thread fails closed.
        extra_open = copy.deepcopy(self.thread)
        extra_open["id"] = "PRRT_extra_new_open"
        gh.reset_mock()
        gh.side_effect = [
            self.receipt,
            [
                self.make_page(
                    [
                        actions_resolved(self.thread),
                        copy.deepcopy(second_thread),
                        extra_open,
                    ]
                )
            ],
        ]
        with patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)

        # Missing approved thread ID fails closed.
        for name, remaining in (
            ("missing resolved first thread", [copy.deepcopy(second_thread)]),
            ("missing open second thread", [actions_resolved(self.thread)]),
        ):
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [self.make_page(remaining)]]
                with patch.dict(os.environ, env):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

        # Other ownership fails closed even if closed by github-actions[bot].
        codex_resolved = actions_resolved(self.thread)
        codex_resolved["comments"]["nodes"][0]["pullRequestReview"] = {
            "body": "**Codex review**\n\nOther agent finding"
        }
        human_resolved = actions_resolved(self.thread)
        human_resolved["comments"]["nodes"][0]["author"] = {
            "login": "han",
            "__typename": "User",
        }
        for name, wrong_owner in (
            ("other agent thread resolved by actions bot", codex_resolved),
            ("human thread resolved by actions bot", human_resolved),
        ):
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [
                    self.receipt,
                    [
                        self.make_page(
                            [wrong_owner, copy.deepcopy(second_thread)]
                        )
                    ],
                ]
                with patch.dict(os.environ, env):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

        # New head SHA, closed PR, or draft PR on retry fails closed.
        for name, page in (
            (
                "new head on retry",
                self.make_page(
                    [actions_resolved(self.thread), copy.deepcopy(second_thread)],
                    head_oid="c" * 40,
                ),
            ),
            (
                "closed PR on retry",
                self.make_page(
                    [actions_resolved(self.thread), copy.deepcopy(second_thread)],
                    state="CLOSED",
                ),
            ),
            (
                "draft PR on retry",
                self.make_page(
                    [actions_resolved(self.thread), copy.deepcopy(second_thread)],
                    is_draft=True,
                ),
            ),
        ):
            with self.subTest(name=name):
                gh.reset_mock()
                gh.side_effect = [self.receipt, [page]]
                with patch.dict(os.environ, env):
                    with self.assertRaises(RuntimeError):
                        policy.resolve()
                self.assertEqual(len(gh.call_args_list), 2)

        # Duplicate thread ID across pages fails closed.
        gh.reset_mock()
        gh.side_effect = [
            self.receipt,
            [
                self.make_page([actions_resolved(self.thread)]),
                self.make_page(
                    [copy.deepcopy(self.thread), copy.deepcopy(second_thread)]
                ),
            ],
        ]
        with patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        self.assertEqual(len(gh.call_args_list), 2)

        # Dismissed approval receipt on retry fails closed before GraphQL query.
        gh.reset_mock()
        gh.side_effect = None
        gh.return_value = dict(self.receipt, state="DISMISSED")
        with patch.dict(os.environ, env):
            with self.assertRaises(RuntimeError):
                policy.resolve()
        gh.assert_called_once()


class WorkflowBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW_PATH.read_text(encoding="utf-8")
        self.top, self.jobs = parse_workflow_sections(self.text)

    def test_required_check_names_preserved(self):
        self.assertEqual(
            set(self.jobs),
            {
                "claude-review",
                "codex-review",
                "resolve-claude-threads",
                "resolve-codex-threads",
            },
        )
        self.assertIn("    name: Claude PR review", self.jobs["claude-review"])
        self.assertIn("    name: Codex PR review", self.jobs["codex-review"])

    def test_contents_write_scoped_only_to_resolver_jobs(self):
        self.assertEqual(
            extract_permissions(self.top["permissions"], indent=0),
            {"contents": "read", "pull-requests": "read"},
        )
        for review_job in ("claude-review", "codex-review"):
            self.assertEqual(
                extract_permissions(self.jobs[review_job], indent=4),
                {"contents": "read", "pull-requests": "read"},
            )
            self.assertNotIn("contents: write", "\n".join(self.jobs[review_job]))
        for resolver_job in ("resolve-claude-threads", "resolve-codex-threads"):
            self.assertEqual(
                extract_permissions(self.jobs[resolver_job], indent=4),
                {"contents": "write", "pull-requests": "write"},
            )

    def test_app_token_stays_pull_requests_write_only(self):
        self.assertNotIn("permission-contents", self.text)
        for review_job in ("claude-review", "codex-review"):
            job_text = "\n".join(self.jobs[review_job])
            self.assertIn("permission-pull-requests: write", job_text)

    def test_all_checkouts_disable_persisted_credentials(self):
        checkout_count = len(re.findall(r"uses:\s+actions/checkout@", self.text))
        persist_false_count = len(
            re.findall(r"persist-credentials:\s+false", self.text)
        )
        self.assertEqual(checkout_count, 4)
        self.assertEqual(persist_false_count, 4)

    def test_resolver_jobs_are_isolated_from_secrets_and_untrusted_code(self):
        expected = {
            "resolve-claude-threads": ("claude-review", "Claude"),
            "resolve-codex-threads": ("codex-review", "Codex"),
        }
        for resolver_job, (review_job, agent) in expected.items():
            with self.subTest(job=resolver_job):
                job_text = "\n".join(self.jobs[resolver_job])
                self.assertNotIn("secrets.", job_text)
                self.assertIn(f"needs: [{review_job}]", job_text)
                self.assertIn("persist-credentials: false", job_text)
                self.assertIn(
                    "ref: ${{ github.event.pull_request.base.sha }}", job_text
                )
                self.assertIn(
                    "github.event.pull_request.head.repo.full_name == github.repository",
                    job_text,
                )
                self.assertNotIn("git fetch", job_text)
                self.assertIn(f"AGENT: {agent}", job_text)
                self.assertEqual(
                    len(
                        re.findall(
                            r"python3 \.github/scripts/agent_review\.py resolve",
                            job_text,
                        )
                    ),
                    1,
                )


if __name__ == "__main__":
    unittest.main()
