"""Focused tests for the RE:RE:RE FastAPI server, orchestrator hooks, and redaction."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from app.evaluation.results import sanitize_record_for_persistence
from app.interfaces.server import RunManager, create_app


class TestServerAndHooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.runs_dir = self.root / "runs"
        self.settings_path = self.root / "ui_settings.json"
        self.manager = RunManager(runs_root=self.runs_dir, settings_path=self.settings_path)
        self.app = create_app(manager=self.manager, model_probe_fn=lambda url: (True, None))
        self.client = TestClient(self.app)

    def tearDown(self):
        if self.manager.active is not None:
            self.manager.active.request_stop()
        if self.manager._worker is not None and self.manager._worker.is_alive():
            self.manager._worker.join(timeout=3.0)
        self.tmp.cleanup()

    def test_health_and_cors_origin_restriction(self):
        resp = self.client.get("/api/health", headers={"Origin": "http://127.0.0.1:5173"})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["backend_ok"])
        self.assertTrue(resp.json()["model_ok"])
        self.assertEqual(resp.headers.get("access-control-allow-origin"), "http://127.0.0.1:5173")

        bad_cors = self.client.get("/api/health", headers={"Origin": "http://evil.example.com"})
        self.assertEqual(bad_cors.status_code, 200)
        self.assertIsNone(bad_cors.headers.get("access-control-allow-origin"))

        offline_app = create_app(
            manager=self.manager,
            model_probe_fn=lambda url: (False, f"Could not reach the model server at {url}."),
        )
        offline_resp = TestClient(offline_app).get("/api/health")
        self.assertFalse(offline_resp.json()["model_ok"])
        self.assertIn("Could not reach the model server", offline_resp.json()["model_error"])

    def test_settings_persistence(self):
        initial = self.client.get("/api/settings").json()
        self.assertTrue(initial["recovery_enabled"])
        self.assertEqual(initial["max_steps"], 50)

        saved = self.client.put(
            "/api/settings",
            json={"model_url": "http://127.0.0.1:5555/v1/", "max_steps": 25, "recovery_enabled": False},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["model_url"], "http://127.0.0.1:5555/v1")
        self.assertEqual(saved.json()["max_steps"], 25)
        self.assertFalse(saved.json()["recovery_enabled"])

        # Survives new manager instance reading ui_settings.json
        reloaded = RunManager(runs_root=self.runs_dir, settings_path=self.settings_path).get_settings()
        self.assertEqual(reloaded["model_url"], "http://127.0.0.1:5555/v1")
        self.assertFalse(reloaded["recovery_enabled"])

    def test_delete_idempotent_and_cors_present_on_errors(self):
        # Deleting an already-removed run succeeds cleanly without 404/CORS error.
        del_missing = self.client.delete(
            "/api/runs/20261223-113729",
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        self.assertEqual(del_missing.status_code, 200)
        self.assertEqual(del_missing.headers.get("access-control-allow-origin"), "http://127.0.0.1:5173")
        self.assertTrue(del_missing.json().get("already_missing"))

        # Even if an unexpected exception escapes, CORS headers are still attached for allowed origins.
        with patch.object(self.manager, "delete_run", side_effect=RuntimeError("boom")):
            err_resp = self.client.delete(
                "/api/runs/20261223-113729",
                headers={"Origin": "http://127.0.0.1:5173"},
            )
            self.assertEqual(err_resp.status_code, 500)
            self.assertEqual(err_resp.headers.get("access-control-allow-origin"), "http://127.0.0.1:5173")

    def test_single_active_run_polling_recovery_and_screenshots(self):
        gate = threading.Event()

        def fake_run(task, mode="full", max_steps=50, fault_config=None, hooks=None, model_url=None, run_dir=None):
            run_path = Path(run_dir)
            (run_path / "step_01_after.jpg").write_bytes(b"\xff\xd8\xff\xe0fakejpg")
            hooks.on_phase("Navigating to the website")
            gate.wait(timeout=3.0)
            rec = {
                "step": 1,
                "mode": mode,
                "action": {"action": "left_click", "coordinate": [120, 340]},
                "blocked": False,
                "block_reason": None,
                "url": "https://example.com",
                "after_url": "https://example.com",
                "seconds": 0.4,
                "error": None,
                "controller_level": 1,
                "recovery_strategy": "RETRY",
                "failure_reason": "Screen barely changed",
                "verification_status": "passed",
                "escalation_decision": "RESET_TO_CONTINUE",
                "last_action_feedback": "Clicked link",
            }
            with open(run_path / "steps.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            hooks.on_step(rec)
            result = {
                "status": "success",
                "reason": None,
                "final_answer": "Found 8 items.",
                "mode": mode,
                "task": task,
                "total_steps": 1,
                "total_seconds": 0.6,
            }
            (run_path / "result.json").write_text(json.dumps(result), encoding="utf-8")
            hooks.on_complete(result)
            return result

        with patch("app.interfaces.server.orchestrator.run", side_effect=fake_run):
            created = self.client.post("/api/runs", json={"task": "Count items on example.com"})
            self.assertEqual(created.status_code, 201)
            run_id = created.json()["id"]

            # Second concurrent run must be rejected
            conflict = self.client.post("/api/runs", json={"task": "Another task"})
            self.assertEqual(conflict.status_code, 409)

            gate.set()
            deadline = time.time() + 3.0
            detail = None
            while time.time() < deadline:
                detail = self.client.get(f"/api/runs/{run_id}").json()
                if detail["status"] == "completed":
                    break
                time.sleep(0.05)

            self.assertIsNotNone(detail)
            self.assertEqual(detail["status"], "completed")
            self.assertEqual(detail["final_answer"], "Found 8 items.")
            recovery_items = [x for x in detail["timeline"] if x["type"] == "recovery"]
            self.assertEqual(len(recovery_items), 1)
            self.assertEqual(recovery_items[0]["level"], "RETRY")
            self.assertNotIn("REWIND", json.dumps(detail))

            step_items = [x for x in detail["timeline"] if x["type"] == "step"]
            self.assertIn("details", step_items[0])
            self.assertEqual(step_items[0]["details"]["target"], "coordinate [120, 340]")
            self.assertEqual(step_items[0]["details"]["recovery"]["strategy"], "RETRY")
            self.assertEqual(step_items[0]["details"]["recovery"]["verification_status"], "passed")
            shot_url = step_items[0]["screenshot_url"]
            self.assertIsNotNone(shot_url)
            shot_resp = self.client.get(shot_url)
            self.assertEqual(shot_resp.status_code, 200)
            self.assertEqual(shot_resp.content, b"\xff\xd8\xff\xe0fakejpg")

        # Past run survives fresh RunManager ("server restart") + rename + delete
        fresh_mgr = RunManager(runs_root=self.runs_dir, settings_path=self.settings_path)
        fresh_client = TestClient(create_app(manager=fresh_mgr, model_probe_fn=lambda url: (True, None)))
        listed = fresh_client.get("/api/runs").json()["runs"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], run_id)

        renamed = fresh_client.patch(f"/api/runs/{run_id}", json={"title": "Example count run"})
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["title"], "Example count run")

        deleted = fresh_client.delete(f"/api/runs/{run_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(fresh_client.get("/api/runs").json()["runs"], [])

    def test_stop_question_approval_and_password_redaction(self):
        def fake_interactive_run(task, mode="full", max_steps=50, fault_config=None, hooks=None, model_url=None, run_dir=None):
            run_path = Path(run_dir)
            secret_ans = hooks.ask_user("Enter your password for demo site:", sensitive=True)
            approved = hooks.request_approval("The agent wants to click 'Submit Order'.", {"action": "left_click"})
            if not approved:
                result = {
                    "status": "stopped",
                    "reason": "Cancelled by user before risky action.",
                    "final_answer": None,
                    "mode": mode,
                    "task": task,
                    "total_steps": 1,
                    "total_seconds": 0.4,
                }
            else:
                result = {
                    "status": "success",
                    "reason": None,
                    "final_answer": f"Submitted safely (len={len(secret_ans)})",
                    "mode": mode,
                    "task": task,
                    "total_steps": 1,
                    "total_seconds": 0.4,
                }
            (run_path / "result.json").write_text(json.dumps(result), encoding="utf-8")
            hooks.on_complete(result)
            return result

        with patch("app.interfaces.server.orchestrator.run", side_effect=fake_interactive_run):
            run_id = self.client.post("/api/runs", json={"task": "Order widget"}).json()["id"]

            # Wait for waiting_for_user
            deadline = time.time() + 3.0
            state = None
            while time.time() < deadline:
                state = self.client.get(f"/api/runs/{run_id}").json()
                if state["status"] == "waiting_for_user":
                    break
                time.sleep(0.03)
            self.assertEqual(state["status"], "waiting_for_user")
            self.assertTrue(state["pending_question"]["sensitive"])

            ans_resp = self.client.post(f"/api/runs/{run_id}/answer", json={"answer": "my-secret-pw-99"})
            self.assertEqual(ans_resp.status_code, 200)

            # Wait for waiting_for_approval
            deadline = time.time() + 3.0
            while time.time() < deadline:
                state = self.client.get(f"/api/runs/{run_id}").json()
                if state["status"] == "waiting_for_approval":
                    break
                time.sleep(0.03)
            self.assertEqual(state["status"], "waiting_for_approval")

            # Reject risky action -> cleanly stopped
            cancel_resp = self.client.post(f"/api/runs/{run_id}/approval", json={"approved": False})
            self.assertEqual(cancel_resp.status_code, 200)

            deadline = time.time() + 3.0
            while time.time() < deadline:
                state = self.client.get(f"/api/runs/{run_id}").json()
                if state["status"] == "stopped":
                    break
                time.sleep(0.03)
            self.assertEqual(state["status"], "stopped")
            self.assertNotIn("my-secret-pw-99", json.dumps(state))
            meta_txt = (self.runs_dir / run_id / "ui_meta.json").read_text(encoding="utf-8")
            self.assertNotIn("my-secret-pw-99", meta_txt)

    def test_sanitize_record_redacts_password_inputs(self):
        raw = {
            "step": 2,
            "action": {"action": "type", "text": "super_secret_pw"},
            "actions": [{"action": "type", "text": "super_secret_pw"}],
            "reply": '<tool_call>{"name":"computer_use","arguments":{"action":"type","text":"super_secret_pw"}}</tool_call>',
            "hint": "Typed super_secret_pw",
        }
        cleaned = sanitize_record_for_persistence(raw, secrets={"super_secret_pw"}, redact_type=True)
        serialized = json.dumps(cleaned)
        self.assertNotIn("super_secret_pw", serialized)
        self.assertEqual(cleaned["action"]["text"], "[REDACTED]")

    def test_delete_run_handles_readonly_files_and_folders(self):
        ro_dir = self.runs_dir / "20261223-210000"
        ro_dir.mkdir(parents=True)
        ro_result = ro_dir / "result.json"
        ro_img = ro_dir / "step_01.jpg"
        ro_result.write_text(json.dumps({"status": "success", "task": "Read-only run", "total_steps": 1, "total_seconds": 1.0}), encoding="utf-8")
        ro_img.write_bytes(b"\xff\xd8\xff\xe0jpg")
        os.chmod(ro_result, stat.S_IREAD)
        os.chmod(ro_img, stat.S_IREAD)
        os.chmod(ro_dir, stat.S_IREAD)

        try:
            resp = self.client.delete("/api/runs/20261223-210000")
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.json(), {"deleted": "20261223-210000"})
            self.assertFalse(ro_dir.exists())
            self.assertEqual(self.client.get("/api/runs").json()["runs"], [])
        finally:
            if ro_dir.exists():
                for p in ro_dir.rglob("*"):
                    try:
                        os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
                    except OSError:
                        pass
                try:
                    os.chmod(ro_dir, stat.S_IWRITE | stat.S_IREAD)
                except OSError:
                    pass


if __name__ == "__main__":
    unittest.main()
