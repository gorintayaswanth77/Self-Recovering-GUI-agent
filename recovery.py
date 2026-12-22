"""Fara-Restore: lightweight rule-based failure monitoring and recovery."""
from collections import OrderedDict, deque
import json
from pathlib import Path
import re

from PIL import Image, ImageChops

CONTINUE = 0
RETRY = 1
REPLAN = 2
RESTART = 3
STOP = 4

LEVEL_NAMES = {
    CONTINUE: "CONTINUE",
    RETRY: "RETRY",
    REPLAN: "REPLAN",
    RESTART: "RESTART",
    STOP: "STOP",
}

BLOCKED_SHORTCUTS = {"f", "t", "w"}
CTRL_KEYS = {"control", "ctrl", "control_l", "control_r"}
CLICK_ACTIONS = {"left_click", "double_click", "triple_click", "right_click"}
IGNORED_UNCHANGED_ACTIONS = {
    "wait",
    "read_page_answer_question",
    "pause_and_memorize_fact",
    "ask_user_question",
}
ERROR_TITLE_MARKERS = (
    "this site can’t be reached",
    "this site can't be reached",
    "404 not found",
    "500 internal server error",
    "502 bad gateway",
    "503 service unavailable",
    "err_name_not_resolved",
    "err_connection_refused",
)


def validate_action(action: dict | None) -> tuple[bool, str | None]:
    """Lightweight pre-action validation blocking known-invalid shortcuts and [0, 0] clicks."""
    if not isinstance(action, dict):
        return True, None
    name = action.get("action", "")
    if name == "key":
        keys = {str(k).lower() for k in action.get("keys", [])}
        if keys & CTRL_KEYS:
            bad_keys = sorted(keys & BLOCKED_SHORTCUTS)
            if bad_keys:
                return False, f"Blocked unsupported browser shortcut Ctrl+{bad_keys[0].upper()}"
    elif name in CLICK_ACTIONS:
        coord = action.get("coordinate")
        if isinstance(coord, (list, tuple)) and len(coord) == 2 and coord[0] == 0 and coord[1] == 0:
            return False, f"Blocked invalid click at [0, 0] via {name}"
    return True, None


def _action_signature(action: dict) -> str:
    """Canonical action string, bucketing click coordinates (16px grid) to catch jitter loops."""
    norm = dict(action)
    if norm.get("action") in CLICK_ACTIONS and isinstance(norm.get("coordinate"), (list, tuple)):
        coord = norm["coordinate"]
        if len(coord) == 2:
            norm["coordinate"] = [int(coord[0]) // 16, int(coord[1]) // 16]
    return json.dumps(norm, sort_keys=True)


class InteractionLedger:
    """Bounded persistent ledger of confirmed control state transitions across turns and REPLANs."""

    def __init__(self, max_entries: int = 24):
        self.max_entries = max(1, int(max_entries))
        self.entries: OrderedDict[str, dict] = OrderedDict()

    def clear(self) -> None:
        """Reset all recorded entries (e.g. on full browser restart)."""
        self.entries.clear()

    def on_navigation(self, before_url: str | None, after_url: str | None) -> None:
        """Remove transient input entries on cross-page navigation while preserving non-input state."""
        if not self.entries or not before_url or not after_url or before_url == after_url:
            return
        stale_keys = [
            cid for cid, entry in self.entries.items()
            if entry.get("control_kind") == "input"
        ]
        for cid in stale_keys:
            self.entries.pop(cid, None)

    def has_entries(self) -> bool:
        """Return True when at least one control state transition is stored."""
        return bool(self.entries)

    def _upsert(self, control_id: str, entry: dict) -> None:
        if control_id in self.entries:
            self.entries.move_to_end(control_id)
        self.entries[control_id] = entry
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)

    def record(
        self,
        step: int,
        action: dict | None,
        meta: dict | None,
        before_url: str | None = None,
        after_url: str | None = None,
    ) -> dict | None:
        """Record a reliable interaction state transition without inventing missing subject labels."""
        if not isinstance(action, dict) or not isinstance(meta, dict) or not meta:
            return None
        if before_url and after_url and before_url != after_url:
            return None
        act_name = str(action.get("action", "") or "")
        if act_name in ("visit_url", "web_search", "history_back", "wait", "terminate", "pause_and_memorize_fact"):
            return None

        raw_key = str(meta.get("control_key") or "").strip()
        ctrl_kind = str(meta.get("control_kind") or "control").strip().lower()

        if meta.get("button_changed") is True or meta.get("control_state_changed") is True:
            raw_subj = str(meta.get("control_subject") or "").strip()
            subj_reliable = bool(raw_subj and meta.get("subject_reliable", True))
            subject = raw_subj if subj_reliable else None
            after_lbl = str(
                meta.get("after_state")
                or meta.get("after_button_label")
                or meta.get("state_after")
                or ""
            ).strip()
            before_lbl = str(
                meta.get("before_state")
                or meta.get("before_button_label")
                or meta.get("state_before")
                or "Previous state"
            ).strip()
            if not after_lbl:
                return None
            if raw_key:
                cid = raw_key
            elif subject:
                cid = f"{ctrl_kind}:{subject.lower()}"
            else:
                cid = f"unidentified:{ctrl_kind}:{step}"
            existing = self.entries.get(cid)
            prev_state = existing["current_state"] if existing else before_lbl
            entry = {
                "control_id": cid,
                "control_kind": ctrl_kind,
                "subject": subject,
                "subject_reliable": subj_reliable,
                "state_reliable": True,
                "prev_state": prev_state,
                "current_state": after_lbl,
                "action": act_name,
                "step": step,
            }
            self._upsert(cid, entry)
            return entry

        if meta.get("select_changed") is True:
            raw_subj = str(meta.get("control_subject") or meta.get("field_label") or "").strip()
            subj_reliable = bool(raw_subj and meta.get("subject_reliable", bool(raw_subj)))
            subject = raw_subj if subj_reliable else None
            cur_opt = str(meta.get("selected_option") or "").strip()
            prev_opt = str(meta.get("before_selected_option") or "Previous option").strip()
            if not cur_opt:
                return None
            cid = raw_key or (f"select:{subject.lower()}" if subject else f"unidentified:select:{step}")
            existing = self.entries.get(cid)
            prev_state = existing["current_state"] if existing else prev_opt
            entry = {
                "control_id": cid,
                "control_kind": "dropdown",
                "subject": subject,
                "subject_reliable": subj_reliable,
                "state_reliable": True,
                "prev_state": prev_state,
                "current_state": cur_opt,
                "action": act_name,
                "step": step,
            }
            self._upsert(cid, entry)
            return entry

        # Never store typed secrets or raw input values in the ledger.
        if act_name == "type" and meta.get("input_focused") is True and meta.get("value_changed") is True:
            raw_subj = str(meta.get("field_label") or meta.get("control_subject") or "").strip()
            subj_reliable = bool(raw_subj and meta.get("subject_reliable", bool(raw_subj)))
            subject = raw_subj if subj_reliable else None
            cid = raw_key or (f"input:{subject.lower()}" if subject else f"unidentified:input:{step}")
            existing = self.entries.get(cid)
            prev_state = existing["current_state"] if existing else "Empty/Previous"
            entry = {
                "control_id": cid,
                "control_kind": "input",
                "subject": subject,
                "subject_reliable": subj_reliable,
                "state_reliable": True,
                "prev_state": prev_state,
                "current_state": "Entered text",
                "action": act_name,
                "step": step,
            }
            self._upsert(cid, entry)
            return entry

        return None

    def format_summary(self, limit: int = 8) -> list[str]:
        """Format recent confirmed states compactly without fabricating missing labels."""
        if not self.entries:
            return []
        recent = list(self.entries.values())[-max(1, int(limit)):]
        lines = []
        for item in recent:
            if item["subject_reliable"] and item["subject"]:
                label = item["subject"]
                if item["control_kind"] not in ("control", "input") and item["control_kind"] not in label.lower():
                    label = f"{label} {item['control_kind']}"
            else:
                kind = item["control_kind"] if item["control_kind"] else "control"
                label = f"Unidentified {kind}"
            lines.append(f"- {label}: {item['current_state']}")
        return lines


def to_thumb(image) -> Image.Image | None:
    """Convert bytes, path, or PIL Image to a 64x64 grayscale thumbnail."""
    if image is None:
        return None
    if isinstance(image, Image.Image):
        img = image
    elif isinstance(image, (bytes, bytearray)):
        from io import BytesIO
        img = Image.open(BytesIO(image))
    elif isinstance(image, (str, Path)):
        img = Image.open(image)
    else:
        return None
    return img.convert("L").resize((64, 64))


def screenshot_diff(img_a, img_b) -> float | None:
    """Mean pixel difference (0-255) on 64x64 grayscale thumbnails."""
    thumb_a = to_thumb(img_a)
    thumb_b = to_thumb(img_b)
    if thumb_a is None or thumb_b is None:
        return None
    diff_bytes = ImageChops.difference(thumb_a, thumb_b).tobytes()
    return sum(diff_bytes) / len(diff_bytes)


class Monitor:
    """Rule-based step monitor that emits failure flags without model calls."""

    def __init__(self, diff_threshold: float = 1.5, max_scroll_streak: int = 6):
        self.diff_threshold = diff_threshold
        self.max_scroll_streak = max_scroll_streak
        self.recent_actions: deque[tuple[str, str]] = deque(maxlen=5)
        self.screen_history: list[tuple[int, str, Image.Image]] = []
        self.scroll_streak = 0
        self.scroll_streak_url = ""

    def reset_window(self) -> None:
        """Clear recent action, scroll streak, and screen history after a restart."""
        self.recent_actions.clear()
        self.screen_history.clear()
        self.scroll_streak = 0
        self.scroll_streak_url = ""

    def prune_stale_screens(self, url: str | None = None, keep_last: int = 1) -> None:
        """Drop stale pre-progress thumbnails for a URL while preserving current state."""
        if not self.screen_history:
            return
        if url is None:
            if keep_last <= 0:
                self.screen_history.clear()
            else:
                self.screen_history = self.screen_history[-keep_last:]
            return
        same_url = [entry for entry in self.screen_history if entry[1] == url]
        other_url = [entry for entry in self.screen_history if entry[1] != url]
        kept_same = same_url[-keep_last:] if keep_last > 0 else []
        merged = other_url + kept_same
        merged.sort(key=lambda entry: entry[0])
        self.screen_history = merged

    def check(
        self,
        step: int,
        max_steps: int,
        action: dict | None,
        url: str,
        before_img=None,
        after_img=None,
        error: str | None = None,
        before_url: str | None = None,
        page_health: dict | None = None,
        action_meta: dict | None = None,
        blocked_reason: str | None = None,
    ) -> tuple[list[tuple[str, str]], float | None]:
        """Run all monitoring rules for a step and return (flags, diff_score)."""
        flags: list[tuple[str, str]] = []
        before_thumb = to_thumb(before_img)
        after_thumb = to_thumb(after_img)
        diff_score = screenshot_diff(before_thumb, after_thumb)
        health = page_health or {}
        meta = action_meta or {}

        if blocked_reason:
            flags.append(("invalid_action", blocked_reason))
        elif error:
            flags.append(("action_error", f"Action error: {error}"))

        cur_url_l = (url or "").lower()
        http_status = health.get("http_status")
        title_l = str(health.get("title", "")).lower()
        if cur_url_l.startswith("chrome-error://"):
            flags.append(("page_error", f"Browser error page loaded ({url})"))
        elif cur_url_l.startswith("about:blank") and step >= 1:
            flags.append(("page_error", "Unexpected navigation to about:blank"))
        elif isinstance(http_status, int) and http_status >= 400:
            flags.append(("page_error", f"HTTP {http_status} navigation error on {url}"))
        elif any(marker in title_l for marker in ERROR_TITLE_MARKERS):
            flags.append(("page_error", f"Browser error page title: {health.get('title')}"))

        if action is not None:
            name = action.get("action", "")

            if not blocked_reason:
                valid, invalid_reason = validate_action(action)
                if not valid and invalid_reason:
                    flags.append(("invalid_action", invalid_reason))

            # Defer to max_scroll_streak so boundary scrolls emit stagnation instead of repeated unchanged_screen.
            scroll_at_boundary = (
                name in {"scroll", "hscroll"}
                and meta.get("scroll_moved") is False
                and meta.get("at_scroll_edge") is True
            )

            interaction_progressed = bool(
                meta.get("select_focused") is True
                or meta.get("select_changed") is True
                or meta.get("button_changed") is True
                or meta.get("count_changed") is True
                or meta.get("ui_changed") is True
            )
            if name == "type" and not blocked_reason:
                if meta.get("select_changed") is True or meta.get("count_changed") is True or meta.get("ui_changed") is True:
                    pass
                elif meta.get("input_focused") is False:
                    flags.append(("unchanged_screen", "Typed text with no input element focused"))
                elif meta.get("input_focused") is True:
                    if action.get("text") and diff_score is not None and diff_score == 0.0 and meta.get("value_changed") is False:
                        flags.append(("unchanged_screen", "Focused input value did not change after typing"))
                elif diff_score is not None and diff_score < self.diff_threshold:
                    flags.append(("unchanged_screen", f"Screen barely changed after {name} (diff={diff_score:.3f})"))
            elif name in CLICK_ACTIONS and not blocked_reason:
                focused_ok = (
                    meta.get("input_focused") is True
                    or meta.get("focus_changed") is True
                    or interaction_progressed
                )
                if not focused_ok and diff_score is not None and diff_score < self.diff_threshold:
                    flags.append((
                        "unchanged_screen",
                        f"Screen barely changed after {name} (diff={diff_score:.3f})",
                    ))
            elif name in {"scroll", "hscroll"} and not blocked_reason:
                if (
                    not scroll_at_boundary
                    and meta.get("scroll_moved") is not True
                    and diff_score is not None
                    and diff_score < self.diff_threshold
                ):
                    flags.append((
                        "unchanged_screen",
                        f"Screen barely changed after {name} (diff={diff_score:.3f})",
                    ))
            elif name == "key" and not blocked_reason:
                focused_ok = (
                    meta.get("input_focused") is True
                    or meta.get("focus_changed") is True
                    or interaction_progressed
                )
                if not focused_ok and diff_score is not None and diff_score < self.diff_threshold:
                    flags.append((
                        "unchanged_screen",
                        f"Screen barely changed after {name} (diff={diff_score:.3f})",
                    ))
            elif not blocked_reason and name not in IGNORED_UNCHANGED_ACTIONS and diff_score is not None:
                if not interaction_progressed and diff_score < self.diff_threshold:
                    flags.append((
                        "unchanged_screen",
                        f"Screen barely changed after {name} (diff={diff_score:.3f})",
                    ))

            scrolling_with_progress = (
                name in {"scroll", "hscroll"}
                and (
                    meta.get("scroll_moved") is True
                    or scroll_at_boundary
                    or (diff_score is not None and diff_score >= self.diff_threshold)
                )
            )
            action_url = before_url if before_url is not None else url
            key = (_action_signature(action), action_url)
            self.recent_actions.append(key)
            repeat_count = sum(1 for item in self.recent_actions if item == key)
            if repeat_count >= 3 and not scrolling_with_progress:
                flags.append((
                    "repeated_action",
                    f"Action '{name}' repeated {repeat_count} times in last 5 steps",
                ))

            if name in {"scroll", "hscroll"} and not blocked_reason and (before_url is None or before_url == url):
                if meta.get("scroll_moved") is True:
                    self.scroll_streak = 0
                    self.scroll_streak_url = url
                else:
                    if self.scroll_streak_url == url:
                        self.scroll_streak += 1
                    else:
                        self.scroll_streak_url = url
                        self.scroll_streak = 1
                    if self.scroll_streak >= self.max_scroll_streak:
                        edge_note = " at page boundary" if meta.get("at_scroll_edge") else ""
                        flags.append((
                            "stagnation",
                            f"Excessive scrolling ({self.scroll_streak} consecutive scrolls{edge_note}) on {url} without scroll progress",
                        ))
            else:
                self.scroll_streak = 0
                self.scroll_streak_url = ""

        action_name = action.get("action", "") if action is not None else ""
        typed_with_progress = (
            action_name == "type"
            and meta.get("input_focused") is True
            and (meta.get("value_changed") is True or not (action or {}).get("text"))
        )
        control_progressed = (
            meta.get("button_changed") is True
            or meta.get("count_changed") is True
            or meta.get("select_changed") is True
            or meta.get("ui_changed") is True
            or (
                action_name in CLICK_ACTIONS | {"key"}
                and (meta.get("focus_changed") is True or meta.get("select_focused") is True)
            )
        )
        state_mutated = (
            typed_with_progress
            or meta.get("button_changed") is True
            or meta.get("count_changed") is True
            or meta.get("select_changed") is True
            or meta.get("ui_changed") is True
        )
        skip_revisit = (
            action_name in IGNORED_UNCHANGED_ACTIONS
            or typed_with_progress
            or control_progressed
            or (
                action_name in {"scroll", "hscroll"}
                and meta.get("scroll_moved") is False
                and meta.get("at_scroll_edge") is True
            )
        )
        same_page_action = (before_url is None or before_url == url) and action_name != "history_back"
        if after_thumb is not None and not blocked_reason and not skip_revisit:
            matches = []
            for prev_step, prev_url, prev_thumb in self.screen_history:
                if prev_url == url:
                    revisit_diff = screenshot_diff(after_thumb, prev_thumb)
                    if revisit_diff is not None and revisit_diff < self.diff_threshold:
                        matches.append((prev_step, revisit_diff))
            old_matches = [m for m in matches if step - m[0] >= 4]
            needed = 1 if same_page_action else 2
            if old_matches and len(matches) >= needed:
                prev_step, revisit_diff = old_matches[0]
                flags.append((
                    "revisited_screen",
                    f"Screen matches step {prev_step} on same URL (diff={revisit_diff:.3f})",
                ))
        if after_thumb is not None and not blocked_reason:
            # Drop pre-progress thumbnails on DOM mutations so post-edit screens don't match pre-edit ones.
            if state_mutated:
                self.prune_stale_screens(url=url, keep_last=0)
            self.screen_history.append((step, url, after_thumb))

        if max_steps > 0 and step >= max_steps * 0.8:
            flags.append(("budget", f"Reached step {step} of {max_steps} (80%+ budget used)"))

        return flags, diff_score


STRATEGY_SEQUENCES = {
    "transient_delay": [RETRY, REPLAN, RESTART, STOP],
    "navigation_failure": [RETRY, REPLAN, RESTART, STOP],
    "invalid_action": [REPLAN, RESTART, STOP],
    "repeated_loop": [REPLAN, RESTART, STOP],
    "lost_state": [RESTART, STOP],
}


class Controller:
    """Failure-aware recovery controller with explicit post-recovery verification."""

    def __init__(self, mode: str = "full", diff_threshold: float = 1.5):
        self.mode = mode
        self.diff_threshold = diff_threshold
        self.escalation = 0
        self.clean_steps = 0
        self.last_flag_step: int | None = None
        self.restarted = False
        self.failed_strategies: set[str] = set()
        self.min_level = 0
        self.pending_recovery: dict | None = None
        self.episode_origin: dict | None = None
        self.failed_coords: list[list[int]] = []
        self.failed_coords_ctx: tuple[str, int] | None = None
        self.click_replan_attempts = 0
        self.last_outcome: dict = {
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
        }

    def update_pending_after_restart(self, url: str, after_img=None) -> None:
        """Align pending RESTART baseline with the post-restart start page state."""
        if self.pending_recovery and self.pending_recovery["level"] == RESTART:
            self.pending_recovery["url_before"] = url
            self.pending_recovery["restart_url"] = url
            self.pending_recovery["thumb_before"] = to_thumb(after_img)

    def _retry_hint(self, failure_flags: list[tuple[str, str]]) -> str:
        """Pick a targeted Level 1 hint based on the highest-priority flag."""
        by_name = dict(failure_flags)
        if "invalid_action" in by_name:
            reason = by_name["invalid_action"]
            if "[0, 0]" in reason or "(0, 0)" in reason or "(0,0)" in reason:
                return "Clicking at (0, 0) hits nothing. Click links or scroll the page instead."
            return "Browser shortcuts are not available. Click links or scroll the page instead."
        if "page_error" in by_name:
            return f"{by_name['page_error']}. Go back or navigate to a valid URL."
        if "action_error" in by_name:
            return "The last action failed or was invalid. Output a valid <tool_call> and try a different action."
        if "stagnation" in by_name:
            return "You have scrolled repeatedly on the same page without progress. Click a link, Next button, or check what you already saw."
        if "repeated_action" in by_name:
            return "You are repeating the same action. Try a different element or approach."
        if "revisited_screen" in by_name:
            return "You returned to a screen you already visited. Try a different link or direction."
        if "unchanged_screen" in by_name and "no input element focused" in by_name["unchanged_screen"].lower():
            return "No input box was focused. Click directly inside the input field before typing."
        return "The last action had no visible effect. Try a different action."

    def clear_failed_coords(self) -> None:
        """Clear failed coordinate memory when view/URL/scroll state changes."""
        self.failed_coords.clear()
        self.failed_coords_ctx = None

    def _record_failed_coord(self, action: dict | None, url: str, meta: dict | None) -> None:
        if not isinstance(action, dict) or action.get("action") not in CLICK_ACTIONS:
            return
        coord = action.get("coordinate")
        if not isinstance(coord, (list, tuple)) or len(coord) != 2:
            return
        scroll_bucket = int((meta or {}).get("scroll_y") or 0) // 40
        ctx_key = (url, scroll_bucket)
        if self.failed_coords_ctx != ctx_key:
            self.failed_coords.clear()
            self.failed_coords_ctx = ctx_key
        pt = [int(coord[0]), int(coord[1])]
        if not any(abs(c[0] - pt[0]) <= 16 and abs(c[1] - pt[1]) <= 16 for c in self.failed_coords):
            self.failed_coords.append(pt)
            if len(self.failed_coords) > 8:
                self.failed_coords.pop(0)

    def is_replan_banned_coord(self, action: dict | None, url: str, scroll_y: int = 0) -> bool:
        """Return True if action clicks an already-failed coordinate after REPLAN forbade it on this view."""
        if self.escalation < REPLAN or not self.failed_coords:
            return False
        if not isinstance(action, dict) or action.get("action") not in CLICK_ACTIONS:
            return False
        coord = action.get("coordinate")
        if not isinstance(coord, (list, tuple)) or len(coord) != 2:
            return False
        scroll_bucket = int(scroll_y or 0) // 40
        if self.failed_coords_ctx != (url, scroll_bucket):
            return False
        cx, cy = int(coord[0]), int(coord[1])
        return any(abs(c[0] - cx) <= 16 and abs(c[1] - cy) <= 16 for c in self.failed_coords)

    def _is_invalid_action(self, action: dict | None) -> bool:
        """Check whether an action is an unsupported shortcut or (0, 0) click."""
        return not validate_action(action)[0]

    def _verify_pending(
        self,
        failure_flags: list[tuple[str, str]],
        context: dict,
    ) -> tuple[str, str]:
        """Verify whether the pending recovery actually resolved the original failure."""
        pending = self.pending_recovery
        assert pending is not None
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
        screen_changed = diff_vs_recovery is not None and diff_vs_recovery >= self.diff_threshold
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
            )
        )
        key_focused_ok = (
            act_name == "key"
            and (
                meta.get("input_focused") is True
                or meta.get("select_focused") is True
                or meta.get("select_changed") is True
            )
        )
        ui_progressed_ok = bool(
            meta.get("button_changed") is True
            or meta.get("count_changed") is True
            or meta.get("select_changed") is True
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

        if "invalid_action" in orig_names:
            if "invalid_action" in cur_names or self._is_invalid_action(action):
                return "failed", "Invalid action was repeated instead of avoided"
            if not interactive_progressed or cur_names:
                return "failed", "Invalid action avoided but no screen or URL progress occurred"
            return "passed", "Invalid action avoided and page state progressed"

        if "revisited_screen" in orig_names:
            if cur_names & {"revisited_screen", "unchanged_screen", "repeated_action"}:
                return "failed", "Agent remained in or returned to previous screen loop"
            if not (progressed or typed_ok):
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

    def _merge_failures(
        self,
        orig_flags: list[tuple[str, str]],
        new_flags: list[tuple[str, str]],
    ) -> list[tuple[str, str]]:
        """Preserve original failure flags while appending any distinct new failure flags."""
        merged = list(orig_flags)
        seen = {(f, r) for f, r in merged}
        for item in new_flags:
            if item not in seen:
                merged.append(item)
                seen.add(item)
        return merged

    def _arm_pending(
        self,
        step: int,
        level: int,
        flags: list[tuple[str, str]],
        context: dict | None,
    ) -> None:
        """Store pending recovery state for verification on the subsequent step."""
        ctx = context or {}
        thumb_src = ctx.get("after_img") if ctx.get("after_img") is not None else ctx.get("before_img")
        act = ctx.get("action")
        ep = self.episode_origin or {}
        self.pending_recovery = {
            "step": step,
            "level": level,
            "strategy": LEVEL_NAMES[level],
            "flags": list(flags),
            "original_failure": [{"flag": f, "reason": r} for f, r in flags],
            "action": act,
            "orig_sig": _action_signature(act) if isinstance(act, dict) else None,
            "action_meta": dict(ctx.get("action_meta") or {}),
            "url_before": ctx.get("url", ""),
            "restart_url": None,
            "thumb_before": to_thumb(thumb_src),
            "clean_recovery_steps": 0,
            "watch_steps": 0,
            "max_watch_steps": 4,
            "required_clean_steps": 2,
            "episode_category": ep.get("category"),
            "episode_action": ep.get("action"),
            "episode_flags": list(ep.get("flags") or []),
        }

    def _classify_failure(
        self,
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

    def _select_strategy(self, category: str) -> int:
        """Pick the next untried strategy for the failure category without repeating failures."""
        for level in STRATEGY_SEQUENCES.get(category, [RETRY, REPLAN, RESTART, STOP]):
            if level == STOP:
                return STOP
            strat = LEVEL_NAMES[level]
            if level < self.min_level or strat in self.failed_strategies:
                continue
            if level == RESTART and self.restarted:
                continue
            return level
        return STOP

    def _reset_episode(self) -> None:
        """Reset per-episode escalation state after verified recovery or 3 clean steps."""
        self.escalation = 0
        self.last_flag_step = None
        self.failed_strategies.clear()
        self.min_level = 0
        self.pending_recovery = None
        self.episode_origin = None
        self.failed_coords.clear()
        self.failed_coords_ctx = None
        self.click_replan_attempts = 0

    def decide(
        self,
        step: int,
        flags: list[tuple[str, str]],
        context: dict | None = None,
    ) -> tuple[int, str | None]:
        """Choose failure-aware recovery level (0-4), verifying any pending recovery first."""
        if self.mode == "none":
            self.last_outcome = {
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
            }
            return CONTINUE, None

        has_budget = any(name == "budget" for name, _ in flags)
        failure_flags = [(name, reason) for name, reason in flags if name != "budget"]
        budget_hint = "You are almost out of steps. Answer now with what you have." if has_budget else None

        raw_flags = list(failure_flags)
        v_status: str | None = None
        v_reason: str | None = None
        prev_strategy: str | None = None
        prev_action: dict | None = None
        prev_was_restart = False

        if self.pending_recovery is not None and context is not None:
            verified = self.pending_recovery
            prev_strategy = verified["strategy"]
            prev_action = verified.get("action")
            prev_was_restart = verified.get("level") == RESTART
            v_status, v_reason = self._verify_pending(failure_flags, context)
            if v_status == "passed":
                cur_act = context.get("action")
                act_name = (cur_act or {}).get("action", "")
                cur_url = str(context.get("url", ""))
                restart_url = verified.get("restart_url") or verified.get("url_before", "")
                moved_off_start = bool(cur_url and restart_url and cur_url != restart_url)
                task_engaged = moved_off_start or act_name in ("visit_url", "web_search", "type", "pause_and_memorize_fact")
                b_status = "passed" if prev_was_restart else None
                t_status = ("progressed" if task_engaged else "start_page_only") if prev_was_restart else "progressed"
                self._reset_episode()
                self.clean_steps = 1
                self.last_outcome = {
                    "failure_category": verified.get("category"),
                    "failure_reason": v_reason,
                    "failed_action": prev_action,
                    "recovery_strategy": prev_strategy,
                    "original_failure": verified["original_failure"],
                    "verification_status": "passed",
                    "verification_reason": v_reason,
                    "browser_recovery_status": b_status,
                    "task_progress_status": t_status,
                    "escalation_decision": "RESET_TO_CONTINUE",
                }
                return CONTINUE, budget_hint
            if v_status == "pending":
                self.clean_steps = 0
                self.last_outcome = {
                    "failure_category": verified.get("category"),
                    "failure_reason": v_reason,
                    "failed_action": prev_action,
                    "recovery_strategy": prev_strategy,
                    "original_failure": verified["original_failure"],
                    "verification_status": "pending",
                    "verification_reason": v_reason,
                    "browser_recovery_status": None,
                    "task_progress_status": None,
                    "escalation_decision": "MONITOR_RECOVERY_WINDOW",
                }
                return CONTINUE, budget_hint
            prev_level = verified["level"]
            allow_refined_click_replan = (
                prev_level == REPLAN
                and verified.get("category") == "transient_delay"
                and self.click_replan_attempts < 2
                and not self.restarted
                and (context.get("action") or {}).get("action") in CLICK_ACTIONS
                and {f for f, _ in failure_flags} == {"unchanged_screen"}
                and (context.get("action") or {}).get("coordinate") is not None
                and verified.get("action") is not None
                and _action_signature(context["action"]) != verified.get("orig_sig")
            )
            if allow_refined_click_replan:
                # Exploratory new click had diff=0 on healthy page: refine REPLAN with target info instead of RESTART.
                self.min_level = REPLAN
            else:
                self.failed_strategies.add(prev_strategy)
                self.min_level = max(self.min_level, prev_level + 1)
            failure_flags = self._merge_failures(verified["flags"], failure_flags)
            self.pending_recovery = None

        if not failure_flags:
            self.clean_steps += 1
            if self.clean_steps >= 3:
                self._reset_episode()
            self.last_outcome = {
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
            }
            return CONTINUE, budget_hint

        self.clean_steps = 0
        orig_failure_dicts = [{"flag": f, "reason": r} for f, r in failure_flags]
        combined_reason = "; ".join(reason for _, reason in failure_flags)
        failed_action = (context or {}).get("action") or prev_action
        b_fail_status = ("passed" if not failure_flags else "failed") if prev_was_restart else None
        t_fail_status = "failed" if v_status == "failed" else None
        if context is not None and any(f in ("unchanged_screen", "repeated_action", "invalid_action") for f, _ in raw_flags):
            self._record_failed_coord(context.get("action"), str(context.get("url", "")), context.get("action_meta"))

        if self.mode == "retry":
            self.last_flag_step = step
            category = self._classify_failure(failure_flags, context)
            hint = self._retry_hint(failure_flags)
            if budget_hint:
                hint = f"{hint} {budget_hint}"
            self._arm_pending(step, RETRY, failure_flags, context)
            self.pending_recovery["category"] = category
            self.last_outcome = {
                "failure_category": category,
                "failure_reason": combined_reason,
                "failed_action": failed_action,
                "recovery_strategy": "RETRY",
                "original_failure": orig_failure_dicts,
                "verification_status": v_status or "pending",
                "verification_reason": v_reason,
                "browser_recovery_status": b_fail_status,
                "task_progress_status": t_fail_status,
                "escalation_decision": f"ESCALATE_{prev_strategy}_TO_RETRY" if v_status == "failed" else "RETRY",
            }
            return RETRY, hint

        within_window = self.last_flag_step is not None and (step - self.last_flag_step) <= 3
        if v_status != "failed" and self.escalation > 0 and not within_window:
            self._reset_episode()

        # In legacy no-context mode, a consecutive failure within window invalidates the prior pending strategy.
        if context is None and self.pending_recovery is not None:
            prev_strategy = self.pending_recovery["strategy"]
            prev_action = self.pending_recovery.get("action")
            self.failed_strategies.add(prev_strategy)
            self.min_level = max(self.min_level, self.pending_recovery["level"] + 1)
            self.pending_recovery = None
            failed_action = failed_action or prev_action

        category = self._classify_failure(failure_flags, context)
        if v_status == "failed" and self.episode_origin is not None:
            raw_names = {f for f, _ in raw_flags}
            if not (raw_names & {"page_error", "invalid_action", "repeated_action", "revisited_screen", "stagnation"}) and category != "lost_state":
                ep_cat = self.episode_origin.get("category")
                if ep_cat:
                    category = ep_cat
        if self.episode_origin is None:
            self.episode_origin = {
                "category": category,
                "flags": list(failure_flags),
                "action": failed_action,
            }
        level = self._select_strategy(category)
        self.last_flag_step = step

        if level == RETRY:
            self.escalation = 1
            hint = self._retry_hint(failure_flags)
            if budget_hint:
                hint = f"{hint} {budget_hint}"
            self._arm_pending(step, RETRY, failure_flags, context)
            self.pending_recovery["category"] = category
            self.last_outcome = {
                "failure_category": category,
                "failure_reason": combined_reason,
                "failed_action": failed_action,
                "recovery_strategy": "RETRY",
                "original_failure": orig_failure_dicts,
                "verification_status": v_status or "pending",
                "verification_reason": v_reason,
                "browser_recovery_status": b_fail_status,
                "task_progress_status": t_fail_status,
                "escalation_decision": f"ESCALATE_{prev_strategy}_TO_RETRY" if v_status == "failed" else f"RETRY({category})",
            }
            return RETRY, hint

        if level == REPLAN:
            self.escalation = 2
            if category == "transient_delay":
                self.click_replan_attempts += 1
            self._arm_pending(step, REPLAN, failure_flags, context)
            self.pending_recovery["category"] = category
            self.last_outcome = {
                "failure_category": category,
                "failure_reason": combined_reason,
                "failed_action": failed_action,
                "recovery_strategy": "REPLAN",
                "original_failure": orig_failure_dicts,
                "verification_status": v_status or "pending",
                "verification_reason": v_reason,
                "browser_recovery_status": b_fail_status,
                "task_progress_status": t_fail_status,
                "escalation_decision": f"ESCALATE_{prev_strategy}_TO_REPLAN" if v_status == "failed" else f"REPLAN({category})",
            }
            return REPLAN, budget_hint

        if level == RESTART:
            self.restarted = True
            if context is not None:
                self.escalation = 3
                self._arm_pending(step, RESTART, failure_flags, context)
                self.pending_recovery["category"] = category
            else:
                # Legacy 2-arg mode resets episode after RESTART while keeping restarted=True.
                self._reset_episode()
            self.last_outcome = {
                "failure_category": category,
                "failure_reason": combined_reason,
                "failed_action": failed_action,
                "recovery_strategy": "RESTART",
                "original_failure": orig_failure_dicts,
                "verification_status": v_status or "pending",
                "verification_reason": v_reason,
                "browser_recovery_status": b_fail_status,
                "task_progress_status": t_fail_status,
                "escalation_decision": f"ESCALATE_{prev_strategy}_TO_RESTART" if v_status == "failed" else f"RESTART({category})",
            }
            return RESTART, None

        reasons = "; ".join(reason for _, reason in failure_flags)
        stop_reason = f"Restart already used and run is still failing: {reasons}"
        self.pending_recovery = None
        self.last_outcome = {
            "failure_category": category,
            "failure_reason": combined_reason,
            "failed_action": failed_action,
            "recovery_strategy": "STOP",
            "original_failure": orig_failure_dicts,
            "verification_status": "failed",
            "verification_reason": v_reason or stop_reason,
            "browser_recovery_status": "failed" if prev_was_restart else None,
            "task_progress_status": "failed",
            "escalation_decision": f"ESCALATE_{prev_strategy}_TO_STOP" if v_status == "failed" else f"STOP({category})",
        }
        return STOP, stop_reason


def format_focus_observation(action_meta: dict | None) -> str | None:
    """Build a temporary single-step observation when a click or Tab focuses an editable input."""
    if not isinstance(action_meta, dict) or action_meta.get("input_focused") is not True:
        return None
    if action_meta.get("select_focused") is True:
        return None
    if "value_changed" in action_meta:
        return None
    label = str(action_meta.get("field_label") or "").strip()
    if label:
        return (
            f"Browser observation: The {label} input is currently focused and ready for typing. "
            "Enter the required text without clicking it again."
        )
    return (
        "Browser observation: An editable text input is currently focused and ready for typing. "
        "Enter the required text without clicking it again."
    )


def format_action_feedback(
    action: dict | None,
    action_meta: dict | None,
    before_url: str | None = None,
    after_url: str | None = None,
) -> str | None:
    """Build a concise structured `Last action result:` line from observed browser state (no sensitive values)."""
    if not isinstance(action, dict) or not isinstance(action_meta, dict) or not action_meta:
        return None
    act_name = str(action.get("action", "") or "")
    if before_url and after_url and before_url != after_url:
        return None
    if act_name in ("visit_url", "web_search", "history_back", "wait", "terminate", "pause_and_memorize_fact"):
        return None

    label = str(action_meta.get("field_label") or "").strip()

    if action_meta.get("select_changed") is True:
        sel = str(action_meta.get("selected_option") or "").strip()
        head = f"{label} dropdown" if label else "Dropdown"
        sel_txt = f" to {sel}" if sel else ""
        return f"Last action result: {head} selection changed{sel_txt}."

    if action_meta.get("select_focused") is True:
        head = f"{label} dropdown" if label else "Dropdown select"
        opts = [str(o).strip() for o in (action_meta.get("select_options") or []) if str(o).strip()]
        cur_opt = str(action_meta.get("selected_option") or "").strip()
        parts = [f"Last action result: {head} is focused."]
        if cur_opt:
            parts.append(f"Current option: {cur_opt}.")
        if opts:
            parts.append(f"Available options: {', '.join(opts)}.")
        parts.append("Select the required option.")
        return " ".join(parts)

    btn_changed = action_meta.get("button_changed") is True or action_meta.get("control_state_changed") is True
    cnt_changed = action_meta.get("count_changed") is True
    if btn_changed or cnt_changed:
        parts = ["Last action result:"]
        after_lbl = str(
            action_meta.get("after_state")
            or action_meta.get("after_button_label")
            or ""
        ).strip()
        raw_subj = str(action_meta.get("control_subject") or "").strip()
        subj_ok = bool(raw_subj and action_meta.get("subject_reliable", True))
        ctrl_kind = str(action_meta.get("control_kind") or "button").strip().lower()
        if btn_changed and after_lbl:
            if subj_ok:
                parts.append(f"{raw_subj} {ctrl_kind} changed to {after_lbl}.")
            else:
                parts.append(f"A {ctrl_kind} changed to {after_lbl}. Subject could not be identified reliably.")
        elif btn_changed:
            if subj_ok:
                parts.append(f"{raw_subj} {ctrl_kind} state updated.")
            else:
                parts.append(f"A {ctrl_kind} state updated. Subject could not be identified reliably.")
        if cnt_changed:
            cnt = action_meta.get("cart_count")
            cnt_kind = str(action_meta.get("count_label") or "Cart count").strip()
            if cnt is not None:
                parts.append(f"{cnt_kind} is {cnt}.")
        return " ".join(parts)

    if action_meta.get("input_focused") is True and act_name in CLICK_ACTIONS | {"key"} and "value_changed" not in action_meta:
        is_pw = bool(action_meta.get("is_password"))
        is_empty = action_meta.get("is_empty")
        head = f"{label} input" if label else ("Password input" if is_pw else "Editable input")
        if is_empty is True:
            state_phrase = "is focused and currently empty"
        elif is_empty is False:
            state_phrase = "is focused and contains existing text"
        else:
            state_phrase = "is focused and ready for typing"
        if is_pw:
            prompt_tail = "Enter the required password."
        elif label and label.lower() in ("username", "password", "email", "search"):
            prompt_tail = f"Enter the {label.lower()}."
        else:
            prompt_tail = "Enter the required text."
        return f"Last action result: {head} {state_phrase}. {prompt_tail}"

    if act_name == "type":
        if action_meta.get("input_focused") is True and action_meta.get("value_changed") is True:
            is_pw = bool(action_meta.get("is_password"))
            head = f"{label} field" if label else ("Password field" if is_pw else "Focused input field")
            return f"Last action result: {head} now contains the entered text."
        if action_meta.get("input_focused") is False:
            return "Last action result: Typing did not update any field because no editable input was focused. Focus the target input first."
        if action_meta.get("input_focused") is True and action_meta.get("value_changed") is False and (action.get("text") or ""):
            return "Last action result: Focused input value remained unchanged after typing."

    if action_meta.get("scrolled_top_miss") is True:
        inv = _format_control_inventory(action_meta, failed_coords=None)
        base = (
            "Last action result: The page is currently scrolled down. "
            "Top navigation controls may be outside the viewport. Scroll up to access them."
        )
        return f"{base} {inv}" if inv else base

    miss_feedback = _format_click_miss_feedback(action, action_meta)
    if miss_feedback:
        return f"Last action result: {miss_feedback}"

    return None


def _format_control_label(ctrl: dict) -> str:
    """Format a visible or offscreen control without ever inventing a missing name."""
    role = str(ctrl.get("role") or "control").strip()
    name = str(ctrl.get("name") or "").strip()
    sticky_tag = "sticky " if ctrl.get("sticky") else ""
    coord = ctrl.get("coord")
    coord_txt = f" at {coord}" if coord is not None else ""
    if name:
        return f"{sticky_tag}{role} '{name}'{coord_txt}"
    return f"{sticky_tag}unnamed {role}{coord_txt}"


def _format_control_inventory(action_meta: dict | None, failed_coords: list[list[int]] | None = None) -> str:
    """Summarize nearby/visible interactive controls and offscreen viewport state concisely."""
    if not isinstance(action_meta, dict):
        return ""
    parts: list[str] = []
    off = action_meta.get("offscreen_counts") or {}
    off_list = action_meta.get("offscreen_controls") or []
    above_n = int(off.get("above", 0) or 0)
    below_n = int(off.get("below", 0) or 0)
    if above_n > 0 or below_n > 0:
        dirs = []
        if above_n > 0:
            dirs.append(f"{above_n} above viewport")
        if below_n > 0:
            dirs.append(f"{below_n} below viewport")
        named_off = [
            f"{str(c.get('role') or 'control')} '{c['name']}' ({c.get('direction', 'offscreen')})"
            for c in off_list
            if str(c.get("name") or "").strip()
        ][:3]
        extra = f": {', '.join(named_off)}" if named_off else ""
        parts.append(f"Offscreen controls ({', '.join(dirs)}){extra}.")

    vis = action_meta.get("visible_controls") or []
    if vis:
        items = [_format_control_label(c) for c in vis[:5]]
        parts.append("Visible enabled controls: " + "; ".join(items) + ".")

    if failed_coords:
        pts = ", ".join(str(c) for c in failed_coords[-4:])
        parts.append(f"Do NOT repeat failed coordinates: {pts}.")
    return " ".join(parts)


def _format_click_miss_feedback(action: dict | None, action_meta: dict | None) -> str | None:
    """Describe what an unsuccessful/low-progress click actually hit and better visible alternatives."""
    if not isinstance(action, dict) or not isinstance(action_meta, dict):
        return None
    if action.get("action") not in CLICK_ACTIONS:
        return None
    hit = action_meta.get("hit_target")
    if not isinstance(hit, dict) or not hit:
        return None
    if (
        action_meta.get("input_focused") is True
        or action_meta.get("select_focused") is True
        or action_meta.get("button_changed") is True
        or action_meta.get("count_changed") is True
    ):
        return None

    coord = action.get("coordinate")
    coord_txt = f" at {coord}" if coord is not None else ""
    kind = hit.get("kind", "")
    parts: list[str] = []
    if kind == "whitespace":
        parts.append(f"The previous click{coord_txt} landed on non-interactive whitespace.")
    elif kind == "image":
        parts.append(f"The clicked coordinate{coord_txt} hit an image rather than an interactive control.")
    elif kind == "non_interactive":
        parts.append(f"The clicked coordinate{coord_txt} hit a non-interactive element rather than an interactive control.")
    elif kind == "interactive":
        role = str(hit.get("role") or "control").strip()
        name = str(hit.get("name") or "").strip()
        name_txt = f"named '{name}'" if name else "whose accessible name could not be determined"
        if hit.get("enabled") is False:
            parts.append(f"The clicked coordinate{coord_txt} hit disabled {role} {name_txt}.")
        else:
            parts.append(f"The clicked coordinate{coord_txt} hit interactive {role} {name_txt}, but its state did not change.")

    scroll_y = int(action_meta.get("scroll_y") or 0)
    off = action_meta.get("offscreen_counts") or {}
    if scroll_y > 0 and (action_meta.get("clicked_top_area") or int(off.get("above", 0) or 0) > 0):
        sticky_vis = [c for c in (action_meta.get("visible_controls") or []) if c.get("sticky")]
        if sticky_vis:
            parts.append(
                f"Page is scrolled down ({scroll_y}px), while sticky controls remain visible; non-sticky top controls may be above the viewport."
            )
        else:
            parts.append(f"The page is currently scrolled down ({scroll_y}px); top controls are outside the viewport. Scroll up before clicking.")

    nearby = action_meta.get("card_controls") or []
    if nearby and kind in ("image", "non_interactive", "whitespace"):
        n_txt = "; ".join(_format_control_label(c) for c in nearby[:2])
        parts.append(f"Nearby interactive controls in that card: {n_txt}.")

    inv = _format_control_inventory(action_meta)
    if inv:
        parts.append(inv)
    return " ".join(parts) if parts else None


def check_termination_readiness(
    task: str,
    answer: str | None,
    current_url: str,
    start_url: str,
    state_history: list[dict] | None = None,
    visited_urls: list[str] | None = None,
    ledger: InteractionLedger | None = None,
    read_page_used: bool = False,
) -> tuple[bool, str | None]:
    """Verify generically whether requested destination observation occurred before terminate."""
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
        if not progressed_after and not read_page_used:
            return (
                False,
                "Cannot terminate yet: controls were updated on the current page, but the requested final view/destination has not been opened and observed yet. Open and inspect the destination view first.",
            )

    return True, None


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
        for cand in ("left_click", "double_click", "triple_click", "right_click", "scroll", "hscroll", "type", "visit_url", "web_search", "history_back", "key"):
            if f"'{cand}'" in joined or f"({cand})" in joined or f"after {cand}" in joined or f"action '{cand}'" in joined:
                act_name = cand
                break

    action_label = act_name or "action"
    if act:
        action_label = json.dumps(act, sort_keys=True)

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


def build_replan_prompt(
    task: str,
    facts: list[str],
    failures: list[str],
    failure_category: str | None = None,
    failed_action: dict | None = None,
    action_meta: dict | None = None,
    failed_coords: list[list[int]] | None = None,
) -> str:
    """Build a text-only prompt asking the model for an action- and failure-specific recovery plan."""
    facts_block = "\n".join(f"- {f}" for f in facts) if facts else "- None yet"
    failures_block = "\n".join(f"- {f}" for f in failures[-5:]) if failures else "- None"
    info = _infer_failed_action_context(failed_action, failures, failure_category, action_meta=action_meta)
    focus_obs = format_action_feedback(failed_action, action_meta)
    focus_line = f"{focus_obs}\n" if focus_obs else ""
    banned_line = (
        f"Failed coordinates on this view (do NOT click again): {', '.join(str(c) for c in failed_coords[-5:])}\n"
        if failed_coords
        else ""
    )
    return (
        f"Task: {task}\n\n"
        f"Failure category: {failure_category or 'general'}\n"
        f"Failed action: {info['action_label']}\n"
        f"{focus_line}"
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
) -> str:
    """Build a prominent action-aware recovery override directive injected into the next VLM request."""
    last_failure = failures[-1] if failures else (failure_reason or "repeated failure detected")
    facts_line = "; ".join(facts[-4:]) if facts else "None yet"
    info = _infer_failed_action_context(
        failed_action, failures, failure_category, failure_reason, action_meta=action_meta
    )
    focus_obs = format_action_feedback(failed_action, action_meta)
    parts = [
        "RECOVERY OVERRIDE (REPLAN):",
        f"Failed action: {info['action_label']}",
        f"Failure category: {failure_category or 'general'}",
        f"Why recovery triggered: {failure_reason or last_failure}",
    ]
    if focus_obs:
        parts.append(focus_obs)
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
) -> str:
    """Build the fresh start message after Level 3 RESTART."""
    facts_block = "\n".join(f"- {f}" for f in facts) if facts else "- None yet"
    failures_block = "\n".join(f"- {f}" for f in failures[-8:]) if failures else "- None"
    last_failure = failures[-1] if failures else "previous steps stalled without progress"
    cat_note = f" ({failure_category})" if failure_category else ""
    return (
        "FRESH BROWSER SESSION (RESTARTED):\n"
        f"The browser was restarted{cat_note} back to the start page because earlier attempts failed to recover: {last_failure}.\n"
        "You are now in a fresh browser session with clean history.\n\n"
        f"Original task objective:\n{task}\n\n"
        "What already failed (do NOT blindly repeat that failed approach):\n"
        f"{failures_block}\n\n"
        f"Memorised facts so far:\n{facts_block}\n\n"
        "Reassess the current page screenshot and choose an appropriate next action toward the task objective."
    )
