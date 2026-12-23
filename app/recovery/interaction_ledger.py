"""Persistent interaction state ledger across turns, navigations, and replans."""
from collections import OrderedDict


class InteractionLedger:
    """Bounded persistent ledger of confirmed control state transitions across turns and REPLANs."""

    def __init__(self, max_entries: int = 24):
        self.max_entries = max(1, int(max_entries))
        self.entries: OrderedDict[str, dict] = OrderedDict()

    def clear(self) -> None:
        """Reset all recorded entries (e.g. on full browser restart)."""
        self.entries.clear()

    def on_navigation(
        self,
        before_url: str | None,
        after_url: str | None,
        action_name: str | None = None,
        page_dropdowns: dict[str, str] | None = None,
    ) -> None:
        """Remove transient inputs and reconcile or flag stale control state across navigation."""
        if not self.entries:
            return
        if before_url and after_url and before_url != after_url:
            stale_keys = [
                cid for cid, entry in self.entries.items()
                if entry.get("control_kind") == "input"
            ]
            for cid in stale_keys:
                self.entries.pop(cid, None)

        if isinstance(page_dropdowns, dict) and page_dropdowns:
            for cid, entry in list(self.entries.items()):
                if entry.get("control_kind") != "dropdown":
                    continue
                subj_l = str(entry.get("subject") or "").strip().lower()
                live_opt = page_dropdowns.get(cid)
                if live_opt is None and subj_l:
                    live_opt = page_dropdowns.get(f"label:{subj_l}")
                if live_opt is not None:
                    if str(live_opt).strip() != str(entry.get("current_state") or "").strip():
                        entry["prev_state"] = entry.get("current_state", "")
                        entry["current_state"] = str(live_opt).strip()
                        entry["unconfirmed"] = False
                        entry["url"] = after_url or entry.get("url", "")
                    else:
                        entry["unconfirmed"] = False

        if before_url and after_url and before_url != after_url:
            returned_to_entry = any(
                e.get("url") and e.get("url") == after_url
                for e in self.entries.values()
            )
            if action_name == "history_back" or returned_to_entry:
                for entry in self.entries.values():
                    if entry.get("control_kind") == "dropdown" and not (
                        isinstance(page_dropdowns, dict)
                        and (entry["control_id"] in page_dropdowns or f"label:{str(entry.get('subject') or '').lower()}" in page_dropdowns)
                    ):
                        entry["unconfirmed"] = True
                    elif entry.get("control_kind") in ("button", "control", "checkbox", "radio button", "switch") and entry.get("url") == after_url:
                        entry["unconfirmed"] = True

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

        if meta.get("button_changed") is True or meta.get("control_state_changed") is True or meta.get("checked_changed") is True:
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
                "unconfirmed": False,
                "url": after_url or before_url or "",
                "prev_state": prev_state,
                "current_state": after_lbl,
                "action": act_name,
                "step": step,
            }
            self._upsert(cid, entry)
            return entry

        if meta.get("select_changed") is True or meta.get("custom_select_changed") is True:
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
                "unconfirmed": False,
                "url": after_url or before_url or "",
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
            suffix = " (unconfirmed after navigation)" if item.get("unconfirmed") else ""
            lines.append(f"- {label}: {item['current_state']}{suffix}")
        return lines
