"""Centralized configuration, paths, and constants for the GUI agent and Fara-Restore."""
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = PROJECT_ROOT / "prompts"
SYSTEM_PROMPT_PATH = PROMPTS_DIR / "system_prompt.txt"
LEGACY_SYSTEM_PROMPT_PATH = PROJECT_ROOT / "system_prompt.txt"

MODEL = "fara1.5-9b"
LM_STUDIO_BASE_URL = "http://127.0.0.1:1234/v1"
LM_STUDIO_API_KEY = "lm-studio"
LM_STUDIO_TIMEOUT = 600

START_URL = "https://www.bing.com"
WIDTH, HEIGHT = 1440, 900
MODEL_WIDTH, MODEL_HEIGHT = 1152, 720
JPEG_QUALITY = 85
MAX_STEPS = 50
KEEP_IMAGES = 3
RUNS_DIR_NAME = "runs"
UI_SETTINGS_PATH = PROJECT_ROOT / "ui_settings.json"
BACKEND_HOST = "127.0.0.1"
BACKEND_PORT = 8000
FRONTEND_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
]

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

VALID_MODES = ("none", "fixed", "full")
FIXED_SEQUENCE = [RETRY, REPLAN, RESTART, STOP]
STRATEGY_SEQUENCES = {
    "transient_delay": [RETRY, REPLAN, RESTART, STOP],
    "invalid_action": [REPLAN, RESTART, STOP],
    "repeated_loop": [REPLAN, RESTART, STOP],
    "navigation_failure": [RETRY, REPLAN, RESTART, STOP],
    "lost_state": [RESTART, STOP],
}


def load_system_prompt() -> str:
    """Load the Fara system prompt from prompts/system_prompt.txt (with legacy root fallback)."""
    path = SYSTEM_PROMPT_PATH if SYSTEM_PROMPT_PATH.exists() else LEGACY_SYSTEM_PROMPT_PATH
    return path.read_text(encoding="utf-8")


SYSTEM = load_system_prompt()
