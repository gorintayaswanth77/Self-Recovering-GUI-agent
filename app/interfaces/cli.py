"""Command-line interface preserving Fara-Restore arguments, defaults, and exit codes."""
import argparse

from app.agent.orchestrator import run
from app.config import MAX_STEPS
from app.evaluation.fault_injection import parse_fault_config


def build_arg_parser():
    """Build CLI argument parser supporting none, fixed, and full recovery modes."""
    parser = argparse.ArgumentParser(description="Fara browser agent with Fara-Restore recovery.")
    parser.add_argument(
        "--mode",
        choices=["none", "fixed", "full"],
        default="full",
        help="Recovery mode: none (no recovery), fixed (RETRY -> REPLAN -> RESTART -> STOP), or full (adaptive FARA-RESTORE).",
    )
    parser.add_argument("--max-steps", type=int, default=MAX_STEPS, help="Maximum GUI agent steps per run.")
    parser.add_argument(
        "--inject-fault",
        default=None,
        help="Test-only JSON fault injection config (disabled by default), e.g. '{\"step\":2,\"kind\":\"noop\"}'.",
    )
    parser.add_argument("task", nargs="*", help="Task prompt for the browser agent.")
    return parser


def main(argv=None, run_fn=None):
    """Parse CLI arguments and run the browser agent task."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    task_text = " ".join(args.task) or "How many articles does English Wikipedia have?"
    fault_cfg = parse_fault_config(args.inject_fault)
    runner = run_fn or run
    runner(task_text, mode=args.mode, max_steps=args.max_steps, fault_config=fault_cfg)
