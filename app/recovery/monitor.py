"""Rule-based pre-action validation, screen-diff monitoring, and failure flag detection."""
from collections import deque
import json

from PIL import Image

from app.agent.screenshots import screenshot_diff, to_thumb
from app.config import (
    BLOCKED_SHORTCUTS,
    CLICK_ACTIONS,
    CTRL_KEYS,
    ERROR_TITLE_MARKERS,
    IGNORED_UNCHANGED_ACTIONS,
)


def _is_valid_coord(coord) -> tuple[bool, bool, str | None]:
    """Validate a [x, y] coordinate pair in normalized 0..1000 viewport space."""
    if not isinstance(coord, (list, tuple)) or len(coord) != 2:
        return False, False, f"Blocked invalid coordinate format {coord}"
    try:
        x = float(coord[0])
        y = float(coord[1])
    except (TypeError, ValueError):
        return False, False, f"Blocked non-numeric coordinate {coord}"
    if x == 0 and y == 0:
        return False, True, None
    if x < 0 or x > 1000 or y < 0 or y > 1000:
        return False, False, f"Blocked out-of-bounds coordinate [{coord[0]}, {coord[1]}] (must be within 0..1000)"
    return True, False, None


def validate_action(action: dict | None) -> tuple[bool, str | None]:
    """Lightweight pre-action validation blocking known-invalid shortcuts and bad coordinates."""
    if not isinstance(action, dict):
        return True, None
    name = action.get("action", "")
    if name == "key":
        keys = {str(k).lower() for k in action.get("keys", [])}
        if keys & CTRL_KEYS:
            bad_keys = sorted(keys & BLOCKED_SHORTCUTS)
            if bad_keys:
                return False, f"Blocked unsupported browser shortcut Ctrl+{bad_keys[0].upper()}"
    elif name == "left_click_drag":
        start_c = action.get("start_coordinate")
        end_c = action.get("coordinate")
        if start_c is None or end_c is None:
            return False, "Blocked left_click_drag: requires distinct start_coordinate and coordinate"
        for label_name, c in (("start_coordinate", start_c), ("coordinate", end_c)):
            ok, is_zero, err = _is_valid_coord(c)
            if is_zero:
                return False, f"Blocked invalid drag {label_name} at [0, 0] via {name}"
            if not ok:
                return False, err or f"Blocked invalid drag {label_name} {c}"
        if list(start_c) == list(end_c):
            return False, "Blocked left_click_drag: start_coordinate and coordinate must differ"
    elif name in CLICK_ACTIONS or name == "mouse_move":
        coord = action.get("coordinate")
        if coord is not None:
            ok, is_zero, err = _is_valid_coord(coord)
            if is_zero:
                return False, f"Blocked invalid click at [0, 0] via {name}"
            if not ok:
                return False, err
    elif name in ("scroll", "hscroll") and action.get("coordinate") is not None:
        ok, is_zero, err = _is_valid_coord(action.get("coordinate"))
        if is_zero:
            return False, f"Blocked invalid scroll coordinate at [0, 0] via {name}"
        if not ok:
            return False, err
    return True, None


def _action_signature(action: dict) -> str:
    """Canonical action string, bucketing click coordinates (16px grid) to catch jitter loops."""
    norm = dict(action)
    if norm.get("action") in CLICK_ACTIONS and isinstance(norm.get("coordinate"), (list, tuple)):
        coord = norm["coordinate"]
        if len(coord) == 2:
            norm["coordinate"] = [int(coord[0]) // 16, int(coord[1]) // 16]
    return json.dumps(norm, sort_keys=True)


class Monitor:
    """Rule-based step monitor that emits failure flags without model calls."""

    def __init__(self, diff_threshold: float = 1.5, max_scroll_streak: int = 6):
        self.diff_threshold = diff_threshold
        self.max_scroll_streak = max_scroll_streak
        self.recent_actions: deque[tuple[str, str]] = deque(maxlen=5)
        self.screen_history: list[tuple[int, str, Image.Image]] = []
        self.inner_scroll_history: list[tuple[int, str, float]] = []
        self.last_memorize_step = 0
        self.active_inner_scroll_url = ""
        self.outer_drift_after_inner = 0
        self.scroll_streak = 0
        self.scroll_streak_url = ""

    def reset_window(self) -> None:
        """Clear recent action, scroll streak, and screen history after a restart."""
        self.recent_actions.clear()
        self.screen_history.clear()
        self.inner_scroll_history.clear()
        self.last_memorize_step = 0
        self.active_inner_scroll_url = ""
        self.outer_drift_after_inner = 0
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
        elif health.get("xhr_error"):
            flags.append(("page_error", str(health["xhr_error"])))
        elif health.get("session_expired"):
            flags.append(("page_error", str(health["session_expired"])))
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
                or meta.get("custom_select_focused") is True
                or meta.get("custom_select_changed") is True
                or meta.get("checked_changed") is True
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
                    or meta.get("scroll_moved") is True
                    or interaction_progressed
                )
                if not focused_ok and diff_score is not None and diff_score < self.diff_threshold:
                    flags.append((
                        "unchanged_screen",
                        f"Screen barely changed after {name} (diff={diff_score:.3f})",
                    ))
            elif name == "mouse_move" and not blocked_reason and diff_score is not None:
                # Single hover moves on normal menus shouldn't fail, but hovering a scrollbar or repeating dead moves must flag.
                move_sig = _action_signature(action)
                repeated_move = any(sig == move_sig for sig, _ in self.recent_actions)
                on_scrollbar = isinstance(meta.get("scrollable_container"), (list, tuple)) and len(meta["scrollable_container"]) == 2
                if (on_scrollbar or repeated_move) and not interaction_progressed and diff_score < self.diff_threshold:
                    why = "hovering scrollbar does not scroll" if on_scrollbar else f"repeated {name}"
                    flags.append((
                        "unchanged_screen",
                        f"Screen barely changed after {why} (diff={diff_score:.3f})",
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
            typed_with_progress = (
                name == "type"
                and meta.get("input_focused") is True
                and (meta.get("value_changed") is True or not (action or {}).get("text"))
            )
            url_changed = before_url is not None and before_url != url
            revisit_hit = False
            if after_thumb is not None and not blocked_reason and not (
                name in IGNORED_UNCHANGED_ACTIONS or typed_with_progress
            ):
                for _, prev_url, prev_thumb in self.screen_history:
                    if prev_url == url:
                        r_diff = screenshot_diff(after_thumb, prev_thumb)
                        if r_diff is not None and r_diff < self.diff_threshold:
                            revisit_hit = True
                            break
            key_with_progress = (
                name == "key"
                and not blocked_reason
                and (
                    meta.get("select_changed") is True
                    or meta.get("ui_changed") is True
                    or meta.get("count_changed") is True
                    or meta.get("focus_changed") is True
                    or (diff_score is not None and diff_score >= self.diff_threshold and not revisit_hit)
                )
            )
            action_with_progress = (
                scrolling_with_progress
                or key_with_progress
                or typed_with_progress
                or url_changed
                or meta.get("select_changed") is True
            )
            action_url = before_url if before_url is not None else url
            key = (_action_signature(action), action_url)
            self.recent_actions.append(key)
            repeat_count = sum(1 for item in self.recent_actions if item == key)
            if repeat_count >= 3 and not action_with_progress:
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
        if action_name == "pause_and_memorize_fact" and not blocked_reason:
            self.last_memorize_step = step
        inner_scroll_moved = bool(
            action_name in {"scroll", "hscroll"}
            and meta.get("scroll_moved") is True
            and meta.get("scroll_target") == "inner_container"
        )
        skip_revisit = (
            action_name in IGNORED_UNCHANGED_ACTIONS
            or typed_with_progress
            or control_progressed
            or inner_scroll_moved
            or (
                action_name in {"scroll", "hscroll"}
                and meta.get("scroll_moved") is False
                and meta.get("at_scroll_edge") is True
            )
        )
        if inner_scroll_moved and not blocked_reason:
            inner_pos = float(meta.get("scroll_after") or 0.0)
            self.outer_drift_after_inner = 0
            if meta.get("at_scroll_edge") is True and inner_pos > 2.0:
                self.active_inner_scroll_url = ""
            else:
                self.active_inner_scroll_url = url
            old_inner = [
                p_step for p_step, p_url, p_pos in self.inner_scroll_history
                if p_url == url and p_step >= self.last_memorize_step and (step - p_step >= 4) and abs(inner_pos - p_pos) <= 30.0
            ]
            if old_inner:
                flags.append((
                    "revisited_screen",
                    f"Inner scroll returned to position ~{round(inner_pos)}px from step {old_inner[0]} on same URL",
                ))
            self.inner_scroll_history.append((step, url, inner_pos))
        elif (
            action is not None
            and not blocked_reason
            and not (before_url is not None and before_url != url)
            and self.active_inner_scroll_url == url
            and action_name in ("scroll", "hscroll", "key")
            and meta.get("scroll_target") == "document"
            and meta.get("scroll_moved") is True
        ):
            vis_in = meta.get("visible_inner_scroll")
            inner_incomplete = (
                isinstance(vis_in, dict)
                and float(vis_in.get("max") or 0.0) > 20.0
                and float(vis_in.get("pos") or 0.0) < float(vis_in.get("max") or 0.0) - 2.0
            )
            pushed_offscreen = vis_in is None and float(meta.get("scroll_after") or 0.0) >= float(meta.get("scroll_before") or 0.0)
            if inner_incomplete or pushed_offscreen:
                self.outer_drift_after_inner += 1
                if self.outer_drift_after_inner >= 2:
                    flags.append((
                        "repeated_action",
                        "Scrolled outer page or page keys repeatedly instead of continuing the active inner scrollable container",
                    ))
        elif before_url is not None and before_url != url:
            self.active_inner_scroll_url = ""
            self.outer_drift_after_inner = 0
        else:
            if action_name != "pause_and_memorize_fact":
                self.outer_drift_after_inner = 0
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
            # Drop pre-progress thumbnails on DOM mutations or inner-container scrolls so low-diff views don't match pre-scroll state.
            if state_mutated or inner_scroll_moved:
                self.prune_stale_screens(url=url, keep_last=0)
            self.screen_history.append((step, url, after_thumb))

        if step >= int(max_steps * 0.8):
            flags.append(("budget", "80%+ budget used"))

        return flags, diff_score
