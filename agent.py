import argparse, base64, io, json, re, time
from pathlib import Path
from urllib.parse import quote_plus

from openai import BadRequestError, OpenAI
from PIL import Image
from playwright.sync_api import sync_playwright

from recovery import (
    CLICK_ACTIONS,
    CONTINUE,
    RETRY,
    REPLAN,
    RESTART,
    STOP,
    Controller,
    InteractionLedger,
    Monitor,
    build_replan_override,
    build_replan_prompt,
    build_restart_note,
    check_termination_readiness,
    compact_history_for_replan,
    fallback_plan,
    format_action_feedback,
    format_focus_observation,
    screenshot_diff,
    validate_action,
)

MODEL = "fara1.5-9b"
START_URL = "https://www.bing.com"
WIDTH, HEIGHT = 1440, 900
MODEL_WIDTH, MODEL_HEIGHT = 1152, 720
JPEG_QUALITY = 85
MAX_STEPS = 50
KEEP_IMAGES = 3   # older screenshots are dropped to save context

client = OpenAI(base_url="http://127.0.0.1:1234/v1", api_key="lm-studio", timeout=600)
SYSTEM = (Path(__file__).parent / "system_prompt.txt").read_text(encoding="utf-8")


def _is_tab_key_action(action):
    """Return True when action presses Tab (focus navigation across fields)."""
    if not isinstance(action, dict) or action.get("action") != "key":
        return False
    return "tab" in {str(k).lower() for k in action.get("keys", [])}


def _is_select_key_action(action):
    """Return True when key action could alter a focused native <select> option."""
    if not isinstance(action, dict) or action.get("action") != "key":
        return False
    keys = {str(k).lower() for k in action.get("keys", [])}
    return bool(keys & {"arrowdown", "arrowup", "enter", "space", " ", "pageup", "pagedown", "home", "end"})


def _inspect_click_focus(page, action):
    """Inspect active focus, select options, button label changes, badge deltas, and top-miss scroll offset."""
    act_name = (action or {}).get("action", "")
    if act_name == "key":
        arg = [None, None]
    else:
        coord = (action or {}).get("coordinate") or []
        if len(coord) != 2:
            return {}
        arg = [float(coord[0]) * WIDTH / 1000.0, float(coord[1]) * HEIGHT / 1000.0]
    try:
        meta = page.evaluate(
            """([cx, cy]) => {
                const el = document.activeElement;
                const prev = window.__faraPrevActive;
                const preClick = window.__faraPreClick || {};
                const tag = el ? el.tagName : "";
                const inputType = el && el.type ? String(el.type).toLowerCase() : "";
                const isSelect = tag === "SELECT";
                const nonTextInput = tag === "INPUT" && (
                    inputType === "button" || inputType === "submit" ||
                    inputType === "reset" || inputType === "image" ||
                    inputType === "hidden" || inputType === "checkbox" || inputType === "radio"
                );
                const editable = !!el && !el.disabled && !el.readOnly && !isSelect && (
                    (tag === "INPUT" && !nonTextInput) ||
                    tag === "TEXTAREA" || el.isContentEditable
                );
                const role = el ? (el.getAttribute("role") || "").toLowerCase() : "";
                const atPoint = (cx !== null && cy !== null) ? document.elementFromPoint(cx, cy) : null;
                const hitActive = !!el && !!atPoint && (el === atPoint || el.contains(atPoint));
                const focusChanged = !!el && el !== document.body && el !== document.documentElement && el !== prev;
                const interactive = editable || isSelect || tag === "BUTTON" || tag === "A" || tag === "OPTION"
                    || tag === "SUMMARY" || role === "button" || role === "link" || role === "textbox"
                    || role === "searchbox" || role === "combobox" || role === "tab" || role === "menuitem";
                const selectFocused = Boolean(isSelect && (focusChanged || hitActive));
                const inputFocused = Boolean(editable && (focusChanged || hitActive));
                const out = {
                    input_focused: inputFocused,
                    focus_changed: Boolean(focusChanged && interactive),
                };

                function extractLabel(node, itype) {
                    if (!node) return "";
                    let label = (node.getAttribute("aria-label") || node.getAttribute("placeholder") || "").trim();
                    if (!label && node.id) {
                        try {
                            const lbl = document.querySelector('label[for="' + CSS.escape(node.id) + '"]');
                            if (lbl) label = (lbl.innerText || lbl.textContent || "").trim();
                        } catch (e) {}
                    }
                    if (!label && typeof node.closest === "function") {
                        const wrapLbl = node.closest("label");
                        if (wrapLbl) label = (wrapLbl.innerText || wrapLbl.textContent || "").trim();
                    }
                    if (!label) {
                        label = (node.getAttribute("name") || node.id || "").replace(/[_-]+/g, " ").trim();
                    }
                    if (!label && itype === "password") label = "Password";
                    return label.replace(/\\s+/g, " ").trim().slice(0, 40);
                }

                function extractControlSubject(node, beforeTxt, afterTxt) {
                    if (!node) return {subject: "", reliable: false};
                    const lblBy = (node.getAttribute("aria-labelledby") || "").trim();
                    if (lblBy) {
                        const txt = lblBy.split(/\\s+/)
                            .map(id => document.getElementById(id))
                            .filter(Boolean)
                            .map(n => n.innerText || n.textContent || "")
                            .join(" ")
                            .replace(/\\s+/g, " ").trim();
                        if (txt && txt.length <= 80 && txt !== beforeTxt && txt !== afterTxt) {
                            return {subject: txt, reliable: true};
                        }
                    }
                    if (node.id) {
                        try {
                            const lbl = document.querySelector('label[for="' + CSS.escape(node.id) + '"]');
                            if (lbl) {
                                const txt = (lbl.innerText || lbl.textContent || "").replace(/\\s+/g, " ").trim();
                                if (txt && txt.length <= 80 && txt !== beforeTxt && txt !== afterTxt) {
                                    return {subject: txt, reliable: true};
                                }
                            }
                        } catch (e) {}
                    }
                    const container = typeof node.closest === "function"
                        ? node.closest("article, li, tr, [role='listitem'], [role='row'], [class*='card' i], [class*='item' i], [class*='product' i]")
                        : null;
                    if (container) {
                        const cands = Array.from(
                            container.querySelectorAll("h1, h2, h3, h4, [role='heading'], [class*='title' i], [class*='name' i]")
                        ).filter(n => !node.contains(n) && !n.contains(node) && (n.offsetWidth > 0 || n.offsetHeight > 0));
                        // Keep leaf title candidates so nested heading+anchor wrappers count once.
                        const leafCands = cands.filter(n => !cands.some(other => other !== n && n.contains(other)));
                        const uniq = [];
                        for (const n of leafCands) {
                            const txt = (n.innerText || n.textContent || "").replace(/\\s+/g, " ").trim();
                            if (!txt || txt.length > 80 || txt === beforeTxt || txt === afterTxt) continue;
                            if (!uniq.includes(txt)) uniq.push(txt);
                        }
                        if (uniq.length === 1) {
                            return {subject: uniq[0], reliable: true};
                        }
                    }
                    return {subject: "", reliable: false};
                }

                if (selectFocused && el) {
                    out.select_focused = true;
                    const label = extractLabel(el, inputType);
                    if (label) {
                        out.field_label = label;
                        out.control_subject = label;
                        out.subject_reliable = true;
                    } else {
                        out.subject_reliable = false;
                    }
                    const opts = Array.from(el.options || [])
                        .map(o => (o.textContent || "").replace(/\\s+/g, " ").trim())
                        .filter(Boolean)
                        .slice(0, 8);
                    if (opts.length) out.select_options = opts;
                    const selOpt = (el.options && el.selectedIndex >= 0)
                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                        : "";
                    if (selOpt) out.selected_option = selOpt;
                    if (preClick.selectVal !== undefined && preClick.selectVal !== null && String(el.value || "") !== String(preClick.selectVal)) {
                        out.select_changed = true;
                        if (preClick.selectOptionText) out.before_selected_option = preClick.selectOptionText;
                    }
                } else if (inputFocused && el) {
                    const label = extractLabel(el, inputType);
                    if (label) out.field_label = label;
                    const curVal = el.value !== undefined ? String(el.value) : (el.textContent || "");
                    out.is_empty = curVal.length === 0;
                    if (inputType === "password") out.is_password = true;
                }

                const postCtrl = (preClick.ctrl && preClick.ctrl.isConnected)
                    ? preClick.ctrl
                    : (atPoint ? (atPoint.closest("button, a, input, select, textarea, summary, [role='button'], [role='switch'], [role='checkbox'], [role='tab']") || atPoint) : null);
                if (postCtrl && preClick.hadCtrl) {
                    const pTag = postCtrl.tagName || "";
                    const pRole = (postCtrl.getAttribute("role") || "").toLowerCase();
                    if (pTag === "BUTTON" || pTag === "A" || pTag === "INPUT" || pTag === "SUMMARY"
                        || pRole === "button" || pRole === "switch" || pRole === "checkbox" || pRole === "tab") {
                        const postText = (
                            (postCtrl.value !== undefined && pTag === "INPUT" ? postCtrl.value : postCtrl.textContent)
                            || postCtrl.getAttribute("aria-label") || ""
                        ).replace(/\\s+/g, " ").trim().slice(0, 60);
                        const postPressed = postCtrl.getAttribute("aria-pressed") || "";
                        const postExpanded = postCtrl.getAttribute("aria-expanded") || "";
                        const postSelected = postCtrl.getAttribute("aria-selected") || "";
                        const postDisabled = Boolean(postCtrl.disabled || postCtrl.getAttribute("aria-disabled") === "true");
                        let transitionBefore = "";
                        let transitionAfter = "";
                        if (postText && preClick.ctrlText && postText !== preClick.ctrlText) {
                            transitionBefore = preClick.ctrlText;
                            transitionAfter = postText;
                        } else if (postExpanded !== (preClick.ctrlExpanded || "") && (postExpanded === "true" || postExpanded === "false")) {
                            transitionBefore = preClick.ctrlExpanded === "true" ? "Expanded" : "Collapsed";
                            transitionAfter = postExpanded === "true" ? "Expanded" : "Collapsed";
                        } else if ((postPressed !== (preClick.ctrlPressed || "") && (postPressed === "true" || postPressed === "false"))
                                   || (postSelected !== (preClick.ctrlSelected || "") && (postSelected === "true" || postSelected === "false"))) {
                            const isNowSel = postPressed === "true" || postSelected === "true";
                            transitionBefore = isNowSel ? "Unselected" : "Selected";
                            transitionAfter = isNowSel ? "Selected" : "Unselected";
                        } else if (Boolean(preClick.ctrlDisabled) !== postDisabled) {
                            transitionBefore = preClick.ctrlDisabled ? "Disabled" : "Enabled";
                            transitionAfter = postDisabled ? "Disabled" : "Enabled";
                        }
                        if (transitionAfter) {
                            out.button_changed = true;
                            out.control_kind = (pTag === "BUTTON" || pRole === "button" || (pTag === "INPUT" && nonTextInput)) ? "button" : "control";
                            out.before_button_label = transitionBefore;
                            out.after_button_label = transitionAfter;
                            const subjInfo = extractControlSubject(postCtrl, transitionBefore, transitionAfter);
                            out.subject_reliable = subjInfo.reliable;
                            if (subjInfo.reliable && subjInfo.subject) {
                                out.control_subject = subjInfo.subject;
                            }
                            if (preClick.ctrlKey && !subjInfo.reliable) {
                                out.control_key = preClick.ctrlKey;
                            }
                        }
                    }
                }

                if (preClick.hadBadgeCheck) {
                    const badgeNodes = document.querySelectorAll(
                        "[aria-label*='cart' i], [class*='badge' i], [class*='cart' i], [data-test*='cart' i]"
                    );
                    let postCount = null;
                    let postKind = preClick.countLabel || "Counter";
                    for (const node of badgeNodes) {
                        if (!node || (node.offsetWidth === 0 && node.offsetHeight === 0)) continue;
                        const txt = (node.textContent || "").trim();
                        if (/^\\d{1,3}$/.test(txt)) {
                            postCount = txt;
                            const hintAttr = `${node.className || ""} ${node.getAttribute("aria-label") || ""} ${node.getAttribute("data-test") || ""}`.toLowerCase();
                            if (hintAttr.includes("cart")) postKind = "Cart count";
                            break;
                        }
                    }
                    if (postCount !== preClick.cartCount) {
                        out.count_changed = true;
                        out.cart_count = postCount !== null ? postCount : "0";
                        out.count_label = postKind;
                    }
                }
                if (
                    cx !== null && cy !== null
                    && !out.input_focused && !out.select_focused
                    && !out.button_changed && !out.count_changed
                ) {
                    const vw = window.innerWidth || 1440;
                    const vh = window.innerHeight || 900;
                    const sy = window.scrollY || window.pageYOffset || 0;
                    const topZone = vh * 0.25;
                    if (sy > 0) {
                        out.scroll_y = Math.round(sy);
                        if (cy <= topZone) {
                            out.clicked_top_area = true;
                        }
                    }

                    const interactiveSel = "button, a[href], input:not([type='hidden']), select, textarea, summary, [role='button'], [role='link'], [role='combobox'], [role='menuitem'], [role='tab'], [role='switch'], [role='checkbox'], [role='radio'], [contenteditable='true']";
                    function getAccName(node) {
                        if (!node) return "";
                        let txt = (node.getAttribute("aria-label") || "").trim();
                        if (!txt) {
                            const lblBy = (node.getAttribute("aria-labelledby") || "").trim();
                            if (lblBy) {
                                txt = lblBy.split(/\\s+/)
                                    .map(id => document.getElementById(id))
                                    .filter(Boolean)
                                    .map(n => n.innerText || n.textContent || "")
                                    .join(" ").trim();
                            }
                        }
                        if (!txt && node.id) {
                            try {
                                const lbl = document.querySelector('label[for="' + CSS.escape(node.id) + '"]');
                                if (lbl) txt = (lbl.innerText || lbl.textContent || "").trim();
                            } catch (e) {}
                        }
                        if (!txt && typeof node.closest === "function") {
                            const wrap = node.closest("label");
                            if (wrap) txt = (wrap.innerText || wrap.textContent || "").trim();
                        }
                        if (!txt) txt = (node.getAttribute("title") || node.getAttribute("alt") || "").trim();
                        if (!txt && node.tagName === "INPUT") {
                            const it = String(node.type || "").toLowerCase();
                            if (it === "button" || it === "submit" || it === "reset") txt = String(node.value || "").trim();
                            else txt = (node.getAttribute("placeholder") || "").trim();
                        }
                        if (!txt) {
                            const img = node.querySelector && node.querySelector("img[alt]");
                            if (img) txt = (img.getAttribute("alt") || "").trim();
                        }
                        if (!txt) {
                            const svgTitle = node.querySelector && node.querySelector("svg > title");
                            if (svgTitle) txt = (svgTitle.textContent || "").trim();
                        }
                        if (!txt) txt = (node.innerText || node.textContent || "").trim();
                        return txt.replace(/\\s+/g, " ").trim().slice(0, 60);
                    }
                    function isStickyOrFixed(node) {
                        let cur = node;
                        for (let i = 0; cur && cur !== document.documentElement && i < 6; i++) {
                            try {
                                const pos = window.getComputedStyle(cur).position;
                                if (pos === "fixed" || pos === "sticky") return true;
                            } catch (e) {}
                            cur = cur.parentElement;
                        }
                        return false;
                    }
                    function isNodeVisible(node, st) {
                        if (!node) return false;
                        if (st && (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") === 0)) return false;
                        const r = node.getBoundingClientRect();
                        return r.width > 0 && r.height > 0;
                    }
                    function normBox(r) {
                        return [
                            Math.round(r.left * 1000 / vw),
                            Math.round(r.top * 1000 / vh),
                            Math.round(r.right * 1000 / vw),
                            Math.round(r.bottom * 1000 / vh),
                        ];
                    }
                    function ctrlRecord(node) {
                        const r = node.getBoundingClientRect();
                        const nTag = node.tagName.toLowerCase();
                        const nRole = (node.getAttribute("role") || "").toLowerCase() || (nTag === "a" ? "link" : nTag);
                        return {
                            role: nRole,
                            name: getAccName(node),
                            coord: [
                                Math.round((r.left + r.width / 2) * 1000 / vw),
                                Math.round((r.top + r.height / 2) * 1000 / vh),
                            ],
                            bbox: normBox(r),
                            sticky: isStickyOrFixed(node),
                        };
                    }

                    const nearestCtrl = (atPoint && typeof atPoint.closest === "function") ? atPoint.closest(interactiveSel) : null;
                    if (!atPoint || atPoint === document.body || atPoint === document.documentElement) {
                        out.hit_target = {kind: "whitespace"};
                    } else if (nearestCtrl) {
                        const r = nearestCtrl.getBoundingClientRect();
                        const nTag = nearestCtrl.tagName.toLowerCase();
                        const nRole = (nearestCtrl.getAttribute("role") || "").toLowerCase() || (nTag === "a" ? "link" : nTag);
                        out.hit_target = {
                            kind: "interactive",
                            tag: nTag,
                            raw_tag: atPoint.tagName.toLowerCase(),
                            via_ancestor: nearestCtrl !== atPoint,
                            role: nRole,
                            name: getAccName(nearestCtrl),
                            enabled: !(nearestCtrl.disabled || nearestCtrl.getAttribute("aria-disabled") === "true"),
                            sticky: isStickyOrFixed(nearestCtrl),
                            bbox: normBox(r),
                        };
                    } else {
                        const rTag = atPoint.tagName.toLowerCase();
                        const hasText = Array.from(atPoint.childNodes || []).some(n => n.nodeType === 3 && n.textContent && n.textContent.trim().length > 0);
                        const hKind = (rTag === "img" || rTag === "picture" || rTag === "svg")
                            ? "image"
                            : (hasText ? "non_interactive" : "whitespace");
                        out.hit_target = {kind: hKind, raw_tag: rTag};
                        const card = typeof atPoint.closest === "function"
                            ? atPoint.closest("article, li, tr, [role='listitem'], [role='row'], [class*='card' i], [class*='item' i], [class*='product' i]")
                            : null;
                        if (card) {
                            const nearby = [];
                            for (const n of card.querySelectorAll(interactiveSel)) {
                                if (n.disabled || n.getAttribute("aria-disabled") === "true") continue;
                                const r = n.getBoundingClientRect();
                                if (r.width <= 0 || r.height <= 0) continue;
                                if (r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw) {
                                    nearby.push(ctrlRecord(n));
                                    if (nearby.length >= 3) break;
                                }
                            }
                            if (nearby.length) out.card_controls = nearby;
                        }
                    }

                    const allCtrls = document.querySelectorAll(interactiveSel);
                    const visCtrls = [];
                    const offCtrls = [];
                    let aboveCount = 0;
                    let belowCount = 0;
                    for (const node of allCtrls) {
                        if (node.disabled || node.getAttribute("aria-disabled") === "true") continue;
                        let st = null;
                        try { st = window.getComputedStyle(node); } catch (e) {}
                        if (!isNodeVisible(node, st)) continue;
                        const r = node.getBoundingClientRect();
                        const inVp = r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
                        if (inVp) {
                            const rec = ctrlRecord(node);
                            const midX = r.left + r.width / 2;
                            const midY = r.top + r.height / 2;
                            rec._dist = Math.hypot(midX - cx, midY - cy);
                            visCtrls.push(rec);
                        } else {
                            let dir = "offscreen";
                            if (r.bottom <= 0) {
                                dir = "above";
                                aboveCount += 1;
                            } else if (r.top >= vh) {
                                dir = "below";
                                belowCount += 1;
                            } else {
                                dir = r.right <= 0 ? "left" : "right";
                            }
                            if (offCtrls.length < 8) {
                                const nTag = node.tagName.toLowerCase();
                                const nRole = (node.getAttribute("role") || "").toLowerCase() || (nTag === "a" ? "link" : nTag);
                                const nm = getAccName(node);
                                if (nm) {
                                    offCtrls.push({role: nRole, name: nm, direction: dir});
                                }
                            }
                        }
                    }
                    visCtrls.sort((a, b) => {
                        const aPrio = (a.sticky ? 0 : 1) + (a.name ? 0 : 2);
                        const bPrio = (b.sticky ? 0 : 1) + (b.name ? 0 : 2);
                        if (aPrio !== bPrio) return aPrio - bPrio;
                        return a._dist - b._dist;
                    });
                    if (visCtrls.length) {
                        out.visible_controls = visCtrls.slice(0, 10).map(({_dist, ...rest}) => rest);
                    }
                    if (aboveCount > 0 || belowCount > 0 || offCtrls.length) {
                        out.offscreen_counts = {above: aboveCount, below: belowCount};
                        if (offCtrls.length) out.offscreen_controls = offCtrls.slice(0, 6);
                    }
                }
                return out;
            }""",
            arg,
        )
        return meta if isinstance(meta, dict) else {}
    except Exception:
        return {}


def _summarize_completed_step(action, action_meta, before_url, after_url):
    """Create a concise, non-sensitive summary of completed step progress for REPLAN history."""
    if not isinstance(action, dict):
        return None
    name = action.get("action", "")
    meta = action_meta if isinstance(action_meta, dict) else {}
    if before_url and after_url and before_url != after_url:
        return f"navigated to {after_url[:80]}"
    if name == "type" and meta.get("input_focused") is True and meta.get("value_changed") is True:
        label = str(meta.get("field_label") or "").strip()
        return f"entered {label}" if label else "entered text into focused field"
    if meta.get("select_changed") is True:
        label = str(meta.get("field_label") or "dropdown").strip()
        sel = str(meta.get("selected_option") or "").strip()
        return f"selected {sel} in {label}" if sel else f"changed {label} selection"
    if meta.get("button_changed") is True or meta.get("count_changed") is True:
        parts = []
        subj = str(meta.get("control_subject") or "").strip() if meta.get("subject_reliable") else ""
        if meta.get("after_button_label"):
            parts.append(f"{subj} -> {meta['after_button_label']}" if subj else f"control now {meta['after_button_label']}")
        if meta.get("count_changed") and meta.get("cart_count") is not None:
            parts.append(f"{str(meta.get('count_label') or 'Cart count').lower()}={meta['cart_count']}")
        return "updated page state (" + ", ".join(parts) + ")" if parts else "updated control state"
    if name == "pause_and_memorize_fact":
        return "memorized fact"
    return None


def _scroll_axis_state(page, action_name):
    """Return (scroll_pos, max_scroll) for vertical scroll or horizontal hscroll."""
    js = (
        "() => [window.scrollY, Math.max(0, document.documentElement.scrollHeight - window.innerHeight)]"
        if action_name == "scroll"
        else "() => [window.scrollX, Math.max(0, document.documentElement.scrollWidth - window.innerWidth)]"
    )
    try:
        res = page.evaluate(js)
        if isinstance(res, (list, tuple)) and len(res) == 2:
            return float(res[0]), float(res[1])
    except Exception:
        pass
    return None


def _compute_scroll_meta(page, action, scroll_before):
    """Measure browser scroll-position delta and boundary state after a scroll action."""
    if scroll_before is None:
        return {}
    after = _scroll_axis_state(page, action["action"])
    if after is None:
        return {}
    before_pos, _ = scroll_before
    after_pos, after_max = after
    delta = abs(after_pos - before_pos)
    px = float(action.get("pixels", 0))
    if action["action"] == "scroll":
        at_edge = (px < 0 and after_pos >= after_max - 2.0) or (px > 0 and after_pos <= 2.0)
    else:
        at_edge = (px > 0 and after_pos >= after_max - 2.0) or (px < 0 and after_pos <= 2.0)
    return {
        "scroll_before": round(before_pos, 1),
        "scroll_after": round(after_pos, 1),
        "scroll_moved": delta > 2.0,
        "scroll_delta": round(delta, 1),
        "at_scroll_edge": bool(at_edge),
    }


def capture_screenshot(page):
    """Capture viewport as JPEG bytes, retrying briefly if Chromium is mid-navigation."""
    for attempt in range(3):
        try:
            return page.screenshot(type="jpeg", quality=JPEG_QUALITY)
        except TypeError:
            return page.screenshot()
        except Exception:
            if attempt == 2:
                raise
            try:
                page.wait_for_load_state("domcontentloaded", timeout=2000)
            except Exception:
                pass
            page.wait_for_timeout(250)


def encode_for_model(raw_bytes):
    """Resize screenshot to MODEL_WIDTH x MODEL_HEIGHT JPEG and return base64 string."""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        if img.size != (MODEL_WIDTH, MODEL_HEIGHT) or img.format != "JPEG":
            buf = io.BytesIO()
            resized = img.convert("RGB").resize((MODEL_WIDTH, MODEL_HEIGHT), Image.Resampling.BILINEAR)
            resized.save(buf, format="JPEG", quality=JPEG_QUALITY)
            raw_bytes = buf.getvalue()
    return base64.b64encode(raw_bytes).decode()


def observe(page, text, image_bytes=None, stats=None):
    """One user turn: screenshot plus text."""
    t0 = time.perf_counter()
    raw = image_bytes if image_bytes is not None else capture_screenshot(page)
    t1 = time.perf_counter()
    image = encode_for_model(raw)
    t2 = time.perf_counter()
    if stats is not None:
        if image_bytes is None:
            stats["capture_ms"] += (t1 - t0) * 1000
        stats["preprocess_ms"] += (t2 - t1) * 1000
    return {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}},
        {"type": "text", "text": text}]}


def trim(history):
    """Keep only the newest screenshots; always keep the text."""
    seen = 0
    for msg in reversed(history):
        if msg["role"] == "user":
            seen += 1
            if seen > KEEP_IMAGES:
                msg["content"] = [c for c in msg["content"] if c["type"] == "text"]


class InferenceError(RuntimeError):
    """Raised when primary and fallback VLM inference requests fail cleanly."""

    def __init__(self, message: str, details: dict):
        super().__init__(message)
        self.details = details


def _inspect_api_error(err: Exception, msgs: list[dict], max_tokens: int) -> dict:
    """Extract and classify HTTP 400 / API error details without leaking base64 payloads."""
    status_code = getattr(err, "status_code", None)
    body = getattr(err, "body", None)
    resp = getattr(err, "response", None)
    resp_text = ""
    if resp is not None:
        try:
            resp_text = (resp.text or "")[:1000]
        except Exception:
            resp_text = ""
    raw_detail = resp_text or (json.dumps(body) if isinstance(body, (dict, list)) else str(body or "")) or str(err)
    lower = raw_detail.lower()
    if any(k in lower for k in ("context", "n_ctx", "too long", "exceed", "n_keep")):
        cause = "context_size"
    elif any(k in lower for k in ("max_tokens", "token limit")):
        cause = "token_limits"
    elif any(k in lower for k in ("image", "base64", "multimodal", "mmproj", "vision")):
        cause = "image_payload"
    elif any(k in lower for k in ("role", "alternat", "template", "invalid", "messages", "json")):
        cause = "request_formatting"
    else:
        cause = "api_constraint"
    img_count = sum(
        1
        for m in msgs
        if m.get("role") == "user" and isinstance(m.get("content"), list)
        and any(c.get("type") == "image_url" for c in m["content"])
    )
    return {
        "status_code": status_code,
        "cause": cause,
        "detail": raw_detail[:500],
        "message_count": len(msgs),
        "image_count": img_count,
        "max_tokens": max_tokens,
    }


def _clone_messages(msgs: list[dict], keep_last_images: int = KEEP_IMAGES) -> list[dict]:
    """Return a clean, alternating copy of messages keeping only the newest user screenshots."""
    copied = []
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):
            new_content = [dict(c) for c in content]
        else:
            new_content = content
        copied.append({"role": m.get("role", "user"), "content": new_content})

    # Ensure leading user role and strict user/assistant alternation for strict Jinja templates.
    while copied and copied[0]["role"] != "user":
        copied.pop(0)
    normalized: list[dict] = []
    for msg in copied:
        if normalized and normalized[-1]["role"] == msg["role"]:
            prev = normalized[-1]
            if isinstance(prev["content"], list) and isinstance(msg["content"], list):
                prev["content"] = [c for c in prev["content"] if c.get("type") == "text"] + msg["content"]
            elif isinstance(prev["content"], str) and isinstance(msg["content"], str):
                prev["content"] = prev["content"] + "\n" + msg["content"]
            else:
                normalized[-1] = msg
        else:
            normalized.append(msg)

    seen_user = 0
    for msg in reversed(normalized):
        if msg["role"] == "user":
            seen_user += 1
            if seen_user > keep_last_images and isinstance(msg["content"], list):
                msg["content"] = [c for c in msg["content"] if c.get("type") == "text"]
    return normalized


def _payload_signature(msgs: list[dict], limit: int) -> tuple:
    """Compact structural signature used to avoid retrying the exact same failing payload."""
    parts = []
    for m in msgs:
        content = m.get("content")
        if isinstance(content, list):
            txt_len = sum(len(str(c.get("text", ""))) for c in content if c.get("type") == "text")
            imgs = sum(1 for c in content if c.get("type") == "image_url")
            parts.append((m.get("role"), txt_len, imgs))
        else:
            parts.append((m.get("role"), len(str(content or "")), 0))
    return (tuple(parts), limit)


def _extract_task_header(history: list[dict]) -> str:
    """Extract short original task text from history[0] when constructing minimal fallbacks."""
    if not history:
        return ""
    c = history[0].get("content")
    if isinstance(c, list):
        txt = " ".join(str(x.get("text", "")) for x in c if x.get("type") == "text")
    else:
        txt = str(c or "")
    return txt.strip().splitlines()[0][:300]


def ask_model(history, usage_out=None, max_tokens=256, stop=None):
    """Call the VLM with a concise 256-token budget and deduplicated BadRequestError fallbacks."""
    def _call(msgs, limit):
        kwargs = {"model": MODEL, "temperature": 0, "max_tokens": limit, "messages": [{"role": "system", "content": SYSTEM}] + msgs}
        if stop:
            kwargs["stop"] = stop
        return client.chat.completions.create(**kwargs)

    primary = _clone_messages(history, keep_last_images=KEEP_IMAGES)
    candidates = [("primary", primary, max_tokens)]

    # Build strictly smaller/safer fallbacks used only if primary returns BadRequestError.
    latest_user = next((m for m in reversed(history) if m.get("role") == "user"), None)
    if len(history) > 3:
        tail = [history[0]] + history[-3:] if history[-3].get("role") == "assistant" else [history[0]] + history[-2:]
        candidates.append(("compact_tail", _clone_messages(tail, keep_last_images=1), min(max_tokens, 256)))
    if latest_user is not None:
        task_hdr = _extract_task_header(history)
        min_user = _clone_messages([latest_user], keep_last_images=1)
        if task_hdr and min_user and isinstance(min_user[0]["content"], list):
            if not any(task_hdr[:40] in str(c.get("text", "")) for c in min_user[0]["content"] if c.get("type") == "text"):
                min_user[0]["content"].insert(0, {"type": "text", "text": f"Task: {task_hdr}\n"})
        candidates.append(("single_turn_image", min_user, min(max_tokens, 192)))
        candidates.append(("single_turn_text_only", _clone_messages(min_user, keep_last_images=0), min(max_tokens, 192)))

    tried_sigs: set[tuple] = set()
    attempt_errors: list[dict] = []
    reply = None
    active_msgs = primary

    for label, cand_msgs, cand_limit in candidates:
        sig = _payload_signature(cand_msgs, cand_limit)
        if sig in tried_sigs:
            continue
        tried_sigs.add(sig)
        try:
            reply = _call(cand_msgs, cand_limit)
            active_msgs = cand_msgs
            break
        except BadRequestError as err:
            info = _inspect_api_error(err, cand_msgs, cand_limit)
            info["tier"] = label
            attempt_errors.append(info)
            print(
                f"[VLM ERROR {info['status_code'] or 400}] tier={label} cause={info['cause']} "
                f"msgs={info['message_count']} imgs={info['image_count']} detail={info['detail'][:160]}"
            )

    if reply is None:
        last_err = attempt_errors[-1] if attempt_errors else {"status_code": 400, "cause": "api_constraint", "detail": "BadRequestError"}
        summary = f"HTTP {last_err.get('status_code') or 400} ({last_err.get('cause')}): {last_err.get('detail')}"
        raise InferenceError(
            summary,
            {
                "status_code": last_err.get("status_code") or 400,
                "cause": last_err.get("cause"),
                "detail": last_err.get("detail"),
                "attempts": attempt_errors,
            },
        )

    # If a valid long reply (e.g., terminate answer) truncated at 256 tokens, retry once with 768 on active_msgs.
    choice = reply.choices[0]
    if getattr(choice, "finish_reason", None) == "length" and max_tokens < 768:
        try:
            reply = _call(active_msgs, 768)
            choice = reply.choices[0]
        except BadRequestError as err:
            info = _inspect_api_error(err, active_msgs, 768)
            print(f"[VLM ERROR {info['status_code'] or 400}] tier=length_retry cause={info['cause']} detail={info['detail'][:160]}")

    content = choice.message.content or ""
    if stop and "</tool_call>" in stop and "<tool_call>" in content and "</tool_call>" not in content:
        content += "\n</tool_call>"
    if usage_out is not None and getattr(reply, "usage", None) is not None:
        usage_out["prompt_tokens"] = getattr(reply.usage, "prompt_tokens", None)
        usage_out["completion_tokens"] = getattr(reply.usage, "completion_tokens", None)
    return content


def ask_text(prompt, facts=None, failures=None, failure_category=None, task="", failed_action=None, action_meta=None):
    """Text-only model call for Level 2 replanning."""
    try:
        reply = client.chat.completions.create(
            model=MODEL, temperature=0, max_tokens=192, stop=["<tool_call>"],
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You are a concise web navigation planner. "
                        "Reply ONLY with a short 3-step numbered plan in plain English. "
                        "Never output <tool_call> or JSON."
                    ),
                },
                {
                    "role": "user",
                    "content": "Task: Find price of item X\nRecent failures:\n- step 3: invalid_action: Ctrl+F\nWrite a short 3-step plan.",
                },
                {
                    "role": "assistant",
                    "content": (
                        "1. Abandon the failing shortcut and do not repeat Ctrl+F. "
                        "2. Inspect visible content with read_page_answer_question or click a specific relevant link. "
                        "3. Verify the answer against the task and terminate once complete."
                    ),
                },
                {"role": "user", "content": prompt},
            ])
        raw = reply.choices[0].message.content or ""
        text = re.sub(r"<think>.*?</think>", "", raw, flags=re.S)
        text = re.sub(r"<tool_call>.*", "", text, flags=re.S).strip()
        if len(text) >= 15:
            return text
    except Exception as err:
        print(f"[REPLAN TEXT ERROR] falling back to deterministic plan: {err}")
    return fallback_plan(
        facts or [],
        failures or [],
        failure_category=failure_category,
        task=task,
        failed_action=failed_action,
        action_meta=action_meta,
    )


def force_final_answer(history, page, facts):
    """Force a final answer when MAX_STEPS is reached without terminate."""
    facts_note = (" Memorised facts: " + "; ".join(facts)) if facts else ""
    prompt = (
        "You have reached the maximum step limit. Do not browse anymore. "
        "Provide your best final answer now using terminate or plain text." + facts_note
    )
    history.append(observe(page, prompt))
    trim(history)
    reply = ask_model(history, max_tokens=512)
    try:
        action = parse(reply)
        if action.get("action") == "terminate":
            return action.get("answer") or reply.strip()
    except Exception:
        pass
    return reply.strip()


def parse_actions(reply):
    """Extract 1..3 <tool_call> actions from a model reply."""
    matches = re.findall(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", reply, re.S)
    if not matches:
        raise ValueError("no tool call in reply")
    return [json.loads(m)["arguments"] for m in matches[:3]]


def parse(reply):
    return parse_actions(reply)[0]


def can_chain_action(prev_a, next_a, prev_url, cur_url, prev_pages, cur_pages, prev_note):
    """Return True only when executing next_a without re-observing is deterministic and safe."""
    if cur_url != prev_url or cur_pages != prev_pages:
        return False
    if prev_note and "already at the" in prev_note:
        return False
    p_name, n_name = prev_a["action"], next_a["action"]
    if p_name in ("visit_url", "web_search", "history_back", "read_page_answer_question", "ask_user_question"):
        return False
    for item in (prev_a, next_a):
        if not validate_action(item)[0]:
            return False
    if p_name == "pause_and_memorize_fact":
        return True
    if p_name in ("left_click", "double_click", "triple_click") and n_name in ("type", "key"):
        return True
    if p_name == "type" and n_name == "key":
        return True
    if p_name in ("type", "key", "scroll", "hscroll") and n_name in ("pause_and_memorize_fact", "terminate"):
        return True
    return False


def read_accessible_text(page):
    """Extract readable page text plus star-rating classes, aria-labels, and full titles."""
    try:
        text = page.evaluate("""() => {
            const stars = { One: "1/5 stars", Two: "2/5 stars", Three: "3/5 stars", Four: "4/5 stars", Five: "5/5 stars" };
            const out = [];
            const walk = (node, inItem) => {
                if (node.nodeType === 3) {
                    const t = node.nodeValue.replace(/\\s+/g, " ").trim();
                    if (t) out.push(t);
                    return;
                }
                if (node.nodeType !== 1) return;
                const tag = node.tagName;
                if (tag === "SCRIPT" || tag === "STYLE" || tag === "NOSCRIPT") return;
                const cls = typeof node.className === "string" ? node.className : "";
                if (cls.includes("star-rating")) {
                    for (const [k, v] of Object.entries(stars)) {
                        if (new RegExp("\\\\b" + k + "\\\\b").test(cls)) { out.push("[" + v + "]"); break; }
                    }
                }
                const aria = node.getAttribute("aria-label");
                if (aria) out.push("[" + aria + "]");
                if (tag === "A" && node.getAttribute("title") && node.textContent.includes("...")) {
                    out.push(node.getAttribute("title").trim());
                    return;
                }
                const isItem = tag === "ARTICLE" || tag === "LI" || tag === "TR";
                for (const child of node.childNodes) walk(child, inItem || isItem);
                if (isItem || (!inItem && ["P", "DIV", "H1", "H2", "H3", "H4", "SECTION"].includes(tag))) {
                    out.push("\\n");
                }
            };
            walk(document.body, false);
            return out.join(" ").replace(/ *\\n */g, "\\n").replace(/\\n{3,}/g, "\\n\\n").trim();
        }""")
        return (text or page.inner_text("body"))[:5000]
    except Exception:
        return page.inner_text("body")[:5000]


def act(page, a):
    """Perform one action. Returns a note for the model, or None."""
    name = a["action"]
    if "coordinate" in a:  # Fara uses a 0-1000 grid
        x = a["coordinate"][0] * WIDTH / 1000
        y = a["coordinate"][1] * HEIGHT / 1000

    if name == "left_click":
        page.mouse.click(x, y)
    elif name == "double_click":
        page.mouse.dblclick(x, y)
    elif name == "triple_click":
        page.mouse.click(x, y, click_count=3)
    elif name == "right_click":
        page.mouse.click(x, y, button="right")
    elif name == "mouse_move":
        page.mouse.move(x, y)
    elif name == "left_click_drag":
        page.mouse.down()
        page.mouse.move(x, y, steps=10)
        page.mouse.up()
    elif name == "type":
        page.keyboard.type(a["text"])
    elif name == "key":
        for k in a["keys"]:
            page.keyboard.down(k)
        for k in reversed(a["keys"]):
            page.keyboard.up(k)
    elif name == "scroll":  # positive means up
        try:
            before_y, max_y = page.evaluate(
                "[window.scrollY, Math.max(0, document.documentElement.scrollHeight - window.innerHeight)]"
            )
        except Exception:
            before_y, max_y = None, None
        page.mouse.wheel(0, -a["pixels"] * HEIGHT / 1000)
        if before_y is not None:
            if a["pixels"] < 0 and before_y >= max_y - 2:
                return "Page is already at the bottom (no more content below)."
            if a["pixels"] > 0 and before_y <= 2:
                return "Page is already at the top (no more content above)."
    elif name == "hscroll":
        try:
            before_x, max_x = page.evaluate(
                "[window.scrollX, Math.max(0, document.documentElement.scrollWidth - window.innerWidth)]"
            )
        except Exception:
            before_x, max_x = None, None
        page.mouse.wheel(a["pixels"] * WIDTH / 1000, 0)
        if before_x is not None:
            if a["pixels"] > 0 and before_x >= max_x - 2:
                return "Page is already at the right edge."
            if a["pixels"] < 0 and before_x <= 2:
                return "Page is already at the left edge."
    elif name == "visit_url":
        url = a["url"]
        page.goto(url if "://" in url else "https://" + url, wait_until="domcontentloaded", timeout=15000)
    elif name == "web_search":
        page.goto("https://www.bing.com/search?q=" + quote_plus(a["query"]), wait_until="domcontentloaded", timeout=15000)
    elif name == "history_back":
        page.go_back(wait_until="domcontentloaded", timeout=15000)
    elif name == "wait":
        time.sleep(min(float(a.get("time", 3)), 10))
    elif name == "read_page_answer_question":
        return "Page text:\n" + read_accessible_text(page)
    elif name == "pause_and_memorize_fact":
        return "Memorized: " + a["fact"]
    elif name == "ask_user_question":
        return "User answered: " + input(a["question"] + "\n> ")
    else:
        raise ValueError("unknown action " + name)


def settle_after(page, action, prev_url):
    """Action-specific settle wait so fast UI actions don't pay a flat 1500ms penalty."""
    name = action["action"]
    if name in ("pause_and_memorize_fact", "read_page_answer_question", "ask_user_question", "wait", "mouse_move"):
        return
    if name in ("scroll", "hscroll", "type", "key"):
        page.wait_for_timeout(150)
        return
    if name in ("visit_url", "web_search", "history_back"):
        page.wait_for_timeout(250)
        return
    # Click or drag: give Chromium a moment to initiate navigation before waiting for load state.
    page.wait_for_timeout(150)
    try:
        page.wait_for_load_state("domcontentloaded", timeout=3000)
    except Exception:
        pass
    if page.url != prev_url:
        page.wait_for_timeout(200)
    else:
        page.wait_for_timeout(100)


def run(task, mode="full", max_steps=MAX_STEPS):
    out = Path("runs") / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    run_start = time.time()
    monitor = Monitor()
    controller = Controller(mode=mode)
    ledger = InteractionLedger()
    memorized_facts = []
    failed_history = []
    completed_actions = []
    state_history = []
    visited_urls = [START_URL]
    read_page_used = False
    terminate_rejections = 0
    last_scroll_y = 0
    restarts = 0
    replans = 0
    total_steps = 0
    model_calls = 0
    gui_actions = 0
    profile_totals = {
        "capture_ms": 0.0,
        "preprocess_ms": 0.0,
        "vlm_ms": 0.0,
        "act_ms": 0.0,
        "wait_ms": 0.0,
        "recovery_diag_ms": 0.0,
        "recovery_exec_ms": 0.0,
    }
    status = "budget"
    stop_reason = None
    final_answer = None
    failed_step = None
    error_details = None

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False)
        try:
            page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT})
            nav_state = {"status": None, "url": None}
            tracked_pages = set()

            def _attach_nav_listener(target_page):
                pid = id(target_page)
                if pid in tracked_pages:
                    return
                tracked_pages.add(pid)

                def _on_response(resp):
                    try:
                        if resp.request.is_navigation_request() and resp.frame == target_page.main_frame:
                            nav_state["status"] = resp.status
                            nav_state["url"] = resp.url
                    except Exception:
                        pass

                try:
                    target_page.on("response", _on_response)
                except Exception:
                    pass

            _attach_nav_listener(page)
            page.goto(START_URL, wait_until="domcontentloaded", timeout=15000)
            t0 = time.perf_counter()
            prev_bytes = capture_screenshot(page)
            profile_totals["capture_ms"] += (time.perf_counter() - t0) * 1000
            history = [observe(page, task, image_bytes=prev_bytes, stats=profile_totals)]

            for step in range(1, max_steps + 1):
                total_steps = step
                timings = {
                    "capture_ms": 0.0,
                    "preprocess_ms": 0.0,
                    "vlm_ms": 0.0,
                    "act_ms": 0.0,
                    "wait_ms": 0.0,
                    "recovery_diag_ms": 0.0,
                    "recovery_exec_ms": 0.0,
                }
                usage = {}

                before_bytes = prev_bytes
                (out / f"step_{step:02}.jpg").write_bytes(before_bytes)

                start = time.time()
                t0 = time.perf_counter()
                trim(history)
                timings["preprocess_ms"] += (time.perf_counter() - t0) * 1000

                t0 = time.perf_counter()
                try:
                    reply = ask_model(history, usage_out=usage)
                except (InferenceError, BadRequestError) as inf_err:
                    timings["vlm_ms"] = (time.perf_counter() - t0) * 1000
                    profile_totals["vlm_ms"] += timings["vlm_ms"]
                    status = "error"
                    failed_step = step
                    if isinstance(inf_err, InferenceError):
                        error_details = inf_err.details
                    else:
                        error_details = _inspect_api_error(inf_err, history, 256)
                    stop_reason = f"VLM inference failed at step {step}: {inf_err}"
                    print(f"[{step}] INFERENCE ERROR: {stop_reason}")
                    break
                timings["vlm_ms"] = (time.perf_counter() - t0) * 1000
                model_calls += 1

                history.append({"role": "assistant", "content": reply})
                record = {
                    "step": step,
                    "mode": mode,
                    "action": None,
                    "actions": [],
                    "blocked": False,
                    "block_reason": None,
                    "url": page.url,
                    "after_url": page.url,
                    "reply": reply,
                    "seconds": round(time.time() - start, 1),
                    "error": None,
                    "flags": [],
                    "failure_flags": [],
                    "scroll_before": None,
                    "scroll_after": None,
                    "scroll_delta": None,
                    "scroll_moved": None,
                    "at_scroll_edge": None,
                    "scroll_streak": None,
                    "page_health": {"http_status": None, "page_error": None},
                    "controller_level": CONTINUE,
                    "hint": None,
                    "diff_score": None,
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
                    "usage": usage,
                    "timings_ms": timings,
                }
                note, done = None, False
                action_meta = {}
                step_executed = False
                try:
                    actions = parse_actions(reply)
                    action = actions[0]
                    record["action"] = action
                    print(f"[{step}] {record['seconds']}s {action}")
                    notes = []
                    for idx, act_item in enumerate(actions):
                        if idx > 0:
                            cur_pages = len(page.context.pages)
                            cur_page = page.context.pages[-1]
                            if not can_chain_action(
                                actions[idx - 1], act_item,
                                prev_act_url, cur_page.url,
                                prev_pages, cur_pages, note,
                            ):
                                break
                            page = cur_page
                            _attach_nav_listener(page)
                            record["action"] = act_item
                            print(f"[{step}.{idx+1}] batch {act_item}")
                        record["actions"].append(act_item)
                        if act_item["action"] == "terminate":
                            term_ok, term_reason = (
                                check_termination_readiness(
                                    task=task,
                                    answer=act_item.get("answer"),
                                    current_url=page.url,
                                    start_url=START_URL,
                                    state_history=state_history,
                                    visited_urls=visited_urls,
                                    ledger=ledger,
                                    read_page_used=read_page_used,
                                )
                                if mode != "none"
                                else (True, None)
                            )
                            if not term_ok and terminate_rejections < 2 and step < max_steps:
                                terminate_rejections += 1
                                record["blocked"] = True
                                record["block_reason"] = term_reason
                                notes.append(f"Action blocked before execution: {term_reason}")
                                print(f"[{step}] BLOCKED TERMINATE: {term_reason}")
                                break
                            done = True
                            status = "success" if term_ok else "incomplete"
                            if not term_ok:
                                stop_reason = term_reason
                            final_answer = act_item.get("answer")
                            print("ANSWER:", final_answer)
                            break
                        if mode != "none":
                            valid, block_reason = validate_action(act_item)
                            if valid and controller.is_replan_banned_coord(act_item, page.url, last_scroll_y):
                                valid = False
                                block_reason = f"Blocked repeated unsuccessful click coordinate {act_item.get('coordinate')}"
                            if not valid:
                                record["blocked"] = True
                                record["block_reason"] = block_reason
                                notes.append(f"Action blocked before execution: {block_reason}")
                                print(f"[{step}] BLOCKED: {block_reason}")
                                break
                        prev_act_url = page.url
                        prev_pages = len(page.context.pages)
                        type_before = None
                        scroll_before = None
                        select_key_before = None
                        if mode != "none" and (act_item["action"] in CLICK_ACTIONS or _is_tab_key_action(act_item)):
                            pre_coord = act_item.get("coordinate") or []
                            pre_arg = (
                                [float(pre_coord[0]) * WIDTH / 1000.0, float(pre_coord[1]) * HEIGHT / 1000.0]
                                if len(pre_coord) == 2
                                else [None, None]
                            )
                            try:
                                page.evaluate(
                                    """([cx, cy]) => {
                                        window.__faraPrevActive = document.activeElement;
                                        const badgeNodes = document.querySelectorAll(
                                            "[aria-label*='cart' i], [class*='badge' i], [class*='cart' i], [data-test*='cart' i]"
                                        );
                                        let cartCount = null;
                                        let countLabel = "Counter";
                                        for (const node of badgeNodes) {
                                            if (!node || (node.offsetWidth === 0 && node.offsetHeight === 0)) continue;
                                            const txt = (node.textContent || "").trim();
                                            if (/^\\d{1,3}$/.test(txt)) {
                                                cartCount = txt;
                                                const hintAttr = `${node.className || ""} ${node.getAttribute("aria-label") || ""} ${node.getAttribute("data-test") || ""}`.toLowerCase();
                                                if (hintAttr.includes("cart")) countLabel = "Cart count";
                                                break;
                                            }
                                        }
                                        const hit = (cx !== null && cy !== null) ? document.elementFromPoint(cx, cy) : null;
                                        const ctrl = hit ? (hit.closest("button, a, input, select, textarea, summary, [role='button'], [role='switch'], [role='checkbox'], [role='tab']") || hit) : null;
                                        const cTag = ctrl ? ctrl.tagName : "";
                                        const ctrlText = ctrl ? (
                                            (ctrl.value !== undefined && cTag === "INPUT" ? ctrl.value : ctrl.textContent)
                                            || ctrl.getAttribute("aria-label") || ""
                                        ).replace(/\\s+/g, " ").trim().slice(0, 60) : "";
                                        const ctrlPressed = ctrl ? (ctrl.getAttribute("aria-pressed") || "") : "";
                                        const ctrlExpanded = ctrl ? (ctrl.getAttribute("aria-expanded") || "") : "";
                                        const ctrlSelected = ctrl ? (ctrl.getAttribute("aria-selected") || "") : "";
                                        const ctrlDisabled = Boolean(ctrl && (ctrl.disabled || ctrl.getAttribute("aria-disabled") === "true"));
                                        const ctrlKey = ctrl ? (
                                            ctrl.id ? ("#" + ctrl.id)
                                            : (ctrl.getAttribute("data-test") ? ("dt:" + ctrl.getAttribute("data-test"))
                                            : (ctrl.getAttribute("name") ? ("name:" + ctrl.getAttribute("name")) : ""))
                                        ) : "";
                                        const selVal = (ctrl && cTag === "SELECT") ? String(ctrl.value || "") : null;
                                        const selOptTxt = (ctrl && cTag === "SELECT" && ctrl.options && ctrl.selectedIndex >= 0)
                                            ? (ctrl.options[ctrl.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                            : "";
                                        window.__faraPreClick = {
                                            ctrl: ctrl,
                                            hadCtrl: Boolean(ctrl),
                                            ctrlText: ctrlText,
                                            ctrlPressed: ctrlPressed,
                                            ctrlExpanded: ctrlExpanded,
                                            ctrlSelected: ctrlSelected,
                                            ctrlDisabled: ctrlDisabled,
                                            ctrlKey: ctrlKey,
                                            selectVal: selVal,
                                            selectOptionText: selOptTxt,
                                            hadBadgeCheck: true,
                                            cartCount: cartCount,
                                            countLabel: countLabel,
                                        };
                                    }""",
                                    pre_arg,
                                )
                            except Exception:
                                pass
                        elif mode != "none" and act_item["action"] in ("scroll", "hscroll"):
                            scroll_before = _scroll_axis_state(page, act_item["action"])
                        elif mode != "none" and _is_select_key_action(act_item):
                            try:
                                select_key_before = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el || el.tagName !== "SELECT") return null;
                                    let label = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || "").trim();
                                    if (!label && el.id) {
                                        try {
                                            const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                                            if (lbl) label = (lbl.innerText || lbl.textContent || "").trim();
                                        } catch (e) {}
                                    }
                                    if (!label && typeof el.closest === "function") {
                                        const wrap = el.closest("label");
                                        if (wrap) label = (wrap.innerText || wrap.textContent || "").trim();
                                    }
                                    if (!label) {
                                        label = (el.getAttribute("name") || el.id || "").replace(/[_-]+/g, " ").trim();
                                    }
                                    label = label.replace(/\\s+/g, " ").trim().slice(0, 40);
                                    const key = el.id
                                        ? ("#" + el.id)
                                        : (el.getAttribute("data-test")
                                            ? ("dt:" + el.getAttribute("data-test"))
                                            : (el.getAttribute("name") ? ("name:" + el.getAttribute("name")) : ""));
                                    const opt = (el.options && el.selectedIndex >= 0)
                                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                        : "";
                                    return {val: String(el.value || ""), opt: opt, label: label, key: key};
                                }""")
                            except Exception:
                                select_key_before = None
                        if mode != "none" and act_item["action"] == "type":
                            try:
                                type_before = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el) return {focused: false, val: ""};
                                    const t = el.tagName;
                                    const it = el.type ? String(el.type).toLowerCase() : "";
                                    const isSelect = t === "SELECT";
                                    const nonText = t === "INPUT" && (
                                        it === "button" || it === "submit" || it === "reset" ||
                                        it === "image" || it === "hidden" || it === "checkbox" || it === "radio"
                                    );
                                    const focused = !el.disabled && !el.readOnly && !isSelect && (
                                        (t === "INPUT" && !nonText) || t === "TEXTAREA" || el.isContentEditable
                                    );
                                    let label = (el.getAttribute("aria-label") || el.getAttribute("placeholder") || "").trim();
                                    if (!label && el.id) {
                                        try {
                                            const lbl = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
                                            if (lbl) label = (lbl.innerText || lbl.textContent || "").trim();
                                        } catch (e) {}
                                    }
                                    if (!label && typeof el.closest === "function") {
                                        const wrap = el.closest("label");
                                        if (wrap) label = (wrap.innerText || wrap.textContent || "").trim();
                                    }
                                    if (!label) {
                                        label = (el.getAttribute("name") || el.id || "").replace(/[_-]+/g, " ").trim();
                                    }
                                    if (!label && it === "password") label = "Password";
                                    label = label.replace(/\\s+/g, " ").trim().slice(0, 40);
                                    return {
                                        focused,
                                        is_select: isSelect,
                                        is_password: it === "password",
                                        field_label: label,
                                        val: el.value !== undefined ? String(el.value) : (el.textContent || ""),
                                    };
                                }""")
                            except Exception:
                                type_before = None
                        t0 = time.perf_counter()
                        note = act(page, act_item)
                        timings["act_ms"] += (time.perf_counter() - t0) * 1000
                        gui_actions += 1
                        step_executed = True
                        if type_before is not None:
                            try:
                                after_type_state = page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el) return {val: "", sel: ""};
                                    const val = el.value !== undefined ? String(el.value) : (el.textContent || "");
                                    const sel = (el.tagName === "SELECT" && el.options && el.selectedIndex >= 0)
                                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                        : "";
                                    return {val, sel};
                                }""")
                                val_after = after_type_state.get("val", "") if isinstance(after_type_state, dict) else ""
                                changed = val_after != type_before.get("val", "")
                                action_meta = {
                                    "input_focused": bool(type_before.get("focused")),
                                    "value_changed": changed,
                                }
                                if type_before.get("field_label"):
                                    action_meta["field_label"] = type_before["field_label"]
                                if type_before.get("is_password"):
                                    action_meta["is_password"] = True
                                if type_before.get("is_select"):
                                    action_meta["select_focused"] = True
                                    if changed:
                                        action_meta["select_changed"] = True
                                    if isinstance(after_type_state, dict) and after_type_state.get("sel"):
                                        action_meta["selected_option"] = after_type_state["sel"]
                            except Exception:
                                pass
                        if act_item["action"] == "pause_and_memorize_fact" and act_item.get("fact"):
                            memorized_facts.append(act_item["fact"])
                        elif act_item["action"] == "read_page_answer_question":
                            read_page_used = True
                        if note:
                            notes.append(note)
                        t0 = time.perf_counter()
                        active_page = page.context.pages[-1]
                        settle_after(active_page, act_item, prev_act_url)
                        timings["wait_ms"] += (time.perf_counter() - t0) * 1000
                        if scroll_before is not None and active_page.url == prev_act_url:
                            action_meta = _compute_scroll_meta(active_page, act_item, scroll_before)
                        elif isinstance(select_key_before, dict) and active_page.url == prev_act_url:
                            try:
                                sel_after = active_page.evaluate("""() => {
                                    const el = document.activeElement;
                                    if (!el || el.tagName !== "SELECT") return null;
                                    const opt = (el.options && el.selectedIndex >= 0)
                                        ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                                        : "";
                                    return {val: String(el.value || ""), opt: opt};
                                }""")
                                if isinstance(sel_after, dict) and (
                                    sel_after.get("val") != select_key_before.get("val")
                                    or sel_after.get("opt") != select_key_before.get("opt")
                                ):
                                    lbl = select_key_before.get("label") or ""
                                    action_meta = {
                                        "input_focused": False,
                                        "select_focused": True,
                                        "select_changed": True,
                                        "before_selected_option": select_key_before.get("opt") or "",
                                        "selected_option": sel_after.get("opt") or sel_after.get("val") or "",
                                        "subject_reliable": bool(lbl),
                                    }
                                    if lbl:
                                        action_meta["field_label"] = lbl
                                        action_meta["control_subject"] = lbl
                                    if select_key_before.get("key") and not lbl:
                                        action_meta["control_key"] = select_key_before["key"]
                            except Exception:
                                pass
                    note = "\n".join(notes) if notes else None
                except Exception as e:
                    record["error"] = str(e)
                    note = f"The last action failed: {e}"
                    print(f"[{step}] ERROR: {e}")

                page = page.context.pages[-1]
                _attach_nav_listener(page)
                record["after_url"] = page.url
                if done:
                    after_bytes = None
                elif record["blocked"] and not step_executed:
                    # Action was blocked before browser execution; reuse before_bytes with zero extra capture.
                    after_bytes = before_bytes
                else:
                    t0 = time.perf_counter()
                    after_bytes = capture_screenshot(page)
                    timings["capture_ms"] += (time.perf_counter() - t0) * 1000
                hint = None
                restarted_this_step = False
                replanned_this_step = False

                if not done:
                    try:
                        if mode == "none":
                            t0 = time.perf_counter()
                            diff = screenshot_diff(before_bytes, after_bytes)
                            timings["recovery_diag_ms"] = (time.perf_counter() - t0) * 1000
                            record["diff_score"] = round(diff, 3) if diff is not None else None
                        else:
                            t0 = time.perf_counter()
                            http_status = nav_state["status"] if nav_state["url"] == page.url else None
                            page_title = ""
                            if (
                                (isinstance(http_status, int) and http_status >= 400)
                                or page.url.startswith(("chrome-error://", "about:blank"))
                                or page.url != record["url"]
                                or record["error"]
                            ):
                                try:
                                    page_title = page.title()
                                except Exception:
                                    page_title = ""
                            page_health = {"http_status": http_status, "title": page_title}
                            click_act = record["action"] or {}
                            if (
                                (click_act.get("action") in CLICK_ACTIONS or _is_tab_key_action(click_act))
                                and not record["blocked"]
                                and not record["error"]
                                and page.url == record["url"]
                                and not action_meta
                            ):
                                pre_diff = screenshot_diff(before_bytes, after_bytes)
                                # Skip heavy inventory on large visual transitions while always checking tiny/low-diff clicks & Tabs.
                                if pre_diff is None or pre_diff < monitor.diff_threshold or _is_tab_key_action(click_act):
                                    action_meta = _inspect_click_focus(page, click_act)

                            if page.url != record["url"]:
                                last_scroll_y = 0
                                visited_urls.append(page.url)
                                controller.clear_failed_coords()
                            elif "scroll_after" in action_meta and action_meta.get("scroll_after") is not None:
                                last_scroll_y = int(action_meta["scroll_after"])
                                if action_meta.get("scroll_moved"):
                                    controller.clear_failed_coords()
                            elif "scroll_y" in action_meta and action_meta.get("scroll_y") is not None:
                                last_scroll_y = int(action_meta["scroll_y"])

                            if not record["blocked"] and not record["error"]:
                                if page.url != record["url"]:
                                    ledger.on_navigation(record["url"], page.url)
                                ledger.record(
                                    step,
                                    record["action"],
                                    action_meta,
                                    before_url=record["url"],
                                    after_url=page.url,
                                )

                            flags, diff = monitor.check(
                                step=step,
                                max_steps=max_steps,
                                action=record["action"],
                                url=page.url,
                                before_img=before_bytes,
                                after_img=after_bytes,
                                error=record["error"],
                                before_url=record["url"],
                                page_health=page_health,
                                action_meta=action_meta,
                                blocked_reason=record["block_reason"],
                            )
                            state_history.append({
                                "step": step,
                                "action": (record["action"] or {}).get("action", ""),
                                "url_changed": page.url != record["url"],
                                "diff_score": round(diff, 3) if diff is not None else 0.0,
                            })
                            if len(state_history) > 25:
                                state_history = state_history[-25:]
                            if (
                                diff is not None
                                and diff < monitor.diff_threshold
                                and action_meta.get("clicked_top_area") is True
                                and (action_meta.get("scroll_y") or 0) > 0
                            ):
                                action_meta["scrolled_top_miss"] = True
                            page_err_reasons = [r for f, r in flags if f == "page_error"]
                            record["page_health"] = {
                                "http_status": http_status,
                                "page_error": page_err_reasons[0] if page_err_reasons else None,
                            }
                            record["flags"] = [{"flag": f, "reason": r} for f, r in flags]
                            record["failure_flags"] = [f for f, _ in flags]
                            if (record["action"] or {}).get("action") in ("scroll", "hscroll"):
                                record["scroll_before"] = action_meta.get("scroll_before")
                                record["scroll_after"] = action_meta.get("scroll_after")
                                record["scroll_delta"] = action_meta.get("scroll_delta")
                                record["scroll_moved"] = action_meta.get("scroll_moved")
                                record["at_scroll_edge"] = action_meta.get("at_scroll_edge")
                                record["scroll_streak"] = monitor.scroll_streak
                            record["diff_score"] = round(diff, 3) if diff is not None else None
                            failure_items = [(f, r) for f, r in flags if f != "budget"]
                            if failure_items:
                                detail = "; ".join(f"{f}: {r}" for f, r in failure_items)
                                failed_history.append(
                                    f"step {step} ({record['action']}): {detail}"
                                )

                            level, decision_text = controller.decide(
                                step,
                                flags,
                                context={
                                    "action": record["action"],
                                    "url": page.url,
                                    "before_url": record["url"],
                                    "before_img": before_bytes,
                                    "after_img": after_bytes,
                                    "diff_score": diff,
                                    "error": record["error"],
                                    "action_meta": action_meta,
                                },
                            )
                            timings["recovery_diag_ms"] = (time.perf_counter() - t0) * 1000
                            record["controller_level"] = level
                            record.update(controller.last_outcome)
                            v_status = record["verification_status"]
                            if v_status == "passed":
                                monitor.prune_stale_screens(url=page.url, keep_last=1)
                            if flags or v_status in ("passed", "failed"):
                                print(
                                    f"[{step}] FARA-RESTORE level={level} "
                                    f"flags={[f for f, _ in flags]} "
                                    f"verify={v_status} decision={record['escalation_decision']}"
                                )

                            t_rec_exec = time.perf_counter()
                            if level in (CONTINUE, RETRY):
                                hint = decision_text
                            elif level == REPLAN:
                                monitor.prune_stale_screens(url=page.url, keep_last=1)
                                f_cat = record.get("failure_category")
                                f_act = record.get("failed_action") or record["action"]
                                f_reason = record.get("failure_reason")
                                plan = ask_text(
                                    build_replan_prompt(
                                        task,
                                        memorized_facts,
                                        failed_history,
                                        failure_category=f_cat,
                                        failed_action=f_act,
                                        action_meta=action_meta,
                                        failed_coords=controller.failed_coords,
                                    ),
                                    facts=memorized_facts,
                                    failures=failed_history,
                                    failure_category=f_cat,
                                    task=task,
                                    failed_action=f_act,
                                    action_meta=action_meta,
                                )
                                replans += 1
                                model_calls += 1
                                hint = build_replan_override(
                                    task=task,
                                    plan=plan,
                                    facts=memorized_facts,
                                    failures=failed_history,
                                    failure_category=f_cat,
                                    budget_hint=decision_text,
                                    failed_action=f_act,
                                    failure_reason=f_reason,
                                    action_meta=action_meta,
                                    failed_coords=controller.failed_coords,
                                )
                                history = compact_history_for_replan(
                                    history,
                                    failed_history,
                                    completed_actions=completed_actions,
                                    state_summary=ledger.format_summary(),
                                )
                                replanned_this_step = True
                            elif level == RESTART:
                                page.goto(START_URL, wait_until="domcontentloaded", timeout=15000)
                                monitor.reset_window()
                                ledger.clear()
                                completed_actions.clear()
                                restarts += 1
                                restart_note = build_restart_note(
                                    task,
                                    memorized_facts,
                                    failed_history,
                                    failure_category=record.get("failure_category"),
                                )
                                record["hint"] = restart_note
                                t_cap = time.perf_counter()
                                prev_bytes = capture_screenshot(page)
                                timings["capture_ms"] += (time.perf_counter() - t_cap) * 1000
                                controller.update_pending_after_restart(page.url, prev_bytes)
                                history = [observe(page, restart_note, image_bytes=prev_bytes, stats=timings)]
                                restarted_this_step = True
                            elif level == STOP:
                                status = "failed"
                                stop_reason = decision_text
                                record["hint"] = decision_text
                                done = True
                                print(f"[{step}] FARA-RESTORE STOP: {stop_reason}")
                            timings["recovery_exec_ms"] += (time.perf_counter() - t_rec_exec) * 1000

                            if hint and not restarted_this_step:
                                record["hint"] = hint
                    except Exception as rec_err:
                        print(f"[{step}] RECOVERY ERROR (falling back): {rec_err}")
                        hint = None
                        restarted_this_step = False

                if not done and not restarted_this_step:
                    prev_bytes = after_bytes
                    step_summary = (
                        _summarize_completed_step(record["action"], action_meta, record["url"], page.url)
                        if mode != "none" and not record["blocked"] and not record["error"]
                        and (not record["failure_flags"] or any(k in action_meta for k in ("value_changed", "button_changed", "count_changed", "select_changed")))
                        else None
                    )
                    if step_summary:
                        completed_actions.append(step_summary)
                    action_feedback = (
                        format_action_feedback(
                            record["action"],
                            action_meta,
                            before_url=record["url"],
                            after_url=page.url,
                        )
                        if mode != "none" and not record["blocked"] and not record["error"]
                        else None
                    )
                    if action_feedback:
                        record["last_action_feedback"] = action_feedback
                    state_lines = ledger.format_summary(limit=8) if mode != "none" else []
                    state_block = (
                        "Confirmed interaction state:\n" + "\n".join(state_lines) + "\n"
                        if state_lines
                        else ""
                    )
                    if replanned_this_step and hint:
                        text = (
                            f"{hint}\n"
                            f"Current URL: {page.url[:100]}\n"
                        )
                        if state_block:
                            text += state_block
                        if note:
                            text += note + "\n"
                        text += "Reassess the current screenshot and execute the new recovery plan now."
                        if action_feedback and action_feedback not in hint:
                            text += f"\n{action_feedback}"
                    else:
                        text = f"Current URL: {page.url[:100]}\n"
                        if state_block:
                            text += state_block
                        if note:
                            text += note + "\n"
                        if hint:
                            text += f"HINT: {hint}\n"
                        text += "Here is the next screenshot. Think about what to do next."
                        if action_feedback:
                            text += f"\n{action_feedback}"
                    history.append(observe(page, text, image_bytes=after_bytes, stats=timings))

                record["timings_ms"] = {k: round(v, 2) for k, v in timings.items()}
                for k, v in timings.items():
                    profile_totals[k] += v
                with open(out / "steps.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(record) + "\n")
                if done:
                    break

            if not done and status != "error" and mode != "none":
                try:
                    t0 = time.perf_counter()
                    final_answer = force_final_answer(history, page, memorized_facts)
                    profile_totals["recovery_exec_ms"] += (time.perf_counter() - t0) * 1000
                    model_calls += 1
                    print("ANSWER (budget):", final_answer)
                except Exception as rec_err:
                    print(f"[budget] RECOVERY ERROR (falling back): {rec_err}")
        except Exception as run_err:
            if status != "error":
                status = "error"
                failed_step = total_steps or None
                stop_reason = f"Unhandled runtime error: {run_err}"
                error_details = {"cause": type(run_err).__name__, "detail": str(run_err)[:500]}
                print(f"[run] RUNTIME ERROR: {stop_reason}")
        finally:
            try:
                browser.close()
            except Exception:
                pass

    result = {
        "status": status,
        "reason": stop_reason,
        "final_answer": final_answer,
        "failed_step": failed_step,
        "error_details": error_details,
        "mode": mode,
        "task": task,
        "total_steps": total_steps,
        "model_calls": model_calls,
        "gui_actions": gui_actions,
        "restarts": restarts,
        "replans": replans,
        "total_seconds": round(time.time() - run_start, 1),
        "profile_ms": {k: round(v, 2) for k, v in profile_totals.items()},
    }
    with open(out / "result.json", "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Fara browser agent with Fara-Restore recovery.")
    parser.add_argument("--mode", choices=["none", "retry", "full"], default="full")
    parser.add_argument("--max-steps", type=int, default=MAX_STEPS)
    parser.add_argument("task", nargs="*")
    args = parser.parse_args()
    task_text = " ".join(args.task) or "How many articles does English Wikipedia have?"
    run(task_text, mode=args.mode, max_steps=args.max_steps)
