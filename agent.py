"""Root CLI entrypoint and backward-compatible facade for FARA-RESTORE.

Core agent, recovery, evaluation, and interface implementations live under
``app/``. Importing symbols or monkeypatching module attributes on ``agent``
remains supported for existing scripts and tests.
"""
from contextlib import contextmanager

from playwright.sync_api import sync_playwright

import app.agent.model as _model_mod
import app.agent.orchestrator as _orchestrator_mod
from app.agent.actions import (
    _is_page_nav_key_action,
    _is_select_key_action,
    _is_tab_key_action,
    act,
    can_chain_action,
)
from app.agent.browser import (
    _extract_task_start_url,
    _is_relevant_xhr_failure,
    _recover_live_page,
    attach_nav_listener,
    settle_after,
)
from app.agent.model import (
    InferenceError,
    _inspect_api_error,
    ask_model,
    ask_text,
    client,
    parse,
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
    _scroll_axis_state,
    _summarize_completed_step,
    format_action_feedback,
    format_focus_observation,
    observe,
    read_accessible_text,
)
from app.agent.prompts import (
    _clone_messages,
    _extract_task_header,
    _payload_signature,
    build_replan_override,
    build_replan_prompt,
    build_restart_note,
    compact_history_for_replan,
    fallback_plan,
    trim,
)
from app.agent.screenshots import capture_screenshot, encode_for_model, screenshot_diff, to_thumb
from app.config import (
    BLOCKED_SHORTCUTS,
    CLICK_ACTIONS,
    CONTINUE,
    CTRL_KEYS,
    ERROR_TITLE_MARKERS,
    FIXED_SEQUENCE,
    HEIGHT,
    IGNORED_UNCHANGED_ACTIONS,
    JPEG_QUALITY,
    KEEP_IMAGES,
    LEVEL_NAMES,
    LM_STUDIO_API_KEY,
    LM_STUDIO_BASE_URL,
    LM_STUDIO_TIMEOUT,
    MAX_STEPS,
    MODEL,
    MODEL_HEIGHT,
    MODEL_WIDTH,
    REPLAN,
    RESTART,
    RETRY,
    START_URL,
    STOP,
    STRATEGY_SEQUENCES,
    SYSTEM,
    VALID_MODES,
    WIDTH,
)
from app.evaluation.fault_injection import FaultInjector, parse_fault_config
from app.interfaces.cli import build_arg_parser, main as _cli_main
from app.recovery import (
    Controller,
    InteractionLedger,
    Monitor,
    check_termination_readiness,
    validate_action,
)


@contextmanager
def _forward_module_patches():
    """Mirror monkeypatched attributes on ``agent`` into submodules during a call."""
    targets = (
        (_orchestrator_mod, (
            "sync_playwright", "ask_model", "ask_text", "START_URL", "MAX_STEPS",
            "act", "capture_screenshot", "observe", "force_final_answer", "parse_actions",
        )),
        (_model_mod, ("ask_model", "ask_text", "MODEL", "SYSTEM", "client")),
    )
    saved = []
    for mod, names in targets:
        for name in names:
            saved.append((mod, name, getattr(mod, name)))
            setattr(mod, name, globals()[name])
    try:
        yield
    finally:
        for mod, name, orig in reversed(saved):
            setattr(mod, name, orig)


def force_final_answer(history, reason):
    """Compatibility wrapper forwarding patched model hooks to ``app.agent.model``."""
    with _forward_module_patches():
        return _model_mod.force_final_answer(history, reason)


def run(task, mode="full", max_steps=MAX_STEPS, fault_config=None, hooks=None, model_url=None, run_dir=None):
    """Run the Fara-Restore agent loop while honoring module-level patches on ``agent``."""
    with _forward_module_patches():
        return _orchestrator_mod.run(
            task,
            mode=mode,
            max_steps=max_steps,
            fault_config=fault_config,
            hooks=hooks,
            model_url=model_url,
            run_dir=run_dir,
        )


def main(argv=None):
    """Parse CLI arguments and dispatch to ``agent.run``."""
    return _cli_main(argv=argv, run_fn=run)


if __name__ == "__main__":
    main()
