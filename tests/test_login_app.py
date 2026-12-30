"""Login app: shortcut install helpers, stale state cleanup, port selection, and error surfacing (no GUI)."""
import importlib.util
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from unittest import mock

os.environ["AESOP_PROBE_OFFLINE"] = "1"
os.environ["AESOP_SIMULATED_ROUTE"] = "1"

from aesop_studio.server import _lock_data_dir  # noqa: E402
from aesop_studio.tasks import remove_tree  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("aesop_login_app", _ROOT / "tools" / "login_app.py")
login_app = importlib.util.module_from_spec(_spec)
assert _spec.loader
_spec.loader.exec_module(login_app)  # noqa: E402


class TestLoginApp(unittest.TestCase):
    def _patch_data(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="aesop-login-"))
        self.addCleanup(remove_tree, tmp)
        patches = [
            mock.patch.object(login_app, "DATA", tmp),
            mock.patch.object(login_app, "PID_FILE", tmp / "server.pid"),
            mock.patch.object(login_app, "PORT_FILE", tmp / "server.port"),
            mock.patch.object(login_app, "LINK_FILE", tmp / "launch-link.txt"),
            mock.patch.object(login_app, "RELOGIN", tmp / "relogin.request"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return tmp

    def _serve(self, version: str) -> int:
        h = type("H", (SimpleHTTPRequestHandler,), {
            "server_version": version,
            "sys_version": "",
            "log_message": lambda *a: None,
        })
        srv = HTTPServer(("127.0.0.1", 0), h)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def test_launcher_icon_has_multiple_resolutions(self):
        data = login_app.ICON_FILE.read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", data)
        self.assertEqual((reserved, kind), (0, 1))
        sizes = set()
        for index in range(count):
            w, h, depth, length, offset = struct.unpack_from("<BB4xHII", data, 6 + index * 16)
            self.assertEqual(w, h)
            self.assertEqual(depth, 32)
            self.assertGreaterEqual(offset, 6 + count * 16)
            self.assertGreater(length, 0)
            self.assertLessEqual(offset + length, len(data))
            sizes.add(w or 256)
        self.assertTrue({16, 32, 48, 256} <= sizes)

    def test_ps_lit_escapes_quotes(self):
        self.assertEqual(login_app._ps_lit("O'Brien"), "'O''Brien'")

    def test_desktop_dir_exists_or_is_under_home(self):
        d = login_app.desktop_dir()
        self.assertTrue(str(d).endswith("Desktop"))

    def test_studio_answers_only_for_studio(self):
        # A squatting file server on the port is not Studio; a server that identifies as AesopStudio is.
        self.assertTrue(login_app.studio_answers(self._serve("AesopStudio")))
        self.assertFalse(login_app.studio_answers(self._serve("SimpleHTTP/0.6")))
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
        s.close()
        self.assertFalse(login_app.studio_answers(closed, timeout=0.5))

    def test_stale_pid_file_is_not_running(self):
        ended = subprocess.Popen([sys.executable, "-c", ""])
        ended.wait()
        self.assertFalse(login_app._pid_alive(ended.pid))

    def test_a_start_keeps_the_last_ten_logs(self):
        tmp = self._patch_data()
        for run in range(1, 13):
            (tmp / "server.log.err").write_text(f"run {run}", encoding="utf-8")
            (tmp / "server.log").write_text("", encoding="utf-8")  # an empty log is not worth a slot
            login_app.keep_old_logs()
        kept = {p.name: p.read_text(encoding="utf-8") for p in tmp.glob("server.log*") if p.stat().st_size}
        self.assertEqual(kept, {f"server.log.err.{i}": f"run {13 - i}" for i in range(1, 11)})

    def test_only_a_wanted_stop_removes_the_running_note(self):
        tmp = self._patch_data()
        note = tmp / "server.running"
        note.write_text("2026-12-27 16:11:00", encoding="utf-8")
        login_app.stop_server()  # nothing runs: the note is about a run that ended by itself
        self.assertTrue(note.exists())
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        login_app._track_proc(proc, None)
        login_app.stop_server()
        self.assertIsNotNone(proc.poll())
        self.assertFalse(note.exists())

    def test_studio_pid_cleans_stale_files_and_preserves_owner_data(self):
        tmp = self._patch_data()
        owner_db = tmp / "aesop.db"
        owner_db.write_bytes(b"owner-data")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        closed_port = s.getsockname()[1]
        s.close()
        (tmp / "server.pid").write_text("999999", encoding="utf-8")
        (tmp / "server.port").write_text(str(closed_port), encoding="utf-8")
        (tmp / "launch-link.txt").write_text(f"http://127.0.0.1:{closed_port}/login?code=old", encoding="utf-8")
        (tmp / "relogin.request").write_text("1", encoding="utf-8")

        self.assertIsNone(login_app.studio_pid())
        for name in ("server.pid", "server.port", "launch-link.txt", "relogin.request"):
            self.assertFalse((tmp / name).exists(), f"stale {name} should be cleaned")
        self.assertEqual(owner_db.read_bytes(), b"owner-data")

    def test_studio_pid_rejects_dead_pid_even_when_port_answers_as_studio(self):
        tmp = self._patch_data()
        port = self._serve("AesopStudio")
        (tmp / "server.pid").write_text("999999", encoding="utf-8")
        (tmp / "server.port").write_text(str(port), encoding="utf-8")
        with mock.patch.object(login_app, "_pid_alive", return_value=False):
            self.assertIsNone(login_app.studio_pid())
        self.assertFalse((tmp / "server.pid").exists())
        self.assertFalse((tmp / "server.port").exists())

    def test_studio_pid_accepts_live_pid_and_answering_studio(self):
        tmp = self._patch_data()
        port = self._serve("AesopStudio")
        (tmp / "server.pid").write_text(str(os.getpid()), encoding="utf-8")
        (tmp / "server.port").write_text(str(port), encoding="utf-8")
        self.assertEqual(login_app.studio_pid(), os.getpid())
        self.assertTrue((tmp / "server.pid").exists())

    def test_clean_stale_state_respects_active_data_dir_lock(self):
        tmp = self._patch_data()
        lock = _lock_data_dir(str(tmp))
        self.addCleanup(lock.close)
        for name in ("server.pid", "server.port", "launch-link.txt", "relogin.request"):
            (tmp / name).write_text("x", encoding="utf-8")
        self.assertFalse(login_app.clean_stale_state())
        for name in ("server.pid", "server.port", "launch-link.txt", "relogin.request"):
            self.assertTrue((tmp / name).exists())

    def test_pick_free_port_skips_busy_port_and_falls_back(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        self.addCleanup(holder.close)
        busy = holder.getsockname()[1]

        chosen = login_app.pick_free_port(preferred=busy, tries=1)
        self.assertNotEqual(chosen, busy)
        self.assertGreaterEqual(chosen, 1)
        self.assertLessEqual(chosen, 65535)

    def test_wait_link_fails_fast_when_server_process_exits(self):
        tmp = self._patch_data()
        (tmp / "server.log.err").write_text("Traceback (most recent call last):\nRuntimeError: boom\n",
                                            encoding="utf-8")
        dead = mock.Mock()
        dead.poll.return_value = 1
        dead.returncode = 1
        with self.assertRaises(RuntimeError) as ctx:
            login_app.wait_link("", timeout=30.0, proc=dead)
        self.assertIn("RuntimeError: boom", str(ctx.exception))
        self.assertIn("server.log.err", str(ctx.exception))

    def test_last_server_error_prefers_not_started_and_skips_access_logs(self):
        tmp = self._patch_data()
        (tmp / "server.log.err").write_text(
            '12:00:01 "GET /api/ping HTTP/1.1" 401 -\n'
            'Aesop Studio not started: no free loopback port\n'
            '12:00:02 "GET /api/ping HTTP/1.1" 401 -\n',
            encoding="utf-8",
        )
        self.assertEqual(login_app.last_server_error(), "Aesop Studio not started: no free loopback port")

    def test_request_relogin_cleans_relogin_file_on_timeout(self):
        tmp = self._patch_data()
        with mock.patch.object(login_app, "wait_link", side_effect=TimeoutError("timed out")):
            with self.assertRaises(TimeoutError):
                login_app.request_relogin()
        self.assertFalse((tmp / "relogin.request").exists())

    def test_main_skips_powershell_when_shortcut_exists_and_continues_if_install_fails(self):
        tmp = self._patch_data()
        desk = tmp / "Desktop"
        desk.mkdir()
        (desk / login_app.SHORTCUT_NAME).write_bytes(b"lnk")
        with mock.patch.object(login_app, "desktop_dir", return_value=desk), \
             mock.patch.object(login_app, "install_shortcut") as m_install, \
             mock.patch.object(login_app, "run_gui") as m_gui:
            self.assertEqual(login_app.main([]), 0)
            m_install.assert_not_called()
            m_gui.assert_called_once()

        (desk / login_app.SHORTCUT_NAME).unlink()
        with mock.patch.object(login_app, "desktop_dir", return_value=desk), \
             mock.patch.object(login_app, "os") as m_os, \
             mock.patch.object(login_app, "install_shortcut", side_effect=RuntimeError("ps blocked")), \
             mock.patch.object(login_app, "run_gui") as m_gui:
            m_os.name = "nt"
            self.assertEqual(login_app.main([]), 0)
            m_gui.assert_called_once()
        self.assertTrue((tmp / "login_app.log").is_file())

    def test_clean_stale_state_creates_and_holds_server_lock_during_cleanup(self):
        tmp = self._patch_data()
        self.assertFalse((tmp / "server.lock").exists())
        for name in ("server.pid", "server.port", "launch-link.txt", "relogin.request"):
            (tmp / name).write_text("stale", encoding="utf-8")

        lock_states: list[bool] = []
        orig_unlink = Path.unlink

        def checking_unlink(path_self: Path, *args, **kwargs):
            if path_self.parent == tmp and path_self.name in ("server.pid", "server.port", "launch-link.txt", "relogin.request"):
                lock_states.append(login_app._data_dir_locked())
            return orig_unlink(path_self, *args, **kwargs)

        with mock.patch.object(Path, "unlink", autospec=True, side_effect=checking_unlink):
            self.assertTrue(login_app.clean_stale_state())

        self.assertTrue((tmp / "server.lock").is_file())
        self.assertEqual(len(lock_states), 4)
        self.assertTrue(all(lock_states), "server.lock must remain held during every unlink")
        self.assertFalse(login_app._data_dir_locked(), "server.lock must be released after cleanup")

    def test_invalid_port_tries_defers_to_guarded_startup_error_handler(self):
        tmp = self._patch_data()
        for bad in ("", "not-a-number", "0"):
            with mock.patch.dict(os.environ, {"AESOP_PORT_TRIES": bad}, clear=False):
                # Importing login_app must not raise on bad env values.
                spec = importlib.util.spec_from_file_location("aesop_login_app_bad_env", _ROOT / "tools" / "login_app.py")
                mod = importlib.util.module_from_spec(spec)
                assert spec and spec.loader
                spec.loader.exec_module(mod)
                with mock.patch.object(mod, "DATA", tmp), \
                     mock.patch.object(mod, "run_gui") as m_gui, \
                     mock.patch.object(mod, "_show_fatal_error", wraps=mod._show_fatal_error) as m_err:
                    # Avoid MessageBoxW popup on Windows runners; still log via _log_launcher_error.
                    if os.name == "nt":
                        with mock.patch.object(mod.ctypes.windll.user32, "MessageBoxW", return_value=1):
                            rc = mod.main([])
                    else:
                        rc = mod.main([])
                    self.assertEqual(rc, 1)
                    m_gui.assert_not_called()
                    m_err.assert_called_once()
                    self.assertIn("AESOP_PORT_TRIES", m_err.call_args[0][0])
        self.assertTrue((tmp / "login_app.log").is_file())

    def test_start_server_locked_wait_ignores_stale_link_until_studio_pid_validates(self):
        tmp = self._patch_data()
        lock = _lock_data_dir(str(tmp))
        self.addCleanup(lock.close)
        # Stale link left over from a previous crashed run while replacement holds server.lock.
        (tmp / "launch-link.txt").write_text("http://127.0.0.1:8765/login?code=stale", encoding="utf-8")

        calls = {"n": 0}

        def fake_studio_pid():
            calls["n"] += 1
            # Initial check + first two locked-wait ticks: not ready yet despite stale launch-link.txt.
            return 4242 if calls["n"] >= 4 else None

        with mock.patch.object(login_app, "studio_pid", side_effect=fake_studio_pid), \
             mock.patch.object(login_app.time, "sleep", return_value=None):
            self.assertIsNone(login_app.start_server())
        self.assertGreaterEqual(calls["n"], 4)

    def test_stop_cancels_in_flight_sign_in_and_kills_pre_pid_child(self):
        tmp = self._patch_data()
        started = threading.Event()
        spawned: list[subprocess.Popen] = []
        real_popen = subprocess.Popen

        def _cleanup_spawned():
            for p in spawned:
                if p.poll() is None:
                    p.kill()
                    try:
                        p.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        pass

        self.addCleanup(_cleanup_spawned)

        def fake_popen(*args, **kwargs):
            cmd = args[0] if args else kwargs.get("args", ())
            if not (isinstance(cmd, (list, tuple)) and "aesop_studio" in cmd):
                # Do not hijack internal subprocess.run calls (e.g. taskkill on Windows).
                return real_popen(*args, **kwargs)
            p = real_popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            spawned.append(p)
            started.set()
            return p

        cancel = threading.Event()
        outcome: dict[str, object] = {}

        def worker():
            try:
                outcome["result"] = login_app.sign_in(cancel=cancel)
            except BaseException as exc:  # noqa: BLE001
                outcome["exc"] = exc

        with mock.patch.object(login_app.subprocess, "Popen", side_effect=fake_popen), \
             mock.patch.object(login_app.webbrowser, "open") as m_open:
            t = threading.Thread(target=worker, daemon=True)
            t.start()
            self.assertTrue(started.wait(timeout=5.0), "child process was not spawned")
            # server.pid does not exist yet — Stop must still cancel worker and kill child.
            self.assertFalse((tmp / "server.pid").exists())
            login_app.stop_server(cancel)
            t.join(timeout=5.0)
            self.assertFalse(t.is_alive(), "sign_in worker did not exit after Stop")
            m_open.assert_not_called()

        self.assertIsInstance(outcome.get("exc"), login_app.LaunchCancelled)
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll(), "pre-PID child process must be terminated by Stop")


if __name__ == "__main__":
    unittest.main()
