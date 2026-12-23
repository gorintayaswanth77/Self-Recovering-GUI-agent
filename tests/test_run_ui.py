"""Unit tests for the single-command run_ui.py launcher."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import run_ui


class _DummyProc:
    def __init__(self, codes):
        self._codes = list(codes)
        self.pid = 999999

    def poll(self):
        if len(self._codes) > 1:
            return self._codes.pop(0)
        return self._codes[0]


class TestRunUiLauncher(unittest.TestCase):
    def test_build_commands_uses_current_interpreter_and_npm(self):
        backend_cmd, frontend_cmd = run_ui.build_commands(python_exe="custom_python")
        self.assertEqual(backend_cmd, ["custom_python", "-m", "app.interfaces.server"])
        self.assertEqual(frontend_cmd[1:], ["run", "dev"])

    def test_resolve_python_executable_prefers_local_venv(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv_py = (
                root / ".venv" / "Scripts" / "python.exe"
                if os.name == "nt"
                else root / ".venv" / "bin" / "python"
            )
            venv_py.parent.mkdir(parents=True)
            venv_py.write_text("", encoding="utf-8")

            global_py = str(root / "global" / "python.exe")
            resolved = run_ui.resolve_python_executable(project_root=root, current_exe=global_py)
            self.assertEqual(Path(resolved).resolve(), venv_py.resolve())

            # Keep current interpreter if already inside .venv
            already_venv = run_ui.resolve_python_executable(project_root=root, current_exe=str(venv_py))
            self.assertEqual(already_venv, str(venv_py))

    def test_single_instance_lock_blocks_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "launcher.lock"
            with run_ui.acquire_single_instance_lock(lock_path):
                with self.assertRaises(RuntimeError):
                    with run_ui.acquire_single_instance_lock(lock_path):
                        pass
            # Released cleanly afterward
            with run_ui.acquire_single_instance_lock(lock_path):
                pass

    def test_is_port_in_use_detects_bound_socket(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        try:
            self.assertTrue(run_ui.is_port_in_use("127.0.0.1", port))
        finally:
            sock.close()
        self.assertFalse(run_ui.is_port_in_use("127.0.0.1", port))

    def test_wait_for_servers_detects_early_failure_and_readiness(self):
        b_fail = _DummyProc([None, 1])
        f_ok = _DummyProc([None, None])
        ok, err = run_ui.wait_for_servers(
            b_fail,
            f_ok,
            timeout_seconds=2.0,
            probe_fn=lambda _u: False,
        )
        self.assertFalse(ok)
        self.assertIn("Backend server exited early", err)

        b_live = _DummyProc([None])
        f_live = _DummyProc([None])
        ok2, err2 = run_ui.wait_for_servers(
            b_live,
            f_live,
            timeout_seconds=2.0,
            probe_fn=lambda _u: True,
        )
        self.assertTrue(ok2)
        self.assertIsNone(err2)

    def test_terminate_process_tree_stops_live_child(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            self.assertIsNone(proc.poll())
            run_ui.terminate_process_tree(proc, "test")
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()


if __name__ == "__main__":
    unittest.main()
