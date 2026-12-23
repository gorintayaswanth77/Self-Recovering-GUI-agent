"""Compatibility re-export shim for Fara-Restore recovery components.

All recovery logic now lives under ``app.recovery`` (and prompt helpers under
``app.agent.prompts``). Existing imports from ``recovery`` continue to work
unchanged.
"""
from app.agent.prompts import (
    build_replan_override,
    build_replan_prompt,
    build_restart_note,
    compact_history_for_replan,
    fallback_plan,
)
from app.recovery import *  # noqa: F401,F403
from app.recovery import __all__ as _RECOVERY_ALL

__all__ = list(_RECOVERY_ALL) + [
    "build_replan_override",
    "build_replan_prompt",
    "build_restart_note",
    "compact_history_for_replan",
    "fallback_plan",
]
