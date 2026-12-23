"""Single-command launcher for the RE:RE:RE FastAPI backend and Vite frontend."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser

PROJECT_ROOT = Path(__file__).resolve().parent
FRONTEND_DIR = PROJECT_ROOT / "frontend"
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_HOST = "127.0.0.1"
FRONTEND_PORT = 5173
BACKEND_READY_URL = f"http://{BACKEND_HOST}:{BACKEND_PORT}/api/settings"
FRONTEND_URL = f"http://{FRONTEND_HOST}:{FRONTEND_PORT}/"
LOCK_FILE_PATH = Path(tempfile.gettempdir()) / "rerere_run_ui.lock"


def is_port_in_use(host: str, port: int, timeout: float = 0.35) -> bool:
    """Return True when a TCP listener is already accepting connections on host:port."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def is_url_ready(url: str, timeout: float = 1.0) -> bool:
    """Return True when an HTTP GET returns status < 500."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= resp.status < 500
    except urllib.error.HTTPError as err:
        return err.code < 500
    except Exception:
        return False


@contextmanager
def acquire_single_instance_lock(lock_path: Path = LOCK_FILE_PATH):
    """Hold an OS-level non-blocking lock so only one launcher runs at a time."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    locked = False
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                locked = True
            except OSError:
                locked = False
        else:
            import fcntl

            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError:
                locked = False

        if not locked:
            raise RuntimeError("Another RE:RE:RE launcher instance is already running.")

        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        yield
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def resolve_npm_command() -> str:
    """Locate the npm executable cleanly across Windows and POSIX."""
    if os.name == "nt":
        found = shutil.which("npm.cmd") or shutil.which("npm")
        return found or "npm.cmd"
    return shutil.which("npm") or "npm"


def _stream_output(proc: subprocess.Popen, prefix: str, stop_event: threading.Event) -> None:
    """Forward lines from a child process stream to stdout with a readable prefix."""
    stream = proc.stdout
    if stream is None:
        return
    try:
        for raw_line in iter(stream.readline, ""):
            if not raw_line:
                break
            line = raw_line.rstrip("\r\n")
            if line:
                print(f"[{prefix}] {line}", flush=True)
            if stop_event.is_set() and proc.poll() is not None:
                break
    except Exception:
        pass
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _kill_windows_tree(root_pid: int) -> None:
    """Terminate a Windows process and its descendants via Win32 Toolhelp snapshot."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_TERMINATE = 0x0001
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    children_map: dict[int, list[int]] = {}
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap != wintypes.HANDLE(-1).value:
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                while True:
                    children_map.setdefault(entry.th32ParentProcessID, []).append(entry.th32ProcessID)
                    if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                        break
        finally:
            kernel32.CloseHandle(snap)

    order: list[int] = []
    stack = [root_pid]
    seen = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        order.append(pid)
        stack.extend(children_map.get(pid, []))

    # Kill deepest descendants first (node/vite before parent cmd/npm wrapper).
    for pid in reversed(order):
        handle = kernel32.OpenProcess(PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            try:
                kernel32.TerminateProcess(handle, 1)
            finally:
                kernel32.CloseHandle(handle)


def terminate_process_tree(proc: subprocess.Popen | None, name: str) -> None:
    """Terminate a child process and any descendants (such as npm -> node/Vite) cleanly."""
    if proc is None:
        return
    if os.name == "nt":
        try:
            _kill_windows_tree(proc.pid)
        except Exception:
            pass
    if proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    try:
        proc.wait(timeout=3)
    except Exception:
        pass


def resolve_python_executable(
    project_root: Path = PROJECT_ROOT,
    current_exe: str | None = None,
) -> str:
    """Prefer the project's .venv Python so `python run_ui.py` works even with an unactivated or global Python."""
    exe = current_exe or sys.executable
    venv_dir = (project_root / ".venv").resolve()
    venv_python = (
        venv_dir / "Scripts" / "python.exe"
        if os.name == "nt"
        else venv_dir / "bin" / "python"
    )
    if venv_python.is_file():
        try:
            exe_path = Path(exe).resolve()
            if venv_dir not in exe_path.parents:
                return str(venv_python)
        except Exception:
            return str(venv_python)
    return exe


def build_commands(python_exe: str | None = None) -> tuple[list[str], list[str]]:
    """Return (backend_cmd, frontend_cmd) preserving existing manual launch commands."""
    py = python_exe or resolve_python_executable()
    backend_cmd = [py, "-m", "app.interfaces.server"]
    frontend_cmd = [resolve_npm_command(), "run", "dev"]
    return backend_cmd, frontend_cmd


def wait_for_servers(
    backend_proc: subprocess.Popen,
    frontend_proc: subprocess.Popen,
    *,
    backend_url: str = BACKEND_READY_URL,
    frontend_url: str = FRONTEND_URL,
    timeout_seconds: float = 35.0,
    stop_event: threading.Event | None = None,
    probe_fn=is_url_ready,
) -> tuple[bool, str | None]:
    """Wait until both servers respond or fail early if either process exits."""
    deadline = time.monotonic() + timeout_seconds
    backend_ready = False
    frontend_ready = False

    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False, "Shutdown requested during startup."

        b_code = backend_proc.poll()
        if b_code is not None:
            return False, f"Backend server exited early with code {b_code}."

        f_code = frontend_proc.poll()
        if f_code is not None:
            return False, f"Frontend server exited early with code {f_code}."

        if not backend_ready and probe_fn(backend_url):
            backend_ready = True
            print(f"[launcher] Backend ready at http://{BACKEND_HOST}:{BACKEND_PORT}", flush=True)

        if not frontend_ready and probe_fn(frontend_url):
            frontend_ready = True
            print(f"[launcher] Frontend ready at {frontend_url}", flush=True)

        if backend_ready and frontend_ready:
            return True, None

        time.sleep(0.25)

    missing = []
    if not backend_ready:
        missing.append(f"backend ({backend_url})")
    if not frontend_ready:
        missing.append(f"frontend ({frontend_url})")
    return False, f"Timed out waiting for {', '.join(missing)} to respond."


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Launch RE:RE:RE backend and frontend together.")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not automatically open the default browser when ready.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    if not FRONTEND_DIR.is_dir():
        print(f"[launcher] ERROR: Frontend directory not found at {FRONTEND_DIR}", file=sys.stderr)
        return 1
    if not (FRONTEND_DIR / "node_modules").exists():
        print(
            f"[launcher] ERROR: Frontend dependencies are missing. Run 'cd {FRONTEND_DIR} && npm install' first.",
            file=sys.stderr,
        )
        return 1

    try:
        lock_ctx = acquire_single_instance_lock()
        lock_ctx.__enter__()
    except RuntimeError as err:
        print(f"[launcher] {err}", file=sys.stderr)
        return 1

    backend_proc: subprocess.Popen | None = None
    frontend_proc: subprocess.Popen | None = None
    stop_event = threading.Event()
    exit_code = 0

    def _handle_signal(_signum, _frame):
        stop_event.set()

    prev_sigint = signal.getsignal(signal.SIGINT)
    prev_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_signal)

    try:
        occupied = []
        if is_port_in_use(BACKEND_HOST, BACKEND_PORT):
            occupied.append(f"backend port {BACKEND_PORT}")
        if is_port_in_use(FRONTEND_HOST, FRONTEND_PORT):
            occupied.append(f"frontend port {FRONTEND_PORT}")
        if occupied:
            print(
                f"[launcher] ERROR: Cannot start because {' and '.join(occupied)} already in use. "
                "Stop the existing server(s) first to avoid duplicate processes.",
                file=sys.stderr,
            )
            return 1

        backend_cmd, frontend_cmd = build_commands()
        print("[launcher] Starting RE:RE:RE FastAPI backend...", flush=True)
        print("[launcher] Starting RE:RE:RE Vite frontend...", flush=True)

        popen_kwargs = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        try:
            backend_proc = subprocess.Popen(backend_cmd, cwd=str(PROJECT_ROOT), **popen_kwargs)
        except Exception as err:
            print(f"[launcher] ERROR: Failed to launch backend: {err}", file=sys.stderr)
            return 1

        try:
            frontend_proc = subprocess.Popen(frontend_cmd, cwd=str(FRONTEND_DIR), **popen_kwargs)
        except Exception as err:
            print(f"[launcher] ERROR: Failed to launch frontend: {err}", file=sys.stderr)
            terminate_process_tree(backend_proc, "backend")
            return 1

        threads = [
            threading.Thread(target=_stream_output, args=(backend_proc, "backend", stop_event), daemon=True),
            threading.Thread(target=_stream_output, args=(frontend_proc, "frontend", stop_event), daemon=True),
        ]
        for t in threads:
            t.start()

        ready, err_msg = wait_for_servers(backend_proc, frontend_proc, stop_event=stop_event)
        if not ready:
            if stop_event.is_set():
                print("\n[launcher] Startup interrupted. Shutting down...", flush=True)
                return 0
            print(f"[launcher] ERROR: {err_msg}", file=sys.stderr, flush=True)
            return 1

        print(f"[launcher] RE:RE:RE is live at {FRONTEND_URL} (Ctrl+C to stop)", flush=True)
        if not args.no_browser:
            try:
                webbrowser.open(FRONTEND_URL.rstrip("/"))
            except Exception as err:
                print(f"[launcher] Note: Could not open browser automatically: {err}", flush=True)

        while not stop_event.is_set():
            b_code = backend_proc.poll()
            f_code = frontend_proc.poll()
            if b_code is not None:
                print(f"[launcher] ERROR: Backend stopped unexpectedly (exit code {b_code}).", file=sys.stderr, flush=True)
                exit_code = 1
                break
            if f_code is not None:
                print(f"[launcher] ERROR: Frontend stopped unexpectedly (exit code {f_code}).", file=sys.stderr, flush=True)
                exit_code = 1
                break
            time.sleep(0.3)

        if stop_event.is_set():
            print("\n[launcher] Shutting down backend and frontend...", flush=True)
        return exit_code

    except KeyboardInterrupt:
        print("\n[launcher] Shutting down backend and frontend...", flush=True)
        return 0
    finally:
        stop_event.set()
        terminate_process_tree(frontend_proc, "frontend")
        terminate_process_tree(backend_proc, "backend")
        if frontend_proc is not None or backend_proc is not None:
            wait_deadline = time.monotonic() + 2.0
            while time.monotonic() < wait_deadline:
                b_busy = backend_proc is not None and is_port_in_use(BACKEND_HOST, BACKEND_PORT, timeout=0.1)
                f_busy = frontend_proc is not None and is_port_in_use(FRONTEND_HOST, FRONTEND_PORT, timeout=0.1)
                if not b_busy and not f_busy:
                    break
                time.sleep(0.1)
        signal.signal(signal.SIGINT, prev_sigint)
        signal.signal(signal.SIGTERM, prev_sigterm)
        try:
            lock_ctx.__exit__(None, None, None)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
