"""Per-step and run-level latency and fault-injection metrics."""


def new_profile_totals() -> dict[str, float]:
    """Create a zeroed cumulative timing breakdown dictionary (in ms)."""
    return {
        "capture_ms": 0.0,
        "preprocess_ms": 0.0,
        "vlm_ms": 0.0,
        "act_ms": 0.0,
        "wait_ms": 0.0,
        "recovery_diag_ms": 0.0,
        "recovery_exec_ms": 0.0,
    }


def new_step_timings() -> dict[str, float]:
    """Create a zeroed per-step timing breakdown dictionary (in ms)."""
    return new_profile_totals()


def accumulate_step_timings(profile_totals: dict[str, float], timings: dict[str, float]) -> None:
    """Accumulate per-step millisecond timings into run-level totals."""
    for key, value in timings.items():
        profile_totals[key] += value


def build_injected_failure_log_entry(record: dict) -> dict:
    """Extract the compact evaluation summary entry for an injected fault step."""
    return {
        **record["injected_failure"],
        "failure_flags": list(record["failure_flags"]),
        "failure_category": record["failure_category"],
        "recovery_strategy": record["recovery_strategy"],
        "escalation_decision": record["escalation_decision"],
    }
