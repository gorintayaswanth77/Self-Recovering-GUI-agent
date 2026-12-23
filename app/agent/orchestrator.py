"""Main execution loop and coordination between browser, VLM, and Fara-Restore."""
import re
import time
from urllib.parse import urlparse

from openai import BadRequestError
from playwright.sync_api import sync_playwright

from app.agent.actions import (
    _is_page_nav_key_action,
    _is_select_key_action,
    _is_tab_key_action,
    act,
    can_chain_action,
)
from app.agent.browser import (
    _extract_task_start_url,
    _recover_live_page,
    attach_nav_listener,
    settle_after,
)
from app.agent.model import (
    InferenceError,
    _inspect_api_error,
    ask_model,
    ask_text,
    force_final_answer,
    parse_actions,
)
from app.agent.observations import (
    _collect_live_selects,
    _collect_termination_page_state,
    _collect_visible_controls,
    _compute_scroll_meta,
    _inspect_click_focus,
    _inspect_scrollbar_target,
    _scroll_axis_details,
    _summarize_completed_step,
    format_action_feedback,
    observe,
)
from app.agent.prompts import (
    build_replan_override,
    build_replan_prompt,
    build_restart_note,
    compact_history_for_replan,
    trim,
)
from app.agent.screenshots import capture_screenshot, screenshot_diff
from app.config import (
    CLICK_ACTIONS,
    CONTINUE,
    HEIGHT,
    MAX_STEPS,
    REPLAN,
    RESTART,
    RETRY,
    START_URL,
    STOP,
    WIDTH,
)
from app.evaluation.fault_injection import FaultInjector
from app.evaluation.metrics import (
    accumulate_step_timings,
    build_injected_failure_log_entry,
    new_profile_totals,
    new_step_timings,
)
from app.evaluation.results import (
    append_step_record,
    build_run_result,
    create_run_dir,
    is_sensitive_field_hint,
    new_step_record,
    redact_secrets_in_text,
    sanitize_record_for_persistence,
    save_step_screenshot,
    write_run_result,
)
from app.recovery.controller import Controller
from app.recovery.interaction_ledger import InteractionLedger
from app.recovery.monitor import Monitor, validate_action
from app.recovery.verification import check_termination_readiness


_RISKY_LABEL_RE = re.compile(
    r"\b(pay|pay now|purchase|place order|complete order|checkout|buy now|confirm order|send|delete|remove account|submit)\b",
    re.I,
)
_SAFE_CONTROL_RE = re.compile(r"\b(login|log in|sign in|search|filter|sort|add to cart|view cart|next|back|cancel)\b", re.I)


def _describe_risky_action(page, act_item: dict, pre_ctrl_text: str | None = None) -> str | None:
    """Return a concise description when an action is about to pay, send, delete, or submit."""
    name = (act_item or {}).get("action", "")
    url = ""
    try:
        url = page.url or ""
    except Exception:
        url = ""
    label = (pre_ctrl_text or "").strip()
    if name in CLICK_ACTIONS:
        if label and _RISKY_LABEL_RE.search(label) and not _SAFE_CONTROL_RE.search(label):
            return f"The agent wants to click '{label}' ({url[:80]})."
        return None
    if name == "key":
        keys = {str(k).lower() for k in (act_item.get("keys") or [])}
        if "enter" in keys:
            try:
                focused_submit = page.evaluate("""() => {
                    const el = document.activeElement;
                    if (!el) return "";
                    const form = el.form || (el.closest ? el.closest("form") : null);
                    const tag = el.tagName || "";
                    const txt = (el.value || el.textContent || el.getAttribute("aria-label") || "").trim();
                    if (tag === "BUTTON" || (tag === "INPUT" && ["submit", "button"].includes(String(el.type || "").toLowerCase()))) {
                        return txt;
                    }
                    if (form) {
                        const btn = form.querySelector("button[type='submit'], input[type='submit'], button:not([type='button'])");
                        if (btn) return (btn.value || btn.textContent || btn.getAttribute("aria-label") || "Submit").trim();
                    }
                    return "";
                }""")
            except Exception:
                focused_submit = ""
            if focused_submit and _RISKY_LABEL_RE.search(focused_submit) and not _SAFE_CONTROL_RE.search(focused_submit):
                return f"The agent wants to submit using '{focused_submit[:60]}' ({url[:80]})."
    return None


def _phase_for_action(act_item: dict | None) -> str:
    """Map an agent action to a short user-facing status update."""
    name = (act_item or {}).get("action", "")
    if name in ("visit_url", "web_search", "history_back"):
        return "Navigating to the website"
    if name in ("scroll", "hscroll"):
        return "Scrolling through the page"
    if name == "type":
        return "Typing into the form"
    if name in CLICK_ACTIONS:
        return "Interacting with the page"
    if name == "read_page_answer_question":
        return "Reading page content"
    if name == "pause_and_memorize_fact":
        return "Noting down what was found"
    if name == "ask_user_question":
        return "Waiting for your answer"
    if name == "terminate":
        return "Finishing task"
    return "Working in the browser"


def run(task, mode="full", max_steps=MAX_STEPS, fault_config=None, hooks=None, model_url=None, run_dir=None):
    """Run the screenshot -> VLM -> action -> browser loop with Fara-Restore recovery."""
    from pathlib import Path
    out = Path(run_dir) if run_dir is not None else create_run_dir()
    if hooks is not None and hasattr(hooks, "on_run_dir"):
        hooks.on_run_dir(str(out))
    if hooks is not None and hasattr(hooks, "on_phase"):
        hooks.on_phase("Starting browser")
    run_start = time.time()
    monitor = Monitor()
    controller = Controller(mode=mode)
    ledger = InteractionLedger()
    fault_injector = FaultInjector(fault_config) if fault_config else None
    injected_failures_log = []
    secret_values: set[str] = set()
    memorized_facts = []
    failed_history = []
    completed_actions = []
    state_history = []
    task_start_url = _extract_task_start_url(task)
    restart_target_url = task_start_url or START_URL
    visited_urls = [START_URL]
    read_page_used = False
    terminate_rejections = 0
    last_scroll_y = 0
    restarts = 0
    replans = 0
    total_steps = 0
    model_calls = 0
    gui_actions = 0
    profile_totals = new_profile_totals()
    status = "budget"
    stop_reason = None
    final_answer = None
    failed_step = None
    error_details = None

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        try:
            page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
            nav_state = {"status": None, "url": None, "xhr_error": None, "xhr_step": 0}
            tracked_pages = set()
            current_step_ref = {"step": 0}

            attach_nav_listener(page, nav_state, current_step_ref, tracked_pages)
            if hooks is not None and hasattr(hooks, "on_phase"):
                hooks.on_phase("Navigating to the website")
            page.goto(START_URL, wait_until="domcontentloaded", timeout=15000)
            t0 = time.perf_counter()
            prev_bytes = capture_screenshot(page)
            profile_totals["capture_ms"] += (time.perf_counter() - t0) * 1000
            history = [observe(page, task, image_bytes=prev_bytes, stats=profile_totals)]

            for step in range(1, max_steps + 1):
                if hooks is not None and getattr(hooks, "is_stopped", lambda: False)():
                    status = "stopped"
                    stop_reason = getattr(hooks, "stop_reason", None) or "Stopped by user."
                    break
                total_steps = step
                current_step_ref["step"] = step
                nav_state["xhr_error"] = None
                timings = new_step_timings()
                usage = {}

                before_bytes = prev_bytes
                save_step_screenshot(out, step, before_bytes)

                start = time.time()
                t0 = time.perf_counter()
                trim(history)
                timings["preprocess_ms"] += (time.perf_counter() - t0) * 1000

                if hooks is not None and hasattr(hooks, "on_phase"):
                    hooks.on_phase("Planning next step")
                t0 = time.perf_counter()
                try:
                    reply = ask_model(history, usage_out=usage, model_url=model_url) if model_url else ask_model(history, usage_out=usage)
                except (InferenceError, BadRequestError) as inf_err:
                    timings["vlm_ms"] = (time.perf_counter() - t0) * 1000
                    profile_totals["vlm_ms"] += timings["vlm_ms"]
                    status = "error"
                    failed_step = step
                    if isinstance(inf_err, InferenceError):
                        error_details = inf_err.details
                    else:
                        error_details = _inspect_api_error(inf_err, history, 256)
                    stop_reason = f"VLM inference failed at step {step}: {inf_err}"
                    print(f"[{step}] INFERENCE ERROR: {stop_reason}")
                    break
                timings["vlm_ms"] = (time.perf_counter() - t0) * 1000
                model_calls += 1

                if hooks is not None and getattr(hooks, "is_stopped", lambda: False)():
                    status = "stopped"
                    stop_reason = getattr(hooks, "stop_reason", None) or "Stopped by user."
                    break

                history.append({"role": "assistant", "content": reply})
                record = new_step_record(step, mode, page.url, usage, timings)
                record["reply"] = reply
                record["seconds"] = round(time.time() - start, 1)
                note, done = None, False
                action_meta = {}
                step_metas = []
                step_executed = False
                step_had_sensitive = False
                try:
                    actions = parse_actions(reply)
                    action = actions[0]
                    record["action"] = action
                    print(f"[{step}] {record['seconds']}s {action}")
                    notes = []
                    prev_meta_for_chain = {}
                    for idx, act_item in enumerate(actions):
                        if hooks is not None and getattr(hooks, "is_stopped", lambda: False)():
                            status = "stopped"
                            stop_reason = getattr(hooks, "stop_reason", None) or "Stopped by user."
                            done = True
                            break
                        if idx > 0:
                            cur_page, br_ok = _recover_live_page(browser, page)
                            if not br_ok or cur_page is None:
                                break
                            cur_pages = len(getattr(getattr(cur_page, "context", None), "pages", [cur_page]))
                            if (
                                actions[idx - 1]["action"] in CLICK_ACTIONS
                                and act_item["action"] == "type"
                                and not prev_meta_for_chain
                                and cur_page.url == prev_act_url
                            ):
                                prev_meta_for_chain = _inspect_click_focus(cur_page, actions[idx - 1])
                                if step_metas:
                                    step_metas[-1]["meta"] = dict(prev_meta_for_chain)
                            if not can_chain_action(
                                actions[idx - 1], act_item,
                                prev_act_url, cur_page.url,
                                prev_pages, cur_pages, note,
                                prev_meta=prev_meta_for_chain,
                            ):
                                break
                            page = cur_page
                            attach_nav_listener(page, nav_state, current_step_ref, tracked_pages)
                            record["action"] = act_item
                            print(f"[{step}.{idx+1}] batch {act_item}")
                        record["actions"].append(act_item)
                        if act_item["action"] == "terminate":
                            term_page_state = (
                                _collect_termination_page_state(page)
                                if mode != "none"
                                else None
                            )
                            term_ok, term_reason = (
                                check_termination_readiness(
                                    task=task,
                                    answer=act_item.get("answer"),
                                    current_url=page.url,
                                    start_url=START_URL,
                                    state_history=state_history,
                                    visited_urls=visited_urls,
                                    ledger=ledger,
                                    read_page_used=read_page_used,
                                    page_state=term_page_state,
                                )
                                if mode != "none"
                                else (True, None)
                            )
                            if not term_ok and terminate_rejections < 2 and step < max_steps:
                                terminate_rejections += 1
                                record["blocked"] = True
                                record["block_reason"] = term_reason
                                if isinstance(term_page_state, dict):
                                    in_sc = term_page_state.get("inner_scroll")
                                    if isinstance(in_sc, dict) and isinstance(in_sc.get("coord"), (list, tuple)) and len(in_sc["coord"]) == 2:
                                        action_meta["scrollable_container"] = list(in_sc["coord"])
                                notes.append(f"Action blocked before execution: {term_reason}")
                                print(f"[{step}] BLOCKED TERMINATE: {term_reason}")
                                break
                            done = True
                            status = "success" if term_ok else "incomplete"
                            if not term_ok:
                                stop_reason = term_reason
                            final_answer = act_item.get("answer")
                            print("ANSWER:", final_answer)
                            break
                        if mode != "none":
                            valid, block_reason = validate_action(act_item)
                            if valid and controller.is_replan_banned_coord(act_item, page.url, last_scroll_y):
                                valid = False
                                block_reason = f"Blocked repeated unsuccessful click coordinate {act_item.get('coordinate')}"
                            if not valid:
                                record["blocked"] = True
                                record["block_reason"] = block_reason
                                notes.append(f"Action blocked before execution: {block_reason}")
                                print(f"[{step}] BLOCKED: {block_reason}")
                                break
                        prev_act_url = page.url
                        prev_pages = len(getattr(getattr(page, "context", None), "pages", [page]))
                        type_before = None
                        scroll_before = None
                        scroll_detail_before = None
                        select_key_before = None
                        page_nav_scroll_before = None
                        item_meta = {}
                        if act_item["action"] in CLICK_ACTIONS or _is_tab_key_action(act_item):
                            pre_coord = act_item.get("coordinate") or []
                            pre_arg = (
                                [float(pre_coord[0]) * WIDTH / 1000.0, float(pre_coord[1]) * HEIGHT / 1000.0]
                                if len(pre_coord) == 2
                                else [None, None]
                            )
                            try:
                                page.evaluate(
                                    """([cx, cy]) => {
                                        window.__faraPrevActive = document.activeElement;
                                        const badgeNodes = document.querySelectorAll(
                                            "[aria-label*='cart' i], [aria-label*='bag' i], [aria-label*='basket' i], [class*='badge' i], [class*='cart' i], [data-test*='cart' i]"
                                        );
                                        let cartCount = null;
                                        let countLabel = "Counter";
                                        for (const node of badgeNodes) {
                                            if (!node || (node.offsetWidth === 0 && node.offsetHeight === 0)) continue;
                                            const hintAttr = `${node.id || ""} ${node.className || ""} ${node.getAttribute("aria-label") || ""} ${node.getAttribute("data-test") || ""}`.toLowerCase();
                                            if (/\\b(notif|alert|unread|message|bell|mail|inbox|chat)\\b/.test(hintAttr) && !/(cart|bag|basket|order|checkout|select)/.test(hintAttr)) continue;
                                            const txt = (node.textContent || "").trim();
                                            if (/^\\d{1,3}$/.test(txt)) {
                                                cartCount = txt;
                                                if (/(cart|bag|basket)/.test(hintAttr)) countLabel = "Cart count";
                                                break;
                                            }
                                        }
                                        const hit = (cx !== null && cy !== null) ? document.elementFromPoint(cx, cy) : null;
                                        let ctrl = hit ? (hit.closest("button, a, input, select, textarea, summary, label, [role='button'], [role='switch'], [role='checkbox'], [role='radio'], [role='tab'], [role='combobox'], [role='option'], [role='menuitem']") || hit) : null;
                                        if (ctrl && ctrl.tagName === "LABEL" && ctrl.control) ctrl = ctrl.control;
                                        const cTag = ctrl ? ctrl.tagName : "";
                                        const cItype = (ctrl && cTag === "INPUT" && ctrl.type) ? String(ctrl.type).toLowerCase() : "";
                                        const ctrlText = ctrl ? (
                                            (ctrl.value !== undefined && cTag === "INPUT" ? ctrl.value : ctrl.textContent)
                                            || ctrl.getAttribute("aria-label") || ""
                                        ).replace(/\\s+/g, " ").trim().slice(0, 60) : "";
                                        const ctrlPressed = ctrl ? (ctrl.getAttribute("aria-pressed") || "") : "";
                                        const ctrlExpanded = ctrl ? (ctrl.getAttribute("aria-expanded") || "") : "";
                                        const ctrlSelected = ctrl ? (ctrl.getAttribute("aria-selected") || "") : "";
                                        const cAriaChecked = ctrl ? (ctrl.getAttribute("aria-checked") || "") : "";
                                        const ctrlChecked = (cTag === "INPUT" && (cItype === "checkbox" || cItype === "radio"))
                                            ? Boolean(ctrl.checked)
                                            : (cAriaChecked === "true" ? true : (cAriaChecked === "false" ? false : null));
                                        const ctrlDisabled = Boolean(ctrl && (ctrl.disabled || ctrl.getAttribute("aria-disabled") === "true"));
                                        const ctrlKey = ctrl ? (
                                            ctrl.id ? ("#" + ctrl.id)
                                            : (ctrl.getAttribute("data-test") ? ("dt:" + ctrl.getAttribute("data-test"))
                                            : (ctrl.getAttribute("name") ? ("name:" + ctrl.getAttribute("name")) : ""))
                                        ) : "";
                                        const selVal = (ctrl && cTag === "SELECT") ? String(ctrl.value || "") : null;
                                        const selOptTxt = (ctrl && cTag === "SELECT" && ctrl.options && ctrl.selectedIndex >= 0)
                                            ? (ctrl.options[ctrl.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                            : "";
                                        window.__faraPreClick = {
                                            ctrl: ctrl,
                                            hadCtrl: Boolean(ctrl),
                                            ctrlText: ctrlText,
                                            ctrlPressed: ctrlPressed,
                                            ctrlExpanded: ctrlExpanded,
                                            ctrlSelected: ctrlSelected,
                                            ctrlChecked: ctrlChecked,
                                            ctrlDisabled: ctrlDisabled,
                                            ctrlKey: ctrlKey,
                                            selectVal: selVal,
                                            selectOptionText: selOptTxt,
                                            hadBadgeCheck: true,
                                            cartCount: cartCount,
                                            countLabel: countLabel,
                                        };
                                    }""",
                                    pre_arg,
                                )
                            except Exception:
                                pass
                        elif act_item["action"] in ("scroll", "hscroll"):
                            scroll_detail_before = _scroll_axis_details(page, act_item["action"], action=act_item)
                            scroll_before = (scroll_detail_before["pos"], scroll_detail_before["max"]) if scroll_detail_before else None
                        elif _is_select_key_action(act_item):
                            try:
                                select_key_before = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el || el.tagName !== "SELECT") return null;
                                    let label = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || "").trim();
                                    if (!label && el.id) {
                                        try {
                                            const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                                            if (lbl) label = (lbl.innerText || lbl.textContent || "").trim();
                                        } catch (e) {}
                                    }
                                    if (!label && typeof el.closest === "function") {
                                        const wrap = el.closest("label");
                                        if (wrap) label = (wrap.innerText || wrap.textContent || "").trim();
                                    }
                                    if (!label) {
                                        label = (el.getAttribute("name") || el.id || "").replace(/[_-]+/g, " ").trim();
                                    }
                                    label = label.replace(/\\s+/g, " ").trim().slice(0, 40);
                                    const key = el.id
                                        ? ("#" + el.id)
                                        : (el.getAttribute("data-test")
                                            ? ("dt:" + el.getAttribute("data-test"))
                                            : (el.getAttribute("name") ? ("name:" + el.getAttribute("name")) : ""));
                                    const opt = (el.options && el.selectedIndex >= 0)
                                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                        : "";
                                    return {val: String(el.value || ""), opt: opt, label: label, key: key};
                                }""")
                            except Exception:
                                select_key_before = None
                        if act_item["action"] == "key" and select_key_before is None and _is_page_nav_key_action(act_item):
                            try:
                                in_editable = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el) return false;
                                    const t = el.tagName;
                                    const it = el.type ? String(el.type).toLowerCase() : "";
                                    return (t === "TEXTAREA" || el.isContentEditable || (t === "INPUT" && !["button","submit","reset","checkbox","radio","image","hidden"].includes(it)));
                                }""")
                                if not in_editable:
                                    page_nav_scroll_before = _scroll_axis_details(page, "scroll", action=None)
                            except Exception:
                                page_nav_scroll_before = None
                        if act_item["action"] == "type":
                            try:
                                type_before = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el) return {focused: false, val: ""};
                                    const t = el.tagName;
                                    const it = el.type ? String(el.type).toLowerCase() : "";
                                    const isSelect = t === "SELECT";
                                    const nonText = t === "INPUT" && (
                                        it === "button" || it === "submit" || it === "reset" ||
                                        it === "image" || it === "hidden" || it === "checkbox" || it === "radio"
                                    );
                                    const focused = !el.disabled && !el.readOnly && !isSelect && (
                                        (t === "INPUT" && !nonText) || t === "TEXTAREA" || el.isContentEditable
                                    );
                                    let label = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || "").trim();
                                    if (!label && el.id) {
                                        try {
                                            const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                                            if (lbl) label = (lbl.innerText || lbl.textContent || "").trim();
                                        } catch (e) {}
                                    }
                                    if (!label && typeof el.closest === "function") {
                                        const wrap = el.closest("label");
                                        if (wrap) label = (wrap.innerText || wrap.textContent || "").trim();
                                    }
                                    if (!label) {
                                        label = (el.getAttribute("name") || el.id || "").replace(/[_-]+/g, " ").trim();
                                    }
                                    if (!label && it === "password") label = "Password";
                                    label = label.replace(/\\s+/g, " ").trim().slice(0, 40);
                                    return {
                                        focused,
                                        is_select: isSelect,
                                        is_password: it === "password",
                                        field_label: label,
                                        val: el.value !== undefined ? String(el.value) : (el.textContent || ""),
                                    };
                                }""")
                            except Exception:
                                type_before = None

                        skip_unfocused_type = (
                            act_item["action"] == "type"
                            and isinstance(type_before, dict)
                            and "focused" in type_before
                            and not type_before.get("focused")
                            and not type_before.get("is_select")
                        )
                        if skip_unfocused_type:
                            item_meta = {
                                "input_focused": False,
                                "value_changed": False,
                                "typing_skipped_unfocused": True,
                            }
                            vis = _collect_visible_controls(page, max_items=6)
                            if vis:
                                item_meta["visible_controls"] = vis
                            step_executed = True
                            step_metas.append({"action": act_item, "meta": item_meta, "before_url": prev_act_url, "after_url": page.url})
                            prev_meta_for_chain = item_meta
                            action_meta = item_meta
                            break

                        is_sensitive_type = (
                            act_item["action"] == "type"
                            and isinstance(type_before, dict)
                            and (
                                bool(type_before.get("is_password"))
                                or is_sensitive_field_hint(type_before.get("field_label"))
                            )
                        )
                        if is_sensitive_type:
                            step_had_sensitive = True
                            raw_txt = act_item.get("text")
                            if isinstance(raw_txt, str) and raw_txt:
                                secret_values.add(raw_txt)

                        if hooks is not None and hasattr(hooks, "request_approval"):
                            pre_ctrl_txt = ""
                            if act_item["action"] in CLICK_ACTIONS:
                                try:
                                    pre_ctrl_txt = page.evaluate("() => (window.__faraPreClick && window.__faraPreClick.ctrlText) || ''")
                                except Exception:
                                    pre_ctrl_txt = ""
                            risky_desc = _describe_risky_action(page, act_item, pre_ctrl_txt)
                            if risky_desc:
                                approved = hooks.request_approval(risky_desc, act_item)
                                if not approved:
                                    status = "stopped"
                                    stop_reason = getattr(hooks, "stop_reason", None) or "Cancelled before risky action."
                                    record["blocked"] = True
                                    record["block_reason"] = stop_reason
                                    done = True
                                    break

                        if hooks is not None and hasattr(hooks, "on_phase"):
                            hooks.on_phase(_phase_for_action(act_item))

                        ask_cb = None
                        if hooks is not None and act_item["action"] == "ask_user_question" and hasattr(hooks, "ask_user"):
                            q_text = str(act_item.get("question") or "Input requested by agent:")
                            q_sensitive = is_sensitive_field_hint(q_text)
                            if q_sensitive:
                                step_had_sensitive = True

                            def _ui_ask_cb(question_prompt, _sens=q_sensitive):
                                ans = hooks.ask_user(question_prompt, sensitive=_sens)
                                if _sens and isinstance(ans, str) and ans:
                                    secret_values.add(ans)
                                return ans

                            ask_cb = _ui_ask_cb

                        t0 = time.perf_counter()
                        act_kwargs = {}
                        if fault_injector is not None:
                            act_kwargs["fault_injector"] = fault_injector
                            act_kwargs["step"] = step
                        if ask_cb is not None:
                            act_kwargs["ask_user_cb"] = ask_cb
                        if hooks is not None and hasattr(hooks, "is_stopped"):
                            act_kwargs["stop_check"] = hooks.is_stopped
                        note = act(page, act_item, **act_kwargs)
                        if hooks is not None and getattr(hooks, "is_stopped", lambda: False)():
                            status = "stopped"
                            stop_reason = getattr(hooks, "stop_reason", None) or "Stopped by user."
                            done = True
                            break
                        if act_item["action"] == "ask_user_question" and is_sensitive_field_hint(act_item.get("question")) and note:
                            note = "User answered: [REDACTED]"
                        timings["act_ms"] += (time.perf_counter() - t0) * 1000
                        gui_actions += 1
                        step_executed = True
                        if type_before is not None:
                            try:
                                after_type_state = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el) return {val: "", sel: ""};
                                    const val = el.value !== undefined ? String(el.value) : (el.textContent || "");
                                    const sel = (el.tagName === "SELECT" && el.options && el.selectedIndex >= 0)
                                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                        : "";
                                    return {val, sel};
                                }""")
                                val_after = after_type_state.get("val", "") if isinstance(after_type_state, dict) else ""
                                changed = val_after != type_before.get("val", "")
                                item_meta = {
                                    "input_focused": bool(type_before.get("focused")),
                                    "value_changed": changed,
                                }
                                if type_before.get("field_label"):
                                    item_meta["field_label"] = type_before["field_label"]
                                if type_before.get("is_password"):
                                    item_meta["is_password"] = True
                                if type_before.get("is_select"):
                                    item_meta["select_focused"] = True
                                    if changed:
                                        item_meta["select_changed"] = True
                                    if isinstance(after_type_state, dict) and after_type_state.get("sel"):
                                        item_meta["selected_option"] = after_type_state["sel"]
                            except Exception:
                                pass
                        if act_item["action"] == "pause_and_memorize_fact" and act_item.get("fact"):
                            memorized_facts.append(act_item["fact"])
                        elif act_item["action"] == "read_page_answer_question":
                            read_page_used = True
                        if note:
                            notes.append(note)
                        t0 = time.perf_counter()
                        live_after, _ = _recover_live_page(browser, page)
                        if live_after is not None:
                            page = live_after
                        settle_after(page, act_item, prev_act_url)
                        timings["wait_ms"] += (time.perf_counter() - t0) * 1000
                        if scroll_before is not None and page.url == prev_act_url:
                            after_det = _scroll_axis_details(page, act_item["action"], action=act_item)
                            if after_det is not None:
                                b_pos, _ = scroll_before
                                a_pos = after_det["pos"]
                                a_max = after_det["max"]
                                delta = abs(a_pos - b_pos)
                                px = float(act_item.get("pixels", 0))
                                if act_item["action"] == "scroll":
                                    at_edge = (px < 0 and a_pos >= a_max - 2.0) or (px > 0 and a_pos <= 2.0)
                                else:
                                    at_edge = (px > 0 and a_pos >= a_max - 2.0) or (px < 0 and a_pos <= 2.0)
                                item_meta = {
                                    "scroll_before": round(b_pos, 1),
                                    "scroll_after": round(a_pos, 1),
                                    "scroll_moved": delta > 2.0,
                                    "scroll_delta": round(delta, 1),
                                    "at_scroll_edge": bool(at_edge),
                                    "scroll_max": round(a_max, 1),
                                    "scroll_viewport": round(after_det["viewport"], 1),
                                    "scroll_target": after_det["target"],
                                }
                                sc_c = after_det.get("coord") or (scroll_detail_before.get("coord") if scroll_detail_before else None)
                                if sc_c is not None:
                                    item_meta["scroll_coord"] = sc_c
                                vis_in = after_det.get("visible_inner")
                                if after_det["target"] == "document" and isinstance(vis_in, dict) and vis_in.get("coord"):
                                    item_meta["visible_inner_scroll"] = vis_in
                            else:
                                item_meta = _compute_scroll_meta(page, act_item, scroll_before)
                        elif isinstance(page_nav_scroll_before, dict) and page.url == prev_act_url:
                            after_det = _scroll_axis_details(page, "scroll", action=None)
                            if after_det is not None:
                                b_pos = float(page_nav_scroll_before["pos"])
                                a_pos = float(after_det["pos"])
                                a_max = float(after_det["max"])
                                delta = abs(a_pos - b_pos)
                                if delta > 2.0:
                                    ks_l = {str(k).lower() for k in (act_item.get("keys") or [])}
                                    at_edge = (a_pos >= a_max - 2.0) if bool(ks_l & {"pagedown", "end"}) else (a_pos <= 2.0)
                                    item_meta = {
                                        "scroll_before": round(b_pos, 1),
                                        "scroll_after": round(a_pos, 1),
                                        "scroll_moved": True,
                                        "scroll_delta": round(delta, 1),
                                        "at_scroll_edge": bool(at_edge),
                                        "scroll_max": round(a_max, 1),
                                        "scroll_viewport": round(after_det["viewport"], 1),
                                        "scroll_target": after_det["target"],
                                    }
                                    vis_in = after_det.get("visible_inner")
                                    if after_det["target"] == "document" and isinstance(vis_in, dict) and vis_in.get("coord"):
                                        item_meta["visible_inner_scroll"] = vis_in
                        elif isinstance(select_key_before, dict) and page.url == prev_act_url:
                            try:
                                sel_after = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el || el.tagName !== "SELECT") return null;
                                    const opt = (el.options && el.selectedIndex >= 0)
                                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                        : "";
                                    return {val: String(el.value || ""), opt: opt};
                                }""")
                                if isinstance(sel_after, dict) and (
                                    sel_after.get("val") != select_key_before.get("val")
                                    or sel_after.get("opt") != select_key_before.get("opt")
                                ):
                                    lbl = select_key_before.get("label") or ""
                                    item_meta = {
                                        "input_focused": False,
                                        "select_focused": True,
                                        "select_changed": True,
                                        "before_selected_option": select_key_before.get("opt") or "",
                                        "selected_option": sel_after.get("opt") or sel_after.get("val") or "",
                                        "subject_reliable": bool(lbl),
                                    }
                                    if lbl:
                                        item_meta["field_label"] = lbl
                                        item_meta["control_subject"] = lbl
                                    if select_key_before.get("key") and not lbl:
                                        item_meta["control_key"] = select_key_before["key"]
                            except Exception:
                                pass
                        elif (
                            idx < len(actions) - 1
                            and (act_item["action"] in CLICK_ACTIONS or _is_tab_key_action(act_item))
                            and not item_meta
                            and page.url == prev_act_url
                        ):
                            item_meta = _inspect_click_focus(page, act_item)
                        elif (
                            idx < len(actions) - 1
                            and act_item["action"] == "key"
                            and actions[idx + 1]["action"] == "type"
                            and not item_meta
                            and page.url == prev_act_url
                        ):
                            try:
                                item_meta = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el) return {input_focused: false};
                                    const t = el.tagName;
                                    const it = el.type ? String(el.type).toLowerCase() : "";
                                    const nonText = t === "INPUT" && (it === "button" || it === "submit" || it === "reset" || it === "image" || it === "hidden" || it === "checkbox" || it === "radio");
                                    const ok = !el.disabled && !el.readOnly && t !== "SELECT" && ((t === "INPUT" && !nonText) || t === "TEXTAREA" || el.isContentEditable);
                                    return {input_focused: ok};
                                }""")
                            except Exception:
                                item_meta = {}
                        step_metas.append({"action": act_item, "meta": item_meta, "before_url": prev_act_url, "after_url": page.url})
                        prev_meta_for_chain = item_meta
                        action_meta = item_meta
                    note = "\n".join(notes) if notes else None
                except Exception as e:
                    record["error"] = str(e)
                    note = f"The last action failed: {e}"
                    print(f"[{step}] ERROR: {e}")

                if fault_injector is not None and fault_injector.events and fault_injector.events[-1]["step"] == step:
                    record["injected_failure"] = dict(fault_injector.events[-1])

                if len(step_metas) > 1:
                    record["action_metas"] = step_metas
                    merged_meta = dict(step_metas[-1]["meta"])
                    has_rich_final = any(
                        merged_meta.get(k) for k in ("value_changed", "button_changed", "checked_changed", "select_changed", "custom_select_changed", "count_changed")
                    )
                    for sm in step_metas[:-1]:
                        m_prev = sm.get("meta") or {}
                        for pk in (
                            "button_changed", "control_state_changed", "checked_changed",
                            "select_changed", "custom_select_changed", "count_changed",
                            "ui_changed", "value_changed", "scroll_moved",
                        ):
                            if m_prev.get(pk) is True:
                                merged_meta[pk] = True
                        if m_prev.get("input_focused") is True and "input_focused" not in merged_meta:
                            merged_meta["input_focused"] = True
                        if not has_rich_final and any(
                            m_prev.get(k) for k in ("button_changed", "control_state_changed", "checked_changed", "select_changed", "custom_select_changed", "count_changed")
                        ):
                            for sk in (
                                "control_kind", "control_subject", "subject_reliable",
                                "after_button_label", "before_button_label", "after_state",
                                "cart_count", "count_label", "selected_option", "field_label",
                            ):
                                if sk in m_prev and sk not in merged_meta:
                                    merged_meta[sk] = m_prev[sk]
                    action_meta = merged_meta

                live_page, browser_connected = _recover_live_page(browser, page)
                if live_page is not None:
                    page = live_page
                    attach_nav_listener(page, nav_state, current_step_ref, tracked_pages)
                try:
                    record["after_url"] = page.url if (live_page is not None) else record["url"]
                except Exception:
                    record["after_url"] = record["url"]

                if done:
                    after_bytes = None
                elif not browser_connected or live_page is None:
                    after_bytes = before_bytes
                    if not record["error"]:
                        record["error"] = "Target closed or browser disconnected"
                elif record["blocked"] and not step_executed:
                    # Action was blocked before browser execution; reuse before_bytes with zero extra capture.
                    after_bytes = before_bytes
                else:
                    try:
                        t0 = time.perf_counter()
                        after_bytes = capture_screenshot(page)
                        timings["capture_ms"] += (time.perf_counter() - t0) * 1000
                        if hooks is not None:
                            save_step_screenshot(out, step, after_bytes, suffix="_after")
                    except Exception as cap_err:
                        after_bytes = before_bytes
                        if not record["error"]:
                            record["error"] = f"Target closed or capture failed: {cap_err}"
                if done and hooks is not None and browser_connected and live_page is not None:
                    try:
                        save_step_screenshot(out, step, capture_screenshot(page), suffix="_after")
                    except Exception:
                        pass
                hint = None
                restarted_this_step = False
                replanned_this_step = False

                if not done:
                    if hooks is not None and hasattr(hooks, "on_phase") and mode != "none":
                        hooks.on_phase("Verifying the action")
                    try:
                        t0 = time.perf_counter()
                        diff = screenshot_diff(before_bytes, after_bytes)
                        click_act = record["action"] or {}
                        cur_page_url = record["after_url"]
                        if (
                            (click_act.get("action") in CLICK_ACTIONS or _is_tab_key_action(click_act))
                            and not record["blocked"]
                            and not record["error"]
                            and browser_connected
                            and cur_page_url == record["url"]
                            and not action_meta
                        ):
                            # Skip heavy inventory on large visual transitions while always checking tiny/low-diff clicks & Tabs.
                            if diff is None or diff < monitor.diff_threshold or _is_tab_key_action(click_act):
                                action_meta = _inspect_click_focus(page, click_act)
                                if step_metas:
                                    step_metas[-1]["meta"] = dict(action_meta)
                        elif (
                            click_act.get("action") == "mouse_move"
                            and not record["blocked"]
                            and not record["error"]
                            and browser_connected
                            and cur_page_url == record["url"]
                            and not action_meta
                            and diff is not None
                            and diff < monitor.diff_threshold
                        ):
                            action_meta = _inspect_scrollbar_target(page, click_act)
                            if step_metas:
                                step_metas[-1]["meta"] = dict(action_meta)

                        if cur_page_url != record["url"]:
                            last_scroll_y = 0
                            visited_urls.append(cur_page_url)
                            if mode != "none":
                                controller.clear_failed_coords()
                        elif "scroll_after" in action_meta and action_meta.get("scroll_after") is not None:
                            last_scroll_y = int(action_meta["scroll_after"])
                            if mode != "none" and action_meta.get("scroll_moved"):
                                controller.clear_failed_coords()
                        elif "scroll_y" in action_meta and action_meta.get("scroll_y") is not None:
                            last_scroll_y = int(action_meta["scroll_y"])

                        if not record["blocked"] and not record["error"]:
                            if cur_page_url != record["url"]:
                                live_selects = _collect_live_selects(page) if ledger.has_entries() else None
                                ledger.on_navigation(
                                    record["url"],
                                    cur_page_url,
                                    action_name=(click_act.get("action") or ""),
                                    page_dropdowns=live_selects,
                                )
                            if len(step_metas) > 1:
                                for sm in step_metas:
                                    ledger.record(
                                        step,
                                        sm["action"],
                                        sm.get("meta"),
                                        before_url=sm.get("before_url"),
                                        after_url=sm.get("after_url"),
                                    )
                            else:
                                ledger.record(
                                    step,
                                    record["action"],
                                    action_meta,
                                    before_url=record["url"],
                                    after_url=cur_page_url,
                                )

                        if (
                            diff is not None
                            and diff < monitor.diff_threshold
                            and action_meta.get("clicked_top_area") is True
                            and (action_meta.get("scroll_y") or 0) > 0
                        ):
                            action_meta["scrolled_top_miss"] = True

                        state_changed_non_scroll = (
                            (record["action"] or {}).get("action") not in ("scroll", "hscroll", "pause_and_memorize_fact", "wait")
                            and (
                                any(action_meta.get(k) for k in ("value_changed", "select_changed", "custom_select_changed", "checked_changed", "count_changed"))
                                or (diff is not None and diff >= 3.0)
                            )
                        )
                        state_history.append({
                            "step": step,
                            "action": (record["action"] or {}).get("action", ""),
                            "url_changed": page.url != record["url"],
                            "diff_score": round(diff, 3) if diff is not None else 0.0,
                            "reset_scroll_coverage": bool(state_changed_non_scroll),
                            "scroll_target": action_meta.get("scroll_target"),
                            "scroll_before": action_meta.get("scroll_before"),
                            "scroll_after": action_meta.get("scroll_after"),
                            "scroll_max": action_meta.get("scroll_max"),
                            "scroll_viewport": action_meta.get("scroll_viewport"),
                            "scroll_moved": action_meta.get("scroll_moved"),
                            "at_scroll_edge": action_meta.get("at_scroll_edge"),
                        })
                        if len(state_history) > 100:
                            state_history = state_history[-100:]

                        if (record["action"] or {}).get("action") in ("scroll", "hscroll") or "scroll_target" in action_meta:
                            record["scroll_before"] = action_meta.get("scroll_before")
                            record["scroll_after"] = action_meta.get("scroll_after")
                            record["scroll_delta"] = action_meta.get("scroll_delta")
                            record["scroll_moved"] = action_meta.get("scroll_moved")
                            record["at_scroll_edge"] = action_meta.get("at_scroll_edge")
                            record["scroll_max"] = action_meta.get("scroll_max")
                            record["scroll_target"] = action_meta.get("scroll_target")
                        record["diff_score"] = round(diff, 3) if diff is not None else None

                        if mode == "none":
                            timings["recovery_diag_ms"] = (time.perf_counter() - t0) * 1000
                        else:
                            http_status = nav_state["status"] if nav_state["url"] == cur_page_url else None
                            xhr_err = nav_state["xhr_error"] if nav_state["xhr_step"] == step else None
                            page_title = ""
                            if browser_connected and (
                                (isinstance(http_status, int) and http_status >= 400)
                                or cur_page_url.startswith(("chrome-error://", "about:blank"))
                                or cur_page_url != record["url"]
                                or record["error"]
                                or xhr_err
                            ):
                                try:
                                    page_title = page.title()
                                except Exception:
                                    page_title = ""
                            login_redirect_msg = None
                            if cur_page_url != record["url"]:
                                b_path = urlparse(record["url"]).path.lower()
                                a_path = urlparse(cur_page_url).path.lower()
                                b_was_login = any(k in b_path for k in ("login", "signin", "auth")) or b_path in ("", "/")
                                a_is_login = any(k in a_path for k in ("/login", "/signin", "/auth", "session_expired"))
                                if a_is_login and not b_was_login and click_act.get("action") != "visit_url":
                                    login_redirect_msg = f"Unexpected session expiry or login redirect to {cur_page_url}"
                            page_health = {
                                "http_status": http_status,
                                "title": page_title,
                                "xhr_error": xhr_err,
                                "session_expired": login_redirect_msg,
                            }

                            flags, diff = monitor.check(
                                step=step,
                                max_steps=max_steps,
                                action=record["action"],
                                url=cur_page_url,
                                before_img=before_bytes,
                                after_img=after_bytes,
                                error=record["error"],
                                before_url=record["url"],
                                page_health=page_health,
                                action_meta=action_meta,
                                blocked_reason=record["block_reason"],
                            )
                            page_err_reasons = [r for f, r in flags if f == "page_error"]
                            record["page_health"] = {
                                "http_status": http_status,
                                "page_error": page_err_reasons[0] if page_err_reasons else None,
                            }
                            record["flags"] = [{"flag": f, "reason": r} for f, r in flags]
                            record["failure_flags"] = [f for f, _ in flags]
                            if (record["action"] or {}).get("action") in ("scroll", "hscroll"):
                                record["scroll_streak"] = monitor.scroll_streak
                            record["diff_score"] = round(diff, 3) if diff is not None else None
                            failure_items = [(f, r) for f, r in flags if f != "budget"]
                            if failure_items:
                                detail = "; ".join(f"{f}: {r}" for f, r in failure_items)
                                failed_history.append(
                                    f"step {step} ({record['action']}): {detail}"
                                )

                            level, decision_text = controller.decide(
                                step,
                                flags,
                                context={
                                    "action": record["action"],
                                    "url": page.url,
                                    "before_url": record["url"],
                                    "before_img": before_bytes,
                                    "after_img": after_bytes,
                                    "diff_score": diff,
                                    "error": record["error"],
                                    "action_meta": action_meta,
                                },
                            )
                            timings["recovery_diag_ms"] = (time.perf_counter() - t0) * 1000
                            record["controller_level"] = level
                            record.update(controller.last_outcome)
                            v_status = record["verification_status"]
                            if v_status == "passed":
                                monitor.prune_stale_screens(url=page.url, keep_last=1)
                            if flags or v_status in ("passed", "failed"):
                                print(
                                    f"[{step}] FARA-RESTORE level={level} "
                                    f"flags={[f for f, _ in flags]} "
                                    f"verify={v_status} decision={record['escalation_decision']}"
                                )

                            t_rec_exec = time.perf_counter()
                            if level in (CONTINUE, RETRY):
                                hint = decision_text
                            elif level == REPLAN:
                                monitor.prune_stale_screens(url=cur_page_url, keep_last=1)
                                f_cat = record.get("failure_category")
                                f_act = record.get("failed_action") or record["action"]
                                f_reason = record.get("failure_reason")
                                replan_meta = dict(action_meta or {})
                                if (
                                    not replan_meta.get("scrollable_container")
                                    and isinstance(action_meta.get("visible_inner_scroll"), dict)
                                    and action_meta["visible_inner_scroll"].get("coord")
                                    and ((f_act or {}).get("action") in ("scroll", "hscroll", "key") or float(action_meta["visible_inner_scroll"].get("pos") or 0.0) > 0.0)
                                ):
                                    replan_meta["scrollable_container"] = list(action_meta["visible_inner_scroll"]["coord"])
                                if browser_connected and not replan_meta.get("scrollable_container") and not replan_meta.get("visible_controls"):
                                    vis_now = _collect_visible_controls(page, max_items=8)
                                    if vis_now:
                                        replan_meta["visible_controls"] = vis_now
                                replan_kw = {
                                    "facts": memorized_facts,
                                    "failures": failed_history,
                                    "failure_category": f_cat,
                                    "task": task,
                                    "failed_action": f_act,
                                    "action_meta": replan_meta,
                                }
                                if model_url:
                                    replan_kw["model_url"] = model_url
                                plan = ask_text(
                                    build_replan_prompt(
                                        task,
                                        memorized_facts,
                                        failed_history,
                                        failure_category=f_cat,
                                        failed_action=f_act,
                                        action_meta=replan_meta,
                                        failed_coords=controller.failed_coords,
                                        current_url=cur_page_url,
                                    ),
                                    **replan_kw,
                                )
                                replans += 1
                                model_calls += 1
                                hint = build_replan_override(
                                    task=task,
                                    plan=plan,
                                    facts=memorized_facts,
                                    failures=failed_history,
                                    failure_category=f_cat,
                                    budget_hint=decision_text,
                                    failed_action=f_act,
                                    failure_reason=f_reason,
                                    action_meta=replan_meta,
                                    failed_coords=controller.failed_coords,
                                    current_url=cur_page_url,
                                )
                                history = compact_history_for_replan(
                                    history,
                                    failed_history,
                                    completed_actions=completed_actions,
                                    state_summary=ledger.format_summary(),
                                )
                                replanned_this_step = True
                            elif level == RESTART:
                                restore_err = None
                                live_r, br_r = _recover_live_page(browser, page)
                                if not br_r or live_r is None:
                                    try:
                                        try:
                                            browser.close()
                                        except Exception:
                                            pass
                                        browser = p.chromium.launch(channel="chrome", headless=False)
                                        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
                                        attach_nav_listener(page, nav_state, current_step_ref, tracked_pages)
                                        browser_connected = True
                                    except Exception as launch_err:
                                        restore_err = f"Browser relaunch failed: {launch_err}"
                                else:
                                    page = live_r
                                    attach_nav_listener(page, nav_state, current_step_ref, tracked_pages)

                                if restore_err is None:
                                    try:
                                        page.goto(restart_target_url, wait_until="domcontentloaded", timeout=15000)
                                    except Exception as goto_err:
                                        restore_err = str(goto_err)

                                if restore_err is not None and not browser_connected:
                                    status = "failed"
                                    stop_reason = f"RESTART impossible: {restore_err}"
                                    record["hint"] = stop_reason
                                    done = True
                                else:
                                    monitor.reset_window()
                                    ledger.clear()
                                    completed_actions.clear()
                                    state_history.clear()
                                    restarts += 1
                                    try:
                                        cur_r_url = page.url
                                    except Exception:
                                        cur_r_url = restart_target_url
                                    restart_note = build_restart_note(
                                        task,
                                        memorized_facts,
                                        failed_history,
                                        failure_category=record.get("failure_category"),
                                        restart_url=cur_r_url,
                                        restore_error=restore_err,
                                    )
                                    record["hint"] = restart_note
                                    t_cap = time.perf_counter()
                                    try:
                                        prev_bytes = capture_screenshot(page)
                                    except Exception as cap_err:
                                        prev_bytes = before_bytes
                                        if not restore_err:
                                            record["error"] = f"Post-restart screenshot failed: {cap_err}"
                                    timings["capture_ms"] += (time.perf_counter() - t_cap) * 1000
                                    controller.update_pending_after_restart(cur_r_url, prev_bytes)
                                    history = [observe(page, restart_note, image_bytes=prev_bytes, stats=timings)]
                                    restarted_this_step = True
                            elif level == STOP:
                                status = "failed"
                                stop_reason = decision_text
                                record["hint"] = decision_text
                                done = True
                                print(f"[{step}] FARA-RESTORE STOP: {stop_reason}")
                            timings["recovery_exec_ms"] += (time.perf_counter() - t_rec_exec) * 1000

                            if hint and not restarted_this_step:
                                record["hint"] = hint
                    except Exception as rec_err:
                        print(f"[{step}] RECOVERY ERROR (falling back): {rec_err}")
                        hint = None
                        restarted_this_step = False

                if not done and not restarted_this_step:
                    prev_bytes = after_bytes
                    step_summary = (
                        _summarize_completed_step(record["action"], action_meta, record["url"], page.url)
                        if not record["blocked"] and not record["error"]
                        and (not record["failure_flags"] or any(k in action_meta for k in ("value_changed", "button_changed", "count_changed", "select_changed")))
                        else None
                    )
                    if step_summary:
                        completed_actions.append(step_summary)
                    action_feedback = None
                    if not record["blocked"] and not record["error"]:
                        action_feedback = format_action_feedback(
                            record["action"],
                            action_meta,
                            before_url=record["url"],
                            after_url=page.url,
                        )
                        if not action_feedback and len(step_metas) > 1:
                            for sm in reversed(step_metas):
                                action_feedback = format_action_feedback(
                                    sm["action"],
                                    sm.get("meta"),
                                    before_url=sm.get("before_url"),
                                    after_url=sm.get("after_url"),
                                )
                                if action_feedback:
                                    break
                    if action_feedback:
                        record["last_action_feedback"] = action_feedback
                    state_lines = ledger.format_summary(limit=8)
                    state_block = (
                        "Confirmed interaction state:\n" + "\n".join(state_lines) + "\n"
                        if state_lines
                        else ""
                    )
                    facts_block = (
                        "Memorised facts so far:\n" + "\n".join(f"- {f}" for f in memorized_facts[-8:]) + "\n"
                        if memorized_facts
                        else ""
                    )
                    if replanned_this_step and hint:
                        text = (
                            f"{hint}\n"
                            f"Current URL: {page.url[:100]}\n"
                        )
                        if state_block:
                            text += state_block
                        if note:
                            text += note + "\n"
                        text += "Reassess the current screenshot and execute the new recovery plan now."
                        if action_feedback and action_feedback not in hint:
                            text += f"\n{action_feedback}"
                    else:
                        text = f"Current URL: {page.url[:100]}\n"
                        if state_block:
                            text += state_block
                        if facts_block:
                            text += facts_block
                        if note:
                            text += note + "\n"
                        if hint:
                            text += f"HINT: {hint}\n"
                        text += "Here is the next screenshot. Think about what to do next."
                        if action_feedback:
                            text += f"\n{action_feedback}"
                    history.append(observe(page, text, image_bytes=after_bytes, stats=timings))

                record["timings_ms"] = {k: round(v, 2) for k, v in timings.items()}
                clean_record = sanitize_record_for_persistence(record, secrets=secret_values, redact_type=step_had_sensitive)
                if clean_record["injected_failure"] is not None:
                    injected_failures_log.append(build_injected_failure_log_entry(clean_record))
                accumulate_step_timings(profile_totals, timings)
                append_step_record(out, clean_record)
                if hooks is not None and hasattr(hooks, "on_step"):
                    hooks.on_step(clean_record)
                if done:
                    break

            if not done and status not in ("error", "stopped") and mode != "none":
                try:
                    t0 = time.perf_counter()
                    final_answer = (
                        force_final_answer(history, page, memorized_facts, model_url=model_url)
                        if model_url
                        else force_final_answer(history, page, memorized_facts)
                    )
                    profile_totals["recovery_exec_ms"] += (time.perf_counter() - t0) * 1000
                    model_calls += 1
                    print("ANSWER (budget):", final_answer)
                    b_state = _collect_termination_page_state(page)
                    b_ok, b_reason = check_termination_readiness(
                        task=task,
                        answer=final_answer,
                        current_url=getattr(page, "url", ""),
                        start_url=START_URL,
                        state_history=state_history,
                        visited_urls=visited_urls,
                        ledger=ledger,
                        read_page_used=read_page_used,
                        page_state=b_state,
                    )
                    if not b_ok:
                        status = "incomplete"
                        stop_reason = b_reason
                except Exception as rec_err:
                    print(f"[budget] RECOVERY ERROR (falling back): {rec_err}")
        except Exception as run_err:
            if status != "error":
                status = "error"
                failed_step = total_steps or None
                stop_reason = f"Unhandled runtime error: {run_err}"
                error_details = {"cause": type(run_err).__name__, "detail": str(run_err)[:500]}
                print(f"[run] RUNTIME ERROR: {stop_reason}")
        finally:
            try:
                browser.close()
            except Exception:
                pass

    result = build_run_result(
        status=status,
        stop_reason=redact_secrets_in_text(stop_reason, secret_values),
        final_answer=redact_secrets_in_text(final_answer, secret_values),
        failed_step=failed_step,
        error_details=error_details,
        mode=mode,
        task=redact_secrets_in_text(task, secret_values),
        total_steps=total_steps,
        model_calls=model_calls,
        gui_actions=gui_actions,
        restarts=restarts,
        replans=replans,
        total_seconds=round(time.time() - run_start, 1),
        injected_failures_log=injected_failures_log,
        profile_totals=profile_totals,
    )
    write_run_result(out, result)
    if hooks is not None and hasattr(hooks, "on_complete"):
        hooks.on_complete(result)
    return result
