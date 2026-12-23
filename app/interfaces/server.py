"""Localhost-only FastAPI server for the RE:RE:RE browser automation chat interface."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import stat
import threading
import time
import uuid

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
import httpx
from pydantic import BaseModel, Field

from app.agent import orchestrator
from app.config import (
    BACKEND_HOST,
    BACKEND_PORT,
    FRONTEND_ORIGINS,
    LEVEL_NAMES,
    LM_STUDIO_BASE_URL,
    MAX_STEPS,
    MODEL,
    RUNS_DIR_NAME,
    UI_SETTINGS_PATH,
)
from app.evaluation.results import (
    create_run_dir,
    is_sensitive_field_hint,
    redact_secrets_in_text,
)

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SCREENSHOT_RE = re.compile(r"^step_\d+(?:_after)?\.jpg$")
_ALLOWED_RECOVERY_LEVELS = {"RETRY", "REPLAN", "RESTART"}


class SettingsPayload(BaseModel):
    model_url: str = Field(default=LM_STUDIO_BASE_URL, min_length=1)
    max_steps: int = Field(default=MAX_STEPS, ge=1, le=200)
    recovery_enabled: bool = Field(default=True)


class CreateRunPayload(BaseModel):
    task: str = Field(..., min_length=1, max_length=4000)
    model_url: str | None = None
    max_steps: int | None = Field(default=None, ge=1, le=200)
    recovery_enabled: bool | None = None
    title: str | None = Field(default=None, max_length=160)


class ApprovalPayload(BaseModel):
    approved: bool


class AnswerPayload(BaseModel):
    answer: str = Field(..., max_length=2000)


class RenameRunPayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=160)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _map_result_status(raw_status: str | None) -> str:
    if raw_status == "success":
        return "completed"
    if raw_status == "stopped":
        return "stopped"
    if raw_status in ("failed", "error", "budget", "incomplete"):
        return "failed"
    return "stopped"


def _summarize_action(action: dict | None) -> tuple[str, str]:
    """Turn a raw action dictionary into concise, non-technical chat copy."""
    if not isinstance(action, dict):
        return "Browser step", "Executed browser action"
    name = str(action.get("action") or "action")
    if name == "visit_url":
        url = str(action.get("url") or "")
        return f"Visit {url[:60]}" if url else "Open website", "Navigated to website"
    if name == "web_search":
        q = str(action.get("query") or "")
        return f'Search "{q[:50]}"', "Ran web search"
    if name in ("left_click", "double_click", "triple_click", "right_click"):
        label = "Double-clicked control" if name == "double_click" else "Clicked on page"
        return label, "Interacted with page element"
    if name == "left_click_drag":
        return "Dragged element", "Completed drag interaction"
    if name == "mouse_move":
        return "Moved pointer", "Hovered page control"
    if name == "type":
        txt = str(action.get("text") or "")
        masked = "[REDACTED]" if txt == "[REDACTED]" else f'"{txt[:35]}"'
        return f"Typed {masked}", "Entered text into active field"
    if name == "key":
        keys = "+".join(str(k) for k in (action.get("keys") or []))
        return f"Pressed {keys}" if keys else "Pressed key", "Sent keyboard input"
    if name in ("scroll", "hscroll"):
        px = action.get("pixels")
        if isinstance(px, (int, float)):
            direction = "down" if (name == "scroll" and px < 0) or (name == "hscroll" and px > 0) else "up"
            if name == "hscroll":
                direction = "right" if px > 0 else "left"
            return f"Scrolled {direction}", "Scrolled page view"
        return "Scrolled page", "Scrolled page view"
    if name == "history_back":
        return "Went back", "Returned to previous page"
    if name == "read_page_answer_question":
        return "Read page content", "Extracted page details"
    if name == "pause_and_memorize_fact":
        fact = str(action.get("fact") or "")
        return "Noted finding", fact[:180] if fact else "Saved observation"
    if name == "ask_user_question":
        q = str(action.get("question") or "")
        return "Asked user", q[:180]
    if name == "wait":
        return "Waited briefly", "Paused for page update"
    if name == "terminate":
        return "Completed task", "Prepared final answer"
    return name.replace("_", " ").capitalize(), "Performed browser action"


def _format_recovery_note(record: dict) -> dict | None:
    """Create a calm inline recovery note from a step record (never exposing REWIND)."""
    level_num = int(record.get("controller_level") or 0)
    strategy = record.get("recovery_strategy")
    v_status = record.get("verification_status")
    escalation = str(record.get("escalation_decision") or "")

    level_name = LEVEL_NAMES.get(level_num, "")
    if level_name not in _ALLOWED_RECOVERY_LEVELS:
        level_name = strategy if strategy in _ALLOWED_RECOVERY_LEVELS else ""

    if not level_name and v_status != "passed":
        return None

    if v_status == "passed" and strategy in _ALLOWED_RECOVERY_LEVELS:
        msg = f"Action didn't produce the expected result. Recovery: {strategy}. Verification passed, continuing."
        return {
            "id": f"rec-pass-{record.get('step')}",
            "type": "recovery",
            "step": record.get("step"),
            "level": strategy,
            "status": "passed",
            "message": msg,
        }

    if level_name:
        reason = str(record.get("failure_reason") or "The action did not make expected progress.").split(";")[0].strip()
        if "stopped" in escalation.lower():
            status_phrase = "Recovery limit reached."
        elif v_status == "failed":
            status_phrase = f"Previous attempt did not resolve it; escalating to {level_name}."
        else:
            status_phrase = f"Recovery: {level_name}. Checking next action."
        return {
            "id": f"rec-step-{record.get('step')}",
            "type": "recovery",
            "step": record.get("step"),
            "level": level_name,
            "status": v_status or "pending",
            "message": f"{reason.rstrip('.')}. {status_phrase}",
        }
    return None


def _format_action_target(action: dict | None) -> str | None:
    """Format existing non-sensitive parameters of an action dict cleanly."""
    if not isinstance(action, dict):
        return None
    parts = []
    if isinstance(action.get("coordinate"), (list, tuple)) and len(action["coordinate"]) == 2:
        parts.append(f"coordinate [{action['coordinate'][0]}, {action['coordinate'][1]}]")
    if isinstance(action.get("start_coordinate"), (list, tuple)) and len(action["start_coordinate"]) == 2:
        parts.append(f"from [{action['start_coordinate'][0]}, {action['start_coordinate'][1]}]")
    if action.get("pixels") is not None:
        parts.append(f"pixels {action['pixels']}")
    if isinstance(action.get("keys"), list) and action["keys"]:
        parts.append(f"keys {'+'.join(str(k) for k in action['keys'])}")
    if action.get("url"):
        parts.append(f"url {str(action['url'])[:100]}")
    if action.get("query"):
        parts.append(f"query \"{str(action['query'])[:80]}\"")
    if action.get("time") is not None:
        parts.append(f"wait {action['time']}s")
    return redact_secrets_in_text(", ".join(parts)) if parts else None


def _build_step_entry(run_id: str, run_dir: Path, record: dict) -> dict:
    """Normalize a raw step record into an expandable UI step summary."""
    step_num = int(record.get("step") or 0)
    action = record.get("action")
    action_label, default_outcome = _summarize_action(action)
    outcome = (
        record.get("block_reason")
        or record.get("last_action_feedback")
        or record.get("error")
        or default_outcome
    )
    after_file = run_dir / f"step_{step_num:02}_after.jpg"
    before_file = run_dir / f"step_{step_num:02}.jpg"
    chosen = after_file.name if after_file.exists() else (before_file.name if before_file.exists() else None)

    before_url = str(record.get("url") or "")
    after_url = str(record.get("after_url") or before_url or "")
    raw_actions = record.get("actions") if isinstance(record.get("actions"), list) else []
    sub_actions = []
    if len(raw_actions) > 1:
        for item in raw_actions:
            lbl, _ = _summarize_action(item)
            target = _format_action_target(item)
            sub_actions.append(f"{lbl} ({target})" if target else lbl)

    page_health = record.get("page_health") if isinstance(record.get("page_health"), dict) else {}
    http_status = page_health.get("http_status")
    page_error = redact_secrets_in_text(page_health.get("page_error"))

    scroll_details = None
    if any(record.get(k) is not None for k in ("scroll_target", "scroll_before", "scroll_after")):
        scroll_details = {
            "target": record.get("scroll_target"),
            "before": record.get("scroll_before"),
            "after": record.get("scroll_after"),
            "max": record.get("scroll_max"),
            "moved": record.get("scroll_moved"),
            "at_edge": record.get("at_scroll_edge"),
        }

    flags = [str(f) for f in (record.get("failure_flags") or []) if f]
    strategy = record.get("recovery_strategy")
    if strategy not in _ALLOWED_RECOVERY_LEVELS:
        strategy = None
    v_status = record.get("verification_status")
    v_reason = redact_secrets_in_text(record.get("verification_reason"))
    rec_details = None
    if strategy or v_status:
        rec_details = {
            "strategy": strategy,
            "failure_reason": redact_secrets_in_text(record.get("failure_reason")),
            "verification_status": v_status,
            "verification_reason": v_reason,
            "decision": record.get("escalation_decision"),
        }

    details = {
        "before_url": before_url or None,
        "after_url": after_url or None,
        "target": _format_action_target(action),
        "sub_actions": sub_actions,
        "http_status": http_status,
        "page_error": page_error,
        "diff_score": record.get("diff_score"),
        "scroll": scroll_details,
        "flags": flags,
        "recovery": rec_details,
        "blocked": bool(record.get("blocked")),
        "block_reason": redact_secrets_in_text(record.get("block_reason")),
    }

    return {
        "id": f"step-{step_num}",
        "type": "step",
        "step": step_num,
        "action_label": redact_secrets_in_text(action_label),
        "outcome": redact_secrets_in_text(str(outcome)),
        "url": after_url,
        "seconds": record.get("seconds"),
        "blocked": bool(record.get("blocked")),
        "error": redact_secrets_in_text(record.get("error")),
        "screenshot_url": f"/api/runs/{run_id}/screenshots/{chosen}" if chosen else None,
        "details": details,
    }


def _force_remove_readonly(func, path, exc_info=None):
    """Clear read-only attributes on Windows/OneDrive files and folders before retrying."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    func(path)


def _clear_win_readonly(target: Path) -> None:
    """Clear Windows READONLY file attribute without breaking directory handles."""
    try:
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass
    if os.name == "nt":
        try:
            import ctypes

            FILE_ATTRIBUTE_READONLY = 0x00000001
            INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            attrs = k32.GetFileAttributesW(str(target))
            if attrs != INVALID_FILE_ATTRIBUTES and (attrs & FILE_ATTRIBUTE_READONLY):
                k32.SetFileAttributesW(str(target), attrs & ~FILE_ATTRIBUTE_READONLY)
        except Exception:
            pass


def _remove_run_dir(run_dir: Path, attempts: int = 5) -> None:
    """Remove a run directory reliably even with OneDrive ReparsePoint/read-only attributes."""
    last_err: Exception | None = None
    for idx in range(attempts):
        if not run_dir.exists():
            return
        try:
            for root, dirs, files in os.walk(run_dir, topdown=False, followlinks=False):
                root_path = Path(root)
                for fname in files:
                    fpath = root_path / fname
                    _clear_win_readonly(fpath)
                    try:
                        fpath.unlink()
                    except FileNotFoundError:
                        pass
                for dname in dirs:
                    dpath = root_path / dname
                    _clear_win_readonly(dpath)
                    try:
                        dpath.rmdir()
                    except FileNotFoundError:
                        pass
            _clear_win_readonly(run_dir)
            try:
                run_dir.rmdir()
            except OSError:
                if run_dir.exists():
                    shutil.rmtree(run_dir, onerror=_force_remove_readonly)
            if not run_dir.exists():
                return
        except FileNotFoundError:
            return
        except Exception as err:
            last_err = err
        time.sleep(0.06 * (idx + 1))
    if run_dir.exists() and last_err is not None:
        raise last_err


def _default_title(task: str) -> str:
    clean = " ".join(str(task or "").strip().split())
    if len(clean) <= 56:
        return clean or "Untitled task"
    return clean[:53].rstrip() + "..."


class LiveRunSession:
    """Thread-safe controller bridge between FastAPI polling endpoints and orchestrator.run."""

    def __init__(
        self,
        *,
        run_id: str,
        run_dir: Path,
        task: str,
        title: str,
        mode: str,
        max_steps: int,
        model_url: str,
    ):
        self.run_id = run_id
        self.run_dir = run_dir
        self.task = task
        self.title = title
        self.mode = mode
        self.max_steps = max_steps
        self.model_url = model_url
        self.created_at = _now_iso()
        self.started_ts = time.time()
        self.status = "running"
        self.phase = "Starting browser"
        self.reason: str | None = None
        self.final_answer: str | None = None
        self.stop_reason: str | None = None
        self.records: list[dict] = []
        self.qa_events: list[dict] = []
        self.pending_approval: dict | None = None
        self.pending_question: dict | None = None
        self.duration_seconds: float = 0.0

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._approval_event = threading.Event()
        self._approval_result = False
        self._answer_event = threading.Event()
        self._answer_value = ""
        self.secrets: set[str] = set()

    def write_meta(self) -> None:
        meta = {
            "id": self.run_id,
            "title": self.title,
            "task": redact_secrets_in_text(self.task, self.secrets),
            "status": self.status,
            "mode": self.mode,
            "recovery_enabled": self.mode != "none",
            "max_steps": self.max_steps,
            "model_url": self.model_url,
            "created_at": self.created_at,
            "duration_seconds": self.duration_seconds,
            "qa_events": self.qa_events,
        }
        (self.run_dir / "ui_meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    # Orchestrator hooks
    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def on_run_dir(self, _path: str) -> None:
        with self._lock:
            self.write_meta()

    def on_phase(self, label: str, detail: str | None = None) -> None:
        with self._lock:
            if self.status == "running":
                self.phase = label if not detail else f"{label}: {detail}"

    def on_step(self, record: dict) -> None:
        with self._lock:
            self.records.append(record)
            self.duration_seconds = round(time.time() - self.started_ts, 1)

    def on_complete(self, result: dict) -> None:
        with self._lock:
            self.duration_seconds = float(result.get("total_seconds") or round(time.time() - self.started_ts, 1))
            self.final_answer = redact_secrets_in_text(result.get("final_answer"), self.secrets)
            self.reason = redact_secrets_in_text(result.get("reason"), self.secrets)
            self.status = _map_result_status(result.get("status"))
            self.phase = {
                "completed": "Task completed",
                "stopped": "Task stopped",
                "failed": "Task failed",
            }.get(self.status, "Finished")
            self.pending_approval = None
            self.pending_question = None
            self.write_meta()

    def request_approval(self, summary: str, action: dict) -> bool:
        req_id = str(uuid.uuid4())[:8]
        with self._lock:
            if self._stop_event.is_set():
                return False
            self._approval_event.clear()
            self._approval_result = False
            self.status = "waiting_for_approval"
            self.phase = "Waiting for your approval"
            self.pending_approval = {
                "id": req_id,
                "summary": redact_secrets_in_text(summary, self.secrets),
                "action_type": str((action or {}).get("action") or "action"),
            }
            self.write_meta()

        while not self._approval_event.wait(timeout=0.2):
            if self._stop_event.is_set():
                return False

        with self._lock:
            approved = bool(self._approval_result) and not self._stop_event.is_set()
            self.pending_approval = None
            if approved:
                self.status = "running"
                self.phase = "Continuing after approval"
            else:
                self.stop_reason = self.stop_reason or "Cancelled by user before risky action."
            self.write_meta()
            return approved

    def ask_user(self, question: str, sensitive: bool = False) -> str:
        req_id = str(uuid.uuid4())[:8]
        clean_q = redact_secrets_in_text(question, self.secrets) or "Please reply to continue:"
        with self._lock:
            if self._stop_event.is_set():
                return ""
            self._answer_event.clear()
            self._answer_value = ""
            self.status = "waiting_for_user"
            self.phase = "Waiting for your answer"
            self.pending_question = {
                "id": req_id,
                "question": clean_q,
                "sensitive": bool(sensitive),
            }
            self.write_meta()

        while not self._answer_event.wait(timeout=0.2):
            if self._stop_event.is_set():
                return ""

        with self._lock:
            ans = self._answer_value
            if sensitive and ans:
                self.secrets.add(ans)
            stored_answer = "[REDACTED]" if sensitive else redact_secrets_in_text(ans, self.secrets)
            self.qa_events.append({
                "id": f"qa-{req_id}",
                "after_step": len(self.records),
                "question": clean_q,
                "answer": stored_answer,
                "sensitive": bool(sensitive),
            })
            self.pending_question = None
            if not self._stop_event.is_set():
                self.status = "running"
                self.phase = "Resuming with your answer"
            self.write_meta()
            return ans

    # API control handlers
    def request_stop(self) -> None:
        with self._lock:
            self.stop_reason = "Stopped by user."
            self._stop_event.set()
            self._approval_result = False
            self._approval_event.set()
            self._answer_event.set()
            self.phase = "Stopping..."

    def resolve_approval(self, approved: bool) -> None:
        with self._lock:
            if self.status != "waiting_for_approval" or self.pending_approval is None:
                raise HTTPException(status_code=409, detail="Run is not waiting for approval.")
            if not approved:
                self.stop_reason = "Cancelled by user before risky action."
            self._approval_result = bool(approved)
            self._approval_event.set()

    def resolve_answer(self, answer: str) -> None:
        with self._lock:
            if self.status != "waiting_for_user" or self.pending_question is None:
                raise HTTPException(status_code=409, detail="Run is not waiting for a user response.")
            self._answer_value = str(answer)
            self._answer_event.set()

    def to_summary(self) -> dict:
        with self._lock:
            dur = (
                self.duration_seconds
                if self.status in ("completed", "failed", "stopped")
                else round(time.time() - self.started_ts, 1)
            )
            return {
                "id": self.run_id,
                "title": self.title,
                "task": redact_secrets_in_text(self.task, self.secrets),
                "status": self.status,
                "phase": self.phase,
                "mode": self.mode,
                "recovery_enabled": self.mode != "none",
                "max_steps": self.max_steps,
                "created_at": self.created_at,
                "duration_seconds": dur,
                "total_steps": len(self.records),
                "final_answer": redact_secrets_in_text(self.final_answer, self.secrets),
                "reason": redact_secrets_in_text(self.reason, self.secrets),
            }

    def to_detail(self) -> dict:
        with self._lock:
            summary = self.to_summary()
            timeline = _build_timeline(self.run_id, self.run_dir, self.records, self.qa_events)
            return {
                **summary,
                "model_url": self.model_url,
                "timeline": timeline,
                "pending_approval": self.pending_approval,
                "pending_question": self.pending_question,
            }


def _build_timeline(run_id: str, run_dir: Path, records: list[dict], qa_events: list[dict] | None = None) -> list[dict]:
    items: list[dict] = []
    qa_by_step: dict[int, list[dict]] = {}
    for qa in (qa_events or []):
        qa_by_step.setdefault(int(qa.get("after_step") or 0), []).append(qa)

    for qa in qa_by_step.get(0, []):
        items.append({"type": "qa", **qa})

    for rec in records:
        step_num = int(rec.get("step") or 0)
        items.append(_build_step_entry(run_id, run_dir, rec))
        rec_note = _format_recovery_note(rec)
        if rec_note is not None:
            items.append(rec_note)
        for qa in qa_by_step.get(step_num, []):
            items.append({"type": "qa", **qa})
    return items


class RunManager:
    """Manages local settings, persisted run artifacts under runs/, and a single active execution."""

    def __init__(self, runs_root: Path | None = None, settings_path: Path | None = None):
        self.runs_root = runs_root or Path(RUNS_DIR_NAME)
        self.settings_path = settings_path or UI_SETTINGS_PATH
        self._lock = threading.RLock()
        self.active: LiveRunSession | None = None
        self._worker: threading.Thread | None = None

    def get_settings(self) -> dict:
        defaults = {
            "model_url": LM_STUDIO_BASE_URL,
            "max_steps": MAX_STEPS,
            "recovery_enabled": True,
        }
        if not self.settings_path.exists():
            return defaults
        try:
            saved = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return {
                "model_url": str(saved.get("model_url") or defaults["model_url"]),
                "max_steps": max(1, min(200, int(saved.get("max_steps") or defaults["max_steps"]))),
                "recovery_enabled": bool(saved.get("recovery_enabled", True)),
            }
        except Exception:
            return defaults

    def update_settings(self, payload: SettingsPayload) -> dict:
        url = payload.model_url.strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(status_code=400, detail="Model URL must start with http:// or https://")
        data = {
            "model_url": url.rstrip("/"),
            "max_steps": int(payload.max_steps),
            "recovery_enabled": bool(payload.recovery_enabled),
        }
        self.settings_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return data

    def _validate_run_id_path(self, run_id: str) -> Path:
        if not _RUN_ID_RE.match(run_id):
            raise HTTPException(status_code=400, detail="Invalid run ID.")
        target = (self.runs_root / run_id).resolve()
        root = self.runs_root.resolve()
        if root not in target.parents:
            raise HTTPException(status_code=400, detail="Invalid run path.")
        return target

    def _safe_run_dir(self, run_id: str) -> Path:
        target = self._validate_run_id_path(run_id)
        if not target.is_dir():
            raise HTTPException(status_code=404, detail="Run not found.")
        return target

    def _load_disk_run(self, run_dir: Path) -> tuple[dict, list[dict], list[dict]]:
        meta_path = run_dir / "ui_meta.json"
        res_path = run_dir / "result.json"
        steps_path = run_dir / "steps.jsonl"

        meta = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}

        res = {}
        if res_path.exists():
            try:
                res = json.loads(res_path.read_text(encoding="utf-8"))
            except Exception:
                res = {}

        records: list[dict] = []
        if steps_path.exists():
            for line in steps_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        records.append(json.loads(line))
                    except Exception:
                        pass

        task = redact_secrets_in_text(res.get("task") or meta.get("task") or "") or ""
        title = meta.get("title") or _default_title(task or run_dir.name)
        mode = str(res.get("mode") or meta.get("mode") or "full")
        if res:
            status = _map_result_status(res.get("status"))
        elif meta.get("status") in ("completed", "failed", "stopped"):
            status = meta["status"]
        else:
            status = "stopped"
        reason = redact_secrets_in_text(res.get("reason")) if res else (
            None if status in ("completed",) else "Run ended before completion."
        )
        final_answer = redact_secrets_in_text(res.get("final_answer"))
        created_at = meta.get("created_at") or datetime.fromtimestamp(
            run_dir.stat().st_mtime, tz=timezone.utc
        ).isoformat()
        duration_seconds = float(res.get("total_seconds") or meta.get("duration_seconds") or 0.0)
        total_steps = int(res.get("total_steps") or len(records))
        max_steps = int(meta.get("max_steps") or MAX_STEPS)
        model_url = str(meta.get("model_url") or LM_STUDIO_BASE_URL)
        qa_events = meta.get("qa_events") if isinstance(meta.get("qa_events"), list) else []

        summary = {
            "id": run_dir.name,
            "title": title,
            "task": task,
            "status": status,
            "phase": {
                "completed": "Task completed",
                "stopped": "Task stopped",
                "failed": "Task failed",
            }.get(status, "Finished"),
            "mode": mode,
            "recovery_enabled": mode != "none",
            "max_steps": max_steps,
            "model_url": model_url,
            "created_at": created_at,
            "duration_seconds": duration_seconds,
            "total_steps": total_steps,
            "final_answer": final_answer,
            "reason": reason,
        }
        return summary, records, qa_events

    def is_run_active(self) -> bool:
        with self._lock:
            return self.active is not None and self.active.status in (
                "running",
                "waiting_for_approval",
                "waiting_for_user",
            )

    def start_run(self, payload: CreateRunPayload) -> dict:
        task_text = payload.task.strip()
        if not task_text:
            raise HTTPException(status_code=400, detail="Task description cannot be empty.")

        with self._lock:
            if self.active is not None and self.active.status in (
                "running",
                "waiting_for_approval",
                "waiting_for_user",
            ):
                raise HTTPException(
                    status_code=409,
                    detail="Another task is already running. Wait for it to finish or stop it first.",
                )

            cfg = self.get_settings()
            recovery_on = cfg["recovery_enabled"] if payload.recovery_enabled is None else bool(payload.recovery_enabled)
            mode = "full" if recovery_on else "none"
            max_steps = int(payload.max_steps or cfg["max_steps"])
            model_url = (payload.model_url or cfg["model_url"]).strip().rstrip("/")
            self.runs_root.mkdir(parents=True, exist_ok=True)
            run_dir = create_run_dir(self.runs_root)
            title = (payload.title or "").strip() or _default_title(task_text)
            session = LiveRunSession(
                run_id=run_dir.name,
                run_dir=run_dir,
                task=task_text,
                title=title,
                mode=mode,
                max_steps=max_steps,
                model_url=model_url,
            )
            session.write_meta()
            self.active = session

            def _worker_fn():
                try:
                    result = orchestrator.run(
                        task_text,
                        mode=mode,
                        max_steps=max_steps,
                        hooks=session,
                        model_url=model_url,
                        run_dir=run_dir,
                    )
                    if session.status in ("running", "waiting_for_approval", "waiting_for_user") and isinstance(result, dict):
                        session.on_complete(result)
                except Exception as exc:
                    session.on_complete({
                        "status": "error",
                        "reason": f"Agent failed unexpectedly: {exc}",
                        "final_answer": None,
                        "total_seconds": round(time.time() - session.started_ts, 1),
                    })

            self._worker = threading.Thread(target=_worker_fn, daemon=True, name=f"rerere-run-{run_dir.name}")
            self._worker.start()
            return session.to_detail()

    def list_runs(self) -> list[dict]:
        self.runs_root.mkdir(parents=True, exist_ok=True)
        items_by_id: dict[str, dict] = {}
        with self._lock:
            active_session = self.active

        for entry in self.runs_root.iterdir():
            if not entry.is_dir():
                continue
            if active_session is not None and entry.name == active_session.run_id and active_session.status in (
                "running",
                "waiting_for_approval",
                "waiting_for_user",
            ):
                items_by_id[entry.name] = active_session.to_summary()
                continue
            has_run_data = (
                (entry / "ui_meta.json").exists()
                or (entry / "result.json").exists()
                or (entry / "steps.jsonl").exists()
            )
            if not has_run_data:
                continue
            summary, _, _ = self._load_disk_run(entry)
            items_by_id[entry.name] = summary

        if active_session is not None and active_session.run_id not in items_by_id:
            items_by_id[active_session.run_id] = active_session.to_summary()

        return sorted(items_by_id.values(), key=lambda x: x["id"], reverse=True)

    def get_run(self, run_id: str) -> dict:
        active = self.active
        if active is not None and active.run_id == run_id and (
            active.status in ("running", "waiting_for_approval", "waiting_for_user")
            or not (active.run_dir / "result.json").exists()
        ):
            return active.to_detail()

        run_dir = self._safe_run_dir(run_id)
        summary, records, qa_events = self._load_disk_run(run_dir)
        return {
            **summary,
            "timeline": _build_timeline(run_id, run_dir, records, qa_events),
            "pending_approval": None,
            "pending_question": None,
        }

    def stop_run(self, run_id: str) -> dict:
        active = self.active
        if active is None or active.run_id != run_id:
            raise HTTPException(status_code=409, detail="This task is no longer running.")
        if active.status in ("completed", "failed", "stopped"):
            return active.to_detail()
        active.request_stop()
        return active.to_detail()

    def approve_run(self, run_id: str, approved: bool) -> dict:
        active = self.active
        if active is None or active.run_id != run_id:
            raise HTTPException(status_code=409, detail="No active approval request for this run.")
        active.resolve_approval(approved)
        return active.to_detail()

    def answer_run(self, run_id: str, answer: str) -> dict:
        active = self.active
        if active is None or active.run_id != run_id:
            raise HTTPException(status_code=409, detail="No active question for this run.")
        active.resolve_answer(answer)
        return active.to_detail()

    def rename_run(self, run_id: str, title: str) -> dict:
        clean_title = title.strip()
        if not clean_title:
            raise HTTPException(status_code=400, detail="Run title cannot be empty.")
        run_dir = self._safe_run_dir(run_id)
        active = self.active
        if active is not None and active.run_id == run_id:
            with active._lock:
                active.title = clean_title
                active.write_meta()
                return active.to_summary()

        meta_path = run_dir / "ui_meta.json"
        meta = {}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {}
        summary, _, _ = self._load_disk_run(run_dir)
        meta.update({
            "id": run_id,
            "title": clean_title,
            "task": meta.get("task") or summary["task"],
            "status": summary["status"],
            "mode": summary["mode"],
            "recovery_enabled": summary["recovery_enabled"],
            "max_steps": summary["max_steps"],
            "created_at": summary["created_at"],
            "duration_seconds": summary["duration_seconds"],
        })
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        summary["title"] = clean_title
        return summary

    def delete_run(self, run_id: str) -> dict:
        worker_to_join: threading.Thread | None = None
        with self._lock:
            active = self.active
            if active is not None and active.run_id == run_id and active.status in (
                "running",
                "waiting_for_approval",
                "waiting_for_user",
            ):
                raise HTTPException(status_code=409, detail="Stop the running task before deleting it.")
            if active is not None and active.run_id == run_id and self._worker is not None and self._worker.is_alive():
                worker_to_join = self._worker

        if worker_to_join is not None:
            worker_to_join.join(timeout=2.5)

        with self._lock:
            active = self.active
            if active is not None and active.run_id == run_id and active.status in (
                "running",
                "waiting_for_approval",
                "waiting_for_user",
            ):
                raise HTTPException(status_code=409, detail="Stop the running task before deleting it.")
            run_dir = self._validate_run_id_path(run_id)
            if not run_dir.exists():
                if active is not None and active.run_id == run_id:
                    self.active = None
                return {"deleted": run_id, "already_missing": True}
            if not run_dir.is_dir():
                raise HTTPException(status_code=404, detail="Run not found.")
            try:
                _remove_run_dir(run_dir)
            except Exception as err:
                raise HTTPException(
                    status_code=500,
                    detail=f"Could not delete run directory ({err}). Close any file open in it and retry.",
                ) from err
            if active is not None and active.run_id == run_id:
                self.active = None
            return {"deleted": run_id}


def check_model_connection(model_url: str) -> tuple[bool, str | None]:
    """Probe the local LM Studio /models endpoint cleanly."""
    url = model_url.rstrip("/") + "/models"
    try:
        with httpx.Client(timeout=2.0) as hc:
            resp = hc.get(url)
        if resp.status_code < 400:
            return True, None
        return False, f"Model server returned HTTP {resp.status_code}."
    except Exception:
        return False, f"Could not reach the model server at {model_url}. Make sure LM Studio is running."


def create_app(manager: RunManager | None = None, model_probe_fn=None) -> FastAPI:
    """Create the localhost-only FastAPI app with CORS restricted to the frontend origin."""
    mgr = manager or RunManager()
    probe = model_probe_fn or check_model_connection

    api = FastAPI(title="RE:RE:RE Local Agent Server")
    allowed_origins = set(FRONTEND_ORIGINS)

    @api.middleware("http")
    async def ensure_cors_on_all_responses(request, call_next):
        origin = request.headers.get("origin")
        if request.method == "OPTIONS" and origin in allowed_origins:
            from fastapi.responses import Response

            return Response(
                status_code=200,
                headers={
                    "Access-Control-Allow-Origin": origin,
                    "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type",
                    "Vary": "Origin",
                },
            )
        try:
            response = await call_next(request)
        except Exception as exc:
            from fastapi.responses import JSONResponse

            response = JSONResponse(
                status_code=500,
                content={"detail": f"Internal server error: {exc}"},
            )
        if origin in allowed_origins and "access-control-allow-origin" not in response.headers:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
        return response

    api.add_middleware(
        CORSMiddleware,
        allow_origins=list(FRONTEND_ORIGINS),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type"],
    )

    @api.get("/api/health")
    def health(model_url: str | None = Query(default=None)):
        settings = mgr.get_settings()
        target_url = (model_url or settings["model_url"]).strip().rstrip("/")
        model_ok, model_err = probe(target_url)
        active = mgr.active
        active_id = (
            active.run_id
            if active is not None and active.status in ("running", "waiting_for_approval", "waiting_for_user")
            else None
        )
        return {
            "backend_ok": True,
            "model_ok": model_ok,
            "model_url": target_url,
            "model_name": MODEL,
            "model_error": model_err,
            "active_run_id": active_id,
        }

    @api.get("/api/settings")
    def get_settings():
        return mgr.get_settings()

    @api.put("/api/settings")
    def put_settings(payload: SettingsPayload):
        return mgr.update_settings(payload)

    @api.get("/api/runs")
    def list_runs():
        return {"runs": mgr.list_runs()}

    @api.post("/api/runs", status_code=201)
    def create_run(payload: CreateRunPayload):
        return mgr.start_run(payload)

    @api.get("/api/runs/{run_id}")
    def get_run(run_id: str):
        return mgr.get_run(run_id)

    @api.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str):
        return mgr.stop_run(run_id)

    @api.post("/api/runs/{run_id}/approval")
    def approve_run(run_id: str, payload: ApprovalPayload):
        return mgr.approve_run(run_id, payload.approved)

    @api.post("/api/runs/{run_id}/answer")
    def answer_run(run_id: str, payload: AnswerPayload):
        return mgr.answer_run(run_id, payload.answer)

    @api.patch("/api/runs/{run_id}")
    def rename_run(run_id: str, payload: RenameRunPayload):
        return mgr.rename_run(run_id, payload.title)

    @api.delete("/api/runs/{run_id}")
    def delete_run(run_id: str):
        return mgr.delete_run(run_id)

    @api.get("/api/runs/{run_id}/screenshots/{filename}")
    def get_screenshot(run_id: str, filename: str):
        if not _SCREENSHOT_RE.match(filename):
            raise HTTPException(status_code=400, detail="Invalid screenshot filename.")
        run_dir = mgr._safe_run_dir(run_id)
        file_path = (run_dir / filename).resolve()
        if run_dir.resolve() not in file_path.parents or not file_path.is_file():
            raise HTTPException(status_code=404, detail="Screenshot not found.")
        return FileResponse(file_path, media_type="image/jpeg")

    return api


app = create_app()


def serve(host: str = BACKEND_HOST, port: int = BACKEND_PORT) -> None:
    """Start the FastAPI backend bound strictly to localhost."""
    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    serve()
