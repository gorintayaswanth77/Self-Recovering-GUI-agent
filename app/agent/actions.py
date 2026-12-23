"""GUI action predicates, safe batch chaining checks, and Playwright action execution."""
import time
from urllib.parse import quote_plus

from app.agent.observations import _scroll_axis_state, read_accessible_text
from app.config import HEIGHT, WIDTH
from app.recovery.monitor import validate_action


def _is_tab_key_action(action):
    """Return True when action presses Tab (focus navigation across fields)."""
    if not isinstance(action, dict) or action.get("action") != "key":
        return False
    return "tab" in {str(k).lower() for k in action.get("keys", [])}


def _is_select_key_action(action):
    """Return True when key action could alter a focused native <select> option."""
    if not isinstance(action, dict) or action.get("action") != "key":
        return False
    keys = {str(k).lower() for k in action.get("keys", [])}
    return bool(keys & {"arrowdown", "arrowup", "enter", "space", " ", "pageup", "pagedown", "home", "end"})


def _is_page_nav_key_action(action):
    """Return True when key action presses a page-scroll key such as PageDown, PageUp, Home, or End."""
    if not isinstance(action, dict) or action.get("action") != "key":
        return False
    keys = {str(k).lower() for k in action.get("keys", [])}
    return bool(keys & {"pagedown", "pageup", "home", "end"})


def can_chain_action(prev_a, next_a, prev_url, cur_url, prev_pages, cur_pages, prev_note, prev_meta=None):
    """Return True only when executing next_a without re-observing is deterministic and safe."""
    if cur_url != prev_url or cur_pages != prev_pages:
        return False
    if prev_note and "already at the" in prev_note:
        return False
    p_name, n_name = prev_a["action"], next_a["action"]
    if p_name in ("visit_url", "web_search", "history_back", "read_page_answer_question", "ask_user_question"):
        return False
    for item in (prev_a, next_a):
        if not validate_action(item)[0]:
            return False
    if isinstance(prev_meta, dict) and prev_meta.get("typing_skipped_unfocused"):
        return False
    if p_name == "pause_and_memorize_fact":
        return True
    if p_name in ("left_click", "double_click", "triple_click") and n_name == "type":
        return isinstance(prev_meta, dict) and prev_meta.get("input_focused") is True
    if p_name in ("left_click", "double_click", "triple_click") and n_name == "key":
        return True
    if p_name == "key" and n_name == "type":
        ks = {str(k).lower() for k in (prev_a.get("keys") or [])}
        is_edit_key = bool(ks & {"backspace", "delete", "tab"}) or ("a" in ks and bool(ks & {"control", "ctrl", "control_l", "control_r"}))
        return is_edit_key and isinstance(prev_meta, dict) and prev_meta.get("input_focused") is True
    if p_name == "type" and n_name == "key":
        return True
    if p_name in ("type", "key", "scroll", "hscroll") and n_name in ("pause_and_memorize_fact", "terminate"):
        return True
    return False


def act(page, a, fault_injector=None, step=None, ask_user_cb=None, stop_check=None):
    """Perform one action. Returns a note for the model, or None."""
    if fault_injector is not None and step is not None:
        event = fault_injector.match_and_consume(step, a)
        if event is not None:
            print(f"[{step}] INJECTED FAILURE ({event['kind']}) on {a.get('action')}")
            if event["kind"] == "error":
                raise RuntimeError(event["error"])
            return None
    name = a["action"]
    if "coordinate" in a:  # Fara uses a 0-1000 grid
        x = a["coordinate"][0] * WIDTH / 1000
        y = a["coordinate"][1] * HEIGHT / 1000

    if name == "left_click":
        page.mouse.click(x, y)
    elif name == "double_click":
        page.mouse.dblclick(x, y)
    elif name == "triple_click":
        page.mouse.click(x, y, click_count=3)
    elif name == "right_click":
        page.mouse.click(x, y, button="right")
    elif name == "mouse_move":
        page.mouse.move(x, y)
    elif name == "left_click_drag":
        sc = a.get("start_coordinate")
        if isinstance(sc, (list, tuple)) and len(sc) == 2:
            sx = sc[0] * WIDTH / 1000
            sy = sc[1] * HEIGHT / 1000
            page.mouse.move(sx, sy)
        page.mouse.down()
        page.mouse.move(x, y, steps=10)
        page.mouse.up()
    elif name == "type":
        page.keyboard.type(a["text"])
    elif name == "key":
        for k in a["keys"]:
            page.keyboard.down(k)
        for k in reversed(a["keys"]):
            page.keyboard.up(k)
    elif name == "scroll":  # positive means up
        tx, ty = (x, y) if "coordinate" in a else (WIDTH / 2.0, HEIGHT / 2.0)
        try:
            if hasattr(page.mouse, "move"):
                page.mouse.move(tx, ty)
        except Exception:
            pass
        before_state = _scroll_axis_state(page, "scroll", action=a)
        page.mouse.wheel(0, -a["pixels"] * HEIGHT / 1000)
        if before_state is not None:
            before_y, max_y = before_state
            if a["pixels"] < 0 and before_y >= max_y - 2:
                return "Page is already at the bottom (no more content below)."
            if a["pixels"] > 0 and before_y <= 2:
                return "Page is already at the top (no more content above)."
    elif name == "hscroll":
        tx, ty = (x, y) if "coordinate" in a else (WIDTH / 2.0, HEIGHT / 2.0)
        try:
            if hasattr(page.mouse, "move"):
                page.mouse.move(tx, ty)
        except Exception:
            pass
        before_state = _scroll_axis_state(page, "hscroll", action=a)
        page.mouse.wheel(a["pixels"] * WIDTH / 1000, 0)
        if before_state is not None:
            before_x, max_x = before_state
            if a["pixels"] > 0 and before_x >= max_x - 2:
                return "Page is already at the right edge."
            if a["pixels"] < 0 and before_x <= 2:
                return "Page is already at the left edge."
    elif name == "visit_url":
        url = a["url"]
        page.goto(url if "://" in url else "https://" + url, wait_until="domcontentloaded", timeout=15000)
    elif name == "web_search":
        page.goto("https://www.bing.com/search?q=" + quote_plus(a["query"]), wait_until="domcontentloaded", timeout=15000)
    elif name == "history_back":
        page.go_back(wait_until="domcontentloaded", timeout=15000)
    elif name == "wait":
        remaining = min(float(a.get("time", 3)), 10)
        if stop_check is None:
            time.sleep(remaining)
        else:
            deadline = time.time() + remaining
            while time.time() < deadline:
                if stop_check():
                    return "Stopped while waiting."
                time.sleep(min(0.2, max(0.0, deadline - time.time())))
    elif name == "read_page_answer_question":
        return "Page text:\n" + read_accessible_text(page)
    elif name == "pause_and_memorize_fact":
        return "Memorized: " + a["fact"]
    elif name == "ask_user_question":
        if ask_user_cb is not None:
            return "User answered: " + ask_user_cb(a["question"])
        return "User answered: " + input(a["question"] + "\n> ")
    else:
        raise ValueError("unknown action " + name)
