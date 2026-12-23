"""Prompt construction, history trimming, and recovery replan/restart message helpers."""
from app.agent.observations import _format_control_inventory, format_action_feedback
from app.config import KEEP_IMAGES
from app.recovery.diagnoser import _infer_failed_action_context


def trim(history):
    """Keep only the newest screenshots; always keep the text."""
    seen = 0
    for msg in reversed(history):
        if msg["role"] == "user":
            seen += 1
            if seen > KEEP_IMAGES:
                msg["content"] = [c for c in msg["content"] if c["type"] == "text"]


def _clone_messages(msgs: list[dict], keep_last_images: int = KEEP_IMAGES) -> list[dict]:
    """Return a clean, alternating copy of messages keeping only the newest user screenshots."""
    copied = []
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):
            new_content = [dict(c) for c in content]
        else:
            new_content = content
        copied.append({"role": m.get("role", "user"), "content": new_content})

    # Ensure leading user role and strict user/assistant alternation for strict Jinja templates.
    while copied and copied[0]["role"] != "user":
        copied.pop(0)
    normalized: list[dict] = []
    for msg in copied:
        if normalized and normalized[-1]["role"] == msg["role"]:
            prev = normalized[-1]
            if isinstance(prev["content"], list) and isinstance(msg["content"], list):
                prev["content"] = [c for c in prev["content"] if c.get("type") == "text"] + msg["content"]
            elif isinstance(prev["content"], str) and isinstance(msg["content"], str):
                prev["content"] = prev["content"] + "\n" + msg["content"]
            else:
                normalized[-1] = msg
        else:
            normalized.append(msg)

    seen_user = 0
    for msg in reversed(normalized):
        if msg["role"] == "user":
            seen_user += 1
            if seen_user > keep_last_images and isinstance(msg["content"], list):
                msg["content"] = [c for c in msg["content"] if c["type"] == "text"]
    return normalized


def _payload_signature(msgs: list[dict], limit: int) -> tuple:
    """Compact structural signature used to avoid retrying the exact same failing payload."""
    parts = []
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):
            txt_len = sum(len(str(c.get("text", ""))) for c in content if c.get("type") == "text")
            imgs = sum(1 for c in content if c.get("type") == "image_url")
            parts.append((m.get("role"), txt_len, imgs))
        else:
            parts.append((m.get("role"), len(str(content or "")), 0))
    return (tuple(parts), limit)


def _extract_task_header(history: list[dict]) -> str:
    """Extract short original task text from history[0] when constructing minimal fallbacks."""
    if not history:
        return ""
    c = history[0].get("content")
    if isinstance(c, list):
        txt = " ".join(str(x.get("text", "")) for x in c if x.get("type") == "text")
    else:
        txt = str(c or "")
    return txt.strip().splitlines()[0][:300]


def build_replan_prompt(
    task: str,
    facts: list[str],
    failures: list[str],
    failure_category: str | None = None,
    failed_action: dict | None = None,
    action_meta: dict | None = None,
    failed_coords: list[list[int]] | None = None,
    current_url: str | None = None,
) -> str:
    """Build a text-only prompt asking the model for an action- and failure-specific recovery plan."""
    facts_block = "\n".join(f"- {f}" for f in facts) if facts else "- None yet"
    failures_block = "\n".join(f"- {f}" for f in failures[-5:]) if failures else "- None"
    info = _infer_failed_action_context(failed_action, failures, failure_category, action_meta=action_meta)
    focus_obs = format_action_feedback(failed_action, action_meta)
    focus_line = f"{focus_obs}\n" if focus_obs else ""
    url_line = f"Current URL: {current_url}\n" if current_url else ""
    inv_line = ""
    if not focus_line and isinstance(action_meta, dict) and not action_meta.get("scrollable_container"):
        inv = _format_control_inventory(action_meta, failed_coords=None)
        if inv:
            inv_line = f"{inv}\n"
    banned_line = (
        f"Failed coordinates on this view (do NOT click again): {', '.join(str(c) for c in failed_coords[-5:])}\n"
        if failed_coords
        else ""
    )
    return (
        f"Task: {task}\n\n"
        f"{url_line}"
        f"Failure category: {failure_category or 'general'}\n"
        f"Failed action: {info['action_label']}\n"
        f"{focus_line}"
        f"{inv_line}"
        f"{banned_line}"
        f"Memorised facts so far:\n{facts_block}\n\n"
        f"Recent issues (with reasons):\n{failures_block}\n\n"
        f"Recovery guidance ({info['kind']}): {info['directive']}\n"
        "Write a short new 3-step plan to complete the remaining task steps from the current page state. "
        "Preserve the original task objective and completed progress, and use valid page interactions (no unsupported browser shortcuts)."
    )


def fallback_plan(
    facts: list[str],
    failures: list[str],
    failure_category: str | None = None,
    task: str = "",
    failed_action: dict | None = None,
    action_meta: dict | None = None,
) -> str:
    """Deterministic recovery plan tailored to the actual failed action and reason."""
    joined = " ".join(failures[-3:])
    last_failure = failures[-1] if failures else "previous action made no progress"
    info = _infer_failed_action_context(failed_action, failures, failure_category, action_meta=action_meta)
    if "unchanged_screen" in joined and info["kind"] == "general":
        step2 = "Click directly on a visible link, input field, or control rather than repeating the ineffective action."
    else:
        step2 = info["fallback_step"]
    steps = [
        f"1. Adjust away from the stalled step ({info['action_name']}: {last_failure}) while preserving completed progress.",
        f"2. {step2}",
    ]
    if facts:
        steps.append(
            f"3. Preserve your task goal{f' ({task})' if task else ''} and memorised facts ({'; '.join(facts[-3:])}), then call terminate once verified."
        )
    else:
        steps.append(
            f"3. Preserve your task goal{f' ({task})' if task else ''}, reassess the screen, gather only what is still needed, and call terminate once ready."
        )
    return " ".join(steps)


def build_replan_override(
    task: str,
    plan: str,
    facts: list[str],
    failures: list[str],
    failure_category: str | None = None,
    budget_hint: str | None = None,
    failed_action: dict | None = None,
    failure_reason: str | None = None,
    action_meta: dict | None = None,
    failed_coords: list[list[int]] | None = None,
    current_url: str | None = None,
) -> str:
    """Build a prominent action-aware recovery override directive injected into the next VLM request."""
    last_failure = failures[-1] if failures else (failure_reason or "repeated failure detected")
    facts_line = "; ".join(facts[-4:]) if facts else "None yet"
    info = _infer_failed_action_context(
        failed_action, failures, failure_category, failure_reason, action_meta=action_meta
    )
    focus_obs = format_action_feedback(failed_action, action_meta)
    inv_line = (
        _format_control_inventory(action_meta, failed_coords=None)
        if (not focus_obs and isinstance(action_meta, dict) and not action_meta.get("scrollable_container"))
        else ""
    )
    parts = [
        "RECOVERY OVERRIDE (REPLAN):",
        *( [f"Current URL: {current_url}"] if current_url else [] ),
        f"Failed action: {info['action_label']}",
        f"Failure category: {failure_category or 'general'}",
        f"Why recovery triggered: {failure_reason or last_failure}",
    ]
    if focus_obs:
        parts.append(focus_obs)
    elif inv_line:
        parts.append(inv_line)
    if failed_coords:
        parts.append("Failed coordinates on this view (do NOT click again): " + ", ".join(str(c) for c in failed_coords[-5:]))
    parts.extend([
        info["directive"],
        f"New plan:\n{plan}",
        f"Original task (must still be completed): {task}",
        f"Memorised facts so far: {facts_line}",
    ])
    if budget_hint:
        parts.append(budget_hint)
    return "\n".join(parts)


def compact_history_for_replan(
    history: list[dict],
    failures: list[str],
    completed_actions: list[str] | None = None,
    state_summary: list[str] | None = None,
) -> list[dict]:
    """Compact bulky image history on REPLAN while preserving task context and confirmed control state."""
    if len(history) <= 2:
        return history
    progress_items: list[str] = [str(x).strip() for x in (completed_actions or []) if str(x).strip()]
    if not progress_items:
        for msg in history[1:]:
            if msg.get("role") == "assistant":
                raw = str(msg.get("content") or "")
                for act_tag in ('"action": "visit_url"', '"action": "type"', '"action": "pause_and_memorize_fact"'):
                    if act_tag in raw:
                        if "visit_url" in act_tag and '"url":' in raw:
                            progress_items.append("navigated to target URL")
                        elif "pause_and_memorize_fact" in act_tag:
                            progress_items.append("recorded fact")
    deduped: list[str] = []
    for item in progress_items:
        if item not in deduped:
            deduped.append(item)
    parts: list[str] = []
    if deduped:
        parts.append(f"Completed progress so far: {'; '.join(deduped[-6:])}.")
    state_lines = [str(x).strip() for x in (state_summary or []) if str(x).strip()]
    if state_lines:
        parts.append("Confirmed interaction state:\n" + "\n".join(state_lines))
    parts.append("Continuing from the current page state with the updated recovery plan.")
    return [
        history[0],
        {
            "role": "assistant",
            "content": "\n".join(parts),
        },
    ]


def build_restart_note(
    task: str,
    facts: list[str],
    failures: list[str],
    failure_category: str | None = None,
    restart_url: str | None = None,
    restore_error: str | None = None,
) -> str:
    """Build the fresh start message after Level 3 RESTART."""
    facts_block = "\n".join(f"- {f}" for f in facts) if facts else "- None yet"
    failures_block = "\n".join(f"- {f}" for f in failures[-8:]) if failures else "- None"
    last_failure = failures[-1] if failures else "previous steps stalled without progress"
    cat_note = f" ({failure_category})" if failure_category else ""
    dest_note = f" at {restart_url}" if restart_url else " back to the start page"
    restore_warn = f"\nNotice: navigating to the target destination failed ({restore_error}); reassess the current view." if restore_error else ""
    return (
        "FRESH BROWSER SESSION (RESTARTED):\n"
        f"The browser was restarted{cat_note}{dest_note} because earlier attempts failed to recover: {last_failure}.\n"
        "You are now in a fresh browser session with clean history. Any prior authentication, form inputs, or cart/filter state did NOT survive this restart."
        f"{restore_warn}\n\n"
        f"Original task objective:\n{task}\n\n"
        "What already failed (do NOT blindly repeat that failed approach):\n"
        f"{failures_block}\n\n"
        f"Memorised facts so far:\n{facts_block}\n\n"
        "Reassess the current page screenshot and choose an appropriate next action toward the task objective."
    )
