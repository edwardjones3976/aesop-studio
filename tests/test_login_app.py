"""Login app: shortcut install helpers, stale state cleanup, port selection, and error surfacing (no GUI)."""
import importlib.util
import os
import shutil
import socket
import tempfile
import threading
import unittest
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from unittest import mock

os.environ["AESOP_PROBE_OFFLINE"] = "1"
os.environ["AESOP_SIMULATED_ROUTE"] = "1"

from aesop_studio.server import _lock_data_dir  # noqa: E402

_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("aesop_login_app", _ROOT / "tools" / "login_app.py")
login_app = importlib.util.module_from_spec(_spec)
assert _spec.loader
_spec.loader.exec_module(login_app)  # noqa: E402


class TestLoginApp(unittest.TestCase):
    def _patch_data(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="aesop-login-"))
        self.addCleanup(shutil.rmtree, tmp, True)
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

    def test_icon_is_valid_ico(self):
        tmp = Path(tempfile.mkdtemp(prefix="aesop-ico-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        ico = login_app.write_icon(tmp / "aesop.ico")
        data = ico.read_bytes()
        self.assertTrue(data.startswith(b"\x00\x00\x01\x00\x01\x00"))
        self.assertGreater(len(data), 64)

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
        self.assertFalse(login_app._pid_alive(1))  # System Idle is PID 0; 1 is unused on Windows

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


if __name__ == "__main__":
    unittest.main()
