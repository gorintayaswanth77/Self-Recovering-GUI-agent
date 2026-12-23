"""Recovery verification and generic termination-readiness validation."""
import re

from app.agent.screenshots import screenshot_diff, to_thumb
from app.config import CLICK_ACTIONS, RESTART
from app.recovery.interaction_ledger import InteractionLedger
from app.recovery.monitor import _action_signature, validate_action

_NUM_WORDS = {
    "zero": 0, "no": 0,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}
_SUMMARY_BULLET_PREFIXES = (
    "opened ", "visited ", "logged ", "sorted ", "added ", "clicked ",
    "went ", "checked ", "scrolled ", "found ", "counted ", "how i",
    "navigated ", "verified ", "confirmed ", "removed ", "entered ", "typed ",
    "selected ", "filtered ", "total", "subtotal", "tax", "shipping",
    "status", "note", "price:", "cart:", "result:", "answer:", "summary",
)


def _parse_small_int(token: str) -> int | None:
    tok = (token or "").strip().lower()
    if tok in _NUM_WORDS:
        return _NUM_WORDS[tok]
    return int(tok) if tok.isdigit() else None


def _extract_requested_item_count(task_l: str) -> int | None:
    m = re.search(
        r"\b(?:add|select|pick|choose|keep|put|buy)\s+"
        r"(?:the\s+|only\s+|exactly\s+)?"
        r"(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b"
        r"(?:\s+[a-z0-9_-]+){0,3}\s+\b"
        r"(?:items?|products?|books?|results?|entries|options?|things?|to\s+(?:the\s+)?(?:cart|bag|basket|list|selection))\b",
        task_l,
    )
    return _parse_small_int(m.group(1)) if m else None


def _extract_answer_claims(answer: str | None) -> tuple[int | None, list[str]]:
    text = str(answer or "")
    text_l = text.lower()
    m_cnt = re.search(
        r"\b(?:the\s+|there\s+are\s+|there\s+is\s+)?(zero|no|one|two|three|four|five|six|seven|eight|nine|ten|\d+)\s+"
        r"(?:cheapest\s+|selected\s+|added\s+)?(?:items?|products?|books?|entries|things?)\s+"
        r"(?:are\s+|is\s+)?(?:in|on|inside)\s+(?:the\s+)?(?:cart|basket|bag|list|summary|selection)\b",
        text_l,
    )
    reported_count = _parse_small_int(m_cnt.group(1)) if m_cnt else None
    claimed_titles: list[str] = []
    for raw_line in text.splitlines():
        m_bul = re.match(r"^\s*(?:[-*\u2022]|\d+[.)])\s+(.+)$", raw_line)
        if not m_bul:
            continue
        cleaned = re.sub(r"[*_`]+", "", m_bul.group(1)).strip()
        if not cleaned or cleaned.lower().startswith(_SUMMARY_BULLET_PREFIXES):
            continue
        title = re.split(r"\s+(?:—|–|-|:)\s+|\s+\(|(?:\s+at|\s+for)\s+[\$£€]\d", cleaned, maxsplit=1)[0].strip()
        if len(title) >= 3 and not re.match(r"^[\$£€]?\d", title):
            claimed_titles.append(title)
    return reported_count, claimed_titles


def _task_requires_exhaustive_scroll(task_l: str) -> bool:
    """Return True when task intent demands full-dataset / extrema inspection rather than partial viewing."""
    if not task_l:
        return False
    if re.search(
        r"\b(currently visible|first paragraph|without scrolling|above the fold|top heading|only the first)\b",
        task_l,
    ):
        return False
    has_universal = bool(
        re.search(
            r"\b(?:inspect|check|scan|review|read|count|list|find|identify|report|collect|compare)\b"
            r"[^.?!]{0,60}\b(?:all|every|each|entire|complete\s+list|full\s+list|total\s+number|how\s+many)\b",
            task_l,
        )
        or re.search(
            r"\b(?:all|every|each)\s+(?:the\s+)?(?:rows?|employees?|items?|products?|entries|records?|results?|books?|listings?|members?|orders?|transactions?|users?|people)\b",
            task_l,
        )
    )
    has_extrema = bool(
        re.search(
            r"\b(?:highest|lowest|cheapest|most\s+expensive|priciest|maximum|minimum|max|min|"
            r"largest|smallest|biggest|oldest|youngest|longest|shortest|top[- ]paid|lowest[- ]paid|best[- ]paid)\b",
            task_l,
        )
    )
    return has_universal or has_extrema


def _evaluate_scroll_coverage(
    state_history: list[dict] | None,
    target_kind: str,
    scroll_max: float,
    viewport_height: float,
    cur_pos: float,
    at_bottom_now: bool,
) -> tuple[bool, bool, tuple[int, int] | None]:
    """Check from state_history whether target scroll region reached bottom and avoided large skipped gaps."""
    relevant: list[dict] = []
    for entry in (state_history or []):
        if entry.get("url_changed") or entry.get("reset_scroll_coverage"):
            relevant.clear()
            continue
        if entry.get("action") in ("scroll", "hscroll") and entry.get("scroll_target") == target_kind:
            relevant.append(entry)

    reached_bottom = at_bottom_now or any(
        bool(e.get("at_scroll_edge")) and float(e.get("scroll_after") or 0.0) > 2.0
        for e in relevant
    )
    if not reached_bottom:
        return False, False, None

    if viewport_height <= 20.0 or scroll_max <= viewport_height * 0.4 or not relevant:
        return True, False, None

    intervals: list[tuple[float, float]] = [(0.0, viewport_height), (cur_pos, cur_pos + viewport_height)]
    for e in relevant:
        b = e.get("scroll_before")
        a = e.get("scroll_after")
        vp = float(e.get("scroll_viewport") or viewport_height)
        if b is not None:
            bf = float(b)
            intervals.append((bf, bf + vp))
        if a is not None:
            af = float(a)
            intervals.append((af, af + vp))

    intervals.sort()
    merged: list[list[float]] = []
    for lo, hi in intervals:
        if not merged or lo > merged[-1][1] + 5.0:
            merged.append([lo, hi])
        else:
            merged[-1][1] = max(merged[-1][1], hi)

    total_span = scroll_max + viewport_height
    largest_gap: tuple[float, float] | None = None
    best_gap_len = 0.0
    for idx in range(len(merged) - 1):
        g_lo = merged[idx][1]
        g_hi = min(total_span, merged[idx + 1][0])
        if g_hi > g_lo and (g_hi - g_lo) > best_gap_len:
            best_gap_len = g_hi - g_lo
            largest_gap = (g_lo, g_hi)
    if largest_gap is not None and best_gap_len > viewport_height * 0.5:
        return True, True, (round(largest_gap[0]), round(largest_gap[1]))
    return True, False, None


def check_termination_readiness(
    task: str,
    answer: str | None,
    current_url: str,
    start_url: str,
    state_history: list[dict] | None = None,
    visited_urls: list[str] | None = None,
    ledger: InteractionLedger | None = None,
    read_page_used: bool = False,
    page_state: dict | None = None,
) -> tuple[bool, str | None]:
    """Verify generically whether requested destination observation and final browser state match terminate claims."""
    ans_l = str(answer or "").lower()
    task_l = str(task or "").lower()

    if any(
        marker in ans_l
        for marker in (
            "couldn't fully verify",
            "could not fully verify",
            "unable to verify",
            "did not open",
            "couldn't open",
            "could not open",
            "before the step limit",
            "not verified on screen",
        )
    ):
        return False, "Final answer states destination state was not verified."

    has_external_goal = bool(re.search(r"https?://\S+", task_l))
    if has_external_goal and current_url == start_url and len(set(visited_urls or [])) <= 1:
        return False, "Cannot terminate on the start page before visiting the target page."

    # Require destination view/read evidence when a task asks to open/view a target and report/verify it.
    requires_final_view = bool(
        re.search(
            r"\b(open|view|visit|go to|navigate to|inspect)\b[^.?!]{1,50}\b(and|then|to)\b[^.?!]{1,80}\b(report|verify|confirm|list|state|check|tell)\b",
            task_l,
        )
    )
    if requires_final_view and ledger and ledger.has_entries() and state_history:
        last_mut_step = max((int(e.get("step", 0)) for e in ledger.entries.values()), default=0)
        progressed_after = any(
            int(s.get("step", 0)) > last_mut_step
            and (
                bool(s.get("url_changed"))
                or float(s.get("diff_score") or 0.0) >= 1.5
                or s.get("action") == "read_page_answer_question"
            )
            for s in state_history
        )
        # If the agent already opened a dedicated destination view (e.g. cart/basket with no Add controls)
        # and removed an extra item while on that view, do not force re-opening the same page.
        already_on_dest_collection = bool(
            isinstance(page_state, dict)
            and page_state.get("displayed_item_count") is not None
        )
        if not progressed_after and not read_page_used and not already_on_dest_collection:
            return (
                False,
                "Cannot terminate yet: controls were updated on the current page, but the requested final view/destination has not been opened and observed yet. Open and inspect the destination view first.",
            )

    if isinstance(page_state, dict) and page_state:
        requested_count = _extract_requested_item_count(task_l)
        reported_count, claimed_titles = _extract_answer_claims(answer)
        badge_count = page_state.get("badge_count")
        remove_btn_count = int(page_state.get("remove_button_count") or 0)
        disp_count = page_state.get("displayed_item_count")
        page_text_l = re.sub(r"\s+", " ", str(page_state.get("page_text") or "")).strip().lower()
        active_collection = bool((requires_final_view and ledger and ledger.has_entries()) or badge_count is not None or remove_btn_count > 0)

        if requested_count is not None:
            if badge_count is not None and int(badge_count) != requested_count:
                return (
                    False,
                    f"Cannot terminate yet: current browser counter shows {badge_count} item(s), which contradicts the requested {requested_count}. Adjust the selection to {requested_count} and re-verify.",
                )
            if (requires_final_view or (ledger and ledger.has_entries())) and remove_btn_count > 0:
                if remove_btn_count != requested_count:
                    return (
                        False,
                        f"Cannot terminate yet: current page displays {remove_btn_count} selected/removable item(s), which contradicts the requested {requested_count}. Remove unintended items and re-verify.",
                    )
                if disp_count is not None and int(disp_count) != requested_count:
                    return (
                        False,
                        f"Cannot terminate yet: current page displays {disp_count} item(s), which contradicts the requested {requested_count}. Remove unintended items and re-verify.",
                    )

        if active_collection:
            observed_count = int(badge_count) if badge_count is not None else (remove_btn_count if remove_btn_count > 0 else None)
            if reported_count is not None and observed_count is not None and reported_count != observed_count:
                return (
                    False,
                    f"Cannot terminate yet: final answer reports {reported_count} item(s), which contradicts the current page state showing {observed_count} item(s).",
                )
            if claimed_titles:
                if page_text_l:
                    for title in claimed_titles:
                        if re.sub(r"\s+", " ", title).lower() not in page_text_l:
                            return (
                                False,
                                f"Cannot terminate yet: final answer cites '{title}', which is not confirmed in the current page state.",
                            )
                if observed_count is not None and len(claimed_titles) != observed_count:
                    return (
                        False,
                        f"Cannot terminate yet: final answer lists {len(claimed_titles)} item(s), which contradicts the {observed_count} item(s) present in the current page state.",
                    )

        if _task_requires_exhaustive_scroll(task_l):
            inner_sc = page_state.get("inner_scroll") if isinstance(page_state.get("inner_scroll"), dict) else None
            has_inner_region = bool(page_state.get("has_inner_scroll_region"))
            if inner_sc and float(inner_sc.get("scroll_max") or 0.0) > 20.0:
                max_p = float(inner_sc["scroll_max"])
                cur_p = float(inner_sc.get("scroll_top") or 0.0)
                vp_h = float(inner_sc.get("viewport_height") or 200.0)
                at_bot = bool(inner_sc.get("at_bottom"))
                sc_coord = inner_sc.get("coord")
                coord_arg = (
                    f"coordinate={[int(sc_coord[0]), int(sc_coord[1])]}, "
                    if isinstance(sc_coord, (list, tuple)) and len(sc_coord) == 2
                    else ""
                )
                rec_px = max(120, min(400, int(round(vp_h * 0.85 * 1000.0 / 900.0))))
                reached_bot, has_gap, gap_range = _evaluate_scroll_coverage(
                    state_history, "inner_container", max_p, vp_h, cur_p, at_bot
                )
                if not reached_bot:
                    pct = min(100, max(0, round((cur_p / max_p) * 100)))
                    rem = max(0, round(max_p - cur_p))
                    return (
                        False,
                        f"Cannot terminate yet: this task requires inspecting the full dataset, but the inner scrollable container is only at {pct}% ({round(cur_p)}/{round(max_p)}px; {rem}px remaining below) and has not reached its bottom boundary. Save any relevant findings from the current view with pause_and_memorize_fact, then call scroll({coord_arg}pixels=-{rec_px}) to inspect the rest before answering.",
                    )
                if has_gap and gap_range is not None:
                    return (
                        False,
                        f"Cannot terminate yet: earlier scroll jumps skipped unseen rows between {gap_range[0]}px and {gap_range[1]}px inside the scrollable container. Save current findings with pause_and_memorize_fact, then scroll back using call scroll({coord_arg}pixels={rec_px}) (use pixels={rec_px} up / -{rec_px} down) to inspect those skipped rows before answering.",
                    )
            elif not has_inner_region:
                doc_max = float(page_state.get("doc_scroll_max") or 0.0)
                if doc_max > 250.0 and page_state.get("rows_below_viewport") is True:
                    doc_cur = float(page_state.get("doc_scroll_y") or 0.0)
                    doc_vp = float(page_state.get("doc_viewport_height") or 900.0)
                    doc_bot = bool(page_state.get("doc_at_bottom"))
                    reached_doc, doc_gap, doc_gap_range = _evaluate_scroll_coverage(
                        state_history, "document", doc_max, doc_vp, doc_cur, doc_bot
                    )
                    if not reached_doc:
                        pct = min(100, max(0, round((doc_cur / doc_max) * 100)))
                        rem = max(0, round(doc_max - doc_cur))
                        return (
                            False,
                            f"Cannot terminate yet: more table/list entries remain below the viewport ({pct}%, {round(doc_cur)}/{round(doc_max)}px; {rem}px remaining) and the page scroll boundary has not been reached. Save findings from the current view with pause_and_memorize_fact and scroll down before answering.",
                        )
                    if doc_gap and doc_gap_range is not None:
                        return (
                            False,
                            f"Cannot terminate yet: fast page scroll jumps skipped unseen entries between {doc_gap_range[0]}px and {doc_gap_range[1]}px. Scroll back with smaller steps to inspect those rows before answering.",
                        )

    return True, None


def verify_pending_recovery(
    pending: dict,
    failure_flags: list[tuple[str, str]],
    context: dict,
    diff_threshold: float,
    is_invalid_action_fn=None,
) -> tuple[str, str]:
    """Verify whether the pending recovery actually resolved the original failure."""
    action = context.get("action")
    cur_url = context.get("url", "")
    after_thumb = to_thumb(context.get("after_img"))
    error = context.get("error")
    thumb_before = pending.get("thumb_before")
    url_before = pending.get("url_before", "")

    diff_vs_recovery = screenshot_diff(thumb_before, after_thumb)
    if diff_vs_recovery is None:
        diff_vs_recovery = context.get("diff_score")

    meta = context.get("action_meta") or {}
    url_changed = bool(cur_url and url_before and cur_url != url_before)
    screen_changed = diff_vs_recovery is not None and diff_vs_recovery >= diff_threshold
    cur_names = {f for f, _ in failure_flags}
    orig_names = {f for f, _ in pending["flags"]}
    orig_reasons = " ".join(r.lower() for _, r in pending["flags"])
    orig_act_name = (pending.get("action") or {}).get("action", "")
    act_name = action.get("action", "") if action else ""

    typed_ok = (
        act_name == "type"
        and meta.get("input_focused") is True
        and (meta.get("value_changed") is True or not (action or {}).get("text"))
    )
    click_focused_ok = (
        act_name in CLICK_ACTIONS
        and (
            meta.get("input_focused") is True
            or meta.get("focus_changed") is True
            or meta.get("select_focused") is True
            or meta.get("custom_select_focused") is True
        )
    )
    key_focused_ok = (
        act_name == "key"
        and (
            meta.get("input_focused") is True
            or meta.get("select_focused") is True
            or meta.get("select_changed") is True
            or meta.get("custom_select_focused") is True
            or meta.get("custom_select_changed") is True
        )
    )
    ui_progressed_ok = bool(
        meta.get("button_changed") is True
        or meta.get("count_changed") is True
        or meta.get("select_changed") is True
        or meta.get("custom_select_changed") is True
        or meta.get("checked_changed") is True
        or meta.get("ui_changed") is True
    )
    scroll_moved_ok = (
        act_name in ("scroll", "hscroll")
        and meta.get("scroll_moved") is True
    )
    progressed = url_changed or screen_changed
    # Bare Tab/focus shift on non-input controls alone does not verify recovery.
    interactive_progressed = progressed or typed_ok or click_focused_ok or key_focused_ok or ui_progressed_ok or scroll_moved_ok

    if error or "action_error" in cur_names:
        return "failed", f"Post-recovery step failed with error: {error or 'action_error'}"

    # After a full RESTART, Monitor.reset_window() starts a fresh session on START_URL:
    # evaluate on current flags and progress evidence, while logging browser recovery vs task progress separately.
    if pending.get("level") == RESTART:
        if cur_names:
            return "failed", f"Browser restart succeeded, but post-restart step failed with {', '.join(sorted(cur_names))}"
        if not interactive_progressed:
            return "failed", "Browser restart succeeded, but post-restart action made no screen, scroll, focus, or URL progress"
        restart_url = pending.get("restart_url") or url_before
        moved_off_start = bool(cur_url and restart_url and cur_url != restart_url)
        task_engaged = moved_off_start or act_name in ("visit_url", "web_search", "type", "pause_and_memorize_fact")
        if task_engaged:
            return "passed", "Browser session recovery succeeded; post-restart action advanced original task state"
        return "passed", "Browser session recovery succeeded on start page; original task progress not yet verified"

    if (
        "invalid_action" in orig_names
        and orig_act_name == "terminate"
        and act_name == "pause_and_memorize_fact"
        and not cur_names
        and int(pending.get("watch_steps", 0)) < 1
    ):
        pending["watch_steps"] = int(pending.get("watch_steps", 0)) + 1
        return "pending", "Memorized observation; awaiting next scroll or verification action"

    if (
        "invalid_action" in orig_names
        and orig_act_name == "terminate"
        and "inner scrollable container" in orig_reasons
        and act_name in ("scroll", "hscroll")
        and meta.get("scroll_target") != "inner_container"
    ):
        if int(pending.get("watch_steps", 0)) < 1 and meta.get("scroll_moved") is True and not cur_names:
            pending["watch_steps"] = int(pending.get("watch_steps", 0)) + 1
            return "pending", "Scrolled outer page; still need to scroll the inner scrollable container"
        return "failed", "Outer document scroll did not advance the inner scrollable container"

    invalid_check = is_invalid_action_fn or (lambda act: not validate_action(act)[0])
    if "invalid_action" in orig_names:
        if "invalid_action" in cur_names or invalid_check(action):
            return "failed", "Invalid action was repeated instead of avoided"
        if not interactive_progressed or cur_names:
            return "failed", "Invalid action avoided but no screen or URL progress occurred"
        return "passed", "Invalid action avoided and page state progressed"

    if "revisited_screen" in orig_names:
        if cur_names & {"revisited_screen", "unchanged_screen", "repeated_action"}:
            return "failed", "Agent remained in or returned to previous screen loop"
        if act_name == "pause_and_memorize_fact" and not cur_names and int(pending.get("watch_steps", 0)) < 1:
            pending["watch_steps"] = int(pending.get("watch_steps", 0)) + 1
            return "pending", "Memorized observation; awaiting next scroll or navigation action"
        inner_scroll_ok = bool(
            act_name in ("scroll", "hscroll")
            and meta.get("scroll_moved") is True
            and meta.get("scroll_target") == "inner_container"
        )
        if not (progressed or typed_ok or inner_scroll_ok):
            return "failed", "Screen and URL did not move away from revisited state"
        return "passed", "Escaped previous screen/navigation loop"

    if "repeated_action" in orig_names:
        orig_act = pending.get("action")
        orig_sig = pending.get("orig_sig") or (_action_signature(orig_act) if isinstance(orig_act, dict) else None)
        cur_sig = _action_signature(action) if isinstance(action, dict) else None
        same_pattern = bool(orig_sig is not None and cur_sig is not None and cur_sig == orig_sig)
        pending["watch_steps"] = int(pending.get("watch_steps", 0)) + 1
        max_watch = int(pending.get("max_watch_steps", 4))
        req_clean = int(pending.get("required_clean_steps", 2))

        if same_pattern and not url_changed:
            return "failed", f"Repeated action pattern '{act_name}' reappeared during verification"
        if cur_names:
            return "failed", f"Post-recovery failure occurred: {', '.join(sorted(cur_names))}"
        if "active inner scrollable container" in orig_reasons and not url_changed:
            if act_name in ("scroll", "hscroll") and meta.get("scroll_target") == "inner_container" and meta.get("scroll_moved") is True:
                return "passed", "Resumed scrolling inside the active inner scrollable container"
            return "failed", "Recovery action still scrolled outer page/keys instead of the inner scrollable container"
        if pending["watch_steps"] > max_watch:
            return "failed", "Bounded verification window expired without sustained non-repeating recovery"

        # Genuine cross-page navigation or confirmed text/memory progress resolves the loop immediately.
        meaningful_progress = bool(
            url_changed
            or (act_name == "type" and typed_ok)
            or act_name == "pause_and_memorize_fact"
        )
        if meaningful_progress:
            return "passed", "Repeated-action pattern stopped with meaningful task progress"

        # On the same URL, a Tab, unrelated button toggle, or select flip alone stays pending without resetting.
        if not (interactive_progressed or meta.get("focus_changed") is True):
            return "failed", "Action changed but produced no visible or URL progress"

        pending["clean_recovery_steps"] = int(pending.get("clean_recovery_steps", 0)) + 1
        clean_cnt = pending["clean_recovery_steps"]
        if clean_cnt >= req_clean:
            return "passed", f"Repeated-action pattern remained stopped across {clean_cnt} consecutive clean actions"
        return "pending", f"Monitoring recovery window ({clean_cnt}/{req_clean} clean non-repeating actions)"

    if "stagnation" in orig_names:
        if cur_names & {"stagnation", "revisited_screen", "unchanged_screen", "repeated_action"}:
            return "failed", "Agent remained stagnant on the same page"
        if act_name in ("scroll", "hscroll") and not url_changed and meta.get("scroll_moved") is not True:
            return "failed", "Continued scrolling on the same URL without progress after stagnation warning"
        return "passed", "Broke out of scroll stagnation"

    if "page_error" in orig_names:
        if "page_error" in cur_names or cur_names or not progressed:
            return "failed", "Page remained on an error state or failed to recover"
        return "passed", "Recovered from browser/HTTP error page"

    is_nav_action = act_name in ("visit_url", "web_search", "history_back")
    ep_cat = pending.get("episode_category") or pending.get("category")
    ep_flags = {f for f, _ in (pending.get("episode_flags") or pending["flags"])}
    ep_act = (pending.get("episode_action") or {}).get("action", "")
    nav_error_signals = any(
        k in orig_reasons for k in ("goto", "go_back", "timeout", "net::", "404", "500", "502", "503")
    )
    strict_nav_origin = (
        "page_error" in orig_names
        or "page_error" in ep_flags
        or nav_error_signals
        or (ep_cat == "navigation_failure" and ep_act in ("visit_url", "web_search", "history_back"))
    )
    if is_nav_action or strict_nav_origin:
        if cur_names:
            return "failed", "Navigation did not succeed or made no progress"
        if is_nav_action and not progressed:
            return "failed", "Navigation did not succeed or made no progress"
        if not is_nav_action and strict_nav_origin and not (progressed or ui_progressed_ok):
            return "failed", "Navigation did not succeed or made no progress"
        if is_nav_action or progressed:
            return "passed", "Navigation succeeded with page/URL progress"
        return "passed", "On-page interaction succeeded after recovery"

    # Relevance check when original failure was typing: only input focus/typing or URL change verifies it.
    ep_act = (pending.get("episode_action") or {}).get("action", "")
    if (orig_act_name == "type" or ep_act == "type") and not url_changed:
        if cur_names:
            return "failed", f"Recovery step triggered {', '.join(sorted(cur_names))}"
        if typed_ok or (act_name in CLICK_ACTIONS and meta.get("input_focused") is True):
            return "passed", "Input field focused or typed text updated after typing failure"
        return "failed", "Unrelated UI action did not establish or update the target input field"

    orig_sc = (pending.get("action_meta") or {}).get("scrollable_container")
    if isinstance(orig_sc, (list, tuple)) and len(orig_sc) == 2 and not url_changed:
        if cur_names:
            return "failed", f"Recovery step triggered {', '.join(sorted(cur_names))}"
        if act_name == "pause_and_memorize_fact" and int(pending.get("watch_steps", 0)) < 1:
            pending["watch_steps"] = int(pending.get("watch_steps", 0)) + 1
            return "pending", "Memorized observation; awaiting next inner-container scroll"
        if act_name in ("scroll", "hscroll") and meta.get("scroll_target") == "inner_container" and meta.get("scroll_moved") is True:
            return "passed", "Scrolled inside the inner scrollable container after recovery"
        return "failed", "Action did not scroll inside the target inner scrollable container"

    if cur_names:
        return "failed", f"Recovery step triggered {', '.join(sorted(cur_names))}"
    if ui_progressed_ok:
        return "passed", "Interactive control, counter, or selection state changed after recovery"
    if typed_ok:
        return "passed", "Typing succeeded in focused input after recovery"
    if click_focused_ok:
        if act_name in CLICK_ACTIONS and not (
            meta.get("input_focused") is True or meta.get("select_focused") is True
        ):
            # Focus-only shift on an inert non-input button/link without DOM change or pixel diff is insufficient.
            if not progressed:
                return "failed", "Click focused a control without any visible or state change"
        return "passed", "Click successfully focused interactive element after recovery"
    if key_focused_ok:
        return "passed", "Keyboard navigation moved to an actionable input or dropdown control"
    if scroll_moved_ok:
        return "passed", "Viewport scrolled to reveal different page content"
    if not progressed:
        return "failed", "Screen and URL remained unchanged after recovery"
    return "passed", f"Screen or URL changed meaningfully after recovery (diff={diff_vs_recovery or 0.0:.2f})"
