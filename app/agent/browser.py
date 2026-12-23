"""Playwright browser lifecycle, page recovery, settling waits, and network health helpers."""
import re
from urllib.parse import urlparse

from app.config import HEIGHT, WIDTH

_ANALYTICS_HOST_MARKERS = (
    "google-analytics", "googletagmanager", "doubleclick", "clarity.ms",
    "hotjar", "sentry.io", "segment.", "mixpanel", "amplitude", "facebook.com/tr",
)


def _extract_task_start_url(task_text):
    """Extract an explicit initial https?:// URL from the task prompt, if present."""
    m = re.search(r"https?://[^\s,;\"'<>()]+", str(task_text or ""))
    return m.group(0).rstrip(".,)") if m else None


def settle_after(page, action, prev_url):
    """Action-specific settle wait so fast UI actions don't pay a flat 1500ms penalty."""
    name = action["action"]
    if name in ("pause_and_memorize_fact", "read_page_answer_question", "ask_user_question", "wait", "mouse_move"):
        return
    if name in ("scroll", "hscroll", "type", "key"):
        page.wait_for_timeout(150)
        return
    if name in ("visit_url", "web_search", "history_back"):
        page.wait_for_timeout(250)
        return
    # Click or drag: give Chromium a moment to initiate navigation before waiting for load state.
    page.wait_for_timeout(150)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=3000)
    except Exception:
        pass
    if page.url != prev_url:
        page.wait_for_timeout(200)
    else:
        page.wait_for_timeout(100)


def _is_relevant_xhr_failure(resp, page_url):
    """Detect meaningful same-origin/API XHR/fetch HTTP failures without failing on harmless analytics."""
    try:
        rtype = resp.request.resource_type
        if rtype not in ("xhr", "fetch"):
            return False
        status = int(resp.status)
        if status < 400:
            return False
        r_url = str(resp.url or "").lower()
        if any(m in r_url for m in _ANALYTICS_HOST_MARKERS) or r_url.endswith("/favicon.ico"):
            return False
        r_host = urlparse(resp.url).netloc.lower()
        p_host = urlparse(page_url).netloc.lower()
        if p_host and r_host and r_host != p_host and not r_host.endswith("." + p_host):
            return False
        return status in (401, 403, 404, 429, 500, 502, 503, 504)
    except Exception:
        return False


def _recover_live_page(browser, current_page):
    """Return (usable_page_or_None, browser_connected) without raising on closed tabs or dead browsers."""
    connected = True
    is_conn_fn = getattr(browser, "is_connected", None)
    if callable(is_conn_fn):
        try:
            connected = bool(is_conn_fn())
        except Exception:
            connected = False
    if not connected:
        return None, False

    def _alive(pg):
        if pg is None:
            return False
        fn = getattr(pg, "is_closed", None)
        if callable(fn):
            try:
                return not fn()
            except Exception:
                return False
        return True

    open_pages = []
    try:
        ctx = getattr(current_page, "context", None)
        if ctx is not None:
            open_pages = [pg for pg in (getattr(ctx, "pages", None) or []) if _alive(pg)]
    except Exception:
        open_pages = []
    if open_pages:
        return open_pages[-1], True
    if _alive(current_page):
        return current_page, True
    try:
        ctx = getattr(current_page, "context", None)
        if ctx is not None and callable(getattr(ctx, "new_page", None)):
            return ctx.new_page(), True
    except Exception:
        pass
    try:
        return browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}), True
    except Exception:
        return None, False


def attach_nav_listener(target_page, nav_state, current_step_ref, tracked_pages):
    """Attach main-frame navigation and same-origin API response tracking to a Playwright page."""
    pid = id(target_page)
    if pid in tracked_pages:
        return
    tracked_pages.add(pid)

    def _on_response(resp):
        try:
            if resp.request.is_navigation_request() and resp.frame == target_page.main_frame:
                nav_state["status"] = resp.status
                nav_state["url"] = resp.url
            elif _is_relevant_xhr_failure(resp, target_page.url):
                nav_state["xhr_error"] = f"HTTP {resp.status} API failure on {resp.url[:120]}"
                nav_state["xhr_step"] = current_step_ref["step"]
        except Exception:
            pass

    try:
        target_page.on("response", _on_response)
    except Exception:
        pass
