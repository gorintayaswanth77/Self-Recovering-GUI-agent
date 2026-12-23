"""Run directory creation, step JSONL logging, and result.json serialization."""
import json
from pathlib import Path
import re
import time

from app.config import CONTINUE, RUNS_DIR_NAME

_SENSITIVE_FIELD_RE = re.compile(
    r"(password|passwd|passcode|pin\b|secret|cvv|cvc|token|api[_\s-]*key|ssn|credential|credit\s*card|otp)",
    re.I,
)


def is_sensitive_field_hint(text: str | None) -> bool:
    """Return True when a field label or user prompt refers to credentials or secrets."""
    return bool(text and _SENSITIVE_FIELD_RE.search(str(text)))


def redact_secrets_in_text(text: str | None, secrets: set[str] | list[str] | None = None) -> str | None:
    """Scrub tracked secret values and common inline secret assignments from text."""
    if text is None:
        return None
    out = str(text)
    if secrets:
        for secret in sorted({s for s in secrets if isinstance(s, str) and len(s) >= 2}, key=len, reverse=True):
            if secret in out:
                out = out.replace(secret, "[REDACTED]")
    out = re.sub(
        r'(["\']?(?:password|passwd|passcode|secret|token|api_key|cvv)["\']?\s*[:=]\s*["\'])([^"\']+)(["\'])',
        r"\1[REDACTED]\3",
        out,
        flags=re.I,
    )
    return out


def sanitize_action_for_logs(action: dict | None, secrets: set[str] | None = None, redact_type: bool = False) -> dict | None:
    """Return a copy of an action dict with sensitive typed text replaced by [REDACTED]."""
    if not isinstance(action, dict):
        return action
    copied = dict(action)
    if copied.get("action") == "type" and isinstance(copied.get("text"), str):
        if redact_type or (secrets and copied["text"] in secrets):
            copied["text"] = "[REDACTED]"
        else:
            copied["text"] = redact_secrets_in_text(copied["text"], secrets)
    for k, v in list(copied.items()):
        if isinstance(v, str) and k != "text":
            copied[k] = redact_secrets_in_text(v, secrets)
    return copied


def sanitize_record_for_persistence(record: dict, secrets: set[str] | None = None, redact_type: bool = False) -> dict:
    """Redact sensitive text fields across a step log record before saving or returning."""
    clean = dict(record)
    clean["action"] = sanitize_action_for_logs(clean.get("action"), secrets, redact_type=redact_type)
    if isinstance(clean.get("actions"), list):
        clean["actions"] = [sanitize_action_for_logs(a, secrets, redact_type=redact_type) for a in clean["actions"]]
    if isinstance(clean.get("failed_action"), dict):
        clean["failed_action"] = sanitize_action_for_logs(clean["failed_action"], secrets, redact_type=False)
    for key in ("reply", "hint", "failure_reason", "verification_reason", "block_reason", "error", "last_action_feedback"):
        if isinstance(clean.get(key), str):
            clean[key] = redact_secrets_in_text(clean[key], secrets)
    if isinstance(clean.get("action_metas"), list):
        sanitized_metas = []
        for item in clean["action_metas"]:
            if isinstance(item, dict):
                copy_item = dict(item)
                copy_item["action"] = sanitize_action_for_logs(copy_item.get("action"), secrets, redact_type=redact_type)
                sanitized_metas.append(copy_item)
            else:
                sanitized_metas.append(item)
        clean["action_metas"] = sanitized_metas
    return clean


def create_run_dir(runs_root: str | Path = RUNS_DIR_NAME) -> Path:
    """Create a collision-safe timestamped run directory under runs_root."""
    base_ts = time.strftime("%Y%m%d-%H%M%S")
    root = Path(runs_root)
    out = root / base_ts
    suffix = 1
    while out.exists():
        out = root / f"{base_ts}-{suffix}"
        suffix += 1
    out.mkdir(parents=True)
    return out


def save_step_screenshot(out: Path, step: int, image_bytes: bytes, suffix: str = "") -> None:
    """Write a step JPEG screenshot (pre-step or optional post-step snapshot)."""
    name = f"step_{step:02}{suffix}.jpg"
    (out / name).write_bytes(image_bytes)


def new_step_record(step: int, mode: str, url: str, usage: dict, timings: dict[str, float]) -> dict:
    """Construct the initial step log dictionary preserving exact schema and defaults."""
    return {
        "step": step,
        "mode": mode,
        "action": None,
        "actions": [],
        "blocked": False,
        "block_reason": None,
        "url": url,
        "after_url": url,
        "reply": None,
        "seconds": None,
        "error": None,
        "flags": [],
        "failure_flags": [],
        "scroll_before": None,
        "scroll_after": None,
        "scroll_delta": None,
        "scroll_moved": None,
        "at_scroll_edge": None,
        "scroll_streak": None,
        "page_health": {"http_status": None, "page_error": None},
        "controller_level": CONTINUE,
        "hint": None,
        "diff_score": None,
        "failure_category": None,
        "failure_reason": None,
        "failed_action": None,
        "recovery_strategy": None,
        "original_failure": [],
        "verification_status": None,
        "verification_reason": None,
        "browser_recovery_status": None,
        "task_progress_status": None,
        "escalation_decision": "CONTINUE",
        "injected_failure": None,
        "usage": usage,
        "timings_ms": timings,
    }


def append_step_record(out: Path, record: dict) -> None:
    """Append one serialized step record to steps.jsonl."""
    with open(out / "steps.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def build_run_result(
    *,
    status: str,
    stop_reason: str | None,
    final_answer: str | None,
    failed_step: int | None,
    error_details: dict | None,
    mode: str,
    task: str,
    total_steps: int,
    model_calls: int,
    gui_actions: int,
    restarts: int,
    replans: int,
    total_seconds: float,
    injected_failures_log: list[dict],
    profile_totals: dict[str, float],
) -> dict:
    """Build the run-level result dictionary matching result.json schema."""
    return {
        "status": status,
        "reason": stop_reason,
        "final_answer": final_answer,
        "failed_step": failed_step,
        "error_details": error_details,
        "mode": mode,
        "task": task,
        "total_steps": total_steps,
        "model_calls": model_calls,
        "gui_actions": gui_actions,
        "restarts": restarts,
        "replans": replans,
        "total_seconds": total_seconds,
        "injected_failures": injected_failures_log,
        "profile_ms": {k: round(v, 2) for k, v in profile_totals.items()},
    }


def write_run_result(out: Path, result: dict) -> None:
    """Persist result.json into the run output directory."""
    with open(out / "result.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
