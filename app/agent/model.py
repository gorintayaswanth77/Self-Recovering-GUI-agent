"""LM Studio VLM client communication, inference fallbacks, error inspection, and tool-call parsing."""
import json
import re

from openai import BadRequestError, OpenAI

from app.agent.observations import observe
from app.agent.prompts import _clone_messages, _extract_task_header, _payload_signature, fallback_plan, trim
from app.config import (
    KEEP_IMAGES,
    LM_STUDIO_API_KEY,
    LM_STUDIO_BASE_URL,
    LM_STUDIO_TIMEOUT,
    MODEL,
    SYSTEM,
)

client = OpenAI(base_url=LM_STUDIO_BASE_URL, api_key=LM_STUDIO_API_KEY, timeout=LM_STUDIO_TIMEOUT)


def _resolve_client(model_url: str | None = None):
    """Use the shared module client unless a custom base URL is requested."""
    if not model_url or model_url.rstrip("/") == LM_STUDIO_BASE_URL.rstrip("/"):
        return client
    return OpenAI(base_url=model_url, api_key=LM_STUDIO_API_KEY, timeout=LM_STUDIO_TIMEOUT)


class InferenceError(RuntimeError):
    """Raised when primary and fallback VLM inference requests fail cleanly."""

    def __init__(self, message: str, details: dict):
        super().__init__(message)
        self.details = details


def _inspect_api_error(err: Exception, msgs: list[dict], max_tokens: int) -> dict:
    """Extract and classify HTTP 400 / API error details without leaking base64 payloads."""
    status_code = getattr(err, "status_code", None)
    body = getattr(err, "body", None)
    resp = getattr(err, "response", None)
    resp_text = ""
    if resp is not None:
        try:
            resp_text = (resp.text or "")[:1000]
        except Exception:
            resp_text = ""
    raw_detail = resp_text or (json.dumps(body) if isinstance(body, (dict, list)) else str(body or "")) or str(err)
    lower = raw_detail.lower()
    if any(k in lower for k in ("context", "n_ctx", "too long", "exceed", "n_keep")):
        cause = "context_size"
    elif any(k in lower for k in ("max_tokens", "token limit")):
        cause = "token_limits"
    elif any(k in lower for k in ("image", "base64", "multimodal", "mmproj", "vision")):
        cause = "image_payload"
    elif any(k in lower for k in ("role", "alternat", "template", "invalid", "messages", "json")):
        cause = "request_formatting"
    else:
        cause = "api_constraint"
    img_count = sum(
        1
        for m in msgs
        if m.get("role") == "user" and isinstance(m.get("content"), list)
        and any(c.get("type") == "image_url" for c in m["content"])
    )
    return {
        "status_code": status_code,
        "cause": cause,
        "detail": raw_detail[:500],
        "message_count": len(msgs),
        "image_count": img_count,
        "max_tokens": max_tokens,
    }


def ask_model(history, usage_out=None, max_tokens=256, stop=None, model_url=None):
    """Call the VLM with a concise 256-token budget and deduplicated BadRequestError fallbacks."""
    active_client = _resolve_client(model_url)

    def _call(msgs, limit):
        kwargs = {"model": MODEL, "temperature": 0, "max_tokens": limit, "messages": [{"role": "system", "content": SYSTEM}] + msgs}
        if stop:
            kwargs["stop"] = stop
        return active_client.chat.completions.create(**kwargs)

    primary = _clone_messages(history, keep_last_images=KEEP_IMAGES)
    candidates = [("primary", primary, max_tokens)]

    # Build strictly smaller/safer fallbacks used only if primary returns BadRequestError.
    latest_user = next((m for m in reversed(history) if m.get("role") == "user"), None)
    if len(history) > 3:
        tail = [history[0]] + history[-3:] if history[-3].get("role") == "assistant" else [history[0]] + history[-2:]
        candidates.append(("compact_tail", _clone_messages(tail, keep_last_images=1), min(max_tokens, 256)))
    if latest_user is not None:
        task_hdr = _extract_task_header(history)
        min_user = _clone_messages([latest_user], keep_last_images=1)
        if task_hdr and min_user and isinstance(min_user[0]["content"], list):
            if not any(task_hdr[:40] in str(c.get("text", "")) for c in min_user[0]["content"] if c.get("type") == "text"):
                min_user[0]["content"].insert(0, {"type": "text", "text": f"Task: {task_hdr}\n"})
        candidates.append(("single_turn_image", min_user, min(max_tokens, 192)))
        candidates.append(("single_turn_text_only", _clone_messages(min_user, keep_last_images=0), min(max_tokens, 192)))

    tried_sigs: set[tuple] = set()
    attempt_errors: list[dict] = []
    reply = None
    active_msgs = primary

    for label, cand_msgs, cand_limit in candidates:
        sig = _payload_signature(cand_msgs, cand_limit)
        if sig in tried_sigs:
            continue
        tried_sigs.add(sig)
        try:
            reply = _call(cand_msgs, cand_limit)
            active_msgs = cand_msgs
            break
        except BadRequestError as err:
            info = _inspect_api_error(err, cand_msgs, cand_limit)
            info["tier"] = label
            attempt_errors.append(info)
            print(
                f"[VLM ERROR {info['status_code'] or 400}] tier={label} cause={info['cause']} "
                f"msgs={info['message_count']} imgs={info['image_count']} detail={info['detail'][:160]}"
            )

    if reply is None:
        last_err = attempt_errors[-1] if attempt_errors else {"status_code": 400, "cause": "api_constraint", "detail": "BadRequestError"}
        summary = f"HTTP {last_err.get('status_code') or 400} ({last_err.get('cause')}): {last_err.get('detail')}"
        raise InferenceError(
            summary,
            {
                "status_code": last_err.get("status_code") or 400,
                "cause": last_err.get("cause"),
                "detail": last_err.get("detail"),
                "attempts": attempt_errors,
            },
        )

    # If a valid long reply (e.g., terminate answer) truncated at 256 tokens, retry once with 768 on active_msgs.
    choice = reply.choices[0]
    if getattr(choice, "finish_reason", None) == "length" and max_tokens < 768:
        try:
            reply = _call(active_msgs, 768)
            choice = reply.choices[0]
        except BadRequestError as err:
            info = _inspect_api_error(err, active_msgs, 768)
            print(f"[VLM ERROR {info['status_code'] or 400}] tier=length_retry cause={info['cause']} detail={info['detail'][:160]}")

    content = choice.message.content or ""
    if stop and "</tool_call>" in stop and "<tool_call>" in content and "</tool_call>" not in content:
        content += "\n</tool_call>"
    if usage_out is not None and getattr(reply, "usage", None) is not None:
        usage_out["prompt_tokens"] = getattr(reply.usage, "prompt_tokens", None)
        usage_out["completion_tokens"] = getattr(reply.usage, "completion_tokens", None)
    return content


def ask_text(prompt, facts=None, failures=None, failure_category=None, task="", failed_action=None, action_meta=None, model_url=None):
    """Text-only model call for Level 2 replanning."""
    active_client = _resolve_client(model_url)
    try:
        reply = active_client.chat.completions.create(
            model=MODEL, temperature=0, max_tokens=192, stop=["<tool_call>"],
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a concise web navigation planner. "
                        "Reply ONLY with a short 3-step numbered plan in plain English. "
                        "Never output <tool_call> or JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": "Task: Find price of item X\nRecent failures:\n- step 3: invalid_action: Ctrl+F\nWrite a short 3-step plan.",
                },
                {
                    "role": "assistant",
                    "content": (
                        "1. Abandon the failing shortcut and do not repeat Ctrl+F. "
                        "2. Inspect visible content with read_page_answer_question or click a specific relevant link. "
                        "3. Verify the answer against the task and terminate once complete."
                    ),
                },
                {"role": "user", "content": prompt},
            ])
        raw = reply.choices[0].message.content or ""
        text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
        text = re.sub(r"<tool_call>.*", "", text, flags=re.S).strip()
        if len(text) >= 15:
            return text
    except Exception as err:
        print(f"[REPLAN TEXT ERROR] falling back to deterministic plan: {err}")
    return fallback_plan(
        facts or [],
        failures or [],
        failure_category=failure_category,
        task=task,
        failed_action=failed_action,
        action_meta=action_meta,
    )


def force_final_answer(history, page, facts, model_url=None):
    """Force a final answer when MAX_STEPS is reached without terminate."""
    facts_note = (" Memorised facts: " + "; ".join(facts)) if facts else ""
    prompt = (
        "You have reached the maximum step limit. Do not browse anymore. "
        "Provide your best final answer now using terminate or plain text." + facts_note
    )
    history.append(observe(page, prompt))
    trim(history)
    reply = ask_model(history, max_tokens=512, model_url=model_url)
    try:
        action = parse(reply)
        if action.get("action") == "terminate":
            return action.get("answer") or reply.strip()
    except Exception:
        pass
    return reply.strip()


def parse_actions(reply):
    """Extract 1..3 <tool_call> actions from a model reply."""
    matches = re.findall(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", reply, re.S)
    if not matches:
        raise ValueError("no tool call in reply")
    return [json.loads(m)["arguments"] for m in matches[:3]]


def parse(reply):
    return parse_actions(reply)[0]
