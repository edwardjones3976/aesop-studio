"""Build + review: one automatic review per build, owner-gated fixes, bounded rounds (simulated routes)."""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio import providers, tasks, team  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.store import Store  # noqa: E402
from aesop_studio.tasks import Supervisor, diff_snapshots, snapshot  # noqa: E402


class TestTeam(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-team-"))
        self.root = self.tmp / "p"
        self.root.mkdir()
        (self.root / "app.py").write_text("print('v1')\n", encoding="utf-8")
        self.git = shutil.which("git") is not None
        if self.git:
            for cmd in (["init", "-q"], ["add", "."], ["-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "v1"]):
                subprocess.run(["git", "-C", str(self.root)] + cmd, check=True, capture_output=True)
        self.store = Store(self.tmp / "d")
        self.sup = Supervisor(self.store)
        self.svc = Services(self.store, self.sup)
        providers.refresh(self.store)
        self.p = self.svc.create_project("P", str(self.root), "simulated")
        self.store.x("INSERT INTO kv(k,v) VALUES(?, 'on')", (f"agent_ack:{self.p['id']}",))

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait_review(self, tid, states=("DONE", "FAILED", "SKIPPED", "BLOCKED")):
        end = time.time() + 40
        while time.time() < end:
            r = team.get(self.store, tid)
            if r and r["state"] in states:
                return r
            time.sleep(0.2)
        return team.get(self.store, tid)

    def test_parse_is_strict(self):
        r = team._parse('ok {"verdict": "approve", "summary": "s", "issues": [{"file": "a.py", "line": 3, "severity": "high", "problem": "p", "fix": "f"}]}')
        self.assertEqual(r["verdict"], "changes")  # approve with a high issue is not an approval
        self.assertEqual(r["issues"][0]["line"], 3)
        self.assertEqual(team._parse("no json")["verdict"], "unclear")

    def test_review_after_build_then_owner_fixes_and_round_cap(self):
        tid = self.sup.create(self.p, "simulated", "WRITE a new file", mode="agent", timeout=30)
        team.plan(self.store, tid, "simulated")
        team.watch(self.store, self.sup, self.svc, tid)
        r = self.wait_review(tid)
        self.assertEqual(r["state"], "BLOCKED")  # sending project files to the reviewer is off by default
        self.svc.update_project(self.p["id"], {"transfer_policy": {"simulated": True}})
        team.retry(self.store, self.sup, self.svc, tid)
        r = self.wait_review(tid)
        self.assertEqual(r["state"], "DONE", r)
        prompt = self.sup.get(r["review_task"])["prompt"]
        self.assertIn("WRITE a new file", prompt)
        if self.git:
            self.assertIn("git diff", r["change_kind"])
            self.assertIn("sim_output.txt", prompt)  # the untracked file the builder created
        self.assertEqual(r["verdict"], "unclear")  # the simulated reviewer does not answer in JSON
        self.assertIsNone(r.get("fix_task"))      # nothing is sent back on its own
        with self.assertRaises(ValueError):
            team.send_fixes(self.store, self.sup, self.svc, tid, [], "")
        # owner sends fixes: a new agent task for the same builder, reviewed again as round 2
        r["issues"] = [{"file": "sim_output.txt", "line": None, "severity": "medium", "problem": "typo", "fix": "fix it"}]
        team._put(self.store, tid, r)
        out = team.send_fixes(self.store, self.sup, self.svc, tid, [0], "please")
        fix = out["task"]["id"]
        self.assertIn("typo", self.sup.get(fix)["prompt"])
        self.assertEqual(team.get(self.store, fix)["round"], 2)
        r2 = self.wait_review(fix)
        self.assertEqual(r2["state"], "DONE")
        r2["round"] = team.MAX_ROUNDS
        r2["issues"] = r["issues"]
        team._put(self.store, fix, r2)
        with self.assertRaises(ValueError):  # bounded: no endless model-to-model loop
            team.send_fixes(self.store, self.sup, self.svc, fix, [0])
        accepted = team.accept(self.store, self.sup, self.svc, fix)
        self.assertTrue(accepted["accepted_at"])
        self.assertEqual(accepted["saved"]["state"], "SAVED" if self.git else "NOT_GIT")

    def test_failed_build_is_not_reviewed_and_resume_after_restart(self):
        self.svc.update_project(self.p["id"], {"transfer_policy": {"simulated": True}})
        bad = self.sup.create(self.p, "simulated", "FAIL now", mode="agent", timeout=30)
        team.plan(self.store, bad, "simulated")
        team.watch(self.store, self.sup, self.svc, bad)
        self.assertEqual(self.wait_review(bad)["state"], "SKIPPED")
        # a plan that was waiting when Studio stopped is picked up again
        tid = self.sup.create(self.p, "simulated", "WRITE again", mode="agent", timeout=30)
        team.plan(self.store, tid, "simulated")
        self.assertEqual(team.resume(self.store, self.sup, self.svc), 1)
        self.assertEqual(self.wait_review(tid)["state"], "DONE")
        self.assertNotIn("simulated", team.reviewers(self.store, "simulated"))  # never reviews its own work


class TestBuildTests(TestTeam):
    def test_tests_run_after_build_and_reach_the_reviewer(self):
        (self.root / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (self.root / "test_calc.py").write_text(
            "import unittest\nfrom calc import add\n\nclass T(unittest.TestCase):\n"
            "    def test_add(self):\n        self.assertEqual(add(2, 2), 4)\n\n"
            "    def test_env_has_no_keys(self):\n        import os\n"
            "        self.assertFalse([k for k in os.environ if 'KEY' in k.upper() or 'TOKEN' in k.upper()])\n",
            encoding="utf-8")
        os.environ["AESOP_FAKE_API_KEY"] = "must-not-leak"
        try:
            self.svc.update_project(self.p["id"], {"transfer_policy": {"simulated": True}})
            tid = self.sup.create(self.p, "simulated", "WRITE something", mode="agent", timeout=30)
            team.plan(self.store, tid, "simulated")
            team.watch(self.store, self.sup, self.svc, tid)
            r = self.wait_review(tid)
        finally:
            os.environ.pop("AESOP_FAKE_API_KEY", None)
        self.assertEqual(r["tests"]["state"], "PASSED", r["tests"])
        self.assertEqual(r["tests"]["summary"], "all 2 passed")
        self.assertIn("Tests, run by Studio", self.sup.get(r["review_task"])["prompt"])
        # a failing test is reported as FAILED with the count, and no reviewer is needed for tests to run
        (self.root / "test_calc.py").write_text(
            "import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.assertEqual(1, 2)\n",
            encoding="utf-8")
        tid2 = self.sup.create(self.p, "simulated", "WRITE more", mode="agent", timeout=30)
        team.plan(self.store, tid2, None)
        team.watch(self.store, self.sup, self.svc, tid2)
        end = time.time() + 60
        while time.time() < end and (team.get(self.store, tid2)["tests"]["state"] in ("WAITING", "RUNNING")):
            time.sleep(0.2)
        t2 = team.get(self.store, tid2)["tests"]
        self.assertEqual(t2["state"], "FAILED")
        self.assertEqual(t2["summary"], "0 of 1 passed")

    def test_no_tests_found(self):
        from aesop_studio import testrun
        self.assertEqual(testrun.run(str(self.tmp / "d"))["state"], "NO_TESTS")


@unittest.skipUnless(shutil.which("git"), "needs git")
class TestAcceptSavesWork(TestTeam):
    """Accept commits exactly the reviewed files, locally, and refuses anything it cannot vouch for."""

    def git_out(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True).stdout

    def reviewed(self, name="new [1].txt", text="hello\n"):
        """A finished, reviewed build that changed app.py and added one file (set directly: no model run needed)."""
        tid = self.sup.create(self.p, "simulated", "nothing", mode="agent", timeout=30)
        end = time.time() + 30
        while self.sup.get(tid)["state"] != "COMPLETED" and time.time() < end:
            time.sleep(0.1)
        (self.root / "app.py").write_text("print('v2')\n", encoding="utf-8")
        (self.root / name).write_text(text, encoding="utf-8")
        self.store.x("UPDATE tasks SET changed_files=? WHERE id=?",
                     (json.dumps({"added": [name], "modified": ["app.py"], "removed": []}), tid))
        rec = team.plan(self.store, tid, "simulated")
        files, complete = team._chain_files(self.store, self.sup, tid)
        rec.update(state="DONE", verdict="approve",
                   reviewed={"files": team._fingerprints(str(self.root), files), "complete": complete})
        team._put(self.store, tid, rec)
        return tid

    def accept(self, tid):
        return team.accept(self.store, self.sup, self.svc, tid)

    def test_only_reviewed_files_are_saved_and_the_owners_own_work_is_left_alone(self):
        before = self.git_out("rev-parse", "HEAD").strip()
        start = self.git_out("branch", "--show-current").strip()
        (self.root / "mine.txt").write_text("draft", encoding="utf-8")
        (self.root / "staged.txt").write_text("staged", encoding="utf-8")
        self.git_out("add", "staged.txt")
        saved = self.accept(self.reviewed())["saved"]
        self.assertEqual((saved["state"], saved["files"], saved["branch"]), ("SAVED", 2, team.SAVE_BRANCH))
        self.assertEqual(self.git_out("show", "--format=", "--name-only", "HEAD").split("\n")[:2],
                         ["app.py", "new [1].txt"])
        self.assertEqual(self.git_out("rev-parse", start).strip(), before)  # the owner's branch did not move
        self.assertEqual(self.git_out("status", "--porcelain"), "A  staged.txt\n?? mine.txt\n")
        self.assertIn("Aesop Studio", self.git_out("log", "-1", "--format=%an"))

    def test_second_accept_adds_a_commit_and_repeating_one_does_not(self):
        first = self.reviewed()
        a = self.accept(first)
        self.assertEqual(self.accept(first)["saved"], a["saved"])
        self.assertEqual(self.git_out("rev-list", "--count", "HEAD").strip(), "2")
        self.accept(self.reviewed("second.txt"))
        self.assertEqual(self.git_out("rev-list", "--count", "HEAD").strip(), "3")

    def test_refuses_a_file_changed_after_the_review(self):
        tid = self.reviewed()
        (self.root / "app.py").write_text("print('later')\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed since the review: app.py"):
            self.accept(tid)
        self.assertIsNone(team.get(self.store, tid).get("accepted_at"))
        self.assertEqual(self.git_out("rev-list", "--count", "HEAD").strip(), "1")

    def test_refuses_changes_inside_another_git_project(self):
        other = self.tmp / "other"
        shutil.copytree(self.root, other)
        self.git_out("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(other), "module")
        self.git_out("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "module")
        shutil.copytree(other, self.root / "copied")  # a git folder that this project does not know as a submodule
        count = self.git_out("rev-list", "--count", "HEAD")
        for folder in ("module", "copied"):
            for name in ("app.py", "gone.py"):  # a changed file, and one that the build removed
                with self.subTest(folder=folder, name=name):
                    if name == "app.py":
                        (self.root / folder / name).write_text("print('v2')\n", encoding="utf-8")
                    tid = self.reviewed()
                    rec = team.get(self.store, tid)
                    rec["reviewed"]["files"] = team._fingerprints(str(self.root), [f"{folder}/{name}"])
                    team._put(self.store, tid, rec)
                    with self.assertRaisesRegex(ValueError, f"is in {folder}, which has a git history of its own"):
                        self.accept(tid)
                    self.assertIsNone(team.get(self.store, tid).get("accepted_at"))
        self.assertEqual(self.git_out("rev-list", "--count", "HEAD"), count)

    @unittest.skipIf(os.name == "nt", "Windows has no executable permission")
    def test_refuses_a_permission_or_link_changed_after_the_review(self):
        app = self.root / "app.py"
        before, _ = snapshot(str(self.root))
        app.chmod(0o755)
        after, _ = snapshot(str(self.root))
        self.assertEqual(diff_snapshots(before, after)["modified"], ["app.py"])  # so a build's chmod is listed, and saved
        tid = self.reviewed()
        app.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "changed since the review: app.py"):
            self.accept(tid)
        app.chmod(0o755)
        self.assertEqual(self.accept(tid)["saved"]["state"], "SAVED")
        app.write_text("elsewhere")
        app.chmod(0o644)
        as_file = team._fingerprints(str(self.root), ["app.py"])
        app.unlink()
        app.symlink_to("elsewhere")  # git stores the same bytes for both
        self.assertNotEqual(team._fingerprints(str(self.root), ["app.py"]), as_file)

    def test_refuses_when_earlier_accepted_work_is_on_another_line(self):
        start = self.git_out("branch", "--show-current").strip()
        self.accept(self.reviewed())
        self.git_out("switch", "-q", start)
        with self.assertRaisesRegex(ValueError, "earlier accepted work"):
            self.accept(self.reviewed("third.txt"))
        self.assertEqual(self.git_out("branch", "--show-current").strip(), start)

    def test_refuses_an_incomplete_file_list_and_a_working_builder(self):
        tid = self.reviewed()
        rec = team.get(self.store, tid)
        rec["reviewed"]["complete"] = False
        team._put(self.store, tid, rec)
        with self.assertRaisesRegex(ValueError, "could not list every file"):
            self.accept(tid)
        rec["reviewed"]["complete"] = True
        team._put(self.store, tid, rec)
        self.store.x("INSERT INTO tasks(id,project_id,provider,prompt,state,created,checkpoint) VALUES(?,?,?,?,?,?,?)",
                     ("task_busy", self.p["id"], "simulated", "x", "RUNNING", time.time(), json.dumps({"mode": "agent"})))
        with self.assertRaisesRegex(ValueError, "still working"):
            self.accept(tid)

    def test_no_builder_can_start_while_accepted_work_is_being_saved(self):
        tid, real, started = self.reviewed(), team._git_ok, []

        def racing(root, *args, **kw):
            if args[0] == "add":
                started.append(self.sup.create(self.p, "simulated", "WRITE a new file", mode="agent", timeout=30))
            return real(root, *args, **kw)
        with patch.object(team, "_git_ok", racing):
            self.accept(tid)
        self.assertEqual(self.sup.get(started[0])["state"], "BLOCKED_OWNER")
        after = self.sup.create(self.p, "simulated", "nothing", mode="agent", timeout=30)
        self.assertNotEqual(self.sup.get(after)["state"], "BLOCKED_OWNER")
        end = time.time() + 30
        while self.sup.get(after)["state"] != "COMPLETED" and time.time() < end:
            time.sleep(0.1)

    def test_a_changed_file_can_be_reviewed_again_and_then_accepted(self):
        self.svc.update_project(self.p["id"], {"transfer_policy": {"simulated": True}})
        tid = self.reviewed()
        (self.root / "app.py").write_text("print('later')\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed since the review"):
            self.accept(tid)
        self.assertEqual(team.retry(self.store, self.sup, self.svc, tid)["tests"]["state"], "WAITING")
        self.assertEqual(self.wait_review(tid)["state"], "DONE")
        self.assertEqual(self.accept(tid)["saved"]["state"], "SAVED")
        self.assertEqual(self.git_out("show", "HEAD:app.py"), "print('later')\n")
        with self.assertRaisesRegex(ValueError, "already accepted"):
            team.retry(self.store, self.sup, self.svc, tid)

    def test_fix_rounds_save_the_first_rounds_files_too(self):
        first = self.reviewed()
        fix = self.reviewed("fixed.txt")
        rec = team.get(self.store, fix)
        rec["parent"] = first
        team._put(self.store, fix, rec)
        files, _ = team._chain_files(self.store, self.sup, fix)
        self.assertEqual(files, ["app.py", "fixed.txt", "new [1].txt"])

    def test_a_file_in_a_folder_is_saved(self):
        (self.root / "src").mkdir()
        self.accept(self.reviewed(os.path.join("src", "a.txt")))  # Windows records this with a backslash
        self.assertIn("src/a.txt", self.git_out("ls-files"))

    def test_deleted_file_is_saved_as_deleted_and_hooks_do_not_run(self):
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        tid = self.reviewed()
        (self.root / "app.py").unlink()
        rec = team.get(self.store, tid)
        rec["reviewed"]["files"] = team._fingerprints(str(self.root), ["app.py"])
        team._put(self.store, tid, rec)
        self.accept(tid)
        self.assertEqual(self.git_out("ls-files"), "")

    def test_git_runs_no_program_from_the_project_and_sees_no_keys(self):
        ran = self.tmp / "ran.txt"
        program = self.tmp / "program.sh"
        program.write_text(f'#!/bin/sh\nenv >> "{ran.as_posix()}"\ncat "$@"\n', encoding="utf-8")
        program.chmod(0o755)
        run = f'sh "{program.as_posix()}"'
        self.git_out("config", "core.fsmonitor", program.as_posix())
        self.git_out("config", "diff.x.textconv", run)
        (self.root / ".git" / "info" / "attributes").write_text("* filter=x diff=x\n", encoding="utf-8")
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "made-up"}):
            tid = self.reviewed()
            self.assertIn("print('v2')", str(team._change_files(str(self.root), None)[1][0][1]))
            self.git_out("config", "filter.x.clean", run)
            changed = {"modified": ["app.py"]}
            self.assertIn("print('v2')", team._change_files(str(self.root), changed)[1][0][1])
            with self.assertRaisesRegex(ValueError, "filter.x.clean"):
                self.accept(tid)
            self.assertFalse(ran.exists())
            self.assertIsNone(team.get(self.store, tid).get("accepted_at"))
            self.git_out("config", "--unset", "filter.x.clean")
            self.assertEqual(self.accept(tid)["saved"]["state"], "SAVED")
            self.assertFalse(ran.exists())
            # The owner's personal filter still works, without the keys.
            personal = self.tmp / "personal.cfg"
            personal.write_text(f'[filter "x"]\n\tclean = sh \\"{program.as_posix()}\\"\n', encoding="utf-8")
            with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(personal)}):
                self.assertEqual(self.accept(self.reviewed("second.txt"))["saved"]["state"], "SAVED")
        self.assertNotIn("made-up", ran.read_text(encoding="utf-8"))

    def test_a_program_that_is_set_for_the_accepted_branch_only_does_not_run(self):
        ran, extra = self.tmp / "ran.txt", self.tmp / "extra.cfg"
        extra.write_text(f'[filter "x"]\n\tclean = "echo ran >> \\"{ran.as_posix()}\\"; cat"\n', encoding="utf-8")
        (self.root / ".git" / "info" / "attributes").write_text("* filter=x\n", encoding="utf-8")
        self.git_out("config", f"includeIf.onbranch:{team.SAVE_BRANCH}.path", extra.as_posix())
        for detached in (False, True):
            with self.subTest(detached=detached):
                if detached:
                    self.git_out("switch", "-q", "--detach")
                before = self.git_out("rev-parse", "--symbolic-full-name", "HEAD"), self.git_out("rev-parse", "HEAD")
                with self.assertRaisesRegex(ValueError, "filter.x.clean"):
                    self.accept(self.reviewed())
                self.assertEqual((self.git_out("rev-parse", "--symbolic-full-name", "HEAD"), self.git_out("rev-parse", "HEAD")), before)
                self.assertFalse(ran.exists())
        self.git_out("config", "--unset", f"includeIf.onbranch:{team.SAVE_BRANCH}.path")
        self.assertEqual(self.accept(self.reviewed())["saved"]["state"], "SAVED")
        self.git_out("config", "hook.x.command", "echo")  # newer versions of git take hooks from the config too
        with self.assertRaisesRegex(ValueError, "hook.x.command"):
            self.accept(self.reviewed("second.txt"))

    @unittest.skipIf(os.name == "nt", "making links on Windows needs a special permission")
    def test_a_link_to_a_folder_is_listed_and_saved(self):
        for folder in ("one", "two"):
            (self.root / folder).mkdir()
            (self.root / folder / "a.txt").write_text(folder, encoding="utf-8")
        (self.root / "moved").symlink_to("one")
        (self.root / "gone").symlink_to("one")
        self.git_out("add", "-A")
        self.git_out("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "links")
        before, _ = tasks.snapshot(str(self.root))
        self.assertNotIn(os.path.join("moved", "a.txt"), before)
        (self.root / "moved").unlink()
        (self.root / "moved").symlink_to("two")
        (self.root / "gone").unlink()
        (self.root / "new").symlink_to("two")
        after, _ = tasks.snapshot(str(self.root))
        changed = tasks.diff_snapshots(before, after)
        self.assertEqual(changed, {"added": ["new"], "removed": ["gone"], "modified": ["moved"]})
        files = ["gone", "moved", "new"]
        rec = {"reviewed": {"files": team._fingerprints(str(self.root), files), "complete": True}}
        self.assertEqual(team._save(str(self.root), rec, {"id": "t", "prompt": "links", "provider": "x"})["state"], "SAVED")
        self.assertEqual(self.git_out("status", "--porcelain").strip(), "")
        self.assertEqual(self.git_out("show", "HEAD:moved").strip(), "two")

    def test_staged_deletions_and_files_that_trade_places_with_folders_are_saved(self):
        for name in ("obsolete.py", "pkg/__init__.py", "plain"):
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text("1\n", encoding="utf-8")
        self.git_out("add", "-A")
        self.git_out("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "files")
        before, _ = snapshot(str(self.root))
        self.git_out("rm", "-q", "obsolete.py")
        shutil.rmtree(self.root / "pkg")
        (self.root / "pkg").write_text("now a file\n", encoding="utf-8")
        (self.root / "plain").unlink()
        (self.root / "plain").mkdir()
        (self.root / "plain" / "a.txt").write_text("now a folder\n", encoding="utf-8")
        changed = diff_snapshots(before, snapshot(str(self.root))[0])
        files = sorted(f.replace(os.sep, "/") for key in changed for f in changed[key])
        self.assertEqual(files, ["obsolete.py", "pkg", "pkg/__init__.py", "plain", "plain/a.txt"])
        rec = {"reviewed": {"files": team._fingerprints(str(self.root), files), "complete": True}}
        (self.root / "plain" / "late.txt").write_text("not reviewed\n", encoding="utf-8")
        self.assertEqual(team._save(str(self.root), rec, {"id": "t", "prompt": "move", "provider": "x"})["state"], "SAVED")
        self.assertEqual(self.git_out("status", "--porcelain").split(), ["??", "plain/late.txt"])
        self.assertEqual(self.git_out("show", "HEAD:pkg").strip(), "now a file")

    @unittest.skipIf(os.name == "nt", "making links on Windows needs a special permission")
    def test_a_folder_that_became_a_link_is_saved(self):
        for folder in ("folder", "other"):
            (self.root / folder).mkdir()
            (self.root / folder / "a.txt").write_text(folder, encoding="utf-8")
        self.git_out("add", "-A")
        self.git_out("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "folders")
        shutil.rmtree(self.root / "folder")
        (self.root / "folder").symlink_to("other")
        rec = {"reviewed": {"files": team._fingerprints(str(self.root), ["folder", "folder/a.txt"]), "complete": True}}
        self.assertEqual(rec["reviewed"]["files"]["folder/a.txt"], "missing")
        self.assertEqual(team._save(str(self.root), rec, {"id": "t", "prompt": "link", "provider": "x"})["state"], "SAVED")
        self.assertEqual(self.git_out("status", "--porcelain").strip(), "")

    def test_folder_without_git_records_the_yes_only(self):
        shutil.rmtree(self.root / ".git", onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
        rec = self.accept(self.reviewed())
        self.assertEqual(rec["saved"]["state"], "NOT_GIT")
        self.assertTrue(rec["accepted_at"])


# Each subclass above would otherwise repeat every test it inherits.
for _name in [n for n in vars(TestTeam) if n.startswith("test_")]:
    setattr(TestAcceptSavesWork, _name, None)


class FakeReviewer:
    """Stands in for the task supervisor: `answer(prompt, n)` gives (state, error or reply) for the n-th turn."""

    def __init__(self, build, answer):
        self.build, self.answer, self.turns, self.cancelled = build, answer, [], []

    def create(self, project, reviewer, prompt, mode, timeout):
        n = len(self.turns)
        self.turns.append(prompt)
        state, said = self.answer(prompt, n)
        self.last = {"id": f"t{n}", "state": state, "error": None if state == "COMPLETED" else said,
                     "checkpoint": json.dumps({"result": said if state == "COMPLETED" else ""})}
        return f"t{n}"

    def final(self, tid):
        return self.build if tid == self.build["id"] else self.last

    get = final

    def output(self, tid):
        return "out", 0

    def cancel(self, tid):
        self.cancelled.append(tid)


APPROVE = json.dumps({"verdict": "approve", "summary": "fine", "issues": []})


class TestLongReviews(unittest.TestCase):
    """2026-12-28: Antigravity and Local Brain refused to review a normal 31-file build, because it was too long."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-long-"))
        self.root = self.tmp / "p"
        self.root.mkdir()
        self.store = Store(self.tmp / "d")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(self.store.close)
        for n in range(6):
            (self.root / f"mod {n}.py").write_text(
                "".join(f'print("module {n}", "line {i}", "C:\\\\x\\\\")\n' for i in range(150)), encoding="utf-8")
        (self.root / "long.js").write_text("x" * 9000 + '"' * 3000, encoding="utf-8")
        (self.root / "Cargo.lock").write_text("LOCKFILE\n" * 5000, encoding="utf-8")
        (self.root / "tool.exe").write_bytes(b"MZ\0\0" * 5000)
        self.changed = {"added": sorted(p.name for p in self.root.iterdir()), "modified": [], "removed": []}
        self.build = {"id": "b", "state": "COMPLETED", "project_id": "p", "provider": "codex", "prompt": 'Do "it" \\" ' * 2000,
                      "checkpoint": json.dumps({"result": '"' * 9000}), "changed_files": json.dumps(self.changed)}
        self.project = {"id": "p", "name": "P", "root": str(self.root),
                        "transfer_policy": dict.fromkeys(("antigravity", "local-brain", "claude", "paid"), True)}
        self.enterContext(patch.object(team, "RETRY_WAITS", (0, 0)))

    def review(self, answer, reviewer="antigravity", go_on=False):
        sup = answer if isinstance(answer, FakeReviewer) else FakeReviewer(self.build, answer)
        svc = type("Svc", (), {"project": lambda _, pid: self.project})()
        if go_on:
            rec = team.get(self.store, "b")
            self.assertTrue(rec["can_continue"])
            with patch.object(team, "watch"):
                team.retry(self.store, sup, svc, "b", go_on=True)
        else:
            team._drop_work(self.store, "b")
            team.plan(self.store, "b", reviewer)
        return team.run_review(self.store, sup, svc, "b"), sup

    def all_sent(self, prompts):
        sent = "\n".join(prompts)
        for n in range(6):
            for i in range(150):
                self.assertIn(f'print("module {n}", "line {i}",', sent)
        self.assertGreaterEqual(sent.count("x"), 9000)
        self.assertNotIn("LOCKFILE", sent)

    def test_every_reviewer_gets_everything_in_prompts_that_fit(self):
        for rid in ("antigravity", "local-brain", "claude"):
            with self.subTest(rid):
                r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE), rid)
                self.assertEqual((r["state"], r["verdict"], r["note"], r["can_continue"]), ("DONE", "approve", None, False))
                self.assertEqual((r["parts_done"], len(sup.turns)), (r["parts"], r["parts"] + 1))
                self.all_sent(sup.turns)
                for p in sup.turns:
                    self.assertLessEqual(providers.prompt_size(rid, p), providers.prompt_limit(rid) or team.PROMPT_CHARS)
                self.assertIn("tool.exe (not text)", sup.turns[0])
                self.assertTrue(all("never report a guess about a file" in p for p in sup.turns))
                self.assertIn("judge the change as a whole", sup.turns[-1])
                self.assertIsNone(team._load_work(self.store, "b"))

    def test_a_reviewer_that_takes_less_than_expected_gets_smaller_parts(self):
        for why in ("this part of the change is too long for Local Brain", "[WinError 206] The filename or extension is too long"):
            r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE) if len(p) < 9000 else ("FAILED", why), "local-brain")
            self.assertEqual((r["state"], r["verdict"]), ("DONE", "approve"), r["note"])
            self.all_sent([p for p in sup.turns if len(p) < 9000])

    def test_an_answer_cut_off_at_its_length_limit_gets_smaller_parts(self):
        r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE if n else APPROVE[:30]))
        self.assertEqual((r["verdict"], r["note"]), ("approve", None))
        self.all_sent(sup.turns[1:])

    def test_a_passing_fault_is_tried_again_and_a_lasting_one_keeps_the_finished_parts(self):
        r, sup = self.review(lambda p, n: ("FAILED", "exit code 1: busy") if n in (1, 2) else ("COMPLETED", APPROVE))
        self.assertEqual((r["verdict"], len(sup.turns)), ("approve", r["parts"] + 3))

        r, sup = self.review(lambda p, n: ("FAILED", "exit code 1: gone") if n >= 2 else ("COMPLETED", APPROVE))
        self.assertEqual((r["state"], r["verdict"], r["parts_done"], len(sup.turns)), ("DONE", "unclear", 2, 8))
        self.assertIn("gone", r["note"])
        r, more = self.review(lambda p, n: ("COMPLETED", APPROVE), go_on=True)
        self.assertEqual((r["verdict"], r["note"], len(more.turns)), ("approve", None, r["parts"] - 2 + 1))
        self.all_sent(sup.turns[:2] + more.turns)

    def test_one_part_that_always_fails_does_not_hold_up_the_others(self):
        def answer(p, n):
            return ("FAILED", "exit code 1: blocked by a filter") if "module 2" in p else ("COMPLETED", APPROVE)
        r, _ = self.review(answer)
        self.assertEqual((r["verdict"], r["can_continue"]), ("unclear", True))
        self.assertGreaterEqual(r["parts_done"], r["parts"] - 2)
        self.assertIn("mod 2.py", r["note"])
        r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE), go_on=True)
        self.assertEqual(r["verdict"], "approve")
        self.assertTrue(all("module 2" in p for p in sup.turns[:-1]))

    def test_text_that_cannot_be_sent_is_not_sent_again(self):
        r, sup = self.review(lambda p, n: ("FAILED", "supervisor error: ValueError: embedded null character"))
        self.assertEqual((r["state"], len(sup.turns)), ("FAILED", 2))

    def test_whatever_a_build_leaves_behind_can_be_sent(self):
        """The first real run stopped at a compiler's text output that ends with a null character."""
        odd = {"null.cfg": b"a = 1\n" * 3000 + b"\0", "short.cfg": b"a\0", "empty.py": b"", "utf16.ps1": "Write 'h\u00e9'".encode("utf-16"),
               "latin.c": "// d\u00e9j\u00e0 vu\n".encode("latin-1"), "bom.py": "\ufeffx = 1".encode(), "emoji.js": "\U0001f600".encode() * 9000,
               "cr.txt": b"a\rb\r\n", "esc.log": b"\x1b[31mred\x1b[0m\n" * 50, "half.py": b"x = '\xed\xa0\x80'\n",
               "pic.png": bytes(range(256)) * 40, "late.bin": b"text " * 2000 + bytes(9000), "slashes.py": b"\\" * 9000 + b'"' * 90}
        for name, raw in odd.items():
            (self.root / name).write_bytes(raw)
        _, files, named, unread = team._change_files(str(self.root), {"added": sorted(odd)})
        self.assertEqual((sorted(named), unread), (["late.bin (not text)", "pic.png (not text)"], []))
        self.assertEqual(sorted(f for f, _ in files), sorted(set(odd) - {"late.bin", "pic.png"}))
        texts = dict(files)
        self.assertEqual((texts["utf16.ps1"], texts["latin.c"]), ("Write 'h\u00e9'", "// d\u00e9j\u00e0 vu\n"))
        for rid in ("antigravity", "local-brain"):
            turns = team._Turns(rid, self.project, self.build, "k", files, named, "r", None)
            for part in team._split(files, turns.first, turns.rest, turns.size):
                prompt = tasks._UNSENDABLE.sub("\ufffd", turns.part(part, 2, 9))
                self.assertTrue(turns.fits(prompt))
                echo = subprocess.run([sys.executable, "-c", "import sys; print(len(sys.argv[1]))", "-p=" + prompt],
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(int(echo.stdout), len(prompt) + 3, echo.stderr[:200])

    def test_a_prompt_with_a_null_or_half_a_character_still_runs(self):
        providers.refresh(self.store)
        sup = Supervisor(self.store)
        project = Services(self.store, sup).create_project("P", str(self.root), "simulated")
        t = team._wait(sup, sup.create(project, "simulated", "a\0b\ud800c", mode="chat", timeout=30))
        self.assertEqual((t["state"], t["prompt"]), ("COMPLETED", "a\ufffdb\ufffdc"))

    def test_code_is_reviewed_before_data_and_compiler_output_is_named(self):
        for name, text in (("a.json", "{}"), ("b.py", "x = 1"), ("a_gen.py", "# Generated by tool\n"), ("k.ptx", "// PTX\0")):
            (self.root / name).write_text(text, encoding="utf-8")
        _, files, named, _ = team._change_files(str(self.root), {"added": ["a.json", "a_gen.py", "b.py", "k.ptx"]})
        self.assertEqual(([f for f, _ in files], named), (["b.py", "a.json", "a_gen.py"], ["k.ptx (generated)"]))

    def test_a_refused_or_failed_review_leaves_a_record(self):
        """On 2026-12-28 three reviews were refused, and nothing said so once the next one had started."""
        from aesop_studio import plan
        self.store.x("INSERT INTO projects(id,name,root,created,updated) VALUES('p','P',?,0,0)", (str(self.root),))
        self.project["transfer_policy"]["antigravity"] = False
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE))
        self.assertEqual((r["state"], sup.turns), ("BLOCKED", []))
        self.assertRegex(err.getvalue(), r"^\d{4}-.*review of b by antigravity: BLOCKED; sending project files to Antigravity is off")
        self.assertIn("Antigravity did not review a build (sending project files", str(plan.activity(self.store, "p")))
        # asking again keeps what happened before
        self.project["transfer_policy"]["antigravity"] = True
        with patch.object(team, "watch"):
            r = team.retry(self.store, sup, None, "b", "antigravity")
        self.assertEqual([(x["reviewer"], x["state"]) for x in r["earlier"]], [("antigravity", "BLOCKED")])
        self.assertIn("is off for this project", r["earlier"][0]["note"])
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            team.run_review(self.store, FakeReviewer(self.build, lambda p, n: ("FAILED", "exit code 1: quota reached")),
                            type("Svc", (), {"project": lambda _, pid: self.project})(), "b")
        self.assertRegex(err.getvalue(), "by antigravity: FAILED, 0 of .* parts; review turn failed: exit code 1: quota")

    def test_a_failed_task_is_in_the_log_without_secrets(self):
        providers.refresh(self.store)
        sup = Supervisor(self.store)
        project = Services(self.store, sup).create_project("P", str(self.root), "simulated")
        with patch("sys.stderr", new_callable=io.StringIO) as err:
            t = team._wait(sup, sup.create(project, "simulated", "FAIL", mode="chat", timeout=30))
            sup._end(t["id"], "FAILED", None, None, error="key sk-" + "abcdefgh" * 3 + "\nx")
        self.assertIn(f"task {t['id']} (simulated) ended FAILED: exit code 3", err.getvalue())
        self.assertNotIn("sk-abc", err.getvalue())

    def test_a_long_task_is_not_cut_in_silence(self):
        self.build["prompt"] = "word " * 1500 + "THE END"
        r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE), "claude")
        self.assertIsNone(r["task_cut"])
        self.assertTrue(all("THE END" in p for p in sup.turns))
        r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE), "local-brain")
        self.assertEqual(r["task_cut"][1], 7507)
        self.assertTrue(all("[cut here for length]" in p for p in sup.turns))
        self.assertGreater(r["task_cut"][0], 2000)

    def test_fixes_go_back_with_the_whole_task_and_note(self):
        from aesop_studio.local_builder import MAX_TASK
        svc = type("Svc", (), {"project": lambda _, pid: self.project})()
        issue = {"file": "a.py", "line": 1, "severity": "high", "problem": "p", "fix": "f"}
        self.build["prompt"] = "word " * 1500 + "THE END"
        for builder in ("codex", "local-brain"):
            self.build["provider"] = builder
            team._put(self.store, "b", {"build_task": "b", "reviewer": "claude", "state": "DONE", "round": 1, "issues": [issue]})
            sup = FakeReviewer(self.build, lambda p, n: ("COMPLETED", "ok"))
            team.send_fixes(self.store, sup, svc, "b", None, "note " * (600 if builder == "codex" else 20) + "NOTE END")
            self.assertIn("NOTE END", sup.turns[0])
            self.assertEqual("THE END" in sup.turns[0], builder == "codex")
            self.assertEqual("[cut here for length]" in sup.turns[0], builder == "local-brain")
        self.assertLessEqual(len(sup.turns[0]), MAX_TASK)

    def test_a_used_up_quota_is_not_tried_again(self):
        r, sup = self.review(lambda p, n: ("FAILED", "exit code 1: Individual quota reached"))
        self.assertEqual((r["state"], len(sup.turns)), ("FAILED", 1))

    def test_going_on_after_the_files_changed_starts_over(self):
        self.review(lambda p, n: ("BLOCKED_OWNER", "route off") if n else ("COMPLETED", APPROVE))
        (self.root / "mod 0.py").write_text("print('new')\n", encoding="utf-8")
        r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE), go_on=True)
        self.assertEqual(len(sup.turns), r["parts"] + 1)
        self.assertIn("print('new')", sup.turns[0] + sup.turns[1])

    def test_going_on_keeps_the_test_result_only_for_the_same_files(self):
        for edit, state in ((False, "PASSED"), (True, "WAITING")):
            self.review(lambda p, n: ("BLOCKED_OWNER", "route off") if n else ("COMPLETED", APPROVE))
            rec = team.get(self.store, "b")
            team._put(self.store, "b", {**rec, "tests": {"state": "PASSED", "summary": "3 passed", "label": "unittest"}})
            if edit:
                (self.root / "mod 0.py").write_text("print('new')\n", encoding="utf-8")
            r, _ = self.review(lambda p, n: ("COMPLETED", APPROVE), go_on=True)
            self.assertEqual(r["tests"]["state"], state)

    def test_a_restart_goes_on_with_the_finished_parts(self):
        class Crash(BaseException):
            pass

        def dies(p, n):
            if n == 2:
                raise Crash
            return "COMPLETED", APPROVE
        with self.assertRaises(Crash):
            self.review(dies)
        self.assertEqual(team.get(self.store, "b")["state"], "REVIEWING")
        with patch.object(team, "watch") as watch:
            self.assertEqual(team.resume(self.store, None, None), 1)
        watch.assert_called_once()
        sup = FakeReviewer(self.build, lambda p, n: ("COMPLETED", APPROVE))
        r = team.run_review(self.store, sup, type("Svc", (), {"project": lambda _, pid: self.project})(), "b")
        self.assertEqual((r["verdict"], len(sup.turns)), ("approve", r["parts"] - 2 + 1))

    def test_the_owner_can_stop_a_long_review(self):
        def answer(p, n):
            if n == 1:
                team.stop(self.store, sup, "b")
            return "COMPLETED", APPROVE
        sup = FakeReviewer(self.build, answer)
        r, _ = self.review(sup)
        self.assertEqual((r["state"], r["note"], r["parts_done"], len(sup.turns)), ("DONE", "you stopped it", 1, 2))
        self.assertIn("t1", sup.cancelled)
        with self.assertRaises(ValueError):
            team.stop(self.store, sup, "b")
        r, _ = self.review(lambda p, n: ("COMPLETED", APPROVE), go_on=True)
        self.assertEqual(r["verdict"], "approve")

    def test_many_turns_and_paid_turns_wait_for_a_yes(self):
        with patch.object(team, "TURNS_BEFORE_ASKING", 2):
            r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE))
            self.assertEqual((len(sup.turns), r["parts_done"], r["verdict"], r["can_continue"]), (2, 2, "unclear", True))
        routes = {"paid": {"billing_basis": "metered"}}
        with patch.object(providers, "cached", return_value=routes):
            r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE), "paid")
            self.assertEqual((len(sup.turns), r["parts_done"], r["can_continue"]), (1, 1, True))
            r, sup = self.review(lambda p, n: ("FAILED", "exit code 1: 503"), "paid")
            self.assertEqual((len(sup.turns), r["state"]), (1, "FAILED"))

            r, sup = self.review(lambda p, n: ("FAILED", "maximum context length exceeded"), "paid")
            self.assertEqual((len(sup.turns), r["state"], r["can_continue"]), (1, "FAILED", True))
            r, more = self.review(lambda p, n: ("COMPLETED", APPROVE), "paid", go_on=True)
            self.assertEqual((len(more.turns), r["parts_done"]), (1, 1))
            self.assertLess(len(more.turns[0]), len(sup.turns[0]))

    def test_stop_also_ends_the_turn_that_replaced_a_failed_one(self):
        class Retried(FakeReviewer):
            def final(self, tid):
                if tid == self.build["id"]:
                    return self.build
                state = "CANCELLED" if "t0-again" in self.cancelled else "RUNNING"
                if state == "RUNNING" and team.get(store, "b")["state"] == "REVIEWING" and not team._stops:
                    team.stop(store, self, "b")
                return {"id": "t0-again", "state": state, "error": None, "checkpoint": "{}"}
        store = self.store
        r, sup = self.review(Retried(self.build, lambda p, n: ("FAILED", "503")))
        self.assertEqual((r["state"], r["note"]), ("FAILED", "the review stopped: you stopped it"))
        self.assertIn("t0-again", sup.cancelled)

    def test_an_outage_does_not_split_for_ever(self):
        r, sup = self.review(lambda p, n: ("FAILED", "timed out after 300s"))
        self.assertEqual((r["state"], len(sup.turns)), ("FAILED", 2))

    def test_unread_files_are_named_and_stop_an_approval(self):
        with patch.object(team, "MAX_FILE_BYTES", 11_000):
            r, sup = self.review(lambda p, n: ("COMPLETED", APPROVE))
        self.assertEqual((r["verdict"], r["left_out"]), ("unclear", ["long.js (very large)"]))
        self.assertIn("long.js (very large)", sup.turns[0])

    def test_a_tools_cache_folder_is_named_and_the_project_folder_is_not_one(self):
        (self.root / "target" / "release").mkdir(parents=True)
        for f in ("CACHEDIR.TAG", "target/CACHEDIR.TAG", "target/release/x.d"):
            (self.root / f).write_text("text", encoding="utf-8")
        _, files, named, _ = team._change_files(str(self.root), {"added": ["mod 0.py", os.path.join("target", "release", "x.d")]})
        self.assertEqual(([f for f, _ in files], named), (["mod 0.py"], ["target/release/x.d (generated)"]))

    def test_no_issue_is_dropped_and_the_last_look_counts(self):
        def answer(p, n):
            whole = "judge the change as a whole" in p
            issue = {"file": "a.py", "line": n, "severity": "medium" if whole else "low", "problem": f"p{n}", "fix": ""}
            return "COMPLETED", json.dumps({"verdict": "approve", "summary": "whole" if whole else "part", "issues": [issue]})
        r, sup = self.review(answer)
        self.assertEqual((r["verdict"], r["summary"], len(r["issues"])), ("changes", "whole", len(sup.turns)))
        self.assertEqual(r["issues"][0]["severity"], "medium")
        self.assertIn("p0", sup.turns[-1])

    def test_a_long_file_is_cut_between_functions_and_both_sides_say_so(self):
        """2026-12-29: Local Brain saw a function that Studio had cut in two and reported that it "ends abruptly"."""
        body = "".join(f"def f{n}(x):\n    if x:\n        a = {n}\n\n    return x\n\n\n" for n in range(200))
        parts = team._split([("a.py", body)], 1500, 3000, len)
        halves = team._halves(parts[1])
        for group in (parts, halves):
            for one, two in zip(group, group[1:]):
                self.assertRegex(one, r"    return x\n\n\n\[Studio cut a\.py here, after line \d+, only to fit\. The file itself goes on, in another part\.\]\n$")
                at = int(re.match(r"=== a\.py \(continued from line (\d+)", two)[1])
                self.assertEqual(two.split("\n")[1], body.split("\n")[at - 1])
                self.assertTrue(two.split("\n")[1].startswith("def f"))
        self.assertLessEqual(max(map(len, parts)), 3000)
        kept = "".join(re.sub(r"(?m)^(=== |\[Studio cut ).*\n", "", p) for p in parts)
        self.assertEqual(kept.rstrip("\n"), body.rstrip("\n"))
        _, sup = self.review(lambda p, n: ("COMPLETED", APPROVE))
        self.assertIn("never report code as incomplete, missing or ending abruptly", sup.turns[0])

    def checked(self, files, cut=(), diff=False, **issue):
        i = team._check({"file": "a.py", "line": None, "quote": "", "problem": "p", **issue}, files, set(cut), diff)
        return i["file"], i["line"], i["shown"]

    def test_an_issue_counts_only_with_a_line_of_the_change(self):
        code = "import os\n\ndef run(x):\n    return os.system(x)\n"
        files = [("src/a.py", code), ("b.py", "keep = 1\n")]
        self.assertEqual(self.checked(files, quote="return  os.system(x)", line=10 ** 15), ("src/a.py", 4, True))
        self.assertEqual(self.checked(files, quote="subprocess.run(x)", line=3), ("src/a.py", 3, False))
        self.assertEqual(self.checked(files, line=10 ** 15), ("src/a.py", None, False))
        self.assertEqual(self.checked(files, quote=")", line=2), ("src/a.py", 2, False))
        self.assertEqual(self.checked(files, ["src/a.py"], quote="def run(x):", problem="run ends abruptly"), ("src/a.py", 3, False))
        self.assertEqual(self.checked(files, quote="def run(x):", problem="run ends abruptly"), ("src/a.py", 3, True))
        self.assertEqual(self.checked(files, file="gone.py", quote="def run(x):"), ("src/a.py", 3, True))
        files.append(("lib/a.py", code))
        self.assertEqual(self.checked(files, quote="def run(x):", line=3), ("a.py", None, False), "either file could be meant")
        files.append(("a.py", "\n" + code))
        self.assertEqual(self.checked(files, quote="def run(x):"), ("a.py", 4, True))
        files.append(("fix.patch", "diff --git a/x b/x\n@@ -90 +90 @@\n+patched = 1\n"))
        self.assertEqual(self.checked(files, file="fix.patch", quote="+patched = 1"), ("fix.patch", 3, True))

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_lines_and_names_of_a_git_change_are_the_real_ones(self):
        repo = self.tmp / "g"
        text = "".join(f"line number {n} here\n" for n in range(1, 60))
        before = {"moves.py": text, "gone.py": text + "only_here = 1\n", "crlf.py": text, "caf\u00e9 x.py": text, "a b/c.py": text,
                  "end.py": "alpha = 1", "note.sql": "-- old comment here\nselect one;\n"}
        after = {"crlf.py": ("number 7", "number seven"), "caf\u00e9 x.py": ("number 8", "number eight"),
                 "a b/c.py": ("number 9", "number nine"), "end.py": ("alpha = 1", "beta = 22"),
                 "note.sql": ("-- old comment here", "++ new comment here")}
        for name, body in before.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(body, encoding="utf-8", newline="\r\n" if name == "crlf.py" else "\n")
        (repo / "pic.dat").write_bytes(bytes(range(256)))

        def git(*args):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.autocrlf=false", *args],
                           cwd=repo, check=True, capture_output=True)
        git("init", "-q")
        git("config", "core.autocrlf", "false")  # as Studio's own git command sees it on Windows
        git("add", "-A")
        git("commit", "-qm", "x")
        for name, (old, new) in after.items():
            body = (repo / name).read_bytes().decode("utf-8")
            (repo / name).write_bytes(body.replace(old, new, 1).encode("utf-8"))
        (repo / "pic.dat").write_bytes(bytes(range(255, -1, -1)))
        (repo / "gone.py").unlink()
        git("mv", "moves.py", "moved.py")
        (repo / "new.py").write_text("one = 1\ntwo_new = 2\n", encoding="utf-8")
        _, files, named, unread = team._change_files(str(repo), {})
        self.assertEqual(sorted(f for f, _ in files), sorted([*after, "gone.py", "moved.py", "new.py"]))
        self.assertEqual((named, unread), (["pic.dat (not text)"], []))
        for name, quote, line in (("crlf.py", "line number seven here", 7), ("caf\u00e9 x.py", "+line number eight here", 8),
                                  ("a b/c.py", "line number nine here", 9), ("end.py", "beta = 22", 1),
                                  ("note.sql", "++ new comment here", 1), ("new.py", "two_new = 2", 2)):
            self.assertEqual(self.checked(files, diff=True, file=name, quote=quote), (name, line, True))
        for name, quote in (("gone.py", "only_here = 1"), ("note.sql", "-- old comment here"), ("end.py", "-alpha = 1")):
            self.assertEqual(self.checked(files, diff=True, file=name, quote=quote, line=1), (name, None, False))
        self.assertEqual(self.checked(files, diff=True, file="crlf.py", line=50), ("crlf.py", None, False), "not a line it was shown")

    def test_a_hidden_key_or_a_heading_does_not_shift_the_lines(self):
        key = "-----BEGIN " + "PRIVATE KEY-----\n" + "A1b2C3d4" * 4 + "\n-----END " + "PRIVATE KEY-----\n"
        (self.root / "mod 0.py").write_text(key + "=== Usage ===\nlast_line = 5\n", encoding="utf-8")
        _, files, _, _ = team._change_files(str(self.root), {"added": ["mod 0.py"]})
        self.assertNotIn("A1b2C3d4", files[0][1])
        self.assertEqual(self.checked(files, file="mod 0.py", quote="last_line = 5"), ("mod 0.py", 5, True))
        self.assertEqual(team._names(team._split(files, 5000, 5000, len)[0]), "mod 0.py")

    def test_the_owner_picks_a_small_models_findings(self):
        def answer(p, n):
            issue = {"file": "mod 0.py", "line": 5, "severity": "high", "fix": "", "quote": 'print("module 0", "line 7", "C:\\x\\")',
                     "problem": "the module prints a wrong path because the slash is doubled"}
            made_up = {**issue, "quote": "print(nothing)", "problem": "nothing is ever released again"}
            return "COMPLETED", json.dumps({"verdict": "changes", "summary": "s", "issues": [issue, made_up]})
        for rid, picked in (("antigravity", [True, False]), ("local-brain", [False, False])):
            r, _ = self.review(answer, rid)
            self.assertEqual([(i["line"], i["shown"], i["picked"]) for i in r["issues"]],
                             [(8, True, picked[0]), (5, False, False)])
            self.assertEqual(r["often_wrong"], rid == "local-brain")

    def test_alike_issues_about_different_lines_are_both_kept(self):
        code = "def mean(x, count):\n    return sum(x) / count\n\ndef offset(count):\n    return count + 1\n"
        issues = [{"file": "m.py", "line": None, "severity": "high", "fix": "", "quote": q, "problem": p} for q, p in (
            ("return sum(x) / count", "The mean calculation divides by zero when count is zero"),
            ("return count + 1", "The offset calculation adds one too many when count is zero"))]
        r = team._merge([{"verdict": "changes", "summary": "", "issues": issues}], None, True, files=[("m.py", code)])
        self.assertEqual([i["line"] for i in r["issues"]], [2, 5])

    def test_the_same_issue_in_other_words_is_listed_once(self):
        def issue(problem, **more):
            return {"file": "native.rs", "line": None, "severity": "high", "problem": problem, "fix": "", "quote": "", **more}
        twin = issue("`allocate` leaks its buffer when the second allocation fails.", file="other/native.rs")
        first = issue("The `pop` method calls `ctx_pop` with a pointer to a null pointer, so the context is lost.")
        again = issue("The `pop` method calls `ctx_pop` with a null pointer and the previous context is lost.", severity="medium")
        other = issue("`allocate` leaks its buffer when the second allocation fails.")
        last = issue("The `ctx_pop` implementation is incorrect, likely causing crashes.")
        new = issue("Nothing checks that five balls were asked for.")
        r = team._merge([{"verdict": "changes", "summary": "", "issues": [first, again, other, twin]}],
                        {"verdict": "changes", "summary": "", "issues": [last, new]}, True)
        self.assertEqual([i["problem"] for i in r["issues"]], [first["problem"], other["problem"], twin["problem"], new["problem"]])


if __name__ == "__main__":
    unittest.main()
