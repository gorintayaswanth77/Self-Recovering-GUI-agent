"""Deterministic test-only browser-action fault injection."""
import json


class FaultInjector:
    """Test-only deterministic failure injector at the browser-action execution layer."""

    def __init__(self, config: dict | None = None):
        self.config = dict(config or {})
        self.enabled = bool(self.config)
        self.kind = str(self.config.get("kind") or "noop")
        if self.kind not in ("noop", "error"):
            raise ValueError(f"Unsupported fault injection kind: {self.kind!r}")
        raw_steps = self.config.get("steps")
        if raw_steps is not None:
            self.steps: set[int] | None = {int(s) for s in raw_steps}
        elif self.config.get("step") is not None:
            self.steps = {int(self.config["step"])}
        else:
            self.steps = None
        act_filter = self.config.get("action")
        self.actions: set[str] | None = (
            {str(a) for a in act_filter}
            if isinstance(act_filter, (list, tuple, set))
            else ({str(act_filter)} if act_filter else None)
        )
        self.error_message = str(self.config.get("error") or "Injected browser action error")
        default_max = 1 if self.steps is None else None
        max_trig = self.config.get("max_triggers", default_max)
        self.max_triggers = int(max_trig) if max_trig is not None else None
        self.events: list[dict] = []
        self.triggered_steps: set[int] = set()

    def match_and_consume(self, step: int, action: dict) -> dict | None:
        if not self.enabled:
            return None
        if self.max_triggers is not None and len(self.events) >= self.max_triggers:
            return None
        if self.steps is not None and step not in self.steps:
            return None
        act_name = str((action or {}).get("action", "") or "")
        if self.actions is not None and act_name not in self.actions:
            return None
        if step in self.triggered_steps:
            return None
        self.triggered_steps.add(step)
        event = {
            "step": step,
            "kind": self.kind,
            "action": dict(action) if isinstance(action, dict) else action,
            "error": self.error_message if self.kind == "error" else None,
        }
        self.events.append(event)
        return event


def parse_fault_config(raw_json: str | None) -> dict | None:
    """Parse CLI --inject-fault JSON string when provided."""
    return json.loads(raw_json) if raw_json else None
