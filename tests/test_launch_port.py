"""Server binding: a port another program listens on is refused (not shared), and Studio moves to the next one."""
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio.server import PortUnavailableError, make_server  # noqa: E402
from aesop_studio.tasks import remove_tree  # noqa: E402

# Windows Hyper-V / HTTP.sys excluded ranges return WinError 10013 on exclusive bind.
# Probe with the same SO_EXCLUSIVEADDRUSE Studio uses, and allow fall-forward past holes.
_SCAN = 32
_MAX_PORT = 65535


def _exclusive_bind_ok(port: int) -> bool:
    """True if Studio's exclusive loopback claim would succeed on this port right now."""
    if port < 0 or port > _MAX_PORT:
        return False
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        probe.bind(("127.0.0.1", port))
        return True
    except (OSError, OverflowError):
        return False
    finally:
        probe.close()


def _hold_exclusive(port: int) -> socket.socket:
    """Bind and keep an exclusive socket so the port stays unusable to Studio."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen(1)
    return sock


def _scan_stop(start: int, span: int = _SCAN) -> int:
    """Exclusive end of a probe/claim window that never exceeds TCP port 65535."""
    return min(start + max(1, span), _MAX_PORT + 1)


@unittest.skipUnless(os.name == "nt", "exclusive loopback port bind (SO_EXCLUSIVEADDRUSE) is Windows-only")
class TestPortClaim(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-port-"))
        # A squatter like the stray `python -m http.server` seen 2026-10-26 (HTTPServer sets SO_REUSEADDR).
        self.squat = HTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler)
        self.port = self.squat.server_address[1]

    def tearDown(self):
        self.squat.server_close()
        remove_tree(self.tmp)

    def _respawn_squatter(self):
        self.squat.server_close()
        self.squat = HTTPServer(("127.0.0.1", 0), SimpleHTTPRequestHandler)
        self.port = self.squat.server_address[1]

    def test_busy_port_is_refused_not_shared(self):
        with self.assertRaises(PortUnavailableError):
            make_server(str(self.tmp / "a"), self.port, tries=1)

    def test_busy_port_moves_to_the_next_free_one(self):
        # A plain bind() probe is not enough: Windows excluded ports can look free until SO_EXCLUSIVEADDRUSE
        # (CI 2026-11-20 windows-latest: neighbour → "forbidden by its access permissions").
        for _ in range(64):
            if self.port >= _MAX_PORT:
                self._respawn_squatter()
                continue
            stop = _scan_stop(self.port + 1)
            expected = None
            for candidate in range(self.port + 1, stop):
                if _exclusive_bind_ok(candidate):
                    expected = candidate
                    break
            if expected is None:
                self._respawn_squatter()
                continue
            tries = stop - self.port
            try:
                srv = make_server(str(self.tmp / "b"), self.port, tries=tries)
            except PortUnavailableError:
                self._respawn_squatter()
                continue
            try:
                if srv.server_address[1] != expected:
                    # Exclusion map or another listener moved between probe and claim; try a new pair.
                    self._respawn_squatter()
                    continue
                self.assertEqual(srv.app.port, expected)
                self.assertIn(f"127.0.0.1:{expected}", srv.app.allowed_hosts())
                return
            finally:
                srv.server_close()
                srv.app._instance_lock.close()
                srv.app.store.close()
        self.skipTest("could not claim the next exclusive-free port near a squatter")

    def test_make_server_falls_forward_past_two_held_ports(self):
        # Hold P and P+1 exclusively; make_server(P, tries=3) must land on P+2.
        # Windows Hyper-V / HTTP.sys can flip P+2 to WinError 10013 between the probe and the
        # claim (CI push run 44655379005 on tip 82f304b); retry a fresh trio instead of failing.
        holders = []
        try:
            for _ in range(64):
                for h in holders:
                    h.close()
                holders = []
                probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                try:
                    probe.bind(("127.0.0.1", 0))
                    start = probe.getsockname()[1]
                finally:
                    probe.close()
                if start > _MAX_PORT - 2:
                    continue
                if not all(_exclusive_bind_ok(start + i) for i in (0, 1, 2)):
                    continue
                try:
                    holders.append(_hold_exclusive(start))
                    holders.append(_hold_exclusive(start + 1))
                except OSError:
                    for h in holders:
                        h.close()
                    holders = []
                    continue
                # Re-check after holding: exclusion can appear once neighbours are claimed.
                if not _exclusive_bind_ok(start + 2):
                    continue
                try:
                    srv = make_server(str(self.tmp / "d"), start, tries=3)
                except PortUnavailableError:
                    continue
                try:
                    if srv.server_address[1] != start + 2:
                        continue
                    self.assertEqual(srv.app.port, start + 2)
                    self.assertIn(f"127.0.0.1:{start + 2}", srv.app.allowed_hosts())
                    return
                finally:
                    srv.server_close()
                    srv.app._instance_lock.close()
                    srv.app.store.close()
            self.skipTest("could not reserve three consecutive exclusive-free ports")
        finally:
            for h in holders:
                h.close()

    def test_refused_bind_releases_the_data_dir_lock(self):
        with self.assertRaises(PortUnavailableError):
            make_server(str(self.tmp / "c"), self.port, tries=1)
        self.squat.server_close()
        srv = make_server(str(self.tmp / "c"), self.port, tries=1)  # same data dir: lock must be free again
        srv.server_close()
        srv.app._instance_lock.close()
        srv.app.store.close()


class TestMakeServerFallback(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-port-fb-"))

    def tearDown(self):
        remove_tree(self.tmp)

    def test_port_zero_sets_actual_bound_port(self):
        srv = make_server(str(self.tmp / "z"), 0, tries=1)
        try:
            actual = srv.server_address[1]
            self.assertGreater(actual, 0)
            self.assertEqual(srv.app.port, actual)
            self.assertIn(f"127.0.0.1:{actual}", srv.app.allowed_hosts())
        finally:
            srv.server_close()
            srv.app._instance_lock.close()
            srv.app.store.close()

    def test_fallback_ephemeral_recovers_when_scan_window_is_busy(self):
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name == "nt":
            holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        self.addCleanup(holder.close)
        busy = holder.getsockname()[1]

        with self.assertRaises(PortUnavailableError):
            make_server(str(self.tmp / "strict"), busy, tries=1, fallback_ephemeral=False)

        srv = make_server(str(self.tmp / "fb"), busy, tries=1, fallback_ephemeral=True)
        try:
            self.assertNotEqual(srv.app.port, busy)
            self.assertEqual(srv.app.port, srv.server_address[1])
            self.assertGreater(srv.app.port, 0)
            self.assertIn(f"127.0.0.1:{srv.app.port}", srv.app.allowed_hosts())
        finally:
            srv.server_close()
            srv.app._instance_lock.close()
            srv.app.store.close()

    def test_the_next_start_reports_a_run_that_was_not_stopped(self):
        data_dir = self.tmp / "crash"
        data_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, AESOP_PROBE_OFFLINE="1", AESOP_SIMULATED_ROUTE="1")
        logs = []
        for run in range(3):
            log = data_dir / f"run{run}.log"
            with log.open("w", encoding="utf-8") as fh:
                proc = subprocess.Popen([sys.executable, "-u", "-m", "aesop_studio", "--port", "0", "--data", str(data_dir)],
                                        cwd=str(Path(__file__).resolve().parent.parent), stdout=fh, stderr=fh, env=env)
            try:
                link, deadline = data_dir / "launch-link.txt", time.time() + 15
                while time.time() < deadline and not link.is_file():
                    time.sleep(0.1)
                self.assertTrue(link.is_file(), log.read_text(encoding="utf-8"))
            finally:
                proc.kill()
                proc.wait()
            link.unlink()
            logs.append(log.read_text(encoding="utf-8"))
            if run == 1:  # what a wanted stop does
                (data_dir / "server.running").unlink()
        told = ["The last run ended without Studio's own stop: started 2" in text for text in logs]
        self.assertEqual(told, [False, True, False], logs)

    def test_cli_startup_clears_stale_relogin_request(self):
        data_dir = self.tmp / "cli"
        data_dir.mkdir(parents=True, exist_ok=True)
        relogin = data_dir / "relogin.request"
        relogin.write_text("1", encoding="utf-8")
        env = dict(os.environ, AESOP_PROBE_OFFLINE="1", AESOP_SIMULATED_ROUTE="1")
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "aesop_studio", "--port", "0", "--data", str(data_dir)],
            cwd=str(Path(__file__).resolve().parent.parent),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        )
        try:
            link_file = data_dir / "launch-link.txt"
            deadline = time.time() + 15.0
            while time.time() < deadline and not link_file.is_file():
                if proc.poll() is not None:
                    self.fail(f"server exited early ({proc.returncode}): {proc.stderr.read()}")
                time.sleep(0.1)
            self.assertTrue(link_file.is_file(), "launch-link.txt was not written")
            first_link = link_file.read_text(encoding="utf-8").strip()
            self.assertFalse(relogin.exists(), "stale relogin.request should be cleared on startup")
            bound_port = int((data_dir / "server.port").read_text(encoding="utf-8").strip())
            self.assertGreater(bound_port, 0)
            self.assertTrue(first_link.startswith(f"http://127.0.0.1:{bound_port}/login?code="))
            # Wait past relogin_watch's 0.5s tick to verify the fresh link was not invalidated.
            time.sleep(0.8)
            self.assertEqual(link_file.read_text(encoding="utf-8").strip(), first_link)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
