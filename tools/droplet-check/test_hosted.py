import os
import unittest
from unittest import mock

import droplet_check as dc
import hosted

SHA = "a" * 40


class FakeGitHub:
    def __init__(self, pulls):
        self.pulls, self.asked = pulls, []

    def pages(self, path):
        self.asked.append(path)
        return self.pulls


def event(kind, branch="topic", owner="someone", sha=SHA):
    return {"workflow_run": {"event": kind, "head_sha": sha, "head_branch": branch,
                             "head_repository": {"owner": {"login": owner}}}}


class Targets(unittest.TestCase):
    def test_reads_the_two_forms(self):
        self.assertEqual(hosted.parse_target("main:" + SHA), ("main", SHA))
        self.assertEqual(hosted.parse_target("pr/12"), ("pr", 12))

    def test_refuses_anything_else(self):
        for text in ("main:abc", "main:" + SHA.upper(), "pr/", "pr/-1", "pr/1;ls", "pr/١", "12", "--event"):
            with self.assertRaises(ValueError, msg=text):
                hosted.parse_target(text)

    def test_a_push_to_main(self):
        self.assertEqual(hosted.from_event(event("push", "main"), FakeGitHub([])), [("main", SHA)])

    def test_a_push_elsewhere_is_nothing(self):
        self.assertEqual(hosted.from_event(event("push", "topic"), FakeGitHub([])), [])

    def test_a_pull_request_only_while_its_head_is_that_commit(self):
        gh = FakeGitHub([{"number": 7, "head": {"sha": SHA}}, {"number": 8, "head": {"sha": "b" * 40}}])
        self.assertEqual(hosted.from_event(event("pull_request"), gh), [("pr", 7)])

    def test_a_branch_name_stays_inside_the_query(self):
        gh = FakeGitHub([])
        hosted.from_event(event("pull_request", branch="x&state=closed#"), gh)
        self.assertIn("head=someone%3Ax%26state%3Dclosed%23", gh.asked[0])

    def test_other_events_are_nothing(self):
        self.assertEqual(hosted.from_event(event("schedule"), FakeGitHub([])), [])


class Environment(unittest.TestCase):
    def test_no_token_reaches_the_job_that_reads_submitted_data(self):
        secrets = {"GH_TOKEN": "x", "GITHUB_TOKEN": "y", "ACTIONS_RUNTIME_TOKEN": "z", "PATH": "/usr/bin"}
        with mock.patch.dict(os.environ, secrets, clear=True):
            env = hosted.Here("/w", "/t").environment()
        self.assertEqual(sorted(env), ["DROPLET_CHECK_BASE", "DROPLET_CHECK_DISK_CACHE",
                                       "DROPLET_CHECK_OUTPUT_BASES", "DROPLET_CHECK_TOOLCHAIN", "PATH"])


class MainsTools(unittest.TestCase):
    def pr(self, owner):
        repo = dc.REPO if owner else "someone/fork"
        name = dc.REPO.split("/")[0] if owner else "someone"
        return {"head": {"sha": SHA, "repo": {"full_name": repo, "owner": {"login": name}}},
                "user": {"login": name}, "base": {"repo": {"full_name": dc.REPO}}}

    def test_an_owners_changed_tools_are_not_built(self):
        plan, seen = hosted.mains_tools(dc.plan_pr)
        out = plan(self.pr(True), ["tools/validate/src/main.rt"], "b" * 40, "mains", "theirs")
        self.assertEqual((out["tools_sha"], out["tools_key"], out["workspace"]), ("b" * 40, "mains", "src-main"))
        self.assertTrue(out["merge"])
        self.assertFalse(out["compare_main"])
        self.assertTrue(seen["branch_tools"])

    def test_the_same_tools_plan_as_on_the_droplet(self):
        plan, seen = hosted.mains_tools(dc.plan_pr)
        out = plan(self.pr(True), ["modules/a/metadata.json"], "b" * 40, "mains", "mains")
        there = dc.plan_pr(self.pr(True), ["modules/a/metadata.json"], "b" * 40, "mains", "mains")
        self.assertEqual(dict(out, tools_sha=None, tools_label=None), dict(there, tools_sha=None, tools_label=None))
        self.assertFalse(seen["branch_tools"])

    def test_a_fork_plans_as_on_the_droplet(self):
        plan, seen = hosted.mains_tools(dc.plan_pr)
        args = (self.pr(False), ["tools/check/x.rt"], "b" * 40, "mains", "theirs")
        self.assertEqual(plan(*args), dc.plan_pr(*args))
        self.assertFalse(seen["branch_tools"])


class Rows(unittest.TestCase):
    def test_reads_the_last_row_of_each_revision_from_a_log(self):
        log = ('2026 HOSTED-CHECK-RESULT {"target": "main", "sha": "a", "n": 1}\nother\n'
               'HOSTED-CHECK-RESULT {"target": "main", "sha": "a", "n": 2}\n')
        self.assertEqual(hosted.rows_of(log), [{"target": "main", "sha": "a", "n": 2}])

    def test_no_verdict_yet_is_no_difference(self):
        self.assertIsNone(hosted.verdict_of("success", "x", None))
        self.assertTrue(hosted.verdict_of("success", "x", ("success", "x")))
        self.assertFalse(hosted.verdict_of("success", "x", ("failure", "x")))


class Table(unittest.TestCase):
    def test_shows_a_difference(self):
        row = {"target": "pr/1", "sha": SHA, "onto": SHA, "here": ["success", "a|b"], "droplet": ["failure", "c"],
               "same_verdict": False, "same_bytes": None, "branch_tools": False}
        line = hosted.table([row]).splitlines()[-1]
        self.assertIn("**no**", line)
        self.assertNotIn("a|b", line)

    def test_names_the_droplet_context(self):
        self.assertIn("droplet", dc.CONTEXT)


if __name__ == "__main__":
    unittest.main()
