"""Failure classification and failed-action context inference for Fara-Restore."""
import json
import re

from app.agent.observations import _format_click_miss_feedback, _format_control_inventory
from app.config import CLICK_ACTIONS


def classify_failure(
    failure_flags: list[tuple[str, str]],
    context: dict | None,
) -> str:
    """Classify failure flags and context into a recovery failure category."""
    ctx = context or {}
    names = {f for f, _ in failure_flags}
    reasons = " ".join(r.lower() for _, r in failure_flags)
    cur_url = str(ctx.get("url", "")).lower()
    act_name = (ctx.get("action") or {}).get("action", "")
    meta = ctx.get("action_meta") or {}

    if cur_url.startswith(("chrome-error://", "about:blank")) or any(
        k in reasons for k in ("target closed", "page closed", "browser has been closed", "lost state", "crashed")
    ):
        return "lost_state"

    if "invalid_action" in names:
        return "invalid_action"

    boundary_scroll = (
        act_name in ("scroll", "hscroll")
        and meta.get("scroll_moved") is False
        and meta.get("at_scroll_edge") is True
    )
    if (names & {"repeated_action", "revisited_screen", "stagnation"}) or boundary_scroll or any(
        k in reasons for k in ("page boundary", "without scroll progress")
    ):
        return "repeated_loop"

    if "page_error" in names or act_name in ("visit_url", "web_search", "history_back") or any(
        k in reasons for k in ("goto", "go_back", "timeout", "navigation", "net::", "err_")
    ):
        return "navigation_failure"

    return "transient_delay"


def _infer_failed_action_context(
    failed_action: dict | None,
    failures: list[str],
    failure_category: str | None = None,
    failure_reason: str | None = None,
    action_meta: dict | None = None,
) -> dict:
    """Derive action-specific failure kind, action label, and dynamic guidance without assuming scrolling."""
    joined = " ".join(failures[-5:] + ([failure_reason] if failure_reason else [])).lower()
    act = failed_action if isinstance(failed_action, dict) else {}
    act_name = str(act.get("action", "") or "").lower()
    meta = action_meta if isinstance(action_meta, dict) else {}

    if not act_name:
        for cand in ("left_click", "double_click", "triple_click", "right_click", "scroll", "hscroll", "type", "visit_url", "web_search", "history_back", "key", "terminate"):
            if f"'{cand}'" in joined or f"({cand})" in joined or f"after {cand}" in joined or f"action '{cand}'" in joined:
                act_name = cand
                break

    action_label = act_name or "action"
    if act:
        action_label = json.dumps(act, sort_keys=True)

    if act_name == "terminate" and ("scrollable" in joined or "bottom boundary" in joined or "skipped unseen" in joined):
        raw_ctx = " ".join(failures[-3:] + ([failure_reason] if failure_reason else []))
        m_sc = re.search(r"scroll\((coordinate=\[[^\]]+\],\s*pixels=-?\d+|pixels=-?\d+)\)", raw_ctx)
        if m_sc:
            call_hint = f"scroll({m_sc.group(1)})"
        else:
            sc_c = meta.get("scrollable_container")
            if isinstance(sc_c, (list, tuple)) and len(sc_c) == 2:
                px_def = 200 if "skipped unseen" in joined else -200
                call_hint = f"scroll(coordinate=[{int(sc_c[0])}, {int(sc_c[1])}], pixels={px_def})"
            else:
                call_hint = "scroll(pixels=200)" if "skipped unseen" in joined else "scroll(pixels=-200)"
        return {
            "kind": "exhaustive_scroll",
            "action_name": "terminate",
            "action_label": action_label,
            "directive": (
                "Do NOT terminate yet: this task requires inspecting the remaining or skipped rows in the scrollable dataset. "
                f"Memorize relevant findings visible on the current screen using `pause_and_memorize_fact`, then call `{call_hint}` "
                "(be sure to include `coordinate` when scrolling an inner container) to inspect the remaining/skipped content up to the boundary."
            ),
            "fallback_step": (
                f"Save any relevant items visible now via `pause_and_memorize_fact`, then execute {call_hint} "
                "until reaching the scroll container boundary before calling terminate."
            ),
        }

    if meta.get("select_focused") is True:
        label = str(meta.get("field_label") or "").strip()
        target_desc = f"the {label} dropdown" if label else "the dropdown select control"
        opts = [str(o).strip() for o in (meta.get("select_options") or []) if str(o).strip()]
        opts_txt = f" Available options: {', '.join(opts)}." if opts else ""
        cur_opt = str(meta.get("selected_option") or "").strip()
        is_repeated_click = act_name in CLICK_ACTIONS and ("repeated_action" in joined or failure_category == "repeated_loop")
        if is_repeated_click:
            coord = act.get("coordinate")
            coord_txt = f" at {coord}" if coord is not None else ""
            cur_txt = f" (current option: {cur_opt})" if cur_opt else ""
            return {
                "kind": "select_dropdown",
                "action_name": act_name,
                "action_label": action_label,
                "directive": (
                    f"Stop clicking{coord_txt}: it keeps focusing {target_desc}{cur_txt}.{opts_txt} "
                    "If you already selected the right option and intended a different control (such as a header/cart control scrolled off-screen), "
                    "scroll back up or locate that control before clicking; otherwise select the needed option directly."
                ),
                "fallback_step": (
                    f"Stop clicking{coord_txt} which repeatedly focuses {target_desc}{cur_txt}; "
                    "if another header control is scrolled off-screen, scroll up and reassess the screenshot before clicking."
                ),
            }
        return {
            "kind": "select_dropdown",
            "action_name": act_name or "select",
            "action_label": action_label,
            "directive": (
                f"Confirmed browser state: {target_desc} is currently focused.{opts_txt} "
                "Select the required option directly from the dropdown controls."
            ),
            "fallback_step": (
                f"{target_desc.capitalize()} is currently focused.{opts_txt} "
                "Select the required option toward the task objective."
            ),
        }

    if meta.get("input_focused") is True and "value_changed" not in meta and act_name in CLICK_ACTIONS | {"key", ""}:
        label = str(meta.get("field_label") or "").strip()
        target_desc = f"the {label} input" if label else "the currently focused editable input"
        lead_desc = f"{label} input" if label else "The currently focused editable input"
        next_hint = (
            ", then proceed to the next field or submit button"
            if label.lower() in ("username", "password", "email", "login")
            else ""
        )
        return {
            "kind": "focused_input",
            "action_name": act_name or "focus",
            "action_label": action_label,
            "directive": (
                f"Confirmed browser state: {lead_desc} is currently focused and ready for typing. "
                f"Emit the `type` action now to enter the required text into {target_desc}{next_hint}."
            ),
            "fallback_step": (
                f"{lead_desc} is already focused and ready for typing. "
                f"Use the `type` action now to enter the required text directly into {target_desc}{next_hint}."
            ),
        }

    sc_coord = meta.get("scrollable_container")
    if isinstance(sc_coord, (list, tuple)) and len(sc_coord) == 2:
        sx, sy = int(sc_coord[0]), int(sc_coord[1])
        coord = act.get("coordinate")
        coord_txt = f" at {coord}" if coord is not None else ""
        if act_name in ("scroll", "hscroll", "key"):
            return {
                "kind": "inner_scroll",
                "action_name": act_name,
                "action_label": action_label,
                "directive": (
                    f"Stop scrolling the outer page or using PageDown/Home keys while the inner container needs scrolling. "
                    f"You MUST include BOTH \"coordinate\": [{sx}, {sy}] AND \"pixels\" in `scroll`: "
                    f"{{\"action\": \"scroll\", \"coordinate\": [{sx}, {sy}], \"pixels\": -200}} "
                    f"(or scroll(coordinate=[{sx}, {sy}], pixels=-500); negative pixels scroll down, positive pixels scroll up)."
                ),
                "fallback_step": (
                    f"Do NOT scroll the outer page or use PageDown/Home; execute "
                    f"{{\"action\": \"scroll\", \"coordinate\": [{sx}, {sy}], \"pixels\": -200}} "
                    f"(scroll(coordinate=[{sx}, {sy}], pixels=-500)) to continue inside the scrollable container."
                ),
            }
        return {
            "kind": "inner_scroll",
            "action_name": act_name or "mouse_move",
            "action_label": action_label,
            "directive": (
                f"Do NOT click, drag, use PageDown, or use mouse_move{coord_txt} on the scrollbar. "
                f"You MUST include BOTH \"coordinate\": [{sx}, {sy}] AND \"pixels\" in `scroll`: "
                f"{{\"action\": \"scroll\", \"coordinate\": [{sx}, {sy}], \"pixels\": -200}} "
                f"(or scroll(coordinate=[{sx}, {sy}], pixels=-500); negative pixels scroll down, positive pixels scroll up)."
            ),
            "fallback_step": (
                f"Do NOT click, PageDown, or mouse_move{coord_txt}; execute "
                f"{{\"action\": \"scroll\", \"coordinate\": [{sx}, {sy}], \"pixels\": -200}} "
                f"(scroll(coordinate=[{sx}, {sy}], pixels=-500)) to scroll down inside the scrollable container."
            ),
        }

    if act_name in CLICK_ACTIONS:
        coord = act.get("coordinate")
        coord_txt = f" at {coord}" if coord is not None else ""
        miss_desc = _format_click_miss_feedback(act, meta) or ""
        inv = _format_control_inventory(meta) if not miss_desc else ""
        extra = f" {miss_desc}" if miss_desc else (f" {inv}" if inv else "")
        return {
            "kind": "click",
            "action_name": act_name,
            "action_label": action_label,
            "directive": (
                f"Stop clicking the same ineffective location{coord_txt}.{extra} "
                "Do not repeat the same unsuccessful coordinate; select a visible interactive control, "
                "scroll appropriately if the target is outside the viewport, or use keyboard actions if a control is already focused."
            ),
            "fallback_step": (
                f"Stop clicking the same ineffective location{coord_txt};{extra} "
                "choose a different visible control coordinate or scroll to reveal offscreen controls instead of repeating that coordinate."
            ),
        }

    if (
        act_name == "type"
        and meta.get("input_focused") is True
        and meta.get("value_changed") is True
        and "no input element focused" not in joined
        and "input value did not change" not in joined
    ):
        label = str(meta.get("field_label") or "").strip()
        field_desc = f"the {label} field" if label else "the focused input field"
        return {
            "kind": "type_next_step",
            "action_name": "type",
            "action_label": action_label,
            "directive": (
                f"Confirmed browser state: {field_desc} now contains the entered text. "
                "Proceed to the next required control (such as the next input field or submit/Login button)."
            ),
            "fallback_step": (
                f"{field_desc.capitalize()} already contains the entered text; proceed to click the next required control "
                "(such as the next input field or the submit/Login button) toward the task objective."
            ),
        }

    if act_name == "type" or "no input element focused" in joined or "input value did not change" in joined:
        return {
            "kind": "type",
            "action_name": act_name or "type",
            "action_label": action_label,
            "directive": (
                "Check whether an input field is focused and whether the text was actually entered. "
                "Click directly inside the intended input field to establish focus before retrying typing."
            ),
            "fallback_step": (
                "Check whether the target input field is focused and whether text was entered; "
                "click directly inside the input field before retrying typing."
            ),
        }

    is_explicit_scroll = act_name in ("scroll", "hscroll") or any(
        k in joined for k in ("excessive scrolling", "without scroll progress", "page boundary", "after scroll", "after hscroll", "'scroll'", "'hscroll'", "(scroll)", "(hscroll)")
    )
    if is_explicit_scroll:
        return {
            "kind": "scroll",
            "action_name": act_name or "scroll",
            "action_label": action_label,
            "directive": (
                "Stop repeating the unsuccessful scrolling operation if the page position is unchanged. "
                "Reassess the current view to determine whether the page boundary has been reached, and use another action "
                "(allow scrolling again only if a genuinely different view or task requirement justifies it)."
            ),
            "fallback_step": (
                "Stop repeating the unsuccessful scrolling operation if the page position is unchanged; "
                "reassess the current view and check whether the page boundary has been reached, then use read_page_answer_question, "
                "click a relevant control, navigate, or terminate (allow scrolling again only if a genuinely different view or task requirement justifies it)."
            ),
        }

    if (
        act_name in ("visit_url", "web_search", "history_back")
        or failure_category in ("navigation_failure", "lost_state")
        or "page_error" in joined
    ):
        return {
            "kind": "navigation",
            "action_name": act_name or "navigation",
            "action_label": action_label,
            "directive": (
                "Reassess the current URL and navigation state before attempting another navigation. "
                "Verify the target URL or use history_back / web_search instead of repeating a failing navigation."
            ),
            "fallback_step": (
                "Reassess the current URL and navigation state before navigating again; "
                "use history_back, a corrected URL, or web_search instead of repeating the broken navigation."
            ),
        }

    if act_name == "key" or failure_category == "invalid_action" or "unsupported browser shortcut" in joined:
        return {
            "kind": "key",
            "action_name": act_name or "key",
            "action_label": action_label,
            "directive": (
                "Reassess focus and whether the key or shortcut action is appropriate. "
                "Avoid unsupported browser shortcuts like Ctrl+F, Ctrl+T, or Ctrl+W and interact with page controls directly."
            ),
            "fallback_step": (
                "Reassess focus and whether the key or shortcut action is appropriate; "
                "avoid unsupported browser shortcuts and click links, buttons, or inputs directly instead."
            ),
        }

    return {
        "kind": "general",
        "action_name": act_name or "action",
        "action_label": action_label,
        "directive": (
            "Stop repeating the same ineffective action loop. "
            "Reassess the current screenshot and page state and choose a different concrete action toward the task objective."
        ),
        "fallback_step": (
            "Stop repeating the same ineffective action loop; reassess the screenshot and page state "
            "and take a different concrete action toward the task objective."
        ),
    }
