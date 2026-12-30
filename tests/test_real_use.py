"""What real projects, files and answers bring along: long texts, Windows files, big folders, slow answers, signed-out CLIs."""
import contextlib
import http.client
import importlib.util
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio import awake, local_builder, locks, plan, providers, roundtable_live, server, services, study, tasks, team, testrun  # noqa: E402
from aesop_studio.security import extract  # noqa: E402
from aesop_studio.server import _sendable, make_server  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.store import Store, new_id  # noqa: E402
from aesop_studio.tasks import TERMINAL, Supervisor, remove_tree  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-real-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        self.store = Store(self.tmp / "data")
        self.sup = Supervisor(self.store)
        self.svc = Services(self.store, self.sup)
        self.p = self.svc.create_project("P", str(self.root), "simulated")
        self.pid = self.p["id"]
        self.cid = self.svc.new_conversation(self.pid)["id"]
        self.store.x("UPDATE projects SET transfer_policy=? WHERE id=?",
                     (json.dumps({r: True for r in ("antigravity", "local-brain", "codex", "simulated")}), self.pid))

    def tearDown(self):
        self.store.close()
        remove_tree(self.tmp)

    def said(self, *texts):
        start = time.time() - 1000
        for i, text in enumerate(texts):
            user = i % 2 == 0
            self.store.x("INSERT INTO messages(id,conversation_id,role,content,status,provider,created,meta) VALUES(?,?,?,?,?,?,?,'{}')",
                         (new_id("msg"), self.cid, "user" if user else "assistant", text, "saved" if user else "generated",
                          None if user else "codex", start + i))

    def wait(self, tid, seconds=30):
        end = time.time() + seconds
        while (t := self.sup.final(tid))["state"] not in TERMINAL and time.time() < end:
            time.sleep(0.05)
        return t

    def until(self, what, seconds=20):
        end = time.time() + seconds
        while not what() and time.time() < end:
            time.sleep(0.02)
        self.assertTrue(what())

    def run_child(self, code, route="claude", mode="chat", **more):
        """One task whose CLI is this Python code."""
        script = self.tmp / "child.py"
        script.write_text(code, encoding="utf-8")
        with mock.patch.object(providers, "build_argv", lambda *a, **k: [sys.executable, str(script)]), \
                mock.patch.object(providers, "usable", return_value=True), \
                mock.patch.object(providers, "recheck_sign_in", return_value={"id": route, "state": "READY_INCLUDED",
                                  "provider": route, "billing_basis": "subscription_included", "supported_modes": [mode]}):
            return self.wait(self.sup.create(self.p, route, "do it", mode=mode, **more))


class TestChatFits(Base):
    LINE = 'print("a line with quotes")\n'

    def test_files_and_conversation_together_fit_every_provider_with_a_limit(self):
        self.said(*[self.LINE * 400] * 6)
        ids = [self.svc.attach(self.pid, f"f{i}.py", (self.LINE * 700).encode())["id"] for i in range(3)]
        for route in ("antigravity", "local-brain"):
            with self.subTest(route):
                context, short = self.svc._context(self.pid, self.cid, "What does f1.py do?", ids, route)
                self.assertLessEqual(providers.prompt_size(route, context), providers.prompt_limit(route))
                self.assertIn("What does f1.py do?", context)
                self.assertTrue(short)  # and Studio knows what did not fit
        self.assertLess(len(subprocess.list2cmdline(["-p=" + self.svc.build_context(
            self.pid, self.cid, "Hi", ids, "antigravity")])), 32_000)  # the real limit of Windows

    def test_a_question_that_is_too_long_is_refused_before_it_is_saved(self):
        with self.assertRaisesRegex(ValueError, "too long for Antigravity.*Send it with Codex or Claude Code"):
            self.svc.send(self.pid, self.cid, "word " * 9000, [], "antigravity")
        self.assertEqual(self.svc.messages(self.pid, self.cid), [])

    def test_the_last_answer_arrives_whole_and_a_cut_is_marked(self):
        answer = "".join(f"line {n} of the program\n" for n in range(900))  # about 20,000 characters
        self.said("old question " + "x" * 9000, "old answer", "Write it", answer)
        context = self.svc.build_context(self.pid, self.cid, "Change line 899", [], "codex")
        self.assertIn("line 899 of the program", context)
        self.assertRegex(context, r"\[cut here: these are the first 6,000 of 9,013 characters\]")
        self.said("Write it", "y" * 90_000)
        self.assertRegex(self.svc.build_context(self.pid, self.cid, "Go on", [], "codex"), r"\[cut here: .* of 90,000 characters\]")

    def test_a_long_file_is_not_cut_without_a_word(self):
        a = self.svc.attach(self.pid, "long.txt", b"0123456789" * 20_000)
        context, short = self.svc._context(self.pid, self.cid, "Read it", [a["id"]], "codex")
        self.assertIn('truncated="160000 of 200000 chars"', context)
        self.assertEqual(short, ["long.txt (first 160,000 of 200,000 characters)"])
        sent = self.svc.send(self.pid, self.cid, "Read it", [a["id"]], "simulated")
        self.wait(sent["task_id"])
        self.assertEqual(self.svc.messages(self.pid, self.cid)[-1]["meta"]["files_cut"], short)


class TestInput(Base):
    def test_text_files_as_windows_saves_them(self):
        for data, want in (("héllo\r\n".encode("utf-16"), "héllo\r\n"), ("café 5".encode("cp1252"), "café 5"),
                           ("\ufeffx = 1".encode("utf-8"), "x = 1"), ("日本\n".encode("utf-16"), "日本\n")):
            with self.subTest(want):
                status, text, _ = extract("notes.txt", data)
                self.assertEqual((status, text), ("extracted", want))
        for data in (bytes(range(256)) * 20, b"MZ\x00\x01\x02", b"\xff\xfe\x00"):
            self.assertEqual(extract("notes.txt", data)[0], "malformed")

    def test_half_characters_and_nulls_never_reach_a_provider_or_the_database(self):
        self.assertEqual(_sendable({"a": ["x\0y", "\ud83d", "\U0001f600"], "n": 1}), {"a": ["x\ufffdy", "\ufffd", "\U0001f600"], "n": 1})
        srv = make_server(str(self.tmp / "served"), 0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            host = f"127.0.0.1:{srv.app.port}"
            con = http.client.HTTPConnection(host)
            con.request("GET", f"/login?code={srv.app.login_code}")
            r = con.getresponse()
            r.read()
            head = {"Cookie": r.getheader("Set-Cookie").split(";")[0], "X-Aesop-Key": r.getheader("Location").split("k=")[1],
                    "Origin": f"http://{host}", "Content-Type": "application/json"}
            con.request("GET", "/api/session", headers=head)
            head["X-CSRF-Token"] = json.loads(con.getresponse().read())["csrf"]
            p = srv.app.svc.create_project("P", str(self.root), "simulated")
            c = srv.app.svc.new_conversation(p["id"])
            url = f"/api/projects/{p['id']}/conversations/{c['id']}/messages"
            with mock.patch.object(sys, "stderr") as err:
                con.request("POST", url, '{"text": "cut emoji \\ud83d and \\u0000", "provider": "simulated"}', head)
                r = con.getresponse()
                self.assertIn(r.status, (200, 201, 202), r.read())
                r.read()
                con.request("POST", url, '{"text": " ", "provider": "simulated"}', head)
                r = con.getresponse()
                self.assertEqual((r.status, json.loads(r.read())["error"]), (400, "message is empty"))
                logged = "".join(str(c.args[0]) for c in err.write.call_args_list)
            self.assertIn("refused (400): message is empty", logged)  # the log says why, not only that
        finally:
            srv.shutdown()
            srv.server_close()
            srv.app._instance_lock.close()
            srv.app.store.close()


class TestAnswers(Base):
    def test_the_reason_at_the_end_of_a_very_long_output_is_kept(self):
        t = self.run_child("import sys\nfor _ in range(300): print('x' * 9999)\nprint('Disk quota is used up')\nsys.exit(1)")
        self.assertEqual((t["state"], t["error"]), ("FAILED", "exit code 1: Disk quota is used up"))

    def test_a_long_build_report_keeps_its_end(self):
        t = self.run_child("for _ in range(300): print('x' * 9999)\nprint('Done: 3 files')")
        self.assertIn("Done: 3 files", json.loads(t["checkpoint"])["result"])

    def test_a_signed_out_cli_says_what_to_do(self):
        t = self.run_child("import sys; print('Not logged in · Please run /login'.encode().decode('ascii', 'replace')); sys.exit(1)")
        self.assertRegex(t["error"], "^Claude Code is signed out on this PC.*`claude auth login`")
        for said, tries in (("Not logged in", 1), ("Not logged in, please log in and Try Again", 1),
                            ("authentication_error: 503 service unavailable", 2)):  # a fault of the service may pass
            with self.subTest(said):
                self.store.x("DELETE FROM tasks")
                self.run_child(f"import sys; print({said!r}, file=sys.stderr); sys.exit(1)")
                self.assertEqual(self.store.one("SELECT COUNT(*) n FROM tasks")["n"], tries)
        self.assertIsNone(providers.sign_in_help("codex", "model not found"))
        self.assertRegex(providers.why_not({"state": "AUTH_REQUIRED", "evidence": "run `codex login`"}, "codex", "agent"),
                         "Codex can't be used for Build now: it is signed out .run `codex login`.")

    def test_a_signed_in_again_cli_works_without_pressing_reverify(self):
        out, ready = {"codex": {"state": "AUTH_REQUIRED"}}, {"codex": {"state": "READY_INCLUDED"}}
        with mock.patch.dict(os.environ, {"AESOP_PROBE_OFFLINE": "0"}), mock.patch.object(providers, "cached", return_value=out), \
                mock.patch.object(providers, "refresh", return_value=ready):
            self.assertEqual(providers.recheck_sign_in(self.store, "codex")["state"], "READY_INCLUDED")

    def test_no_reason_and_no_answer_are_said_plainly(self):
        for code, want in (("import sys; sys.exit(3)", "stopped without saying why .exit code 3."), ("", "finished without an answer")):
            with self.subTest(want):
                t = self.run_child(code)
                m = {"id": new_id("msg"), "meta": json.dumps({"task_id": t["id"]})}
                self.store.x("INSERT INTO messages(id,conversation_id,role,content,status,provider,created,meta) "
                             "VALUES(?,?,'assistant','','submitted','claude',1,?)", (m["id"], self.cid, m["meta"]))
                self.svc._resolve(m)
                got = self.store.one("SELECT content,status FROM messages WHERE id=?", (m["id"],))
                self.assertEqual(got["status"], "failed")
                self.assertRegex(got["content"], want)

    def test_an_answer_may_take_longer_than_five_minutes(self):
        self.assertEqual(services._chat_timeout("codex"), 900)
        with mock.patch.object(providers, "_agy_cmd", return_value=["agy"]):
            argv = providers.build_argv("antigravity", "chat", ".", "o", prompt="hi", timeout=900)
            self.assertEqual(argv[argv.index("--print-timeout") + 1], "880s")
            with self.assertRaisesRegex(RuntimeError, "24,000 characters is refused"):
                providers.build_argv("antigravity", "chat", ".", "o", prompt='"' * 13_000)


class TestProjects(Base):
    def test_a_folder_with_thousands_of_files_is_listed_whole(self):
        for n in range(5200):
            (self.root / f"f{n}.txt").touch()
        found, cut = tasks.snapshot(str(self.root))
        self.assertEqual((len(found), cut), (5200, False))

    def write(self, name, text="import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_tests_in_plain_folders_run(self):
        self.write("app.py", "x = 1\n")
        self.write("tests/test_app.py", "import unittest, app\nclass T(unittest.TestCase):\n    def test_a(self): self.assertEqual(app.x, 1)\n")
        self.write("tools/tests/one_test.py")
        r = testrun.run(str(self.root))
        self.assertEqual((r["state"], r["summary"]), ("PASSED", "all 2 passed"), r)
        self.write("tests/test_bad.py", "import unittest\nclass T(unittest.TestCase):\n    def test_b(self): self.fail()\n")
        r = testrun.run(str(self.root))
        self.assertEqual((r["state"], r["summary"]), ("FAILED", "2 of 3 passed"), r)

    def test_a_test_file_that_fits_both_names_runs_once(self):
        for name in ("test_alpha_test.py", "beta_test.py", "text_test.py", "t_test.py", "_test.py", "test_gamma.py"):
            self.write(name)
        r = testrun.run(str(self.root))
        self.assertEqual((r["state"], r["summary"]), ("PASSED", "all 6 passed"), r)

    def test_a_test_file_without_tests_is_neither_pass_nor_failure(self):
        self.write("tests/test_later.py", "# to do\n")
        self.assertEqual(testrun.run(str(self.root))["state"], "NO_TESTS")

    def test_a_test_run_that_is_stuck_ends_with_everything_it_started(self):
        self.write("test_stuck.py", "import subprocess, sys\nsubprocess.run([sys.executable, '-c', 'import time; time.sleep(60)'])\n")
        with mock.patch.object(testrun, "TIMEOUT_S", 2):
            t0 = time.time()
            r = testrun.run(str(self.root))
        self.assertEqual((r["state"], r["summary"]), ("FAILED", "timed out after 2s"))
        self.assertLess(time.time() - t0, 30)

    STUCK = "import os, time\nopen('pid.txt', 'w').write(str(os.getpid()))\nprint('begun', flush=True)\ntime.sleep(90)\n"

    def stuck_test_runs(self):
        """The process of a test that has begun and won't end by itself."""
        end = time.time() + 20
        while time.time() < end:
            try:
                return int((self.root / "pid.txt").read_text())
            except (OSError, ValueError):
                time.sleep(0.05)
        self.fail("the test did not begin")

    def ended(self, pid):
        end = time.time() + 15
        while tasks.pid_alive(pid) and time.time() < end:
            time.sleep(0.1)
        return not tasks.pid_alive(pid)

    def test_the_owner_stops_a_test_run(self):
        self.write("test_stuck.py", self.STUCK)
        self.store.x("INSERT INTO tasks(id,project_id,provider,prompt,state,cwd,created,checkpoint) VALUES('b',?,'codex','x','COMPLETED',?,1,'{}')",
                     (self.pid, str(self.root)))
        with self.assertRaisesRegex(ValueError, "no test run"):
            team.stop_tests(self.store, "b")
        runs = [threading.Thread(target=team.run_tests, args=(self.store, self.sup, self.svc, "b")) for _ in range(2)]
        with mock.patch.object(testrun, "run", side_effect=testrun.run) as run:
            for r in runs:
                r.start()
            pid = self.stuck_test_runs()
            team.stop_tests(self.store, "b")
            for r in runs:
                r.join(20)
        self.assertEqual((run.call_count, [r.is_alive() for r in runs]), (1, [False, False]))  # pressed twice, run once
        tests = team.get(self.store, "b")["tests"]
        self.assertEqual((tests["state"], "begun" in tests["output"]), ("STOPPED", True))
        self.assertIn("the owner stopped them", team._tests_text(tests))
        self.assertTrue(self.ended(pid))

    def test_a_stop_that_comes_too_late_keeps_the_result(self):
        stop = threading.Event()
        stop.set()  # pressed while the last tests end by themselves
        self.write("test_a.py")
        real = testrun.winjob.start

        def done_at_once(*a, **k):
            p, job = real(*a, **k)
            p.wait(30)
            return p, job
        with mock.patch.object(testrun.winjob, "start", side_effect=done_at_once) as start:
            self.assertEqual(testrun.run(str(self.root), stop)["state"], "PASSED")
            self.write("tests/test_b.py")
            self.assertEqual(testrun.run(str(self.root), stop)["state"], "STOPPED")  # there was more to run
        self.assertEqual(start.call_count, 2)

    @unittest.skipUnless(os.name == "nt", "only Windows ends them with Studio")
    def test_a_test_run_ends_when_studio_goes_down(self):
        """Also what a test has started, which is the process that is looked at here."""
        (self.tmp / "child.py").write_text(self.STUCK, encoding="utf-8")
        self.write("test_stuck.py", f"import subprocess, sys\nsubprocess.run([sys.executable, {str(self.tmp / 'child.py')!r}])\n")
        studio = subprocess.Popen([sys.executable, "-c", f"from aesop_studio import testrun; testrun.run({str(self.root)!r})"],
                                  cwd=Path(__file__).resolve().parent.parent)
        try:
            pid = self.stuck_test_runs()
        finally:
            studio.kill()
            studio.wait(20)
        self.assertTrue(self.ended(pid))

    @unittest.skipUnless(os.name == "nt", "only Windows starts them paused")
    def test_a_program_that_windows_does_not_let_go_on_is_started_the_ordinary_way(self):
        self.write("test_a.py")
        pids, real = [], testrun.winjob.contain
        with mock.patch.object(testrun.winjob, "contain", lambda pid: pids.append(pid) or real(pid)), \
                mock.patch.object(testrun.winjob, "_resume", return_value=False):
            self.assertEqual(testrun.run(str(self.root))["state"], "PASSED")
            t = self.run_child("import sys; print(sys.stdin.read())")
        self.assertEqual((t["state"], self.sup.output(t["id"])[0].strip()), ("COMPLETED", "do it"))
        self.assertEqual(len(pids), 4)  # each was started twice
        for pid in pids:
            self.assertTrue(self.ended(pid))

    def test_a_paused_program_that_can_not_be_ended_does_not_keep_its_job(self):
        for fault in ({"kill.side_effect": PermissionError("access denied")},
                      {"wait.side_effect": subprocess.TimeoutExpired("x", 10)}):  # refused, or not done in time
            paused = mock.Mock(**fault)
            with self.subTest(fault), mock.patch.multiple(
                    testrun.winjob, os=SimpleNamespace(name="nt"), contain=mock.Mock(return_value=7),
                    subprocess=mock.Mock(**{"Popen.return_value": paused, "TimeoutExpired": subprocess.TimeoutExpired}),
                    _resume=mock.Mock(return_value=False), terminate=mock.Mock(return_value=False), close=mock.DEFAULT) as made:
                with self.assertRaises(OSError):
                    testrun.winjob.start(["x"])
                made["close"].assert_called_once_with(7)
                self.assertTrue(paused.stdin.close.called and paused.stdout.close.called and paused.stderr.close.called)

    @unittest.skipUnless(os.name == "nt", "only Windows has jobs")
    def test_closing_the_job_ends_a_paused_program_that_can_not_be_ended(self):
        pids, real = [], testrun.winjob.contain
        with mock.patch.multiple(testrun.winjob, contain=lambda pid: pids.append(pid) or real(pid),
                                 _resume=mock.Mock(return_value=False), terminate=mock.Mock(return_value=False)), \
                mock.patch.object(subprocess.Popen, "kill", side_effect=PermissionError("access denied")):
            with self.assertRaises(PermissionError):
                testrun.winjob.start([sys.executable, "-c", "pass"], stdout=subprocess.PIPE)
        self.assertEqual(len(pids), 1)
        self.assertTrue(self.ended(pids[0]))

    @unittest.skipUnless(os.name == "nt", "only Windows has jobs")
    def test_what_a_program_starts_at_once_ends_with_it(self):
        """Its job is made slowly here. A program that was already running would have started its child outside of it."""
        pid_file = (self.root / "pid.txt").as_posix()
        code = ("import os, subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, '-c', \"import os, time; open(%r, 'w').write(str(os.getpid())); time.sleep(90)\"], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x200)\n"
                "while not (os.path.exists(%r) and os.path.getsize(%r)): time.sleep(0.05)\n") % (pid_file, pid_file, pid_file)
        self.write("test_starts.py", code + "import unittest\nclass T(unittest.TestCase):\n    def test_a(self): pass\n")
        real = testrun.winjob.contain
        ways = {"task": lambda: self.run_child(code)["state"], "test run": lambda: testrun.run(str(self.root))["state"],
                "check of a provider": lambda: providers._contained([sys.executable, "-c", code], 30)[0]}
        with mock.patch.object(testrun.winjob, "contain", lambda pid: time.sleep(1) or real(pid)):
            for name, way in ways.items():
                with self.subTest(name):
                    (self.root / "pid.txt").unlink(missing_ok=True)
                    self.assertIn(way(), ("COMPLETED", "PASSED", 0))
                    self.assertTrue(self.ended(self.stuck_test_runs()))

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True, capture_output=True)

    def test_accept_works_where_the_files_belong_to_an_older_windows_account(self):
        self.write("a.txt", "one\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        with mock.patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):  # git's own switch for this case
            root = str(self.root.resolve())
            plain = subprocess.run(["git", "-C", root, "status"], capture_output=True, text=True)
            self.assertNotEqual(plain.returncode, 0)
            (self.root / "a.txt").write_text("two\n", encoding="utf-8")
            rec = {"reviewed": {"complete": True, "files": team._fingerprints(root, ["a.txt"])}}
            saved = team._save(root, rec, {"id": "task_1", "prompt": "p", "provider": "codex"})
        self.assertEqual((saved["state"], saved["files"]), ("SAVED", 1))

    def test_no_program_from_an_older_accounts_git_settings_runs(self):
        """Studio trusts such a folder now, so the programs that its own git settings name must still not run."""
        ran, program = self.tmp / "ran.txt", self.tmp / "program.sh"
        program.write_text(f'#!/bin/sh\necho ran >> "{ran.as_posix()}"\ncat\n', encoding="utf-8", newline="\n")
        program.chmod(0o755)
        run = f'sh "{program.as_posix()}"'
        self.write("a.txt", "one\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("commit", "-qm", "first")
        (self.root / ".git" / "info" / "attributes").write_text("* filter=x diff=x merge=x\n", encoding="utf-8")
        root = str(self.root.resolve())

        def accept(text):
            (self.root / "a.txt").write_text(text, encoding="utf-8")
            team._change_files(root, {"modified": ["a.txt"]})
            rec = {"reviewed": {"complete": True, "files": team._fingerprints(root, ["a.txt"])}}
            return team._save(root, rec, {"id": "task_1", "prompt": "p", "provider": "codex"})["state"]

        self.git("config", "filter.x.clean", run)  # first show that this program would run, and that the test sees it
        (self.root / "a.txt").write_text("control\n", encoding="utf-8")
        self.git("add", "a.txt")
        self.assertTrue(ran.exists())
        self.git("config", "--unset", "filter.x.clean")
        self.git("reset", "-q")
        ran.unlink()
        with mock.patch.dict(os.environ, {"GIT_TEST_ASSUME_DIFFERENT_OWNER": "1"}):
            for key in ("filter.x.clean", "filter.x.smudge", "filter.x.process", "lfs.extension.x.clean", "hook.x.command"):
                with self.subTest(key):
                    self.setting(key, run)
                    with self.assertRaisesRegex(ValueError, key):
                        accept("two\n")
                    self.setting(key)
            hooks = self.tmp / "hooks"
            hooks.mkdir()
            for name in ("pre-commit", "commit-msg", "post-commit", "post-checkout", "post-index-change", "reference-transaction"):
                (hooks / name).write_bytes(program.read_bytes())
                (hooks / name).chmod(0o755)
            for key in ("diff.x.command", "diff.x.textconv", "diff.external", "merge.x.driver", "core.fsmonitor", "core.pager",
                        "pager.diff", "core.editor", "gpg.program", "core.sshCommand", "credential.helper", "trailer.x.command"):
                self.setting(key, program.as_posix() if key == "core.fsmonitor" else run)
            self.setting("alias.commit", "!" + run)
            self.setting("commit.gpgsign", "true")
            self.setting("core.hooksPath", hooks.as_posix())
            self.assertEqual(accept("three\n"), "SAVED")
            self.assertIn("a.txt", local_builder.project_files(Path(root)))
        self.assertFalse(ran.exists())

    def setting(self, key, value=None):
        """Written as the folder's owner would, which git allows without a look at who that is."""
        file = str(self.root / ".git" / "config")
        subprocess.run(["git", "config", "--file", file, *([key, value] if value else ["--unset", key])], check=True, capture_output=True)

    def test_accept_never_calls_a_broken_history_no_history(self):
        (self.root / ".git").mkdir()  # not a git folder that git can open
        with self.assertRaisesRegex(ValueError, "could not open this project's history"):
            team._save(str(self.root), {"reviewed": {"complete": True, "files": {}}}, {"id": "t", "prompt": "p", "provider": "codex"})


class TestRoundtable(Base):
    def events(self, n):
        out = [{"kind": "opening", "speaker": "a", "label": "E1", "seq": 1, "content": "OPENING of a"}]
        return out + [{"kind": "message", "speaker": "b", "label": f"E{i}", "seq": i, "content": f"<{i}>" + "x" * 480 + f"</{i}>"}
                      for i in range(2, n)]

    def test_a_long_timeline_loses_whole_old_messages_and_keeps_the_openings(self):
        broker = roundtable_live.Broker.__new__(roundtable_live.Broker)
        broker.events = lambda rt_id: self.events(100)
        text, last = broker._transcript("r", {}, 10_000)
        self.assertEqual(last, 99)
        self.assertLess(len(text), 10_200)
        self.assertIn("OPENING of a", text)
        self.assertIn("</99>", text)
        self.assertRegex(text, r"^\(\d+ earlier message\(s\) left out for length\)")
        self.assertEqual(text.count("<") - text.count("</"), text.count("</"))  # none is cut in the middle
        whole, _ = broker._transcript("r", {}, roundtable_live.MEMO_CHARS)
        self.assertIn("<2>", whole)
        prompt, _ = broker._fitted("r", {"names": {}}, "antigravity", 60_000, lambda t: "Objective\n" + t)
        self.assertLessEqual(providers.prompt_size("antigravity", prompt), providers.MAX_ARGV_PROMPT)

    def test_stop_reaches_the_retry_of_a_memo_whose_first_try_failed(self):
        made = []

        def build(route, mode, cwd, last, model, prompt=None, **_more):
            made.append(1)
            code = "import sys; print('503 service unavailable', file=sys.stderr); sys.exit(1)" if len(made) == 1 \
                else "import time; time.sleep(60)"
            return [sys.executable, "-c", code]
        broker = roundtable_live.Broker(self.store, self.sup)
        broker._fitted = lambda *_: ("Write the memo", 0)
        s = {"rec": {"objective": "x", "deliverable": ""}, "project": self.svc.project(self.pid), "inflight": {},
             "stop": threading.Event(), "cond": threading.Condition()}
        ended = []
        with mock.patch.object(providers, "build_argv", build), mock.patch.object(tasks, "RETRY_ROUTES", {"simulated"}):
            turn = threading.Thread(target=lambda: ended.append(broker._memo_turn("rt", s, {"name": "Sim", "route_id": "simulated"})))
            turn.start()
            deadline = time.time() + 20
            while time.time() < deadline:
                tid = s["inflight"].get("memo")
                last = self.sup.final(tid) if tid else None
                if last and last["id"] != tid and last["state"] == "RUNNING" and last["pid"]:
                    break
                time.sleep(0.05)
            self.assertEqual((self.sup.get(tid)["state"], last["state"]), ("FAILED", "RUNNING"))
            with mock.patch.object(broker, "_live", lambda _id: s), mock.patch.object(broker, "status", lambda _id: None):
                broker.stop("rt")
            turn.join(15)
        self.assertFalse(turn.is_alive())
        self.assertTrue(ended[0][0].startswith("CANCELLED"), ended)

    def test_another_speaker_writes_the_memo_when_the_first_can_not(self):
        broker = roundtable_live.Broker.__new__(roundtable_live.Broker)
        broker.store, seen, saved = self.store, [], {}
        broker._event = lambda *a, **k: seen.append(a[1:3])
        broker._save = lambda rt_id, **k: saved.update(k)
        broker._coverage = lambda s: {"summary": "ok"}
        broker._memo_turn = lambda rt_id, s, l: ("FAILED: quota", "", "t1") if l["id"] == "claude" else ("COMPLETED", "## The memo", "t2")
        lanes = [{"id": i, "name": i, "route_id": i} for i in ("codex", "claude")]
        state = {i: {"turns": 1, "name": i, "route": i, "last_latency_s": 1, "cost_usd": 0.0, "state": "idle"} for i in ("codex", "claude")}
        broker._synthesize("r", {"speakers": lanes, "state": state, "stop": threading.Event()})
        self.assertIn("## The memo", saved["memo"])
        self.assertEqual(seen[0], ("gap", "claude could not write the memo (FAILED: quota)."))


class TestSleepAndPowerLoss(Base):
    CONTINUOUS, SYSTEM = awake.ES_CONTINUOUS, awake.ES_SYSTEM_REQUIRED

    def setUp(self):
        """A copy of awake for this test alone: threads that earlier tests left behind still use the real one."""
        super().setUp()
        spec = importlib.util.find_spec("aesop_studio.awake")
        self.awake = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.awake)

    def test_windows_is_asked_to_stay_up_only_while_something_runs(self):
        calls = []
        self.awake._request = lambda flags: calls.append(flags) or 1
        self.awake._keeper = threading.Thread(target=self.awake._keep, daemon=True)  # by hand, so that it runs on Linux too
        self.awake._keeper.start()
        time.sleep(0.1)
        self.assertEqual(calls, [])
        with self.awake.holding():
            self.until(lambda: calls == [self.CONTINUOUS | self.SYSTEM])
            with self.awake.holding():
                pass
            time.sleep(0.1)
            self.assertEqual(len(calls), 1)  # the other one is still at work
        self.until(lambda: calls[1:] == [self.SYSTEM, self.CONTINUOUS])

    @unittest.skipUnless(os.name == "nt", "asks Windows itself")
    def test_windows_takes_the_request(self):
        self.assertTrue(awake._request(self.CONTINUOUS | self.SYSTEM))
        self.assertEqual(awake._request(self.CONTINUOUS), self.CONTINUOUS | self.SYSTEM)  # what was set before this call
        self.assertGreaterEqual(awake.uptime() + 1, awake.now())

    def test_a_task_holds_it_and_lets_go_even_when_it_fails(self):
        for code, state in (("print('hi')", "COMPLETED"), ("raise SystemExit(3)", "FAILED")):
            seen = []
            real = tasks._cap_output
            with mock.patch.object(tasks, "awake", self.awake), \
                    mock.patch.object(tasks, "_cap_output", lambda text: seen.append(self.awake._open) or real(text)):
                self.assertEqual(self.run_child(code)["state"], state)
            self.assertEqual(seen, [1])
            self.until(lambda: self.awake._open == 0)

    def test_the_time_the_pc_slept_does_not_count(self):
        clock = {"now": 100.0, "up": 100.0}
        ended = []
        with mock.patch.object(self.awake, "now", lambda: clock["now"]), mock.patch.object(self.awake, "uptime", lambda: clock["up"]), \
                mock.patch.object(self.awake, "CHECK_S", 0.02):
            limit = self.awake.Limit(60)
            limit.watch(lambda: ended.append(1))
            clock["up"] += 8 * 3600  # a night's sleep
            time.sleep(0.2)
            self.assertEqual((ended, limit.left(), limit.slept()), ([], 60, 8 * 3600))
            clock["now"] += 61
            self.until(lambda: ended == [1], 5)

    def cut_off(self, prompt="Write two files", created=None):
        """A build that had written one file when the power went."""
        tid = new_id("task")
        out = self.store.data_dir / "task-output" / f"{tid}.log"
        out.parent.mkdir(exist_ok=True)
        Path(str(out) + ".before.json").write_text(json.dumps({"entries": tasks.snapshot(str(self.root))[0], "truncated": False}))
        (self.root / "one.txt").write_text("half")
        self.store.x("INSERT INTO tasks(id,project_id,provider,prompt,state,cwd,output_path,created,started,checkpoint) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?)", (tid, self.pid, "simulated", prompt, "RUNNING", str(self.root), str(out),
                                                     (created or time.time()) - 600, time.time() - 600, json.dumps({"mode": "agent"})))
        team.plan(self.store, tid, None)
        self.sup.note_changes(self.sup.reconcile())
        return tid

    def test_a_build_that_was_cut_off_says_when_and_what_it_had_changed(self):
        running = self.store.data_dir / "server.running"
        running.write_text("then")
        os.utime(running, (time.time() - 300,) * 2)
        t = self.sup.get(self.cut_off())
        self.assertEqual(t["state"], "INTERRUPTED")
        self.assertRegex(t["error"], r"^Studio or the PC went down at about \d\d:\d\d on [\d-]+, before this was finished\.$")
        self.assertAlmostEqual(t["ended"], time.time() - 300, delta=30)
        self.assertEqual(json.loads(t["changed_files"])["added"], ["one.txt"])

    def test_continue_finishes_it_and_covers_what_both_changed(self):
        self.store.x("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (f"agent_ack:{self.pid}", "on"))
        first = self.cut_off()
        plan.add_for_task(self.store, self.pid, first, "Write two files")
        self.assertEqual(plan.list_items(self.store, self.sup, self.pid)[0]["status"], "failed")
        told = []

        def build(route, mode, cwd, last, model, prompt=None, **_more):
            told.append(prompt)
            return [sys.executable, "-c", "open('two.txt', 'w').write('done')"]
        with mock.patch.object(providers, "build_argv", build):
            second = team.go_on(self.store, self.sup, self.svc, first)["id"]
            t = self.wait(second)
        self.assertEqual(t["state"], "COMPLETED", t["error"])
        self.assertTrue(told[0].startswith("Write two files\n\n[This task was started in this project before"))
        self.assertEqual(sorted(json.loads(t["changed_files"])["added"]), ["one.txt", "two.txt"])
        self.assertEqual(json.loads(self.sup.get(first)["checkpoint"])["continued_as"], second)
        self.assertEqual([i["status"] for i in plan.effective_items(self.store, self.pid)], ["done"])  # the plan went along
        self.assertEqual([i["status"] for i in plan.list_items(self.store, self.sup, self.pid)], ["done"])
        self.assertEqual(self.store.q("SELECT id FROM repairs WHERE status LIKE 'OPEN%'"), [])
        for tid, why in ((first, "already continued"), (second, "cut off or failed")):
            with self.assertRaisesRegex(ValueError, why):
                team.go_on(self.store, self.sup, self.svc, tid)
        self.store.x("UPDATE tasks SET state='FAILED' WHERE id=?", (second,))  # cut off a second time: the task is not wrapped twice
        with mock.patch.object(providers, "build_argv", build):
            self.wait(team.go_on(self.store, self.sup, self.svc, second)["id"])
        self.assertEqual(told[1], told[0])

    def test_continue_is_refused_when_another_build_came_after(self):
        old, _new = self.cut_off(created=time.time() - 60), self.cut_off("Another")
        with self.assertRaisesRegex(ValueError, "another build has worked"):
            team.go_on(self.store, self.sup, self.svc, old)

    def test_a_chat_that_was_cut_off_offers_retry(self):
        sent = self.svc.send(self.pid, self.cid, "Hi", [], "simulated")
        self.wait(sent["task_id"])
        self.store.x("UPDATE tasks SET state='RUNNING', started=? WHERE id=?", (time.time(), sent["task_id"]))
        self.store.x("UPDATE messages SET status='submitted', content='' WHERE role='assistant'")
        self.sup.reconcile()
        m = self.svc.messages(self.pid, self.cid)[-1]
        self.assertEqual(m["status"], "failed")
        self.assertRegex(m["content"], r"^Interrupted: Studio or the PC went down.*Press Retry to ask again\.$")

    def test_the_log_says_when_the_pc_itself_was_off(self):
        for up, said in ((60, "The PC itself has been off"), (10 ** 7, "a crash all look like this")):
            running = self.store.data_dir / "server.running"
            running.write_text("then")
            os.utime(running, (time.time() - 3600,) * 2)
            with mock.patch.object(awake, "uptime", return_value=up), mock.patch.object(server.Handler, "_log") as log:
                server.note_start(self.store.data_dir, self.store)
            self.assertIn(said, log.call_args_list[0][0][0])


class TestFullDisk(Base):
    """The disk fills up, also for a moment only. The error is made here: no test may fill a real disk."""

    def full(self, after=0):
        """Every write to the database after the first ones fails like on a full disk until free() is called."""
        real, state = self.store.tx, {"left": after, "full": True}

        @contextlib.contextmanager
        def tx():
            with real() as c:
                yield c
                if state["full"] and state["left"] <= 0:
                    raise sqlite3.OperationalError("database or disk is full")
                state["left"] -= 1
        patch = mock.patch.object(self.store, "tx", tx)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(state.update, full=False)
        return lambda: state.update(full=False)

    def test_a_write_that_sqlite_has_undone_itself_reports_the_real_fault(self):
        with self.assertRaisesRegex(sqlite3.OperationalError, "disk is full"), self.store.tx() as c:
            c.execute("ROLLBACK")  # what SQLite does on some full disks
            raise sqlite3.OperationalError("database or disk is full")
        self.store.x("INSERT INTO kv(k,v) VALUES('after','1')")

    def test_an_answer_that_comes_while_the_disk_is_full_is_saved_later(self):
        go = self.tmp / "go"
        tid = []

        def ask():
            tid.append(self.run_child(f"import os, time\nwhile not os.path.exists({str(go)!r}): time.sleep(.05)\nprint('the answer')"))
        t = threading.Thread(target=ask)
        t.start()
        self.until(lambda: self.store.one("SELECT 1 FROM tasks WHERE state='RUNNING'"), 20)
        free = self.full()
        go.touch()
        time.sleep(1.5)
        self.assertEqual(self.store.one("SELECT state FROM tasks")["state"], "RUNNING")
        free()
        t.join(30)
        self.assertEqual((tid[0]["state"], json.loads(tid[0]["checkpoint"])["result"].strip()), ("COMPLETED", "the answer"))
        self.assertEqual(self.store.q("SELECT id FROM ledger WHERE status='reserved'"), [])

    def test_a_start_that_fails_halfway_leaves_nothing_behind_that_blocks_the_project(self):
        self.store.x("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (f"agent_ack:{self.pid}", "on"))
        for after in range(1, 4):
            free = self.full(after)
            with self.assertRaises(sqlite3.OperationalError):
                self.sup.create(self.p, "simulated", "x", mode="agent")
            free()
            self.until(lambda: not self.store.q("SELECT id FROM tasks WHERE state NOT IN ('FAILED','COMPLETED')"), 10)
            self.assertEqual(self.store.q("SELECT id FROM ledger WHERE status='reserved'"), [])
        self.assertEqual(self.wait(self.sup.create(self.p, "simulated", "x", mode="agent"))["state"], "COMPLETED")

    def test_output_that_can_not_be_written_does_not_stop_the_program(self):
        real = tasks._RedactingLog

        def broken(*a, **k):
            log = real(*a, **k)
            log.f = mock.MagicMock(wraps=log.f, write=mock.Mock(side_effect=OSError(28, "No space left on device")))
            log.f.__exit__.side_effect = lambda *_: real_file.close()
            real_file = log.f._mock_wraps
            return log
        with mock.patch.object(tasks, "_RedactingLog", broken):
            t = self.run_child("for _ in range(4000): print('y' * 50)\nprint('the end')")
        self.assertEqual(t["state"], "COMPLETED", t["error"])
        self.assertTrue(json.loads(t["checkpoint"])["result"].strip().endswith("the end"))

    def waits_without_keeping_others_out(self, work, *others):
        """work, in the background on a full disk, waits; meanwhile the page is told at once, and `others` can go on."""
        free, out = self.full(), []
        worker = threading.Thread(target=self.store.background(lambda: out.append(work())), daemon=True)
        worker.start()
        time.sleep(0.4)
        self.assertTrue(worker.is_alive(), "it did not wait")

        def page():
            try:
                self.store.x("INSERT INTO kv(k,v) VALUES('page','1')")
            except sqlite3.OperationalError as e:
                out.append(str(e))
            for lock in others:
                with lock:
                    out.append("free")
        t = threading.Thread(target=page, daemon=True)
        t.start()
        t.join(5)
        self.assertEqual(out, ["database or disk is full"] + ["free"] * len(others))
        free()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        return out[-1]

    def test_notes_about_a_model_wait_without_keeping_the_page_out(self):
        self.store.x("INSERT OR REPLACE INTO kv(k,v) VALUES('routes',?)", (json.dumps({"cursor": {"state": "READY_INCLUDED"}}),))
        rid = "antigravity"
        self.waits_without_keeping_others_out(lambda: providers.record_model_success(self.store, rid, "m1"))
        self.assertEqual(providers._model_state(self.store, rid)["model_in_use"], "m1")
        self.waits_without_keeping_others_out(lambda: providers.record_model_quota(self.store, rid, "m1", 1, "429 quota reached"))
        self.assertEqual([e["model"] for e in providers._model_state(self.store, rid)["models_exhausted"]], ["m1"])
        self.waits_without_keeping_others_out(lambda: providers.mark_signed_out(self.store, "cursor"), providers._REFRESH_LOCK)
        self.assertEqual(json.loads(self.store.one("SELECT v FROM kv WHERE k='routes'")["v"])["cursor"]["state"], "AUTH_REQUIRED")

    def test_plan_steps_and_a_finished_study_wait_without_keeping_the_page_out(self):
        self.waits_without_keeping_others_out(lambda: plan.add(self.store, self.pid, "first step"))
        study.ensure_schema(self.store)
        self.store.x("INSERT INTO studies(id,project_id,ref_id,ref_name,topic,provider,state,created) VALUES('s',?,'r','R','t','codex','RUNNING',1)",
                     (self.pid,))
        task = {"id": "t", "state": "COMPLETED", "checkpoint": json.dumps({"result": "text"})}
        found = {"findings": [{"claim": "c", "evidence": "e", "limitation": ""}], "steps": ["first step", "second step"], "report": "r"}
        with mock.patch.object(study, "parse", return_value=found):
            ref = {"name": "R", "id": "r", "path": "p", "target": "p", "kind": "folder"}
            self.waits_without_keeping_others_out(
                lambda: study.finish(self.store, self.sup, self.svc, self.pid, "s", task, ref, "t", "codex"), study._finish_lock(self.pid))
        self.assertEqual([i["content"] for i in plan.list_items(self.store, self.sup, self.pid)], ["first step", "second step"])
        self.assertEqual(study.get(self.store, "s")["state"], "DONE")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM findings")["n"], 1)

    def test_a_live_roundtable_waits_without_blocking_its_own_stop(self):
        live = roundtable_live.Broker(self.store, self.sup)
        s = {"state": {"a": {"state": "idle"}}}
        with mock.patch.object(live, "_save") as save:
            save.side_effect = lambda rt, **k: self.store.x("INSERT OR REPLACE INTO kv(k,v) VALUES('said',?)", (json.dumps(k),))
            self.waits_without_keeping_others_out(lambda: live._set_speaker("rt", s, "a", state="working"), live.lock)
        self.assertIn("working", self.store.one("SELECT v FROM kv WHERE k='said'")["v"])
        self.waits_without_keeping_others_out(lambda: live._event("rt", "system", "hello"), live.lock)
        self.assertEqual([e["content"] for e in live.events("rt")], ["hello"])

    def test_a_task_that_the_background_starts_waits_for_room(self):
        tid = self.waits_without_keeping_others_out(lambda: self.sup.create(self.p, "simulated", "hello", mode="chat"))
        self.assertEqual(self.wait(tid)["state"], "COMPLETED")
        self.assertEqual(self.store.one("SELECT COUNT(*) n FROM tasks")["n"], 1)
        self.assertEqual(self.store.q("SELECT id FROM ledger WHERE status='reserved'"), [])

    def test_the_page_says_it_in_words_when_studio_is_down_or_a_text_is_too_long(self):
        root = Path(server.__file__).parent.parent
        js = (root / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("Studio doesn't answer. If it was closed, start it again.", js)
        limit = re.search(r"const BODY_MAX = (\d+);", js)[1]  # the same on both sides
        self.assertIn(f"n > {int(limit):_}", (root / "aesop_studio" / "server.py").read_text(encoding="utf-8"))

    def test_nothing_waits_for_the_disk_while_it_holds_a_lock(self):
        """The rule itself: whichever of Studio's locks is held, the fault comes back at once."""
        for lock in (self.store.write_lock, locks.Lock(), locks.RLock(), locks.Condition()):
            free, out = self.full(), []

            def work():
                try:
                    with lock:
                        self.store.x("INSERT INTO kv(k,v) VALUES('x','1')")
                except sqlite3.OperationalError as e:
                    out.append((str(e), locks.held()))
            t = threading.Thread(target=self.store.background(work), daemon=True)
            t.start()
            t.join(5)
            free()
            self.assertEqual(out, [("database or disk is full", 0)])
        for f in Path(locks.__file__).parent.glob("*.py"):  # and every lock is one that is counted
            if f.name != "locks.py":
                self.assertNotRegex(f.read_text(encoding="utf-8"), r"threading\.(R?Lock|Condition|Semaphore|BoundedSemaphore)\b|\bimport R?Lock\b", f.name)

    def test_studio_says_why_it_does_not_start(self):
        said = io.StringIO()
        with mock.patch.object(server, "make_server", side_effect=sqlite3.OperationalError("database or disk is full")), \
                contextlib.redirect_stderr(said), self.assertRaises(SystemExit):
            server.main(["--data", str(self.tmp / "data")])
        self.assertIn("is full. Free some space", said.getvalue())

    def test_how_a_project_looked_is_kept_only_while_a_build_can_be_continued(self):
        self.store.x("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (f"agent_ack:{self.pid}", "on"))
        kept = lambda: {f.name.split(".")[0] for f in (self.store.data_dir / "task-output").glob("*.before.json")}  # noqa: E731
        self.wait(self.sup.create(self.p, "simulated", "x", mode="agent"))
        self.until(lambda: not kept(), 5)
        failed = self.run_child("raise SystemExit(1)", route="simulated", mode="agent")
        time.sleep(0.3)
        self.assertEqual((failed["state"], kept()), ("FAILED", {failed["id"]}))
        self.wait(team.go_on(self.store, self.sup, self.svc, failed["id"])["id"])
        self.until(lambda: not kept(), 5)


class TestFolders(Base):
    def test_a_finished_thread_lets_go_of_the_database(self):
        closed = []
        real = Store._connect

        class Watched:
            def __init__(self, c):
                self.c = c

            def __getattr__(self, name):
                return getattr(self.c, name)

            def close(self):
                closed.append(1)
                self.c.close()

        with mock.patch.object(Store, "_connect", lambda s: Watched(real(s))):
            threads = [threading.Thread(target=lambda: self.store.q("SELECT 1")) for _ in range(5)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            del t, threads
        self.assertEqual(len(closed), 5)

    def test_read_only_files_are_deleted_too(self):
        folder = self.tmp / "repo"
        folder.mkdir()
        (folder / "object").write_text("x", encoding="utf-8")
        (folder / "object").chmod(0o444)
        unlink = os.unlink

        def like_windows(p, *a, **k):
            if not os.stat(p, dir_fd=k.get("dir_fd"), follow_symlinks=False).st_mode & 0o200:
                raise PermissionError(5, "Access is denied", str(p))
            return unlink(p, *a, **k)

        with mock.patch("os.unlink", like_windows):
            self.assertTrue(remove_tree(folder))
        self.assertFalse(folder.exists())


if __name__ == "__main__":
    unittest.main()
