"""DOM inspection, scroll-axis state measurement, and structured action feedback."""
import time

from app.agent.screenshots import capture_screenshot, encode_for_model
from app.config import CLICK_ACTIONS, HEIGHT, WIDTH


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
                    || role === "searchbox" || role === "combobox" || role === "tab" || role === "menuitem"
                    || role === "checkbox" || role === "radio" || role === "switch";
                const comboboxNode = !editable && !isSelect && el
                    ? ((role === "combobox" || el.getAttribute("aria-haspopup") === "listbox" || el.getAttribute("aria-haspopup") === "menu") ? el
                       : (atPoint && atPoint.closest ? atPoint.closest("[role='combobox'], [aria-haspopup='listbox'], [aria-haspopup='menu']") : null))
                    : null;
                const selectFocused = Boolean(isSelect && (focusChanged || hitActive));
                const customSelectFocused = Boolean(comboboxNode && (focusChanged || hitActive || el === comboboxNode));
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
                } else if (customSelectFocused && comboboxNode) {
                    out.custom_select_focused = true;
                    const label = extractLabel(comboboxNode, "");
                    if (label) {
                        out.field_label = label;
                        out.control_subject = label;
                        out.subject_reliable = true;
                    }
                    const curExp = comboboxNode.getAttribute("aria-expanded");
                    if (curExp === "true" || curExp === "false") {
                        out.expanded = curExp === "true";
                        if (preClick.ctrlExpanded !== undefined && curExp !== (preClick.ctrlExpanded || "")) {
                            out.ui_changed = true;
                        }
                    }
                    const curText = (
                        (comboboxNode.value !== undefined && comboboxNode.tagName === "INPUT" ? comboboxNode.value : comboboxNode.textContent)
                        || ""
                    ).replace(/\\s+/g, " ").trim().slice(0, 60);
                    if (curText) out.selected_option = curText;
                    if (preClick.ctrlText && curText && curText !== preClick.ctrlText) {
                        out.custom_select_changed = true;
                        out.ui_changed = true;
                        out.before_selected_option = preClick.ctrlText;
                    }
                    const listId = comboboxNode.getAttribute("aria-controls") || comboboxNode.getAttribute("aria-owns") || "";
                    let optNodes = [];
                    if (listId) {
                        const listEl = document.getElementById(listId);
                        if (listEl) optNodes = Array.from(listEl.querySelectorAll("[role='option'], [role='menuitem'], li"));
                    }
                    if (!optNodes.length) {
                        optNodes = Array.from(document.querySelectorAll("[role='listbox'] [role='option'], [role='menu'] [role='menuitem']"));
                    }
                    const visOpts = optNodes
                        .filter(o => o && (o.offsetWidth > 0 || o.offsetHeight > 0))
                        .map(o => (o.innerText || o.textContent || "").replace(/\\s+/g, " ").trim())
                        .filter(Boolean)
                        .slice(0, 8);
                    if (visOpts.length) out.select_options = visOpts;
                } else if (inputFocused && el) {
                    const label = extractLabel(el, inputType);
                    if (label) out.field_label = label;
                    const curVal = el.value !== undefined ? String(el.value) : (el.textContent || "");
                    out.is_empty = curVal.length === 0;
                    if (inputType === "password") out.is_password = true;
                    else if (curVal.length > 0) out.existing_text_preview = curVal.replace(/\\s+/g, " ").trim().slice(0, 60);
                }

                const postCtrl = (preClick.ctrl && preClick.ctrl.isConnected)
                    ? preClick.ctrl
                    : (atPoint ? (atPoint.closest("button, a, input, select, textarea, summary, label, [role='button'], [role='switch'], [role='checkbox'], [role='radio'], [role='tab'], [role='combobox']") || atPoint) : null);
                const resolvedPostCtrl = (postCtrl && postCtrl.tagName === "LABEL" && postCtrl.control) ? postCtrl.control : postCtrl;
                if (resolvedPostCtrl && preClick.hadCtrl) {
                    const pCtrl = resolvedPostCtrl;
                    const pTag = pCtrl.tagName || "";
                    const pInputType = pTag === "INPUT" && pCtrl.type ? String(pCtrl.type).toLowerCase() : "";
                    const pRole = (pCtrl.getAttribute("role") || "").toLowerCase();
                    const isCheckable = (pTag === "INPUT" && (pInputType === "checkbox" || pInputType === "radio"))
                        || pRole === "checkbox" || pRole === "radio" || pRole === "switch";
                    if (pTag === "BUTTON" || pTag === "A" || pTag === "INPUT" || pTag === "SUMMARY"
                        || pRole === "button" || pRole === "switch" || pRole === "checkbox" || pRole === "radio"
                        || pRole === "tab" || pRole === "combobox" || pRole === "option" || pRole === "menuitem") {
                        const postText = (
                            (pCtrl.value !== undefined && pTag === "INPUT" ? pCtrl.value : pCtrl.textContent)
                            || pCtrl.getAttribute("aria-label") || ""
                        ).replace(/\\s+/g, " ").trim().slice(0, 60);
                        const postPressed = pCtrl.getAttribute("aria-pressed") || "";
                        const postExpanded = pCtrl.getAttribute("aria-expanded") || "";
                        const postSelected = pCtrl.getAttribute("aria-selected") || "";
                        const postAriaChecked = pCtrl.getAttribute("aria-checked") || "";
                        const postChecked = (pTag === "INPUT" && (pInputType === "checkbox" || pInputType === "radio"))
                            ? Boolean(pCtrl.checked)
                            : (postAriaChecked === "true" ? true : (postAriaChecked === "false" ? false : null));
                        const postDisabled = Boolean(pCtrl.disabled || pCtrl.getAttribute("aria-disabled") === "true");
                        let transitionBefore = "";
                        let transitionAfter = "";
                        if (isCheckable && preClick.ctrlChecked !== undefined && preClick.ctrlChecked !== null && postChecked !== null && postChecked !== preClick.ctrlChecked) {
                            transitionBefore = preClick.ctrlChecked ? "Checked" : "Unchecked";
                            transitionAfter = postChecked ? "Checked" : "Unchecked";
                            out.checked_changed = true;
                            out.checked = postChecked;
                            out.control_kind = (pInputType === "radio" || pRole === "radio")
                                ? "radio button"
                                : (pRole === "switch" ? "switch" : "checkbox");
                        } else if (postText && preClick.ctrlText && postText !== preClick.ctrlText) {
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
                            out.control_state_changed = true;
                            if (!out.control_kind) {
                                out.control_kind = (pTag === "BUTTON" || pRole === "button" || (pTag === "INPUT" && nonTextInput)) ? "button" : "control";
                            }
                            out.before_button_label = transitionBefore;
                            out.after_button_label = transitionAfter;
                            let subjInfo = extractControlSubject(pCtrl, transitionBefore, transitionAfter);
                            if (!subjInfo.reliable && isCheckable) {
                                const cLbl = extractLabel(pCtrl, pInputType);
                                if (cLbl) {
                                    subjInfo = {subject: cLbl, reliable: true};
                                } else {
                                    const nextTxt = pCtrl.nextSibling && pCtrl.nextSibling.nodeType === 3
                                        ? String(pCtrl.nextSibling.nodeValue || "").replace(/\\s+/g, " ").trim().slice(0, 40)
                                        : "";
                                    if (nextTxt) subjInfo = {subject: nextTxt, reliable: true};
                                }
                            }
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
                        "[aria-label*='cart' i], [aria-label*='bag' i], [aria-label*='basket' i], [class*='badge' i], [class*='cart' i], [data-test*='cart' i]"
                    );
                    let postCount = null;
                    let postKind = preClick.countLabel || "Counter";
                    for (const node of badgeNodes) {
                        if (!node || (node.offsetWidth === 0 && node.offsetHeight === 0)) continue;
                        const hintAttr = `${node.id || ""} ${node.className || ""} ${node.getAttribute("aria-label") || ""} ${node.getAttribute("data-test") || ""}`.toLowerCase();
                        if (/\\b(notif|alert|unread|message|bell|mail|inbox|chat)\\b/.test(hintAttr) && !/(cart|bag|basket|order|checkout|select)/.test(hintAttr)) continue;
                        const txt = (node.textContent || "").trim();
                        if (/^\\d{1,3}$/.test(txt)) {
                            postCount = txt;
                            if (/(cart|bag|basket)/.test(hintAttr)) postKind = "Cart count";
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
                    && !out.input_focused && !out.select_focused && !out.custom_select_focused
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
                        const cl = Math.max(0, r.left);
                        const ct = Math.max(0, r.top);
                        const cr = Math.min(vw, r.right);
                        const cb = Math.min(vh, r.bottom);
                        const nTag = node.tagName.toLowerCase();
                        const nRole = (node.getAttribute("role") || "").toLowerCase() || (nTag === "a" ? "link" : nTag);
                        return {
                            role: nRole,
                            name: getAccName(node),
                            coord: [
                                Math.max(1, Math.min(999, Math.round(((cl + cr) / 2) * 1000 / vw))),
                                Math.max(1, Math.min(999, Math.round(((ct + cb) / 2) * 1000 / vh))),
                            ],
                            bbox: normBox({left: cl, top: ct, right: cr, bottom: cb}),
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
                            for (const cNode of card.querySelectorAll(interactiveSel)) {
                                if (cNode.disabled || cNode.getAttribute("aria-disabled") === "true") continue;
                                let st = null;
                                try { st = window.getComputedStyle(cNode); } catch (e) {}
                                if (!isNodeVisible(cNode, st)) continue;
                                nearby.push(ctrlRecord(cNode));
                                if (nearby.length >= 3) break;
                            }
                            if (nearby.length) out.card_controls = nearby;
                        }
                        let scNode = null;
                        let curS = atPoint;
                        while (curS && curS !== document.documentElement && curS !== document.body) {
                            try {
                                const stS = window.getComputedStyle(curS);
                                if ((stS.overflowY === "auto" || stS.overflowY === "scroll" || stS.overflowY === "overlay")
                                    && curS.scrollHeight > curS.clientHeight + 4) {
                                    scNode = curS;
                                    break;
                                }
                            } catch (e) {}
                            curS = curS.parentElement;
                        }
                        if (!scNode) {
                            for (const cand of document.querySelectorAll("div, section, main, tbody, ul, aside")) {
                                try {
                                    const stC = window.getComputedStyle(cand);
                                    if ((stC.overflowY === "auto" || stC.overflowY === "scroll" || stC.overflowY === "overlay")
                                        && cand.scrollHeight > cand.clientHeight + 4) {
                                        const cr = cand.getBoundingClientRect();
                                        if (cx >= cr.left - 24 && cx <= cr.right + 24 && cy >= cr.top - 24 && cy <= cr.bottom + 24) {
                                            scNode = cand;
                                            break;
                                        }
                                    }
                                } catch (e) {}
                            }
                        }
                        if (scNode) {
                            const sr = scNode.getBoundingClientRect();
                            const scl = Math.max(0, sr.left), sct = Math.max(0, sr.top);
                            const scr = Math.min(vw, sr.right), scb = Math.min(vh, sr.bottom);
                            if (scr > scl && scb > sct) {
                                const mx = (scl + scr) / 2;
                                let pickedY = (sct + scb) / 2;
                                for (const frac of [0.5, 0.72, 0.28, 0.88, 0.15]) {
                                    const py = sct + (scb - sct) * frac;
                                    const hitP = document.elementFromPoint(mx, py);
                                    if (hitP && (hitP === scNode || scNode.contains(hitP))) {
                                        pickedY = py;
                                        break;
                                    }
                                }
                                out.scrollable_container = [
                                    Math.max(1, Math.min(999, Math.round(mx * 1000 / vw))),
                                    Math.max(1, Math.min(999, Math.round(pickedY * 1000 / vh))),
                                ];
                            }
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
                        const visW = Math.min(vw, r.right) - Math.max(0, r.left);
                        const visH = Math.min(vh, r.bottom) - Math.max(0, r.top);
                        const rawMidY = r.top + r.height / 2;
                        const rawMidX = r.left + r.width / 2;
                        const inVp = visW >= 4 && visH >= 4 && rawMidY > 0 && rawMidY < vh && rawMidX > 0 && rawMidX < vw;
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


def _inspect_scrollbar_target(page, action):
    """Lightweight check for zero-diff mouse_move actions targeting a scrollbar or inner scroll pane."""
    coord = (action or {}).get("coordinate") or []
    if len(coord) != 2:
        return {}
    arg = [float(coord[0]) * WIDTH / 1000.0, float(coord[1]) * HEIGHT / 1000.0]
    try:
        res = page.evaluate(
            """([cx, cy]) => {
                const vw = window.innerWidth || 1440;
                const vh = window.innerHeight || 900;
                const atPoint = document.elementFromPoint(cx, cy);
                const interactiveHover = atPoint && typeof atPoint.closest === "function"
                    ? atPoint.closest("a[href], button, input, select, textarea, summary, [role='button'], [role='menuitem'], [role='tab'], [aria-haspopup]")
                    : null;
                if (interactiveHover) return {};
                let scNode = null;
                let curS = atPoint;
                while (curS && curS !== document.documentElement && curS !== document.body) {
                    try {
                        const stS = window.getComputedStyle(curS);
                        if ((stS.overflowY === "auto" || stS.overflowY === "scroll" || stS.overflowY === "overlay")
                            && curS.scrollHeight > curS.clientHeight + 4) {
                            scNode = curS;
                            break;
                        }
                    } catch (e) {}
                    curS = curS.parentElement;
                }
                if (!scNode) {
                    for (const cand of document.querySelectorAll("div, section, main, tbody, ul, aside")) {
                        try {
                            const stC = window.getComputedStyle(cand);
                            if ((stC.overflowY === "auto" || stC.overflowY === "scroll" || stC.overflowY === "overlay")
                                && cand.scrollHeight > cand.clientHeight + 4) {
                                const cr = cand.getBoundingClientRect();
                                if (cx >= cr.left - 24 && cx <= cr.right + 24 && cy >= cr.top - 24 && cy <= cr.bottom + 24) {
                                    scNode = cand;
                                    break;
                                }
                            }
                        } catch (e) {}
                    }
                }
                if (!scNode) return {};
                const sr = scNode.getBoundingClientRect();
                const scl = Math.max(0, sr.left), sct = Math.max(0, sr.top);
                const scr = Math.min(vw, sr.right), scb = Math.min(vh, sr.bottom);
                if (scr <= scl || scb <= sct) return {};
                const mx = (scl + scr) / 2;
                let pickedY = (sct + scb) / 2;
                for (const frac of [0.5, 0.72, 0.28, 0.88, 0.15]) {
                    const py = sct + (scb - sct) * frac;
                    const hitP = document.elementFromPoint(mx, py);
                    if (hitP && (hitP === scNode || scNode.contains(hitP))) {
                        pickedY = py;
                        break;
                    }
                }
                return {
                    scrollable_container: [
                        Math.max(1, Math.min(999, Math.round(mx * 1000 / vw))),
                        Math.max(1, Math.min(999, Math.round(pickedY * 1000 / vh))),
                    ],
                };
            }""",
            arg,
        )
        return res if isinstance(res, dict) else {}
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


def _scroll_axis_state(page, action_name, action=None):
    """Return (scroll_pos, max_scroll) for the active scroll container or document."""
    is_v = action_name == "scroll"
    coord = (action or {}).get("coordinate") if isinstance(action, dict) else None
    has_coord = isinstance(coord, (list, tuple)) and len(coord) == 2
    cx_expr = f"{float(coord[0]) * WIDTH / 1000.0:.2f}" if has_coord else "(window.innerWidth || 1440) / 2"
    cy_expr = f"{float(coord[1]) * HEIGHT / 1000.0:.2f}" if has_coord else "(window.innerHeight || 900) / 2"
    axis_fn = "el => [el.scrollTop, Math.max(0, el.scrollHeight - el.clientHeight)]" if is_v else "el => [el.scrollLeft, Math.max(0, el.scrollWidth - el.clientWidth)]"
    win_expr = "[window.scrollY, Math.max(0, document.documentElement.scrollHeight - window.innerHeight)]" if is_v else "[window.scrollX, Math.max(0, document.documentElement.scrollWidth - window.innerWidth)]"
    prop_ov = "overflowY" if is_v else "overflowX"
    js = f"""() => {{
        const pick = {axis_fn};
        const tx = {cx_expr};
        const ty = {cy_expr};
        const hit = document.elementFromPoint(tx, ty);
        let cur = hit;
        while (cur && cur !== document.documentElement && cur !== document.body) {{
            try {{
                const st = window.getComputedStyle(cur);
                const ov = st.{prop_ov};
                const vals = pick(cur);
                if ((ov === 'auto' || ov === 'scroll' || ov === 'overlay') && vals[1] > 2) {{
                    return vals;
                }}
            }} catch (e) {{}}
            cur = cur.parentElement;
        }}
        const winVals = {win_expr};
        if (winVals[1] > 2) return winVals;
        let best = null;
        let bestArea = 0;
        for (const node of document.querySelectorAll('div, section, main, tbody, ul, aside, article')) {{
            try {{
                if (node.offsetWidth === 0 && node.offsetHeight === 0) continue;
                const st = window.getComputedStyle(node);
                const ov = st.{prop_ov};
                const vals = pick(node);
                if ((ov === 'auto' || ov === 'scroll' || ov === 'overlay') && vals[1] > 2) {{
                    const area = node.clientWidth * node.clientHeight;
                    if (area > bestArea) {{ bestArea = area; best = vals; }}
                }}
            }} catch (e) {{}}
        }}
        return best || winVals;
    }}"""
    try:
        res = page.evaluate(js)
        if isinstance(res, (list, tuple)) and len(res) >= 2:
            return float(res[0]), float(res[1])
    except Exception:
        pass
    return None


def _compute_scroll_meta(page, action, scroll_before):
    """Measure browser scroll-position delta and boundary state after a scroll action."""
    if scroll_before is None:
        return {}
    after = _scroll_axis_state(page, action["action"], action=action)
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


def _scroll_axis_details(page, action_name, action=None):
    """Collect scroll offset, max extent, viewport size, and target kind without altering _scroll_axis_state."""
    is_v = action_name == "scroll"
    coord = (action or {}).get("coordinate") if isinstance(action, dict) else None
    has_coord = isinstance(coord, (list, tuple)) and len(coord) == 2
    cx_expr = f"{float(coord[0]) * WIDTH / 1000.0:.2f}" if has_coord else "(window.innerWidth || 1440) / 2"
    cy_expr = f"{float(coord[1]) * HEIGHT / 1000.0:.2f}" if has_coord else "(window.innerHeight || 900) / 2"
    axis_fn = (
        "el => [el.scrollTop, Math.max(0, el.scrollHeight - el.clientHeight), el.clientHeight]"
        if is_v
        else "el => [el.scrollLeft, Math.max(0, el.scrollWidth - el.clientWidth), el.clientWidth]"
    )
    win_expr = (
        "[window.scrollY, Math.max(0, document.documentElement.scrollHeight - window.innerHeight), window.innerHeight]"
        if is_v
        else "[window.scrollX, Math.max(0, document.documentElement.scrollWidth - window.innerWidth), window.innerWidth]"
    )
    prop_ov = "overflowY" if is_v else "overflowX"
    js = f"""() => {{
        const pick = {axis_fn};
        const vw = window.innerWidth || 1440;
        const vh = window.innerHeight || 900;
        const tx = {cx_expr};
        const ty = {cy_expr};
        const unoccludedCoord = (el) => {{
            try {{
                const r = el.getBoundingClientRect();
                const cl = Math.max(0, r.left), ct = Math.max(0, r.top);
                const cr = Math.min(vw, r.right), cb = Math.min(vh, r.bottom);
                if (cr <= cl || cb <= ct) return null;
                const mx = (cl + cr) / 2;
                for (const frac of [0.5, 0.72, 0.28, 0.88, 0.15]) {{
                    const py = ct + (cb - ct) * frac;
                    const hitP = document.elementFromPoint(mx, py);
                    if (hitP && (hitP === el || el.contains(hitP))) {{
                        return [
                            Math.max(1, Math.min(999, Math.round(mx * 1000 / vw))),
                            Math.max(1, Math.min(999, Math.round(py * 1000 / vh))),
                        ];
                    }}
                }}
                return null;
            }} catch (e) {{ return null; }}
        }};
        const toCoord = (el) => {{
            const uc = unoccludedCoord(el);
            if (uc) return uc;
            try {{
                const r = el.getBoundingClientRect();
                return [
                    Math.max(1, Math.min(999, Math.round(((Math.max(0, r.left) + Math.min(vw, r.right)) / 2) * 1000 / vw))),
                    Math.max(1, Math.min(999, Math.round(((Math.max(0, r.top) + Math.min(vh, r.bottom)) / 2) * 1000 / vh))),
                ];
            }} catch (e) {{ return null; }}
        }};
        const hit = document.elementFromPoint(tx, ty);
        let cur = hit;
        while (cur && cur !== document.documentElement && cur !== document.body) {{
            try {{
                const st = window.getComputedStyle(cur);
                const ov = st.{prop_ov};
                const vals = pick(cur);
                if ((ov === 'auto' || ov === 'scroll' || ov === 'overlay') && vals[1] > 2) {{
                    return {{pos: vals[0], max: vals[1], viewport: vals[2], target: 'inner_container', coord: toCoord(cur)}};
                }}
            }} catch (e) {{}}
            cur = cur.parentElement;
        }}
        const findVisibleInner = () => {{
            let bestVis = null;
            let bestScore = 0;
            for (const node of document.querySelectorAll('div, section, main, tbody, ul, ol, aside, article')) {{
                try {{
                    if (node.offsetWidth === 0 && node.offsetHeight === 0) continue;
                    const st = window.getComputedStyle(node);
                    const ov = st.{prop_ov};
                    const vals = pick(node);
                    if ((ov === 'auto' || ov === 'scroll' || ov === 'overlay') && vals[1] > 20 && vals[2] >= 60) {{
                        const r = node.getBoundingClientRect();
                        if (r.bottom > 20 && r.top < vh - 20 && r.right > 20 && r.left < vw - 20) {{
                            const hasRows = Boolean(node.querySelector('tr, li, [role="row"], [role="listitem"]'));
                            const score = node.clientWidth * node.clientHeight * (hasRows ? 4 : 1);
                            if (score > bestScore) {{
                                const uc = unoccludedCoord(node);
                                if (uc) {{
                                    bestScore = score;
                                    bestVis = {{pos: vals[0], max: vals[1], viewport: vals[2], coord: uc}};
                                }}
                            }}
                        }}
                    }}
                }} catch (e) {{}}
            }}
            return bestVis;
        }};
        const winVals = {win_expr};
        if (winVals[1] > 2) {{
            return {{pos: winVals[0], max: winVals[1], viewport: winVals[2], target: 'document', coord: null, visible_inner: findVisibleInner()}};
        }}
        let best = null;
        let bestArea = 0;
        for (const node of document.querySelectorAll('div, section, main, tbody, ul, aside, article')) {{
            try {{
                if (node.offsetWidth === 0 && node.offsetHeight === 0) continue;
                const st = window.getComputedStyle(node);
                const ov = st.{prop_ov};
                const vals = pick(node);
                if ((ov === 'auto' || ov === 'scroll' || ov === 'overlay') && vals[1] > 2) {{
                    const area = node.clientWidth * node.clientHeight;
                    if (area > bestArea) {{
                        bestArea = area;
                        best = {{pos: vals[0], max: vals[1], viewport: vals[2], target: 'inner_container', coord: toCoord(node)}};
                    }}
                }}
            }} catch (e) {{}}
        }}
        return best || {{pos: winVals[0], max: winVals[1], viewport: winVals[2], target: 'document', coord: null}};
    }}"""
    try:
        res = page.evaluate(js)
        if isinstance(res, dict) and "pos" in res and "max" in res:
            return {
                "pos": float(res["pos"]),
                "max": float(res["max"]),
                "viewport": float(res.get("viewport") or (HEIGHT if is_v else WIDTH)),
                "target": str(res.get("target") or "document"),
                "coord": res.get("coord"),
                "visible_inner": res.get("visible_inner"),
            }
        if isinstance(res, (list, tuple)) and len(res) >= 2:
            return {
                "pos": float(res[0]),
                "max": float(res[1]),
                "viewport": float(res[2]) if len(res) >= 3 else float(HEIGHT if is_v else WIDTH),
                "target": "document",
                "coord": None,
            }
    except Exception:
        pass
    return None


def _collect_visible_controls(page, max_items=10):
    """Lightweight fallback scan of visible viewport interactive controls for REPLAN/unfocused-type."""
    try:
        vis = page.evaluate(f"""() => {{
            const vw = window.innerWidth || {WIDTH};
            const vh = window.innerHeight || {HEIGHT};
            const sel = "button, a[href], input:not([type='hidden']), select, textarea, summary, [role='button'], [role='link'], [role='combobox'], [role='checkbox'], [role='radio'], [contenteditable='true']";
            const out = [];
            for (const n of document.querySelectorAll(sel)) {{
                if (n.disabled || n.getAttribute("aria-disabled") === "true") continue;
                let st = null;
                try {{ st = window.getComputedStyle(n); }} catch (e) {{}}
                if (st && (st.display === "none" || st.visibility === "hidden" || parseFloat(st.opacity || "1") === 0)) continue;
                const r = n.getBoundingClientRect();
                const cl = Math.max(0, r.left), ct = Math.max(0, r.top), cr = Math.min(vw, r.right), cb = Math.min(vh, r.bottom);
                const mx = r.left + r.width / 2, my = r.top + r.height / 2;
                if (cr - cl < 4 || cb - ct < 4 || mx <= 0 || mx >= vw || my <= 0 || my >= vh) continue;
                const tag = n.tagName.toLowerCase();
                const role = (n.getAttribute("role") || "").toLowerCase() || (tag === "a" ? "link" : tag);
                const name = (n.getAttribute("aria-label") || n.getAttribute("placeholder") || n.value || n.innerText || n.textContent || "").replace(/\\s+/g, " ").trim().slice(0, 60);
                out.push({{
                    role: role,
                    name: name,
                    coord: [
                        Math.max(1, Math.min(999, Math.round(((cl + cr) / 2) * 1000 / vw))),
                        Math.max(1, Math.min(999, Math.round(((ct + cb) / 2) * 1000 / vh))),
                    ],
                }});
                if (out.length >= {int(max_items)}) break;
            }}
            return out;
        }}""")
        return vis if isinstance(vis, list) else []
    except Exception:
        return []


def _collect_live_selects(page):
    """Read live <select> options on the current page to reconcile stale dropdown ledger entries."""
    try:
        res = page.evaluate("""() => {
            const out = {};
            for (const el of document.querySelectorAll("select")) {
                if (el.offsetWidth === 0 && el.offsetHeight === 0) continue;
                const opt = (el.options && el.selectedIndex >= 0)
                    ? (el.options[el.selectedIndex].textContent || "").replace(/\\s+/g, " ").trim()
                    : "";
                if (!opt) continue;
                if (el.id) out["#" + el.id] = opt;
                const dt = el.getAttribute("data-test");
                if (dt) out["dt:" + dt] = opt;
                const nm = el.getAttribute("name");
                if (nm) out["name:" + nm] = opt;
                const lbl = (el.getAttribute("aria-label") || nm || el.id || "").replace(/[_-]+/g, " ").trim().toLowerCase();
                if (lbl) out["label:" + lbl] = opt;
            }
            return out;
        }""")
        return res if isinstance(res, dict) else {}
    except Exception:
        return {}


def _collect_termination_page_state(page):
    """Collect generic live DOM counters and visible text to verify terminate claims."""
    try:
        info = page.evaluate("""() => {
            const badgeNodes = document.querySelectorAll(
                "[aria-label*='cart' i], [aria-label*='bag' i], [aria-label*='basket' i], "
                + "[class*='badge' i], [class*='cart' i], [data-test*='cart' i]"
            );
            let badgeCount = null;
            for (const node of badgeNodes) {
                if (!node || (node.offsetWidth === 0 && node.offsetHeight === 0)) continue;
                const hintAttr = `${node.id || ""} ${node.className || ""} ${node.getAttribute("aria-label") || ""} ${node.getAttribute("data-test") || ""}`.toLowerCase();
                if (/\\b(notif|alert|unread|message|bell|mail|inbox|chat)\\b/.test(hintAttr) && !/(cart|bag|basket|order|checkout|select)/.test(hintAttr)) continue;
                const txt = (node.textContent || "").trim();
                if (/^\\d{1,3}$/.test(txt)) {
                    badgeCount = parseInt(txt, 10);
                    break;
                }
            }
            const controls = document.querySelectorAll(
                "button, [role='button'], input[type='button'], input[type='submit'], a[role='button']"
            );
            let removeButtons = [];
            let hasAddButtons = false;
            for (const el of controls) {
                if (!el || (el.offsetWidth === 0 && el.offsetHeight === 0)) continue;
                if (el.disabled || el.getAttribute("aria-disabled") === "true") continue;
                const rawLbl = (
                    (el.tagName === "INPUT" ? el.value : (el.innerText || el.textContent))
                    || el.getAttribute("aria-label") || ""
                ).replace(/\\s+/g, " ").trim().toLowerCase();
                if (!rawLbl) continue;
                if (/^(remove|delete)\\b/.test(rawLbl)) removeButtons.push(el);
                else if (/^add\\b/.test(rawLbl)) hasAddButtons = true;
            }
            let displayedItemCount = null;
            if (removeButtons.length > 0 && !hasAddButtons) {
                const containers = new Set();
                for (const btn of removeButtons) {
                    const box = typeof btn.closest === "function"
                        ? btn.closest("article, li, tr, [role='listitem'], [role='row'], [class*='item' i], [class*='card' i], [class*='row' i]")
                        : null;
                    containers.add(box || btn);
                }
                displayedItemCount = containers.size;
            }
            const bodyTxt = document.body ? String(document.body.innerText || document.body.textContent || "") : "";
            const vw = window.innerWidth || 1440;
            const vh = window.innerHeight || 900;
            let bestInner = null;
            let bestArea = 0;
            let hasInnerRegion = false;
            for (const node of document.querySelectorAll("div, section, main, tbody, ul, ol, aside, table, [role='grid'], [role='table'], [role='listbox']")) {
                try {
                    if (node.offsetWidth === 0 && node.offsetHeight === 0) continue;
                    const st = window.getComputedStyle(node);
                    const ov = st.overflowY;
                    if (ov !== "auto" && ov !== "scroll" && ov !== "overlay") continue;
                    if (node.clientHeight < 60) continue;
                    const maxS = Math.max(0, node.scrollHeight - node.clientHeight);
                    const hasRows = Boolean(node.querySelector("tr, li, [role='row'], [role='listitem']"));
                    if (hasRows || maxS > 20) hasInnerRegion = true;
                    if (maxS <= 20) continue;
                    const area = node.clientWidth * node.clientHeight * (hasRows ? 4 : 1);
                    if (area > bestArea) {
                        const r = node.getBoundingClientRect();
                        if (r.width <= 0 || r.height <= 0) continue;
                        const cl = Math.max(0, r.left), ct = Math.max(0, r.top);
                        const cr = Math.min(vw, r.right), cb = Math.min(vh, r.bottom);
                        if (cr <= cl || cb <= ct) continue;
                        bestArea = area;
                        const sTop = Number(node.scrollTop || 0);
                        const mx = (cl + cr) / 2;
                        let pickedY = (ct + cb) / 2;
                        for (const frac of [0.5, 0.72, 0.28, 0.88, 0.15]) {
                            const py = ct + (cb - ct) * frac;
                            const hitP = document.elementFromPoint(mx, py);
                            if (hitP && (hitP === node || node.contains(hitP))) {
                                pickedY = py;
                                break;
                            }
                        }
                        bestInner = {
                            scroll_top: Math.round(sTop * 10) / 10,
                            scroll_max: Math.round(maxS * 10) / 10,
                            viewport_height: Math.round(node.clientHeight),
                            at_bottom: sTop >= maxS - 2,
                            coord: [
                                Math.max(1, Math.min(999, Math.round(mx * 1000 / vw))),
                                Math.max(1, Math.min(999, Math.round(pickedY * 1000 / vh))),
                            ],
                        };
                    }
                } catch (e) {}
            }
            const docMax = Math.max(0, Number((document.documentElement && document.documentElement.scrollHeight) || 0) - vh);
            const docY = Number(window.scrollY || 0);
            let rowsBelow = false;
            if (!bestInner) {
                for (const row of document.querySelectorAll("main tr, table tr, [role='row'], [role='listitem'], main li, main article")) {
                    try {
                        if (row.closest("footer, nav, header")) continue;
                        if (row.offsetWidth === 0 && row.offsetHeight === 0) continue;
                        const rr = row.getBoundingClientRect();
                        if (rr.height > 0 && rr.top >= vh - 4) {
                            rowsBelow = true;
                            break;
                        }
                    } catch (e) {}
                }
            }
            return {
                badge_count: badgeCount,
                remove_button_count: removeButtons.length,
                displayed_item_count: displayedItemCount,
                has_inner_scroll_region: hasInnerRegion,
                inner_scroll: bestInner,
                doc_scroll_y: Math.round(docY * 10) / 10,
                doc_scroll_max: Math.round(docMax * 10) / 10,
                doc_viewport_height: Math.round(vh),
                doc_at_bottom: docY >= docMax - 2,
                rows_below_viewport: rowsBelow,
                page_text: bodyTxt.replace(/\\s+/g, " ").trim().slice(0, 8000),
            };
        }""")
        return info if isinstance(info, dict) else {}
    except Exception:
        return {}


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


def format_focus_observation(action_meta: dict | None) -> str | None:
    """Build a temporary single-step observation when a click or Tab focuses an editable input."""
    if not isinstance(action_meta, dict) or action_meta.get("input_focused") is not True:
        return None
    if action_meta.get("select_focused") is True:
        return None
    if "value_changed" in action_meta:
        return None
    label = str(action_meta.get("field_label") or "").strip()
    if label:
        return (
            f"Browser observation: The {label} input is currently focused and ready for typing. "
            "Enter the required text without clicking it again."
        )
    return (
        "Browser observation: An editable text input is currently focused and ready for typing. "
        "Enter the required text without clicking it again."
    )


def format_action_feedback(
    action: dict | None,
    action_meta: dict | None,
    before_url: str | None = None,
    after_url: str | None = None,
) -> str | None:
    """Build a concise structured `Last action result:` line from observed browser state (no sensitive values)."""
    if not isinstance(action, dict) or not isinstance(action_meta, dict) or not action_meta:
        return None
    act_name = str(action.get("action", "") or "")
    if before_url and after_url and before_url != after_url:
        return None
    if act_name in ("visit_url", "web_search", "history_back", "wait", "terminate", "pause_and_memorize_fact"):
        return None

    label = str(action_meta.get("field_label") or "").strip()

    if action_meta.get("select_changed") is True or action_meta.get("custom_select_changed") is True:
        sel = str(action_meta.get("selected_option") or "").strip()
        head = f"{label} dropdown" if label else "Dropdown"
        sel_txt = f" to {sel}" if sel else ""
        return f"Last action result: {head} selection changed{sel_txt}."

    if action_meta.get("select_focused") is True:
        head = f"{label} dropdown" if label else "Dropdown select"
        opts = [str(o).strip() for o in (action_meta.get("select_options") or []) if str(o).strip()]
        cur_opt = str(action_meta.get("selected_option") or "").strip()
        parts = [f"Last action result: {head} is focused."]
        if cur_opt:
            parts.append(f"Current option: {cur_opt}.")
        if opts:
            parts.append(f"Available options: {', '.join(opts)}.")
        parts.append("Select the required option.")
        return " ".join(parts)

    if action_meta.get("custom_select_focused") is True:
        head = f"{label} combobox" if label else "Custom dropdown"
        exp = action_meta.get("expanded")
        exp_txt = " (expanded)" if exp is True else (" (collapsed)" if exp is False else "")
        opts = [str(o).strip() for o in (action_meta.get("select_options") or []) if str(o).strip()]
        cur_opt = str(action_meta.get("selected_option") or "").strip()
        parts = [f"Last action result: {head} is focused{exp_txt}."]
        if cur_opt:
            parts.append(f"Current value: {cur_opt}.")
        if opts:
            parts.append(f"Visible options: {', '.join(opts)}.")
        parts.append("Select an option or type to filter if searchable.")
        return " ".join(parts)

    btn_changed = (
        action_meta.get("button_changed") is True
        or action_meta.get("control_state_changed") is True
        or action_meta.get("checked_changed") is True
    )
    cnt_changed = action_meta.get("count_changed") is True
    if btn_changed or cnt_changed:
        parts = ["Last action result:"]
        after_lbl = str(
            action_meta.get("after_state")
            or action_meta.get("after_button_label")
            or ""
        ).strip()
        raw_subj = str(action_meta.get("control_subject") or "").strip()
        subj_ok = bool(raw_subj and action_meta.get("subject_reliable", True))
        ctrl_kind = str(action_meta.get("control_kind") or "button").strip().lower()
        if btn_changed and after_lbl:
            if subj_ok:
                parts.append(f"{raw_subj} {ctrl_kind} changed to {after_lbl}.")
            else:
                parts.append(f"A {ctrl_kind} changed to {after_lbl}. Subject could not be identified reliably.")
        elif btn_changed:
            if subj_ok:
                parts.append(f"{raw_subj} {ctrl_kind} state updated.")
            else:
                parts.append(f"A {ctrl_kind} state updated. Subject could not be identified reliably.")
        if cnt_changed:
            cnt = action_meta.get("cart_count")
            cnt_kind = str(action_meta.get("count_label") or "Cart count").strip()
            if cnt is not None:
                parts.append(f"{cnt_kind} is {cnt}.")
        return " ".join(parts)

    if action_meta.get("input_focused") is True and act_name in CLICK_ACTIONS | {"key"} and "value_changed" not in action_meta:
        is_pw = bool(action_meta.get("is_password"))
        is_empty = action_meta.get("is_empty")
        preview = str(action_meta.get("existing_text_preview") or "").strip() if not is_pw else ""
        head = f"{label} input" if label else ("Password input" if is_pw else "Editable input")
        if is_empty is True:
            state_phrase = "is focused and currently empty"
            tail_replace = ""
        elif is_empty is False:
            if preview:
                state_phrase = f"is focused and already contains '{preview}'"
            else:
                state_phrase = "is focused and contains existing text"
            tail_replace = " Use key ['Control', 'a'] then type to replace it, or type directly to append."
        else:
            state_phrase = "is focused and ready for typing"
            tail_replace = ""
        if is_pw:
            prompt_tail = "Enter the required password."
        elif label and label.lower() in ("username", "password", "email", "search"):
            prompt_tail = f"Enter the {label.lower()}."
        else:
            prompt_tail = "Enter the required text."
        return f"Last action result: {head} {state_phrase}.{tail_replace or (' ' + prompt_tail)}"

    if act_name == "type":
        if action_meta.get("typing_skipped_unfocused") is True:
            inv = _format_control_inventory(action_meta, failed_coords=None)
            msg = "Last action result: Typing did not execute because no editable input was focused. Click inside the target input field first."
            return f"{msg} {inv}" if inv else msg
        if action_meta.get("input_focused") is True and action_meta.get("value_changed") is True:
            is_pw = bool(action_meta.get("is_password"))
            head = f"{label} field" if label else ("Password field" if is_pw else "Focused input field")
            return f"Last action result: {head} now contains the entered text."
        if action_meta.get("input_focused") is False:
            return "Last action result: Typing did not update any field because no editable input was focused. Focus the target input first."
        if action_meta.get("input_focused") is True and action_meta.get("value_changed") is False and (action.get("text") or ""):
            return "Last action result: Focused input value remained unchanged after typing."

    if action_meta.get("scrolled_top_miss") is True:
        inv = _format_control_inventory(action_meta, failed_coords=None)
        base = (
            "Last action result: The page is currently scrolled down. "
            "Top navigation controls may be outside the viewport. Scroll up to access them."
        )
        return f"{base} {inv}" if inv else base

    if act_name == "key" and action_meta.get("scroll_moved") is True and action_meta.get("scroll_target") == "document":
        vis_in = action_meta.get("visible_inner_scroll")
        if isinstance(vis_in, dict) and vis_in.get("coord") and float(vis_in.get("max") or 0.0) > 20.0:
            in_c = vis_in["coord"]
            in_pos = round(float(vis_in.get("pos") or 0.0))
            in_max = round(float(vis_in.get("max") or 0.0))
            in_vp = float(vis_in.get("viewport") or 200.0)
            rec_in = max(120, min(400, int(round(in_vp * 0.85 * 1000.0 / 900.0))))
            key_lbl = "+".join(str(k) for k in (action.get("keys") or [])) or "key"
            sc_after_k = round(float(action_meta.get("scroll_after") or 0.0))
            sc_max_k = round(float(action_meta.get("scroll_max") or 0.0))
            return (
                f"Last action result: Key {key_lbl} scrolled the outer page ({sc_after_k}/{sc_max_k}px), "
                f"NOT the inner scrollable container (still at {in_pos}/{in_max}px) — "
                f'output {{"action": "scroll", "coordinate": [{int(in_c[0])}, {int(in_c[1])}], "pixels": -{rec_in}}} '
                f"(scroll(coordinate=[{int(in_c[0])}, {int(in_c[1])}], pixels=-{rec_in})) to scroll inside it."
            )

    if act_name in ("scroll", "hscroll") and action_meta.get("scroll_max") is not None:
        sc_max = float(action_meta.get("scroll_max") or 0.0)
        sc_after = float(action_meta.get("scroll_after") or 0.0)
        sc_before = float(action_meta.get("scroll_before") or 0.0)
        sc_delta = float(action_meta.get("scroll_delta") or 0.0)
        sc_vp = float(action_meta.get("scroll_viewport") or 0.0)
        sc_target = str(action_meta.get("scroll_target") or "document")
        sc_coord = action_meta.get("scroll_coord") or action.get("coordinate")
        at_edge = bool(action_meta.get("at_scroll_edge"))
        moved = bool(action_meta.get("scroll_moved"))
        px = float(action.get("pixels") or 0.0)
        is_forward = (px < 0) if act_name == "scroll" else (px > 0)
        target_label = "inner scrollable container" if sc_target == "inner_container" else "page"
        coord_hint = (
            f" at coordinate={[int(sc_coord[0]), int(sc_coord[1])]}"
            if sc_target == "inner_container" and isinstance(sc_coord, (list, tuple)) and len(sc_coord) == 2
            else ""
        )
        if sc_max > 2.0 and moved:
            pct = min(100, max(0, round((sc_after / sc_max) * 100)))
            rem = max(0, round(sc_max - sc_after))
            if at_edge:
                if is_forward:
                    return (
                        f"Last action result: Scrolled {target_label}{coord_hint} to the end boundary "
                        f"({round(sc_after)}/{round(sc_max)}px; 100% — no further content beyond this edge)."
                    )
                return f"Last action result: Scrolled {target_label}{coord_hint} to the start boundary (0/{round(sc_max)}px)."
            dir_word = ("below" if is_forward else "above") if act_name == "scroll" else ("right" if is_forward else "left")
            rem_dir = rem if is_forward else round(sc_after)
            skip_warn = ""
            if is_forward and sc_vp > 20.0 and sc_delta > sc_vp * 1.1:
                step_sign = -1 if act_name == "scroll" else 1
                rec_mag = max(120, min(500, int(round(sc_vp * 0.85 * 1000.0 / (900.0 if act_name == "scroll" else 1440.0)))))
                coord_json = (
                    f'"coordinate": [{int(sc_coord[0])}, {int(sc_coord[1])}], '
                    if sc_target == "inner_container" and isinstance(sc_coord, (list, tuple)) and len(sc_coord) == 2
                    else ""
                )
                skip_warn = (
                    f" Step ({round(sc_delta)}px) > ~{round(sc_vp)}px viewport and may have skipped rows"
                    f' — use {{"action": "{act_name}", {coord_json}"pixels": {step_sign * rec_mag}}} (pixels={step_sign * rec_mag}) so no rows are missed.'
                )
            inner_note = ""
            vis_in = action_meta.get("visible_inner_scroll")
            if sc_target == "document" and isinstance(vis_in, dict) and vis_in.get("coord") and float(vis_in.get("max") or 0.0) > 20.0:
                in_c = vis_in["coord"]
                in_pos = round(float(vis_in.get("pos") or 0.0))
                in_max = round(float(vis_in.get("max") or 0.0))
                in_vp = float(vis_in.get("viewport") or 200.0)
                rec_in = max(120, min(400, int(round(in_vp * 0.85 * 1000.0 / 900.0))))
                inner_note = (
                    f" Note: a visible inner scrollable area is still at {in_pos}/{in_max}px and was NOT scrolled by window scroll"
                    f" — to scroll it, output {{\"action\": \"scroll\", \"coordinate\": [{int(in_c[0])}, {int(in_c[1])}], \"pixels\": -{rec_in}}} "
                    f"(scroll(coordinate=[{int(in_c[0])}, {int(in_c[1])}], pixels=-{rec_in}))."
                )
            mem_nudge = (
                " IMPORTANT: if this view shows any matching entry/value, call pause_and_memorize_fact NOW before scrolling past it."
                if (sc_target == "inner_container" and not at_edge)
                else ""
            )
            return (
                f"Last action result: Scrolled {target_label}{coord_hint} to {pct}% "
                f"({round(sc_after)}/{round(sc_max)}px; ~{rem_dir}px still remains {dir_word}). "
                f"This is only the current viewport, NOT the scroll boundary.{skip_warn}{inner_note}{mem_nudge}"
            )

    miss_feedback = _format_click_miss_feedback(action, action_meta)
    if miss_feedback:
        return f"Last action result: {miss_feedback}"

    return None


def _format_control_label(ctrl: dict) -> str:
    """Format a visible or offscreen control without ever inventing a missing name."""
    role = str(ctrl.get("role") or "control").strip()
    name = str(ctrl.get("name") or "").strip()
    sticky_tag = "sticky " if ctrl.get("sticky") else ""
    coord = ctrl.get("coord")
    coord_txt = f" at {coord}" if coord is not None else ""
    if name:
        return f"{sticky_tag}{role} '{name}'{coord_txt}"
    return f"{sticky_tag}unnamed {role}{coord_txt}"


def _format_control_inventory(action_meta: dict | None, failed_coords: list[list[int]] | None = None) -> str:
    """Summarize nearby/visible interactive controls and offscreen viewport state concisely."""
    if not isinstance(action_meta, dict):
        return ""
    parts: list[str] = []
    off = action_meta.get("offscreen_counts") or {}
    off_list = action_meta.get("offscreen_controls") or []
    above_n = int(off.get("above", 0) or 0)
    below_n = int(off.get("below", 0) or 0)
    if above_n > 0 or below_n > 0:
        dirs = []
        if above_n > 0:
            dirs.append(f"{above_n} above viewport")
        if below_n > 0:
            dirs.append(f"{below_n} below viewport")
        named_off = [
            f"{str(c.get('role') or 'control')} '{c['name']}' ({c.get('direction', 'offscreen')})"
            for c in off_list
            if str(c.get("name") or "").strip()
        ][:3]
        extra = f": {', '.join(named_off)}" if named_off else ""
        parts.append(f"Offscreen controls ({', '.join(dirs)}){extra}.")

    vis = action_meta.get("visible_controls") or []
    if vis:
        items = [_format_control_label(c) for c in vis[:5]]
        parts.append("Visible enabled controls: " + "; ".join(items) + ".")

    if failed_coords:
        pts = ", ".join(str(c) for c in failed_coords[-4:])
        parts.append(f"Do NOT repeat failed coordinates: {pts}.")
    return " ".join(parts)


def _format_click_miss_feedback(action: dict | None, action_meta: dict | None) -> str | None:
    """Describe what an unsuccessful/low-progress click or hover hit and better alternatives."""
    if not isinstance(action, dict) or not isinstance(action_meta, dict):
        return None
    act_name = action.get("action")
    sc_coord = action_meta.get("scrollable_container")
    has_sc = isinstance(sc_coord, (list, tuple)) and len(sc_coord) == 2
    if act_name == "mouse_move":
        if not has_sc:
            return None
        coord = action.get("coordinate")
        coord_txt = f" at {coord}" if coord is not None else ""
        sx, sy = int(sc_coord[0]), int(sc_coord[1])
        return (
            f"mouse_move{coord_txt} over a scrollbar or scrollable container does NOT scroll the content. "
            f"Do NOT hover, click, or drag the scrollbar. Call {{\"action\": \"scroll\", \"coordinate\": [{sx}, {sy}], \"pixels\": -500}} "
            f"(scroll(coordinate=[{sx}, {sy}], pixels=-500); negative pixels scroll down, positive pixels scroll up)."
        )
    if act_name not in CLICK_ACTIONS:
        return None
    hit = action_meta.get("hit_target")
    if not isinstance(hit, dict) or not hit:
        return None
    if (
        action_meta.get("input_focused") is True
        or action_meta.get("select_focused") is True
        or action_meta.get("button_changed") is True
        or action_meta.get("count_changed") is True
    ):
        return None

    coord = action.get("coordinate")
    coord_txt = f" at {coord}" if coord is not None else ""
    kind = hit.get("kind", "")
    if has_sc:
        sx, sy = int(sc_coord[0]), int(sc_coord[1])
        parts = [
            f"The click{coord_txt} hit a non-interactive area or scrollbar beside a scrollable inner container.",
            f"Do NOT click or use mouse_move on the scrollbar. Issue {{\"action\": \"scroll\", \"coordinate\": [{sx}, {sy}], \"pixels\": -500}} "
            f"(scroll(coordinate=[{sx}, {sy}], pixels=-500); negative pixels scroll down inside the container, positive pixels scroll up).",
        ]
        inv_sc = _format_control_inventory({"offscreen_counts": action_meta.get("offscreen_counts"), "offscreen_controls": action_meta.get("offscreen_controls")})
        if inv_sc:
            parts.append(inv_sc)
        return " ".join(parts)

    parts: list[str] = []
    if kind == "whitespace":
        parts.append(f"The previous click{coord_txt} landed on non-interactive whitespace.")
    elif kind == "image":
        parts.append(f"The clicked coordinate{coord_txt} hit an image rather than an interactive control.")
    elif kind == "non_interactive":
        parts.append(f"The clicked coordinate{coord_txt} hit a non-interactive element rather than an interactive control.")
    elif kind == "interactive":
        role = str(hit.get("role") or "control").strip()
        name = str(hit.get("name") or "").strip()
        name_txt = f"named '{name}'" if name else "whose accessible name could not be determined"
        if hit.get("enabled") is False:
            parts.append(f"The clicked coordinate{coord_txt} hit disabled {role} {name_txt}.")
        else:
            parts.append(f"The clicked coordinate{coord_txt} hit interactive {role} {name_txt}, but its state did not change.")

    scroll_y = int(action_meta.get("scroll_y") or 0)
    off = action_meta.get("offscreen_counts") or {}
    if scroll_y > 0 and (action_meta.get("clicked_top_area") or int(off.get("above", 0) or 0) > 0):
        sticky_vis = [c for c in (action_meta.get("visible_controls") or []) if c.get("sticky")]
        if sticky_vis:
            parts.append(
                f"Page is scrolled down ({scroll_y}px), while sticky controls remain visible; non-sticky top controls may be above the viewport."
            )
        else:
            parts.append(f"The page is currently scrolled down ({scroll_y}px); top controls are outside the viewport. Scroll up before clicking.")

    nearby = action_meta.get("card_controls") or []
    if nearby and kind in ("image", "non_interactive", "whitespace"):
        n_txt = "; ".join(_format_control_label(c) for c in nearby[:2])
        parts.append(f"Nearby interactive controls in that card: {n_txt}.")

    inv = _format_control_inventory(action_meta)
    if inv:
        parts.append(inv)
    return " ".join(parts) if parts else None
