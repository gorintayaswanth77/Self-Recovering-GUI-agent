"""Fara-Restore failure monitoring, diagnosis, verification, ledger, and controller package."""
from app.agent.observations import (
    _format_click_miss_feedback,
    _format_control_inventory,
    _format_control_label,
    format_action_feedback,
    format_focus_observation,
)
from app.agent.screenshots import screenshot_diff, to_thumb
from app.config import (
    BLOCKED_SHORTCUTS,
    CLICK_ACTIONS,
    CONTINUE,
    CTRL_KEYS,
    ERROR_TITLE_MARKERS,
    FIXED_SEQUENCE,
    IGNORED_UNCHANGED_ACTIONS,
    LEVEL_NAMES,
    REPLAN,
    RESTART,
    RETRY,
    STOP,
    STRATEGY_SEQUENCES,
    VALID_MODES,
)
from app.recovery.controller import Controller
from app.recovery.diagnoser import _infer_failed_action_context, classify_failure
from app.recovery.interaction_ledger import InteractionLedger
from app.recovery.monitor import Monitor, _action_signature, _is_valid_coord, validate_action
from app.recovery.verification import (
    _evaluate_scroll_coverage,
    _extract_answer_claims,
    _extract_requested_item_count,
    _parse_small_int,
    _task_requires_exhaustive_scroll,
    check_termination_readiness,
    verify_pending_recovery,
)

__all__ = [
    "BLOCKED_SHORTCUTS",
    "CLICK_ACTIONS",
    "CONTINUE",
    "CTRL_KEYS",
    "Controller",
    "ERROR_TITLE_MARKERS",
    "FIXED_SEQUENCE",
    "IGNORED_UNCHANGED_ACTIONS",
    "InteractionLedger",
    "LEVEL_NAMES",
    "Monitor",
    "REPLAN",
    "RESTART",
    "RETRY",
    "STOP",
    "STRATEGY_SEQUENCES",
    "VALID_MODES",
    "_action_signature",
    "_evaluate_scroll_coverage",
    "_extract_answer_claims",
    "_extract_requested_item_count",
    "_format_click_miss_feedback",
    "_format_control_inventory",
    "_format_control_label",
    "_infer_failed_action_context",
    "_is_valid_coord",
    "_parse_small_int",
    "_task_requires_exhaustive_scroll",
    "check_termination_readiness",
    "classify_failure",
    "format_action_feedback",
    "format_focus_observation",
    "screenshot_diff",
    "to_thumb",
    "validate_action",
    "verify_pending_recovery",
]
