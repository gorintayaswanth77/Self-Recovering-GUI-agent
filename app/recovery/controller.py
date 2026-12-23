"""Failure-aware recovery controller selecting RETRY, REPLAN, RESTART, or STOP."""
from app.agent.screenshots import to_thumb
from app.config import (
    CLICK_ACTIONS,
    CONTINUE,
    FIXED_SEQUENCE,
    LEVEL_NAMES,
    REPLAN,
    RESTART,
    RETRY,
    STOP,
    STRATEGY_SEQUENCES,
    VALID_MODES,
)
from app.recovery.diagnoser import classify_failure
from app.recovery.monitor import _action_signature, validate_action
from app.recovery.verification import verify_pending_recovery


class Controller:
    """Recovery controller supporting none, fixed, and adaptive (full) modes."""

    def __init__(self, mode: str = "full", diff_threshold: float = 1.5):
        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported recovery mode: {mode!r}. Expected one of {VALID_MODES}.")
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
        return verify_pending_recovery(
            pending,
            failure_flags,
            context,
            diff_threshold=self.diff_threshold,
            is_invalid_action_fn=self._is_invalid_action,
        )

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
        return classify_failure(failure_flags, context)

    def _select_strategy(self, category: str) -> int:
        """Pick the next untried strategy without repeating failures."""
        sequence = FIXED_SEQUENCE if self.mode == "fixed" else STRATEGY_SEQUENCES.get(category, FIXED_SEQUENCE)
        for level in sequence:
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
                self.mode == "full"
                and prev_level == REPLAN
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
            if context is not None or self.mode == "fixed":
                self.escalation = 3
                self._arm_pending(step, RESTART, failure_flags, context)
                self.pending_recovery["category"] = category
            else:
                # Legacy 2-arg full-mode path resets episode after RESTART while keeping restarted=True.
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
