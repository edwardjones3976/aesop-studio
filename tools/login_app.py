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

PORT = int(os.environ.get("AESOP_PORT", 8765))
PORT_TRIES = int(os.environ.get("AESOP_PORT_TRIES", 10))
DATA = Path(os.environ.get("AESOP_DATA", Path(os.environ.get("LOCALAPPDATA", ".")) / "AesopStudio"))
PID_FILE = DATA / "server.pid"  # both written by the server itself once it has bound
PORT_FILE = DATA / "server.port"
LINK_FILE = DATA / "launch-link.txt"
RELOGIN = DATA / "relogin.request"
ICON_FILE = ROOT / "tools" / "aesop.ico"
SHORTCUT_NAME = "Aesop Studio.lnk"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_ACCESS_LOG_RE = re.compile(r'^\d{2}:\d{2}:\d{2}\s+"[A-Z]+\s+')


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


def _data_dir_locked(data_dir: Path | None = None) -> bool:
    """True when a live Studio instance holds the exclusive server.lock in data_dir."""
    lock_path = (data_dir or DATA) / "server.lock"
    if not lock_path.is_file():
        return False
    try:
        fh = open(lock_path, "r+b")
    except OSError:
        return True
    try:
        if os.name == "nt":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        fh.close()


def clean_stale_state() -> bool:
    """Remove transient runtime files (pid/port/launch-link/relogin) when no live Studio owns DATA.
    Never touches owner data (aesop.db, backups, logs, or project files)."""
    if _data_dir_locked():
        return False
    for f in (LINK_FILE, PID_FILE, PORT_FILE, RELOGIN):
        f.unlink(missing_ok=True)
    return True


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


def pick_free_port(preferred: int = PORT, tries: int = PORT_TRIES) -> int:
    """Return the first free loopback port in [preferred, preferred + tries), else an OS-assigned loopback port."""
    start = max(1, int(preferred))
    stop = min(start + max(1, int(tries)), 65536)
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


def start_server() -> subprocess.Popen | None:
    DATA.mkdir(parents=True, exist_ok=True)
    if studio_pid():
        return None
    if _data_dir_locked():
        # Another Studio instance owns DATA (e.g. still booting from a rapid double-click); wait for it.
        for _ in range(150):
            if studio_pid() or LINK_FILE.is_file():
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
    clean_stale_state()
    chosen_port = pick_free_port(PORT, PORT_TRIES)
    log, err = DATA / "server.log", DATA / "server.log.err"
    with log.open("w", encoding="utf-8") as log_f, err.open("w", encoding="utf-8") as err_f:
        proc = subprocess.Popen(
            [console_python(), "-u", "-m", "aesop_studio", "--port", str(chosen_port), "--data", str(DATA)],
            cwd=str(ROOT), stdout=log_f, stderr=err_f, creationflags=CREATE_NO_WINDOW)
    for _ in range(20):
        code = proc.poll()
        if code is not None:
            detail = last_server_error() or f"server exited {code}"
            raise RuntimeError(f"{detail}\nSee {err}")
        if LINK_FILE.is_file():
            return proc
        time.sleep(0.25)
    return proc


def wait_link(previous: str = "", timeout: float = 90.0, proc: subprocess.Popen | None = None) -> str:
    err_path = DATA / "server.log.err"
    end = time.time() + timeout
    while time.time() < end:
        if LINK_FILE.is_file():
            try:
                now = LINK_FILE.read_text(encoding="utf-8").strip()
            except OSError:
                now = ""
            if now.startswith("http://127.0.0.1:") and now != previous:
                return now
        if proc is not None:
            code = proc.poll()
            if code is not None:
                detail = last_server_error() or f"server exited {code}"
                raise RuntimeError(f"{detail}\nSee {err_path}")
        err = last_server_error()
        if err and "not started" in err.lower():
            raise RuntimeError(f"{err}\nSee {err_path}")
        time.sleep(0.2)
    detail = last_server_error()
    raise TimeoutError(
        f"{detail}\nSee {err_path}" if detail
        else f"Studio did not issue a sign-in link within {int(timeout)}s. See {err_path}"
    )


def request_relogin() -> str:
    previous = LINK_FILE.read_text(encoding="utf-8").strip() if LINK_FILE.is_file() else ""
    RELOGIN.write_text("1", encoding="utf-8")
    try:
        return wait_link(previous, timeout=15.0)
    except Exception:
        RELOGIN.unlink(missing_ok=True)
        raise


def sign_in() -> str:
    """Start Studio if needed and open a fresh one-time login link in the browser."""
    url: str | None = None
    if studio_pid():
        try:
            url = request_relogin()
        except (TimeoutError, RuntimeError, OSError):
            if studio_pid():
                raise
            clean_stale_state()
    if url is None:
        try:
            proc = start_server()
            if proc is None and studio_pid():
                url = request_relogin()
            else:
                url = wait_link("", proc=proc)
        except RuntimeError as e:
            if studio_pid():
                url = request_relogin()
            else:
                raise e
    webbrowser.open(url)
    return url.split("?", 1)[0]


def stop_server() -> None:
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
    for f in (LINK_FILE, PID_FILE, PORT_FILE, RELOGIN):
        f.unlink(missing_ok=True)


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

    busy = {"login": False}

    def set_status(msg: str) -> None:
        status.set(msg)
        root.update_idletasks()

    def do_login() -> None:
        if busy["login"]:
            return
        busy["login"] = True
        sign_btn.configure(state="disabled")
        set_status("Opening a one-time sign-in link…")

        def worker() -> None:
            try:
                host = sign_in()
                root.after(0, lambda h=host: _on_login_ok(h))
            except Exception as e:  # noqa: BLE001
                err_msg = str(e)
                _log_launcher_error(f"sign_in failed: {err_msg}")
                root.after(0, lambda m=err_msg: _on_login_err(m))

        threading.Thread(target=worker, daemon=True).start()

    def _on_login_ok(host: str) -> None:
        busy["login"] = False
        sign_btn.configure(state="normal")
        set_status(f"Signed-in browser opened.\n{host}")

    def _on_login_err(err_msg: str) -> None:
        busy["login"] = False
        sign_btn.configure(state="normal")
        set_status(err_msg)
        messagebox.showerror("Aesop Studio", err_msg)

    def do_stop() -> None:
        stop_server()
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
    # Avoid invoking PowerShell on every double-click of an existing Desktop shortcut; only try best-effort
    # shortcut creation if missing on Windows, and never let shortcut creation block or abort the GUI.
    if os.name == "nt" and not (desktop_dir() / SHORTCUT_NAME).is_file():
        try:
            install_shortcut()
        except Exception as e:  # noqa: BLE001
            _log_launcher_error(f"shortcut install skipped: {e}")
    try:
        run_gui()
    except Exception as e:  # noqa: BLE001
        _show_fatal_error(f"Aesop Studio could not open: {e}\nSee {DATA / 'login_app.log'}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
