"""Aesop Studio login app: start the local server, open a one-time sign-in link, pin a Desktop shortcut."""
from __future__ import annotations

import http.client
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

if os.name == "nt":
    import ctypes
    import msvcrt
else:
    import fcntl

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_PORT = 8765
DEFAULT_PORT_TRIES = 10
PORT: int | None = None
PORT_TRIES: int | None = None
DATA = Path(os.environ.get("AESOP_DATA", Path(os.environ.get("LOCALAPPDATA", ".")) / "AesopStudio"))
PID_FILE = DATA / "server.pid"  # both written by the server itself once it has bound
PORT_FILE = DATA / "server.port"
LINK_FILE = DATA / "launch-link.txt"
RELOGIN = DATA / "relogin.request"
ICON_FILE = ROOT / "tools" / "aesop.ico"
SHORTCUT_NAME = "Aesop Studio.lnk"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_ACCESS_LOG_RE = re.compile(r'^\d{2}:\d{2}:\d{2}\s+"[A-Z]+\s+')
_ACTIVE_PROC_LOCK = threading.Lock()
_ACTIVE_PROCS: set[subprocess.Popen] = set()


class LaunchCancelled(Exception):
    """Raised when a pending sign-in/startup is cancelled by Stop."""


def _parse_int_env(name: str, default: int, *, minimum: int = 1, maximum: int | None = None) -> int:
    if name not in os.environ:
        return default
    raw = os.environ[name]
    try:
        val = int(raw.strip())
    except ValueError as e:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from e
    if val < minimum or (maximum is not None and val > maximum):
        bound = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ValueError(f"{name} must be {bound}, got {val}")
    return val


def configured_port() -> int:
    if PORT is not None:
        return int(PORT)
    return _parse_int_env("AESOP_PORT", DEFAULT_PORT, minimum=1, maximum=65535)


def configured_port_tries() -> int:
    if PORT_TRIES is not None:
        return int(PORT_TRIES)
    return _parse_int_env("AESOP_PORT_TRIES", DEFAULT_PORT_TRIES, minimum=1)


def console_python() -> str:
    p = Path(sys.executable)
    if p.name.lower() == "pythonw.exe":
        c = p.with_name("python.exe")
        if c.is_file():
            return str(c)
    return sys.executable


def windowed_python() -> str:
    p = Path(sys.executable)
    w = p.with_name("pythonw.exe")
    return str(w if w.is_file() else p)


def _pid_alive(pid: int) -> bool:
    """Windows: os.kill(pid, 0) is not a reliable existence check."""
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
                           capture_output=True, text=True, timeout=15, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return f'"{pid}"' in r.stdout


def _try_acquire_data_lock(data_dir: Path | None = None):
    """Acquire server.lock nonblockingly (creating it if absent). Returns the open locked handle, or None if held."""
    d = data_dir or DATA
    d.mkdir(parents=True, exist_ok=True)
    lock_path = d / "server.lock"
    try:
        fh = open(lock_path, "a+b")
    except OSError:
        return None
    try:
        if os.name == "nt":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except OSError:
        fh.close()
        return None


def _release_data_lock(fh) -> None:
    try:
        if os.name == "nt":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        fh.close()


def _data_dir_locked(data_dir: Path | None = None) -> bool:
    """True when a live Studio instance holds the exclusive server.lock in data_dir."""
    lock_path = (data_dir or DATA) / "server.lock"
    if not lock_path.is_file():
        return False
    fh = _try_acquire_data_lock(data_dir)
    if fh is None:
        return True
    _release_data_lock(fh)
    return False


def clean_stale_state() -> bool:
    """Remove transient runtime files (pid/port/launch-link/relogin) while holding server.lock exclusively.
    Never touches owner data (aesop.db, backups, logs, or project files)."""
    fh = _try_acquire_data_lock()
    if fh is None:
        return False
    try:
        for f in (LINK_FILE, PID_FILE, PORT_FILE, RELOGIN):
            f.unlink(missing_ok=True)
        return True
    finally:
        _release_data_lock(fh)


def port_available(port: int) -> bool:
    """True if loopback 127.0.0.1:port can be bound exclusively right now."""
    if port < 0 or port > 65535:
        return False
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", port))
        return True
    except (OSError, OverflowError):
        return False
    finally:
        s.close()


def pick_free_port(preferred: int | None = None, tries: int | None = None) -> int:
    """Return the first free loopback port in [preferred, preferred + tries), else an OS-assigned loopback port."""
    start = max(1, int(configured_port() if preferred is None else preferred))
    count = max(1, int(configured_port_tries() if tries is None else tries))
    stop = min(start + count, 65536)
    for candidate in range(start, stop):
        if port_available(candidate):
            return candidate
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])
    finally:
        s.close()


def studio_answers(port: int, timeout: float = 2.0) -> bool:
    """True when loopback:port is Aesop Studio (by its Server header). netstat is not used: Windows sometimes
    reports a listener's owner as PID 0, and another program can hold the port."""
    if port <= 0 or port > 65535:
        return False
    try:
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        c.request("GET", "/api/ping")
        ok = (c.getresponse().getheader("Server") or "").startswith("AesopStudio")
        c.close()
        return ok
    except (OSError, http.client.HTTPException):
        return False


def studio_pid() -> int | None:
    """Live Studio process: the pid the server recorded for itself, if alive and its recorded port answers as Studio."""
    try:
        pid = int(PID_FILE.read_text(encoding="utf-8").strip())
        port = int(PORT_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        if any(f.is_file() for f in (PID_FILE, PORT_FILE, LINK_FILE, RELOGIN)):
            clean_stale_state()
        return None
    if pid > 0 and _pid_alive(pid) and studio_answers(port):
        return pid
    clean_stale_state()
    return None


def last_server_error() -> str:
    err = DATA / "server.log.err"
    try:
        text = err.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""
    if not text:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in reversed(lines):
        if "not started" in line.lower():
            return line
    non_access = [line for line in lines if not _ACCESS_LOG_RE.match(line)]
    pick = non_access[-3:] if non_access else lines[-1:]
    return "\n".join(pick)


def _log_launcher_error(msg: str) -> None:
    try:
        DATA.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (DATA / "login_app.log").open("a", encoding="utf-8") as fh:
            fh.write(f"[{stamp}] {msg}\n")
    except OSError:
        pass


def _show_fatal_error(msg: str) -> None:
    _log_launcher_error(msg)
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(0, msg, "Aesop Studio", 0x10)
            return
        except Exception:  # noqa: BLE001
            pass
    print(f"Aesop Studio error: {msg}", file=sys.stderr)


def desktop_dir() -> Path:
    home = Path.home() / "Desktop"
    if home.is_dir():
        return home
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "Desktop"


def write_icon(path: Path = ICON_FILE) -> Path:
    """16×16 32-bit ICO of the Studio mark (no extra packages)."""
    w = h = 16
    pixels = bytearray()
    for y in range(h - 1, -1, -1):
        for x in range(w):
            inside = 1 <= x <= 14 and 1 <= y <= 14
            dx, dy = x - 8, y - 8
            ring = 25 <= dx * dx + dy * dy <= 49
            stem = 7 <= x <= 8 and 4 <= y <= 12
            bar = 5 <= x <= 10 and 8 <= y <= 9
            if not inside:
                pixels += b"\x00\x00\x00\x00"
            elif ring or stem or bar:
                pixels += b"\x6c\x91\xff\xff"  # BGRA coral
            else:
                pixels += b"\x1c\x18\x16\xff"
    and_row = b"\x00\x00\x00\x00"
    xor_and = bytes(pixels) + and_row * h
    dib = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, len(xor_and), 0, 0, 0, 0) + xor_and
    entry = struct.pack("<BBBBHHII", w, h, 0, 0, 1, 32, len(dib), 22)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00\x00\x01\x00\x01\x00" + entry + dib)
    return path


def install_shortcut(desktop: Path | None = None, timeout: float = 15.0) -> Path:
    desk = desktop or desktop_dir()
    desk.mkdir(parents=True, exist_ok=True)
    ico = write_icon()
    lnk = desk / SHORTCUT_NAME
    target = windowed_python()
    args = f'"{Path(__file__).resolve()}"'
    work = str(ROOT)
    ps = (
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut({_ps_lit(str(lnk))}); "
        f"$s.TargetPath = {_ps_lit(target)}; $s.Arguments = {_ps_lit(args)}; "
        f"$s.WorkingDirectory = {_ps_lit(work)}; $s.WindowStyle = 1; "
        f"$s.Description = 'Sign in to Aesop Studio on this PC'; "
        f"$s.IconLocation = {_ps_lit(str(ico))}; $s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", ps], check=True,
                   timeout=timeout, creationflags=CREATE_NO_WINDOW)
    if not lnk.is_file():
        raise RuntimeError(f"shortcut was not created at {lnk}")
    return lnk


def _ps_lit(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _check_cancelled(cancel: threading.Event | None, proc: subprocess.Popen | None = None) -> None:
    if cancel is not None and cancel.is_set():
        if proc is not None:
            _terminate_proc(proc)
        raise LaunchCancelled("Studio launch cancelled.")


def _terminate_proc(proc: subprocess.Popen) -> None:
    with _ACTIVE_PROC_LOCK:
        _ACTIVE_PROCS.discard(proc)
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=CREATE_NO_WINDOW)
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
    else:
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass


def _track_proc(proc: subprocess.Popen, cancel: threading.Event | None) -> None:
    with _ACTIVE_PROC_LOCK:
        # Prune already-exited entries so the set stays bounded.
        for p in list(_ACTIVE_PROCS):
            if p.poll() is not None:
                _ACTIVE_PROCS.discard(p)
        if cancel is not None and cancel.is_set():
            cancelled = True
        else:
            _ACTIVE_PROCS.add(proc)
            cancelled = False
    if cancelled:
        _terminate_proc(proc)
        raise LaunchCancelled("Studio launch cancelled.")


def start_server(cancel: threading.Event | None = None) -> subprocess.Popen | None:
    DATA.mkdir(parents=True, exist_ok=True)
    _check_cancelled(cancel)
    if studio_pid():
        return None
    if _data_dir_locked():
        # Another Studio instance owns DATA (e.g. still booting from a rapid double-click); wait until
        # studio_pid() validates the live replacement (never trust a possibly stale launch-link.txt).
        for _ in range(150):
            _check_cancelled(cancel)
            if studio_pid():
                return None
            if not _data_dir_locked():
                break
            time.sleep(0.2)
        if _data_dir_locked():
            detail = last_server_error()
            raise RuntimeError(
                detail or f"Another Aesop Studio instance owns {DATA} but did not answer. "
                          f"Click Stop or check {DATA / 'server.log.err'}."
            )
    _check_cancelled(cancel)
    clean_stale_state()
    chosen_port = pick_free_port()
    _check_cancelled(cancel)
    log, err = DATA / "server.log", DATA / "server.log.err"
    with log.open("w", encoding="utf-8") as log_f, err.open("w", encoding="utf-8") as err_f:
        proc = subprocess.Popen(
            [console_python(), "-u", "-m", "aesop_studio", "--port", str(chosen_port), "--data", str(DATA)],
            cwd=str(ROOT), stdout=log_f, stderr=err_f, creationflags=CREATE_NO_WINDOW)
    _track_proc(proc, cancel)
    for _ in range(20):
        _check_cancelled(cancel, proc)
        code = proc.poll()
        if code is not None:
            detail = last_server_error() or f"server exited {code}"
            raise RuntimeError(f"{detail}\nSee {err}")
        if LINK_FILE.is_file():
            return proc
        time.sleep(0.25)
    return proc


def wait_link(previous: str = "", timeout: float = 90.0, proc: subprocess.Popen | None = None,
              cancel: threading.Event | None = None) -> str:
    err_path = DATA / "server.log.err"
    end = time.time() + timeout
    while time.time() < end:
        _check_cancelled(cancel, proc)
        if LINK_FILE.is_file():
            try:
                now = LINK_FILE.read_text(encoding="utf-8").strip()
            except OSError:
                now = ""
            if now.startswith("http://127.0.0.1:") and now != previous:
                _check_cancelled(cancel, proc)
                return now
        if proc is not None:
            code = proc.poll()
            if code is not None:
                _check_cancelled(cancel, proc)
                detail = last_server_error() or f"server exited {code}"
                raise RuntimeError(f"{detail}\nSee {err_path}")
        err = last_server_error()
        if err and "not started" in err.lower():
            raise RuntimeError(f"{err}\nSee {err_path}")
        time.sleep(0.2)
    _check_cancelled(cancel, proc)
    detail = last_server_error()
    raise TimeoutError(
        f"{detail}\nSee {err_path}" if detail
        else f"Studio did not issue a sign-in link within {int(timeout)}s. See {err_path}"
    )


def request_relogin(cancel: threading.Event | None = None) -> str:
    _check_cancelled(cancel)
    previous = LINK_FILE.read_text(encoding="utf-8").strip() if LINK_FILE.is_file() else ""
    RELOGIN.write_text("1", encoding="utf-8")
    try:
        return wait_link(previous, timeout=15.0, cancel=cancel)
    except BaseException:
        RELOGIN.unlink(missing_ok=True)
        raise


def sign_in(cancel: threading.Event | None = None) -> str:
    """Start Studio if needed and open a fresh one-time login link in the browser."""
    _check_cancelled(cancel)
    url: str | None = None
    proc: subprocess.Popen | None = None
    if studio_pid():
        try:
            url = request_relogin(cancel=cancel)
        except (TimeoutError, RuntimeError, OSError):
            _check_cancelled(cancel)
            if studio_pid():
                raise
            clean_stale_state()
    if url is None:
        try:
            proc = start_server(cancel=cancel)
            _check_cancelled(cancel, proc)
            if proc is None and studio_pid():
                url = request_relogin(cancel=cancel)
            else:
                url = wait_link("", proc=proc, cancel=cancel)
        except RuntimeError as e:
            _check_cancelled(cancel, proc)
            if studio_pid():
                url = request_relogin(cancel=cancel)
            else:
                raise e
    _check_cancelled(cancel, proc)
    webbrowser.open(url)
    return url.split("?", 1)[0]


def stop_server(cancel: threading.Event | None = None) -> None:
    if cancel is not None:
        cancel.set()
    with _ACTIVE_PROC_LOCK:
        procs = list(_ACTIVE_PROCS)
        _ACTIVE_PROCS.clear()
    for proc in procs:
        _terminate_proc(proc)
    pid = studio_pid()
    if pid:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=CREATE_NO_WINDOW)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass
        for _ in range(20):
            if not _data_dir_locked():
                break
            time.sleep(0.1)
    clean_stale_state()


def run_gui() -> None:
    import tkinter as tk
    from tkinter import messagebox

    root = tk.Tk()
    root.title("Aesop Studio")
    root.configure(bg="#161412")
    root.resizable(False, False)
    root.geometry("420x260")
    try:
        root.iconbitmap(str(write_icon()))
    except tk.TclError:
        pass
    root.deiconify()
    root.lift()
    try:
        root.attributes("-topmost", True)
        root.after(250, lambda: root.attributes("-topmost", False))
    except tk.TclError:
        pass
    root.focus_force()

    status = tk.StringVar(value="Starting…")
    tk.Label(root, text="Aesop Studio", fg="#ece7df", bg="#161412",
             font=("Segoe UI", 16, "bold")).pack(pady=(22, 4))
    tk.Label(root, text="Local sign-in for this PC. Loopback only.",
             fg="#a39b8f", bg="#161412", font=("Segoe UI", 9)).pack()
    tk.Label(root, textvariable=status, fg="#ff916c", bg="#161412",
             font=("Segoe UI", 10), wraplength=380, justify="center").pack(pady=16)

    state: dict[str, object] = {"login": False, "gen": 0, "cancel": None}

    def set_status(msg: str) -> None:
        status.set(msg)
        root.update_idletasks()

    def do_login() -> None:
        if state["login"]:
            return
        state["login"] = True
        gen = int(state["gen"]) + 1
        state["gen"] = gen
        cancel = threading.Event()
        state["cancel"] = cancel
        sign_btn.configure(state="disabled")
        set_status("Opening a one-time sign-in link…")

        def worker(my_gen: int, my_cancel: threading.Event) -> None:
            try:
                host = sign_in(cancel=my_cancel)
                root.after(0, lambda: _on_login_ok(my_gen, host))
            except LaunchCancelled:
                root.after(0, lambda: _on_login_cancelled(my_gen))
            except Exception as e:  # noqa: BLE001
                if my_cancel.is_set():
                    root.after(0, lambda: _on_login_cancelled(my_gen))
                    return
                err_msg = str(e)
                _log_launcher_error(f"sign_in failed: {err_msg}")
                root.after(0, lambda m=err_msg: _on_login_err(my_gen, m))

        threading.Thread(target=worker, args=(gen, cancel), daemon=True).start()

    def _on_login_ok(my_gen: int, host: str) -> None:
        if my_gen != state["gen"]:
            return
        state["login"] = False
        state["cancel"] = None
        sign_btn.configure(state="normal")
        set_status(f"Signed-in browser opened.\n{host}")

    def _on_login_cancelled(my_gen: int) -> None:
        if my_gen != state["gen"]:
            return
        state["login"] = False
        state["cancel"] = None
        sign_btn.configure(state="normal")

    def _on_login_err(my_gen: int, err_msg: str) -> None:
        if my_gen != state["gen"]:
            return
        state["login"] = False
        state["cancel"] = None
        sign_btn.configure(state="normal")
        set_status(err_msg)
        messagebox.showerror("Aesop Studio", err_msg)

    def do_stop() -> None:
        cancel = state["cancel"]
        if isinstance(cancel, threading.Event):
            cancel.set()
        state["gen"] = int(state["gen"]) + 1
        state["login"] = False
        state["cancel"] = None
        sign_btn.configure(state="normal")
        stop_server(cancel if isinstance(cancel, threading.Event) else None)
        set_status("Studio stopped.")

    row = tk.Frame(root, bg="#161412")
    row.pack(pady=8)
    sign_btn = tk.Button(row, text="Sign in", command=do_login, bg="#ff916c", fg="#1a1410",
                         activebackground="#ffb090", relief="flat", padx=18, pady=8,
                         font=("Segoe UI", 10, "bold"))
    sign_btn.pack(side="left", padx=6)
    tk.Button(row, text="Stop", command=do_stop, bg="#2a2622", fg="#ece7df",
              activebackground="#3a342e", relief="flat", padx=18, pady=8,
              font=("Segoe UI", 10)).pack(side="left", padx=6)
    root.after(80, do_login)
    root.mainloop()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    install_only = "--install-shortcut" in argv
    if install_only:
        lnk = install_shortcut()
        print(lnk)
        return 0
    try:
        # Validate env config inside the guarded startup path so bad AESOP_PORT / AESOP_PORT_TRIES
        # logs to login_app.log and displays a dialog under pythonw.exe instead of dying on import.
        configured_port()
        configured_port_tries()
        # Avoid invoking PowerShell on every double-click of an existing Desktop shortcut; only try best-effort
        # shortcut creation if missing on Windows, and never let shortcut creation block or abort the GUI.
        if os.name == "nt" and not (desktop_dir() / SHORTCUT_NAME).is_file():
            try:
                install_shortcut()
            except Exception as e:  # noqa: BLE001
                _log_launcher_error(f"shortcut install skipped: {e}")
        run_gui()
    except Exception as e:  # noqa: BLE001
        _show_fatal_error(f"Aesop Studio could not open: {e}\nSee {DATA / 'login_app.log'}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
