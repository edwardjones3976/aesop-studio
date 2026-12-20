"""Fail closed when a public PR, queue or rerun doesn't match the trusted request."""
import copy
import unittest
from unittest.mock import patch

from scripts.desk_ci import run as ci


class DeskCodeTest(unittest.TestCase):
    def setUp(self):
        repo = {"full_name": ci.REPO}
        owner = {"login": ci.OWNER}
        self.head = "a" * 40
        self.pr = dict(number=7, state="open", draft=False, user=owner, mergeable=True,
                       merge_commit_sha="b" * 40, head=dict(repo=repo, sha=self.head),
                       base=dict(repo=dict(repo), ref="main", sha="c" * 40))
        self.candidate = ci.identity(self.pr, self.head)
        self.run_info = dict(event="pull_request", path=ci.WORKFLOW, head_repository=repo,
                             head_sha=self.head, actor=owner, triggering_actor=owner,
                             status="queued", id=123, run_attempt=2)
        self.batch = ci.check_run(self.run_info, self.candidate)
        self.jobs = [dict(id=i, run_id=123, status="queued", head_sha=self.head, name=name,
                          labels=["self-hosted", "aesop-desk-123-2-" + slot])
                     for i, (slot, name) in enumerate(ci.JOBS.items())]

    def test_gate(self):
        with patch.object(ci, "api", return_value={"jobs": self.jobs}):
            self.assertEqual(set(ci.find_jobs(self.batch)),
                             {"win311", "win312", "win314", "linux311", "linux312", "linux314", "scan"})

    def test_untrusted_or_stale_pr(self):
        for change in [dict(user={"login": "other"}), dict(mergeable=None), dict(draft=True),
                       dict(state="closed"), dict(head=dict(self.pr["head"], sha="d" * 40)),
                       dict(head=dict(self.pr["head"], repo={"full_name": "fork/studio"})),
                       dict(base=dict(self.pr["base"], ref="other"))]:
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                ci.identity(self.pr | change, self.head)
        with patch.object(ci, "api", side_effect=[self.pr, {"object": {"sha": "d" * 40}}]):
            with self.assertRaises(RuntimeError):
                ci.snapshot(7, self.head)

    def test_wrong_run_or_actor(self):
        for change in [dict(path="other"), dict(event="push"), dict(status="completed"),
                       dict(triggering_actor={"login": "other"}), dict(head_sha="d" * 40)]:
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                ci.check_run(self.run_info | change, self.candidate)

    def test_missing_duplicate_misdirected_or_superseded_job(self):
        for change in [dict(labels=["self-hosted"]), dict(head_sha="d" * 40), dict(run_id=9),
                       dict(labels=["self-hosted", "aesop-desk-123-1-win311"]),
                       dict(status="in_progress"), self.jobs[-1], None]:
            jobs = copy.deepcopy(self.jobs)
            if change is None:
                jobs.pop()
            else:
                jobs[0].update(change)
            with self.subTest(change=change), patch.object(ci, "api", return_value={"jobs": jobs}):
                with self.assertRaises(RuntimeError):
                    ci.find_jobs(self.batch)

    def test_competing_queue(self):
        for response in [dict(total_count=2, workflow_runs=[{"id": 123}]),
                         dict(total_count=1, workflow_runs=[{"id": 99}])]:
            with patch.object(ci, "api", return_value=response), self.assertRaises(RuntimeError):
                ci.no_other_queue("123")

    def test_runner_exit_precedes_github_conclusion(self):
        final = {"status": "completed", "conclusion": "success"}
        with patch.object(ci, "api", side_effect=[{"status": "in_progress"}, final]), \
                patch.object(ci.time, "sleep") as pause:
            self.assertEqual(ci.completed_job(123), final)
            pause.assert_called_once()

    def test_failed_or_missing_conclusion_never_passes(self):
        failure = {"status": "completed", "conclusion": "failure"}
        with patch.object(ci, "api", return_value=failure) as api:
            self.assertEqual(ci.completed_job(123), failure)
            api.assert_called_once()
        with patch.object(ci, "api", return_value={"status": "in_progress"}), \
                patch.object(ci.time, "sleep"), self.assertRaises(RuntimeError):
            ci.completed_job(123)
