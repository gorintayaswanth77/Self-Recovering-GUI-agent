"""Unit tests for Fara-Restore Monitor and Controller (no browser needed)."""
import os
import sys
import unittest

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from PIL import Image

from recovery import (
    CONTINUE,
    REPLAN,
    RESTART,
    RETRY,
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
    validate_action,
)
from agent import _compute_scroll_meta, _inspect_click_focus, _is_tab_key_action, _scroll_axis_state


def solid_img(shade: int) -> Image.Image:
    """Create a simple synthetic grayscale test image."""
    return Image.new("RGB", (64, 64), (shade, shade, shade))


class TestMonitor(unittest.TestCase):
    def test_unchanged_screen_and_ignored_actions(self):
        mon = Monitor()
        img_a = solid_img(20)
        img_b = solid_img(200)

        flags, diff = mon.check(1, 50, {"action": "wait", "time": 2}, "https://a.com", img_a, img_a)
        self.assertEqual(flags, [])
        self.assertEqual(diff, 0.0)

        flags, _ = mon.check(2, 50, {"action": "read_page_answer_question", "question": "q"}, "https://a.com", img_a, img_a)
        self.assertEqual(flags, [])

        flags, _ = mon.check(3, 50, {"action": "left_click", "coordinate": [100, 200]}, "https://a.com", img_a, img_b)
        self.assertEqual(flags, [])

        flags, diff = mon.check(4, 50, {"action": "left_click", "coordinate": [100, 200]}, "https://a.com", img_b, img_b)
        self.assertEqual([f for f, _ in flags], ["unchanged_screen"])
        self.assertEqual(diff, 0.0)

    def test_repeated_action(self):
        mon = Monitor()
        a1 = {"action": "left_click", "coordinate": [130, 554]}
        a2 = {"action": "left_click", "coordinate": [200, 300]}
        imgs = [solid_img(i * 40) for i in range(6)]

        self.assertEqual(mon.check(1, 50, a1, "https://a.com", imgs[0], imgs[1])[0], [])
        self.assertEqual(mon.check(2, 50, a2, "https://a.com", imgs[1], imgs[2])[0], [])
        self.assertEqual(mon.check(3, 50, a1, "https://a.com", imgs[2], imgs[3])[0], [])
        flags, _ = mon.check(4, 50, a1, "https://a.com", imgs[3], imgs[4])
        self.assertEqual([f for f, _ in flags], ["repeated_action"])

        mon_pages = Monitor()
        next_click = {"action": "left_click", "coordinate": [887, 929]}
        for s in range(1, 5):
            flags, _ = mon_pages.check(
                s, 50, next_click, f"https://a.com/page-{s+1}",
                imgs[0], imgs[1], before_url=f"https://a.com/page-{s}",
            )
            self.assertNotIn("repeated_action", [f for f, _ in flags])

    def test_productive_scroll_not_flagged_as_repeated(self):
        mon = Monitor()
        scroll = {"action": "scroll", "pixels": -561}
        imgs = [solid_img(i * 50) for i in range(5)]

        for step in range(1, 5):
            flags, _ = mon.check(step, 50, scroll, "https://a.com", imgs[step - 1], imgs[step])
            self.assertNotIn("repeated_action", [f for f, _ in flags])

        mon2 = Monitor()
        for step in range(1, 4):
            flags, _ = mon2.check(step, 50, scroll, "https://a.com", imgs[0], imgs[0])
        self.assertEqual([f for f, _ in flags], ["unchanged_screen", "repeated_action"])

    def test_revisited_screen_after_4_steps_same_url(self):
        mon = Monitor()
        screens = [solid_img(20), solid_img(70), solid_img(120), solid_img(170), solid_img(220)]
        actions = [{"action": "scroll", "pixels": -100 * i} for i in range(1, 6)]

        for step in range(1, 5):
            flags, _ = mon.check(step, 50, actions[step - 1], "https://a.com", screens[step - 1], screens[step])
            self.assertEqual(flags, [])

        flags, _ = mon.check(5, 50, actions[4], "https://a.com", screens[4], screens[1])
        self.assertEqual([f for f, _ in flags], ["revisited_screen"])

        flags_diff_url, _ = mon.check(6, 50, {"action": "visit_url", "url": "https://b.com"}, "https://b.com", screens[1], screens[1])
        self.assertNotIn("revisited_screen", [f for f, _ in flags_diff_url])

        mon_single = Monitor()
        mon_single.check(1, 50, {"action": "visit_url", "url": "https://a.com"}, "https://a.com", screens[0], screens[1], before_url="https://start.com")
        for s in range(2, 5):
            mon_single.check(s, 50, {"action": "scroll", "pixels": -200}, "https://b.com", screens[s - 1], screens[s], before_url="https://b.com")
        flags_back, _ = mon_single.check(5, 50, {"action": "history_back"}, "https://a.com", screens[4], screens[1], before_url="https://b.com")
        self.assertNotIn("revisited_screen", [f for f, _ in flags_back])

        mon_nav = Monitor()
        mon_nav.check(1, 50, {"action": "visit_url", "url": "https://a.com"}, "https://a.com", screens[0], screens[1], before_url="https://start.com")
        for s in range(2, 5):
            mon_nav.check(s, 50, {"action": "scroll", "pixels": -200}, "https://b.com", screens[s - 1], screens[s], before_url="https://b.com")
        flags_nav, _ = mon_nav.check(
            5, 50, {"action": "left_click", "coordinate": [129, 338]},
            "https://a.com", screens[4], screens[1], before_url="https://b.com",
        )
        self.assertNotIn("revisited_screen", [f for f, _ in flags_nav])

        flags_mem, _ = mon.check(
            9, 50, {"action": "pause_and_memorize_fact", "fact": "Cheapest is £16.97"},
            "https://a.com", screens[1], screens[1], before_url="https://a.com",
        )
        self.assertEqual(flags_mem, [])

        mon_loop = Monitor()
        mon_loop.check(1, 50, {"action": "visit_url", "url": "https://a.com"}, "https://a.com", screens[0], screens[1], before_url="https://start.com")
        mon_loop.check(2, 50, {"action": "left_click", "coordinate": [10, 10]}, "https://b.com", screens[1], screens[2], before_url="https://a.com")
        flags_first_back, _ = mon_loop.check(3, 50, {"action": "history_back"}, "https://a.com", screens[2], screens[1], before_url="https://b.com")
        self.assertNotIn("revisited_screen", [f for f, _ in flags_first_back])
        mon_loop.check(4, 50, {"action": "left_click", "coordinate": [10, 10]}, "https://b.com", screens[1], screens[2], before_url="https://a.com")
        flags_second_back, _ = mon_loop.check(5, 50, {"action": "history_back"}, "https://a.com", screens[2], screens[1], before_url="https://b.com")
        self.assertIn("revisited_screen", [f for f, _ in flags_second_back])

    def test_invalid_actions_and_action_error_and_budget(self):
        mon = Monitor()
        a, b = solid_img(10), solid_img(90)

        for key in ["f", "t", "w"]:
            flags, _ = mon.check(1, 50, {"action": "key", "keys": ["Control", key]}, "https://a.com", a, b)
            self.assertIn("invalid_action", [f for f, _ in flags])

        flags_l, _ = mon.check(1, 50, {"action": "key", "keys": ["Control", "l"]}, "https://a.com", a, b)
        self.assertNotIn("invalid_action", [f for f, _ in flags_l])

        flags, _ = mon.check(2, 50, {"action": "left_click", "coordinate": [0, 0]}, "https://a.com", a, b)
        self.assertEqual([f for f, _ in flags], ["invalid_action"])

        flags, _ = mon.check(3, 50, None, "https://a.com", a, b, error="no tool call in reply")
        self.assertEqual([f for f, _ in flags], ["action_error"])

        flags, _ = mon.check(40, 50, {"action": "scroll", "pixels": -200}, "https://a.com", a, solid_img(150))
        self.assertEqual([f for f, _ in flags], ["budget"])


class TestController(unittest.TestCase):
    def test_full_escalation_and_reset(self):
        ctrl = Controller(mode="full")
        shortcut = [("invalid_action", "Unsupported browser shortcut Ctrl+F")]
        unchanged = [("unchanged_screen", "No visual change")]

        level, hint = ctrl.decide(1, [])
        self.assertEqual((level, hint), (CONTINUE, None))

        level, hint = ctrl.decide(2, unchanged)
        self.assertEqual(level, RETRY)
        self.assertIn("no visible effect", hint.lower())

        for s in (3, 4, 5):
            self.assertEqual(ctrl.decide(s, [])[0], CONTINUE)

        level, hint = ctrl.decide(6, unchanged)
        self.assertEqual(level, RETRY)
        self.assertIn("no visible effect", hint.lower())

        self.assertEqual(ctrl.decide(7, [])[0], CONTINUE)
        level, _ = ctrl.decide(8, unchanged)
        self.assertEqual(level, REPLAN)

        level, _ = ctrl.decide(9, unchanged)
        self.assertEqual(level, RESTART)

        level, _ = ctrl.decide(10, unchanged)
        self.assertEqual(level, RETRY)
        level, _ = ctrl.decide(11, unchanged)
        self.assertEqual(level, REPLAN)
        level, reason = ctrl.decide(12, unchanged)
        self.assertEqual(level, STOP)
        self.assertIn("Restart already used", reason)

    def test_budget_does_not_escalate(self):
        ctrl = Controller(mode="full")
        for step in (40, 41, 42):
            level, hint = ctrl.decide(step, [("budget", "80%+ budget used")])
            self.assertEqual(level, CONTINUE)
            self.assertEqual(hint, "You are almost out of steps. Answer now with what you have.")

    def test_modes_none_and_fixed(self):
        none_ctrl = Controller(mode="none")
        self.assertEqual(none_ctrl.decide(1, [("unchanged_screen", "no diff")]), (CONTINUE, None))

        fixed_ctrl = Controller(mode="fixed")
        img = solid_img(50)
        ctx = {
            "action": {"action": "key", "keys": ["Control", "f"]},
            "url": "https://a.com",
            "after_img": img,
            "diff_score": 0.0,
        }
        self.assertEqual(fixed_ctrl.decide(1, [("invalid_action", "Ctrl+F")], context=ctx)[0], RETRY)
        self.assertEqual(fixed_ctrl.decide(2, [("invalid_action", "Ctrl+F")], context=ctx)[0], REPLAN)
        self.assertEqual(fixed_ctrl.decide(3, [("invalid_action", "Ctrl+F")], context=ctx)[0], RESTART)
        self.assertEqual(fixed_ctrl.decide(4, [("invalid_action", "Ctrl+F")], context=ctx)[0], STOP)
        with self.assertRaises(ValueError):
            Controller(mode="retry")

    def test_fallback_plan_uses_facts_and_failures(self):
        plan = fallback_plan(["Mystery: Hide Away (£11.84)"], ["step 3: unchanged_screen"])
        self.assertIn("Hide Away (£11.84)", plan)
        self.assertIn("Click directly", plan)


class TestRecoveryVerification(unittest.TestCase):
    def test_successful_recovery_and_controller_reset(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img1, img2, img3 = solid_img(20), solid_img(100), solid_img(200)

        act1 = {"action": "left_click", "coordinate": [200, 200]}
        flags1, diff1 = mon.check(1, 50, act1, "https://a.com", img1, img1, before_url="https://a.com")
        lvl1, _ = ctrl.decide(1, flags1, context={
            "action": act1, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img1, "after_img": img1, "diff_score": diff1, "error": None,
        })
        self.assertEqual(lvl1, RETRY)
        self.assertEqual(ctrl.last_outcome["verification_status"], "pending")
        self.assertEqual(ctrl.last_outcome["recovery_strategy"], "RETRY")

        act2 = {"action": "scroll", "pixels": -500}
        flags2, diff2 = mon.check(2, 50, act2, "https://a.com", img1, img2, before_url="https://a.com")
        lvl2, _ = ctrl.decide(2, flags2, context={
            "action": act2, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img1, "after_img": img2, "diff_score": diff2, "error": None,
        })
        self.assertEqual(lvl2, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")
        self.assertEqual(ctrl.escalation, 0)
        self.assertIsNone(ctrl.pending_recovery)

        act3 = {"action": "left_click", "coordinate": [300, 300]}
        flags3, diff3 = mon.check(3, 50, act3, "https://a.com", img2, img2, before_url="https://a.com")
        lvl3, _ = ctrl.decide(3, flags3, context={
            "action": act3, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img2, "after_img": img2, "diff_score": diff3, "error": None,
        })
        self.assertEqual(lvl3, RETRY)

        ctrl2 = Controller(mode="full")
        bad = {"action": "key", "keys": ["Control", "f"]}
        lvl, _ = ctrl2.decide(1, [("invalid_action", "Ctrl+F")], context={
            "action": bad, "url": "https://a.com", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)
        good = {"action": "left_click", "coordinate": [100, 300]}
        lvl, _ = ctrl2.decide(2, [], context={
            "action": good, "url": "https://a.com/next", "after_img": img3, "diff_score": 80.0, "error": None,
        })
        self.assertEqual(lvl, CONTINUE)
        self.assertEqual(ctrl2.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl2.failed_strategies, set())
        self.assertEqual(ctrl2.min_level, 0)

    def test_recovery_appears_successful_but_no_actual_progress(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img1 = solid_img(40)

        act1 = {"action": "left_click", "coordinate": [120, 400]}
        flags1, diff1 = mon.check(1, 50, act1, "https://a.com", img1, img1, before_url="https://a.com")
        lvl1, _ = ctrl.decide(1, flags1, context={
            "action": act1, "url": "https://a.com", "after_img": img1, "diff_score": diff1, "error": None,
        })
        self.assertEqual(lvl1, RETRY)

        act2 = {"action": "wait", "time": 2}
        flags2, diff2 = mon.check(2, 50, act2, "https://a.com", img1, img1, before_url="https://a.com")
        self.assertEqual(flags2, [])
        lvl2, _ = ctrl.decide(2, flags2, context={
            "action": act2, "url": "https://a.com", "after_img": img1, "diff_score": diff2, "error": None,
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "ESCALATE_RETRY_TO_REPLAN")
        self.assertEqual(ctrl.last_outcome["original_failure"][0]["flag"], "unchanged_screen")

    def test_failed_recovery_escalation_chain_with_restart_verification(self):
        ctrl = Controller(mode="full")
        img1, img_bing = solid_img(30), solid_img(90)

        act_click = {"action": "left_click", "coordinate": [50, 50]}
        lvl1, _ = ctrl.decide(1, [("unchanged_screen", "No visual change")], context={
            "action": act_click, "url": "https://a.com", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, RETRY)

        lvl2, _ = ctrl.decide(2, [("unchanged_screen", "Still no change")], context={
            "action": act_click, "url": "https://a.com", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "ESCALATE_RETRY_TO_REPLAN")

        lvl3, _ = ctrl.decide(3, [("unchanged_screen", "Still stuck")], context={
            "action": {"action": "scroll", "pixels": -200}, "url": "https://a.com",
            "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl3, RESTART)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "ESCALATE_REPLAN_TO_RESTART")
        ctrl.update_pending_after_restart("https://www.bing.com", img_bing)

        lvl4, reason = ctrl.decide(4, [("action_error", "Timeout")], context={
            "action": {"action": "visit_url", "url": "https://a.com"}, "url": "https://www.bing.com",
            "after_img": img_bing, "diff_score": 0.0, "error": "Timeout",
        })
        self.assertEqual(lvl4, STOP)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "ESCALATE_RESTART_TO_STOP")
        self.assertIn("Restart already used", reason)

    def test_navigation_and_revisited_screen_verification(self):
        ctrl_nav = Controller(mode="full")
        img1, img2 = solid_img(15), solid_img(180)
        nav_fail = {"action": "visit_url", "url": "https://bad.invalid"}
        lvl, _ = ctrl_nav.decide(1, [("action_error", "goto timeout")], context={
            "action": nav_fail, "url": "https://www.bing.com", "after_img": img1, "diff_score": 0.0, "error": "goto timeout",
        })
        self.assertEqual(lvl, RETRY)
        lvl, _ = ctrl_nav.decide(2, [("action_error", "goto timeout")], context={
            "action": nav_fail, "url": "https://www.bing.com", "after_img": img1, "diff_score": 0.0, "error": "goto timeout",
        })
        self.assertEqual(lvl, REPLAN)
        self.assertEqual(ctrl_nav.last_outcome["escalation_decision"], "ESCALATE_RETRY_TO_REPLAN")
        nav_ok = {"action": "visit_url", "url": "https://good.example"}
        lvl, _ = ctrl_nav.decide(3, [], context={
            "action": nav_ok, "url": "https://good.example", "after_img": img2, "diff_score": 120.0, "error": None,
        })
        self.assertEqual(lvl, CONTINUE)
        self.assertEqual(ctrl_nav.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl_nav.failed_strategies, set())

        ctrl_rev = Controller(mode="full")
        lvl, _ = ctrl_rev.decide(1, [("revisited_screen", "Matched step 1")], context={
            "action": {"action": "scroll", "pixels": 500}, "url": "https://a.com",
            "after_img": img1, "diff_score": 20.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)
        lvl, _ = ctrl_rev.decide(2, [("revisited_screen", "Matched step 1 again")], context={
            "action": {"action": "scroll", "pixels": -500}, "url": "https://a.com",
            "after_img": img1, "diff_score": 20.0, "error": None,
        })
        self.assertEqual(lvl, RESTART)
        self.assertEqual(ctrl_rev.last_outcome["verification_status"], "failed")
        ctrl_rev.update_pending_after_restart("https://www.bing.com", img1)
        lvl, _ = ctrl_rev.decide(3, [], context={
            "action": {"action": "visit_url", "url": "https://a.com/page-2"}, "url": "https://a.com/page-2",
            "after_img": img2, "diff_score": 90.0, "error": None,
        })
        self.assertEqual(lvl, CONTINUE)
        self.assertEqual(ctrl_rev.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl_rev.escalation, 0)
        self.assertTrue(ctrl_rev.restarted)


class TestFailureAwareDecisions(unittest.TestCase):
    def test_different_failure_types_choose_different_initial_strategies(self):
        img1 = solid_img(40)

        c_delay = Controller(mode="full")
        lvl, _ = c_delay.decide(1, [("unchanged_screen", "diff=0.0")], context={
            "action": {"action": "left_click", "coordinate": [200, 300]}, "url": "https://a.com",
            "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl, RETRY)

        c_nav = Controller(mode="full")
        lvl, _ = c_nav.decide(1, [("action_error", "Page.goto timeout")], context={
            "action": {"action": "visit_url", "url": "https://a.com"}, "url": "https://www.bing.com",
            "after_img": img1, "diff_score": 0.0, "error": "Page.goto timeout",
        })
        self.assertEqual(lvl, RETRY)

        c_inv = Controller(mode="full")
        lvl, _ = c_inv.decide(1, [("invalid_action", "Ctrl+F")], context={
            "action": {"action": "key", "keys": ["Control", "f"]}, "url": "https://a.com",
            "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)

        c_rep = Controller(mode="full")
        lvl, _ = c_rep.decide(1, [("repeated_action", "Repeated 3 times")], context={
            "action": {"action": "left_click", "coordinate": [100, 100]}, "url": "https://a.com",
            "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)

        c_lost = Controller(mode="full")
        lvl, _ = c_lost.decide(1, [("action_error", "net::ERR_FAILED")], context={
            "action": {"action": "left_click", "coordinate": [100, 100]}, "url": "chrome-error://chromewebdata/",
            "after_img": img1, "diff_score": 0.0, "error": "net::ERR_FAILED",
        })
        self.assertEqual(lvl, RESTART)

    def test_never_repeats_ineffective_strategy_or_downgrades(self):
        ctrl = Controller(mode="full")
        img1 = solid_img(30)

        lvl1, _ = ctrl.decide(1, [("invalid_action", "Ctrl+T")], context={
            "action": {"action": "key", "keys": ["Control", "t"]}, "url": "https://a.com",
            "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, REPLAN)

        lvl2, _ = ctrl.decide(2, [("unchanged_screen", "diff=0.0")], context={
            "action": {"action": "left_click", "coordinate": [250, 250]}, "url": "https://a.com",
            "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl2, RESTART)
        self.assertIn("REPLAN", ctrl.failed_strategies)

    def test_lost_state_after_restart_already_used_stops_immediately(self):
        ctrl = Controller(mode="full")
        ctrl.restarted = True
        img1 = solid_img(25)
        lvl, _ = ctrl.decide(5, [("action_error", "Target closed")], context={
            "action": {"action": "left_click", "coordinate": [10, 10]}, "url": "about:blank",
            "after_img": img1, "diff_score": 0.0, "error": "Target closed",
        })
        self.assertEqual(lvl, STOP)


class TestPreActionValidation(unittest.TestCase):
    def test_blocks_invalid_shortcuts_and_zero_clicks(self):
        for key in ("f", "t", "w", "F", "T", "W"):
            ok, reason = validate_action({"action": "key", "keys": ["Control", key]})
            self.assertFalse(ok)
            self.assertIn("Ctrl+", reason)

        for click_type in ("left_click", "double_click", "triple_click", "right_click"):
            ok, reason = validate_action({"action": click_type, "coordinate": [0, 0]})
            self.assertFalse(ok)
            self.assertIn("[0, 0]", reason)

    def test_allows_valid_shortcuts_and_clicks(self):
        valid_actions = [
            {"action": "key", "keys": ["Enter"]},
            {"action": "key", "keys": ["Home"]},
            {"action": "key", "keys": ["Control", "l"]},
            {"action": "key", "keys": ["Control", "L"]},
            {"action": "key", "keys": ["Ctrl", "l"]},
            {"action": "key", "keys": ["Control", "c"]},
            {"action": "key", "keys": ["Control", "a"]},
            {"action": "left_click", "coordinate": [100, 200]},
            {"action": "left_click", "coordinate": [0, 1]},
            {"action": "double_click", "coordinate": [500, 500]},
        ]
        for act in valid_actions:
            ok, reason = validate_action(act)
            self.assertTrue(ok, f"Expected valid action {act}, got {reason}")
            self.assertIsNone(reason)


class TestPageHealthAndStagnation(unittest.TestCase):
    def test_browser_error_pages_and_http_errors(self):
        mon = Monitor()
        a, b = solid_img(10), solid_img(90)

        flags, _ = mon.check(1, 50, {"action": "visit_url", "url": "https://bad.invalid"}, "chrome-error://chromewebdata/", a, b)
        self.assertIn("page_error", [f for f, _ in flags])

        flags, _ = mon.check(2, 50, {"action": "left_click", "coordinate": [100, 100]}, "about:blank", a, b, before_url="https://a.com")
        self.assertIn("page_error", [f for f, _ in flags])

        for status in (404, 500):
            flags, _ = mon.check(3, 50, {"action": "visit_url", "url": f"https://a.com/{status}"}, f"https://a.com/{status}", a, b, page_health={"http_status": status, "title": ""})
            self.assertIn("page_error", [f for f, _ in flags])

        flags, _ = mon.check(4, 50, {"action": "visit_url", "url": "https://a.com/missing"}, "https://a.com/missing", a, b, page_health={"http_status": None, "title": "404 Not Found"})
        self.assertIn("page_error", [f for f, _ in flags])

    def test_excessive_scrolling_triggers_stagnation_while_legitimate_browsing_does_not(self):
        mon = Monitor(max_scroll_streak=6)
        imgs = [solid_img((i * 35) % 250) for i in range(10)]
        scroll = {"action": "scroll", "pixels": -500}

        for s in range(1, 6):
            flags, _ = mon.check(s, 50, scroll, "https://a.com", imgs[s - 1], imgs[s], before_url="https://a.com")
            self.assertNotIn("stagnation", [f for f, _ in flags])

        flags, _ = mon.check(6, 50, scroll, "https://a.com", imgs[5], imgs[6], before_url="https://a.com")
        self.assertEqual([f for f, _ in flags], ["stagnation"])

        flags, _ = mon.check(7, 50, {"action": "read_page_answer_question", "question": "price?"}, "https://a.com", imgs[6], imgs[6], before_url="https://a.com")
        self.assertEqual(flags, [])
        flags, _ = mon.check(8, 50, scroll, "https://a.com", imgs[6], imgs[7], before_url="https://a.com")
        self.assertEqual(flags, [])

    def test_type_action_focus_validation(self):
        mon = Monitor()
        img_a = solid_img(40)
        flags, _ = mon.check(1, 50, {"action": "type", "text": "hi"}, "https://a.com", img_a, img_a, action_meta={"input_focused": True, "value_changed": True})
        self.assertEqual(flags, [])

        img_b = solid_img(90)
        flags, _ = mon.check(2, 50, {"action": "type", "text": "hi"}, "https://a.com", img_a, img_b, action_meta={"input_focused": False, "value_changed": False})
        self.assertEqual([f for f, _ in flags], ["unchanged_screen"])

    def test_blocked_action_reaches_monitor_and_controller(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img = solid_img(50)

        bad_act = {"action": "key", "keys": ["Control", "f"]}
        ok, block_reason = validate_action(bad_act)
        self.assertFalse(ok)

        flags, _ = mon.check(
            1, 50, bad_act, "https://a.com", img, img,
            before_url="https://a.com", blocked_reason=block_reason,
        )
        self.assertEqual([f for f, _ in flags], ["invalid_action"])

        lvl, _ = ctrl.decide(1, flags, context={
            "action": bad_act, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img, "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)
        self.assertEqual(ctrl.last_outcome["failure_category"], "invalid_action")
        self.assertEqual(ctrl.last_outcome["recovery_strategy"], "REPLAN")
        self.assertEqual(ctrl.last_outcome["verification_status"], "pending")

    def test_new_failure_categories_select_appropriate_strategies(self):
        mon = Monitor(max_scroll_streak=3)
        ctrl = Controller(mode="full")
        a, b = solid_img(10), solid_img(120)

        flags_404, _ = mon.check(1, 50, {"action": "visit_url", "url": "https://a.com/404"}, "https://a.com/404", a, b, page_health={"http_status": 404, "title": ""})
        lvl1, hint = ctrl.decide(1, flags_404, context={"action": {"action": "visit_url", "url": "https://a.com/404"}, "url": "https://a.com/404", "after_img": b, "diff_score": 110.0, "error": None})
        self.assertEqual(lvl1, RETRY)
        self.assertEqual(ctrl.last_outcome["failure_category"], "navigation_failure")
        self.assertIn("404", hint)

        flags_404_2, _ = mon.check(2, 50, {"action": "scroll", "pixels": -200}, "https://a.com/404", b, b, page_health={"http_status": 404, "title": ""})
        lvl2, _ = ctrl.decide(2, flags_404_2, context={"action": {"action": "scroll", "pixels": -200}, "url": "https://a.com/404", "after_img": b, "diff_score": 0.0, "error": None})
        self.assertEqual(lvl2, REPLAN)

        ctrl_err = Controller(mode="full")
        flags_err, _ = Monitor().check(1, 50, {"action": "visit_url", "url": "https://bad.test"}, "chrome-error://chromewebdata/", a, b)
        lvl_err, _ = ctrl_err.decide(1, flags_err, context={"action": {"action": "visit_url", "url": "https://bad.test"}, "url": "chrome-error://chromewebdata/", "after_img": b, "diff_score": 110.0, "error": None})
        self.assertEqual(lvl_err, RESTART)
        self.assertEqual(ctrl_err.last_outcome["failure_category"], "lost_state")

        ctrl_stag = Controller(mode="full")
        mon_stag = Monitor(max_scroll_streak=3)
        imgs = [solid_img(20), solid_img(60), solid_img(100), solid_img(140)]
        for s in range(1, 4):
            f_stag, _ = mon_stag.check(s, 50, {"action": "scroll", "pixels": -500}, "https://a.com", imgs[s-1], imgs[s], before_url="https://a.com")
        lvl_stag, _ = ctrl_stag.decide(3, f_stag, context={"action": {"action": "scroll", "pixels": -500}, "url": "https://a.com", "after_img": imgs[3], "diff_score": 40.0, "error": None})
        self.assertEqual(lvl_stag, REPLAN)
        self.assertEqual(ctrl_stag.last_outcome["failure_category"], "repeated_loop")


class TestContextAwareClickAndVerification(unittest.TestCase):
    def test_click_focusing_input_without_visual_change_does_not_fail(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img = solid_img(100)
        click_act = {"action": "left_click", "coordinate": [500, 120]}

        flags, diff = mon.check(
            2, 50, click_act, "https://en.wikipedia.org/wiki/Main_Page",
            img, img, before_url="https://en.wikipedia.org/wiki/Main_Page",
            action_meta={"input_focused": True, "focus_changed": True},
        )
        self.assertEqual(diff, 0.0)
        self.assertEqual(flags, [])

        lvl, hint = ctrl.decide(2, flags, context={
            "action": click_act,
            "url": "https://en.wikipedia.org/wiki/Main_Page",
            "before_url": "https://en.wikipedia.org/wiki/Main_Page",
            "before_img": img,
            "after_img": img,
            "diff_score": diff,
            "error": None,
            "action_meta": {"input_focused": True, "focus_changed": True},
        })
        self.assertEqual(lvl, CONTINUE)
        self.assertIsNone(hint)

    def test_click_hitting_input_area_but_failing_focus_triggers_unchanged_screen(self):
        mon = Monitor()
        img = solid_img(100)
        click_act = {"action": "left_click", "coordinate": [500, 120]}

        flags, _ = mon.check(
            2, 50, click_act, "https://en.wikipedia.org/wiki/Main_Page",
            img, img, before_url="https://en.wikipedia.org/wiki/Main_Page",
            action_meta={"input_focused": False, "focus_changed": False},
        )
        self.assertEqual([f for f, _ in flags], ["unchanged_screen"])

    def test_typing_changes_value_and_passes_pending_retry_verification(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img = solid_img(100)

        click_act = {"action": "left_click", "coordinate": [500, 120]}
        f2, d2 = mon.check(
            2, 50, click_act, "https://en.wikipedia.org/wiki/Main_Page",
            img, img, before_url="https://en.wikipedia.org/wiki/Main_Page",
        )
        lvl2, _ = ctrl.decide(2, f2, context={
            "action": click_act,
            "url": "https://en.wikipedia.org/wiki/Main_Page",
            "before_url": "https://en.wikipedia.org/wiki/Main_Page",
            "before_img": img,
            "after_img": img,
            "diff_score": d2,
            "error": None,
        })
        self.assertEqual(lvl2, RETRY)

        type_act = {"action": "type", "text": "Artificial Intelligence"}
        type_meta = {"input_focused": True, "value_changed": True}
        f3, d3 = mon.check(
            3, 50, type_act, "https://en.wikipedia.org/wiki/Main_Page",
            img, img, before_url="https://en.wikipedia.org/wiki/Main_Page",
            action_meta=type_meta,
        )
        self.assertEqual(f3, [])

        lvl3, _ = ctrl.decide(3, f3, context={
            "action": type_act,
            "url": "https://en.wikipedia.org/wiki/Main_Page",
            "before_url": "https://en.wikipedia.org/wiki/Main_Page",
            "before_img": img,
            "after_img": img,
            "diff_score": d3,
            "error": None,
            "action_meta": type_meta,
        })
        self.assertEqual(lvl3, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")

    def test_typing_without_focused_input_triggers_failure_and_escalates(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img = solid_img(100)

        f1, _ = mon.check(1, 50, {"action": "left_click", "coordinate": [200, 200]}, "https://a.com", img, img, before_url="https://a.com")
        lvl1, _ = ctrl.decide(1, f1, context={
            "action": {"action": "left_click", "coordinate": [200, 200]},
            "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img, "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, RETRY)

        type_act = {"action": "type", "text": "hello"}
        bad_meta = {"input_focused": False, "value_changed": False}
        f2, _ = mon.check(
            2, 50, type_act, "https://a.com", img, img,
            before_url="https://a.com", action_meta=bad_meta,
        )
        self.assertEqual([f for f, _ in f2], ["unchanged_screen"])

        lvl2, _ = ctrl.decide(2, f2, context={
            "action": type_act, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img, "after_img": img, "diff_score": 0.0, "error": None,
            "action_meta": bad_meta,
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "ESCALATE_RETRY_TO_REPLAN")

    def test_genuine_failed_click_still_triggers_failure_and_escalates(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img = solid_img(100)

        click1 = {"action": "left_click", "coordinate": [120, 300]}
        f1, _ = mon.check(1, 50, click1, "https://a.com", img, img, before_url="https://a.com")
        lvl1, _ = ctrl.decide(1, f1, context={
            "action": click1, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img, "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, RETRY)

        click2 = {"action": "left_click", "coordinate": [150, 350]}
        f2, _ = mon.check(2, 50, click2, "https://a.com", img, img, before_url="https://a.com", action_meta={})
        self.assertEqual([f for f, _ in f2], ["unchanged_screen"])
        lvl2, _ = ctrl.decide(2, f2, context={
            "action": click2, "url": "https://a.com", "before_url": "https://a.com",
            "before_img": img, "after_img": img, "diff_score": 0.0, "error": None,
            "action_meta": {},
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")

    def test_repeated_scrolling_still_triggers_stagnation_detection(self):
        mon = Monitor(max_scroll_streak=4)
        ctrl = Controller(mode="full")
        imgs = [solid_img(10 + i * 25) for i in range(5)]

        flags = []
        for s in range(1, 5):
            flags, _ = mon.check(
                s, 50, {"action": "scroll", "pixels": -500},
                "https://a.com", imgs[s - 1], imgs[s], before_url="https://a.com",
            )
        self.assertEqual([f for f, _ in flags], ["stagnation"])
        lvl, _ = ctrl.decide(4, flags, context={
            "action": {"action": "scroll", "pixels": -500},
            "url": "https://a.com", "before_url": "https://a.com",
            "before_img": imgs[3], "after_img": imgs[4], "diff_score": 25.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)

    def test_inspect_click_focus_handles_eval_and_invalid_coords(self):
        class StubPage:
            def __init__(self, result):
                self.result = result
                self.calls = []

            def evaluate(self, script, arg):
                self.calls.append(arg)
                return self.result

        page = StubPage({"input_focused": True, "focus_changed": True})
        meta = _inspect_click_focus(page, {"action": "left_click", "coordinate": [500, 100]})
        self.assertEqual(meta, {"input_focused": True, "focus_changed": True})
        self.assertEqual(page.calls, [[720.0, 90.0]])
        self.assertEqual(_inspect_click_focus(page, {"action": "left_click"}), {})


class TestScrollStagnationReplanAndRestart(unittest.TestCase):
    def test_consecutive_scrolling_with_scroll_position_changes_does_not_stagnate(self):
        mon = Monitor(max_scroll_streak=6)
        imgs = [solid_img((i * 20) % 250) for i in range(12)]
        scroll = {"action": "scroll", "pixels": -1500}

        mon.scroll_streak = 4
        mon.scroll_streak_url = "https://en.wikipedia.org/wiki/Artificial_intelligence"
        for s in range(1, 11):
            flags, _ = mon.check(
                s, 50, scroll,
                "https://en.wikipedia.org/wiki/Artificial_intelligence",
                imgs[s - 1], imgs[s],
                before_url="https://en.wikipedia.org/wiki/Artificial_intelligence",
                action_meta={"scroll_moved": True, "scroll_delta": 900.0, "at_scroll_edge": False},
            )
            self.assertEqual(flags, [])
            self.assertEqual(mon.scroll_streak, 0)

    def test_repeated_scrolling_at_bottom_triggers_stagnation(self):
        mon = Monitor(max_scroll_streak=4)
        img = solid_img(100)
        flags = []
        for s in range(1, 5):
            flags, _ = mon.check(
                s, 50, {"action": "scroll", "pixels": -500 - s},
                "https://en.wikipedia.org/wiki/Artificial_intelligence",
                img, img,
                before_url="https://en.wikipedia.org/wiki/Artificial_intelligence",
                action_meta={"scroll_moved": False, "scroll_delta": 0.0, "at_scroll_edge": True},
            )
        names = [f for f, _ in flags]
        self.assertIn("stagnation", names)
        reasons = dict(flags)
        self.assertIn("at page boundary", reasons["stagnation"])

    def test_replan_instructions_include_failure_reason_and_abandon_loop(self):
        task = "Open Artificial Intelligence on Wikipedia and read the last heading."
        failures = [
            "step 7 ({'action': 'scroll', 'pixels': -4723}): stagnation: Excessive scrolling (6 consecutive scrolls at page boundary) without scroll progress"
        ]
        facts = ["Reached References section near bottom"]

        prompt = build_replan_prompt(task, facts, failures, failure_category="repeated_loop")
        self.assertIn("Excessive scrolling (6 consecutive scrolls at page boundary)", prompt)
        self.assertIn("stop repeating the unsuccessful scrolling operation", prompt.lower())
        self.assertIn("allow scrolling again only if a genuinely different view", prompt.lower())

        fb = fallback_plan(facts, failures, failure_category="repeated_loop", task=task)
        self.assertIn("Excessive scrolling", fb)
        self.assertIn("Stop repeating the unsuccessful scrolling operation", fb)
        self.assertIn("allow scrolling again only if a genuinely different view", fb)
        self.assertIn(facts[0], fb)

        override = build_replan_override(
            task=task, plan=fb, facts=facts, failures=failures, failure_category="repeated_loop"
        )
        self.assertTrue(override.startswith("RECOVERY OVERRIDE (REPLAN):"))
        self.assertIn("stop repeating the unsuccessful scrolling operation", override.lower())
        self.assertIn(task, override)
        self.assertIn(facts[0], override)

        hist = [
            {"role": "user", "content": [{"type": "text", "text": task}]},
            {"role": "assistant", "content": "<tool_call>scroll 1</tool_call>"},
            {"role": "user", "content": [{"type": "text", "text": "screen 2"}]},
            {"role": "assistant", "content": "<tool_call>scroll 2</tool_call>"},
        ]
        compacted = compact_history_for_replan(hist, failures, completed_actions=["entered Username"])
        self.assertEqual(len(compacted), 2)
        self.assertEqual(compacted[0], hist[0])
        self.assertEqual(compacted[1]["role"], "assistant")
        self.assertIn("entered Username", compacted[1]["content"])
        self.assertNotIn("My previous approach failed", compacted[1]["content"])

    def test_restart_instructions_describe_fresh_session(self):
        task = "Find the last heading on Wikipedia AI article."
        failures = ["step 8 ({'action': 'scroll', 'pixels': -2344}): stagnation: Bottom reached"]
        note = build_restart_note(task, ["Fact 1"], failures, failure_category="repeated_loop")
        self.assertIn("FRESH BROWSER SESSION (RESTARTED):", note)
        self.assertIn("fresh browser session", note)
        self.assertIn("Bottom reached", note)
        self.assertIn("Reassess the current page screenshot", note)
        self.assertIn(task, note)
        self.assertIn("Fact 1", note)

    def test_productive_scrolling_after_restart_passes_verification(self):
        ctrl = Controller(mode="full")
        img_old, img_bing_1, img_bing_2 = solid_img(20), solid_img(60), solid_img(150)

        lvl1, _ = ctrl.decide(7, [("stagnation", "Excessive scrolling at bottom")], context={
            "action": {"action": "scroll", "pixels": -1000},
            "url": "https://en.wikipedia.org/wiki/Artificial_intelligence",
            "after_img": img_old, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, REPLAN)

        lvl2, _ = ctrl.decide(8, [("stagnation", "Excessive scrolling at bottom")], context={
            "action": {"action": "scroll", "pixels": -1000},
            "url": "https://en.wikipedia.org/wiki/Artificial_intelligence",
            "after_img": img_old, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl2, RESTART)
        ctrl.update_pending_after_restart("https://www.bing.com/", img_bing_1)

        lvl3, _ = ctrl.decide(9, [], context={
            "action": {"action": "scroll", "pixels": -846},
            "url": "https://www.bing.com/",
            "before_url": "https://www.bing.com/",
            "before_img": img_bing_1,
            "after_img": img_bing_2,
            "diff_score": 82.968,
            "error": None,
            "action_meta": {"scroll_moved": True, "scroll_delta": 600.0, "at_scroll_edge": False},
        })
        self.assertEqual(lvl3, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")
        self.assertTrue(ctrl.restarted)

    def test_genuine_failure_or_no_progress_after_restart_still_fails(self):
        img_bing = solid_img(70)

        ctrl1 = Controller(mode="full")
        ctrl1.decide(7, [("stagnation", "stuck")], context={"action": {"action": "scroll", "pixels": -500}, "url": "https://a.com", "after_img": img_bing, "diff_score": 0.0, "error": None})
        lvl_r1, _ = ctrl1.decide(8, [("stagnation", "stuck")], context={"action": {"action": "scroll", "pixels": -500}, "url": "https://a.com", "after_img": img_bing, "diff_score": 0.0, "error": None})
        self.assertEqual(lvl_r1, RESTART)
        ctrl1.update_pending_after_restart("https://www.bing.com/", img_bing)

        lvl_s1, _ = ctrl1.decide(9, [], context={
            "action": {"action": "wait", "time": 2},
            "url": "https://www.bing.com/",
            "after_img": img_bing,
            "diff_score": 0.0,
            "error": None,
        })
        self.assertEqual(lvl_s1, STOP)
        self.assertEqual(ctrl1.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl1.last_outcome["escalation_decision"], "ESCALATE_RESTART_TO_STOP")

        ctrl2 = Controller(mode="full")
        ctrl2.decide(7, [("stagnation", "stuck")], context={"action": {"action": "scroll", "pixels": -500}, "url": "https://a.com", "after_img": img_bing, "diff_score": 0.0, "error": None})
        ctrl2.decide(8, [("stagnation", "stuck")], context={"action": {"action": "scroll", "pixels": -500}, "url": "https://a.com", "after_img": img_bing, "diff_score": 0.0, "error": None})
        ctrl2.update_pending_after_restart("https://www.bing.com/", img_bing)

        lvl_s2, _ = ctrl2.decide(9, [("unchanged_screen", "Screen barely changed after scroll")], context={
            "action": {"action": "scroll", "pixels": -500},
            "url": "https://www.bing.com/",
            "after_img": img_bing,
            "diff_score": 0.0,
            "error": None,
            "action_meta": {"scroll_moved": False, "scroll_delta": 0.0, "at_scroll_edge": True},
        })
        self.assertEqual(lvl_s2, STOP)
        self.assertEqual(ctrl2.last_outcome["verification_status"], "failed")

    def test_compute_scroll_meta_helper(self):
        class ScrollStubPage:
            def __init__(self, responses):
                self.responses = list(responses)

            def evaluate(self, js):
                return self.responses.pop(0)

        page_moved = ScrollStubPage([[0, 5000], [750, 5000]])
        before = _scroll_axis_state(page_moved, "scroll")
        meta_moved = _compute_scroll_meta(page_moved, {"action": "scroll", "pixels": -800}, before)
        self.assertEqual(meta_moved, {
            "scroll_before": 0.0,
            "scroll_after": 750.0,
            "scroll_moved": True,
            "scroll_delta": 750.0,
            "at_scroll_edge": False,
        })

        page_bottom = ScrollStubPage([[5000, 5000], [5000, 5000]])
        before_b = _scroll_axis_state(page_bottom, "scroll")
        meta_bottom = _compute_scroll_meta(page_bottom, {"action": "scroll", "pixels": -800}, before_b)
        self.assertEqual(meta_bottom, {
            "scroll_before": 5000.0,
            "scroll_after": 5000.0,
            "scroll_moved": False,
            "scroll_delta": 0.0,
            "at_scroll_edge": True,
        })

    def test_mocked_agent_run_replan_restart_and_productive_recovery(self):
        import io
        import json
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        import agent

        def jpeg_bytes(shade: int) -> bytes:
            buf = io.BytesIO()
            Image.new("RGB", (1152, 720), (shade, shade, shade)).save(buf, format="JPEG", quality=85)
            return buf.getvalue()

        class FakeMouse:
            def __init__(self, page):
                self.page = page

            def wheel(self, dx, dy):
                if self.page.move_next_scroll:
                    self.page.scroll_y = min(5000, self.page.scroll_y + int(abs(dy)))
                    self.page.shade = min(240, self.page.shade + 60)

        class FakePage:
            def __init__(self):
                self.url = "https://www.bing.com/"
                self.scroll_y = 0
                self.max_y = 5000
                self.shade = 20
                self.move_next_scroll = False
                self.mouse = FakeMouse(self)
                self.gotos = []
                self.context = type("Ctx", (), {"pages": [self]})()

            def on(self, event, cb):
                pass

            def goto(self, url, wait_until="domcontentloaded", timeout=15000):
                self.gotos.append(url)
                self.url = url
                self.scroll_y = 0
                self.shade = 40

            def screenshot(self, **kwargs):
                return jpeg_bytes(self.shade)

            def evaluate(self, js, arg=None):
                if "scrollY" in js:
                    return [self.scroll_y, self.max_y]
                return {}

            def wait_for_timeout(self, ms):
                pass

            def wait_for_load_state(self, state, timeout=3000):
                pass

            def title(self):
                return "Mock Page"

        class FakePW:
            def __init__(self, fake_page):
                self.page = fake_page

            def __enter__(self):
                page = self.page

                class Browser:
                    def new_page(self, viewport=None):
                        return page

                    def close(self):
                        pass

                class Chromium:
                    def launch(self, **kwargs):
                        return Browser()

                return type("P", (), {"chromium": Chromium()})()

            def __exit__(self, *args):
                pass

        fake_page = FakePage()
        seen_prompts = []
        replies = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "pixels": -500}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "pixels": -800}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
        ])

        def fake_ask_model(history, usage_out=None, **kwargs):
            last_text = " ".join(
                c["text"] for c in history[-1]["content"] if c.get("type") == "text"
            )
            seen_prompts.append((len(history), last_text))
            idx = len(seen_prompts)
            fake_page.move_next_scroll = idx == 3
            return next(replies)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", lambda: FakePW(fake_page)), \
                     patch.object(agent, "ask_model", fake_ask_model), \
                     patch.object(agent, "ask_text", lambda prompt, **kw: "1. Abandon failed shortcut. 2. Inspect content. 3. Finish."):
                    agent.run("Find answer on example page", mode="full", max_steps=10)

                run_dirs = list(Path(tmp, "runs").iterdir())
                self.assertEqual(len(run_dirs), 1)
                result = json.loads((run_dirs[0] / "result.json").read_text(encoding="utf-8"))
                steps = [
                    json.loads(line)
                    for line in (run_dirs[0] / "steps.jsonl").read_text(encoding="utf-8").splitlines()
                ]
            finally:
                os.chdir(old_cwd)

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["final_answer"], "Done")
        self.assertEqual(result["replans"], 1)
        self.assertEqual(result["restarts"], 1)
        self.assertIn("RECOVERY OVERRIDE (REPLAN):", seen_prompts[1][1])
        self.assertEqual(seen_prompts[1][0], 3)
        self.assertIn("FRESH BROWSER SESSION (RESTARTED):", seen_prompts[2][1])
        self.assertEqual(seen_prompts[2][0], 1)
        self.assertGreaterEqual(len(fake_page.gotos), 2)
        for key in (
            "scroll_before", "scroll_after", "scroll_delta",
            "scroll_moved", "at_scroll_edge", "scroll_streak",
            "failure_flags", "failure_category",
        ):
            self.assertIn(key, steps[1])
            self.assertIn(key, steps[2])
        self.assertFalse(steps[1]["scroll_moved"])
        self.assertEqual(steps[1]["scroll_streak"], 1)
        self.assertEqual(steps[1]["failure_flags"], ["unchanged_screen"])
        self.assertTrue(steps[2]["scroll_moved"])
        self.assertGreater(steps[2]["scroll_delta"], 0.0)
        self.assertEqual(steps[2]["scroll_streak"], 0)
        self.assertEqual(steps[2]["failure_flags"], [])
        self.assertEqual(steps[2]["verification_status"], "passed")
        self.assertEqual(steps[2]["escalation_decision"], "RESET_TO_CONTINUE")


class TestHeadlessScrollStagnation(unittest.TestCase):
    def test_scroll_to_bottom_and_eight_boundary_scrolls_reproduces_stagnation(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        from agent import _compute_scroll_meta, _scroll_axis_state, act, capture_screenshot

        blocks = "".join(
            f"<div style='height:450px;background:#{i%2}0{i%3}0{i%4}0;color:#fff;font-size:28px'>Section {i}</div>"
            for i in range(18)
        )
        data_url = "data:text/html," + quote(f"<html><body style='margin:0'>{blocks}</body></html>")

        mon = Monitor(max_scroll_streak=6)
        ctrl = Controller(mode="full")
        moving_logs = []
        boundary_logs = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto(data_url, wait_until="domcontentloaded")
            prev_bytes = capture_screenshot(page)

            step = 0
            while True:
                step += 1
                scroll_act = {"action": "scroll", "pixels": -1200}
                sb = _scroll_axis_state(page, "scroll")
                act(page, scroll_act)
                page.wait_for_timeout(40)
                meta = _compute_scroll_meta(page, scroll_act, sb)
                after_bytes = capture_screenshot(page)
                flags, diff = mon.check(
                    step, 50, scroll_act, page.url, prev_bytes, after_bytes,
                    before_url=page.url, action_meta=meta,
                )
                lvl, _ = ctrl.decide(step, flags, context={
                    "action": scroll_act, "url": page.url, "before_url": page.url,
                    "before_img": prev_bytes, "after_img": after_bytes,
                    "diff_score": diff, "error": None, "action_meta": meta,
                })
                moving_logs.append({
                    "step": step, **meta, "scroll_streak": mon.scroll_streak,
                    "flags": [f for f, _ in flags], "level": lvl,
                })
                prev_bytes = after_bytes
                if meta["at_scroll_edge"] or step >= 20:
                    break

            for entry in moving_logs[:-1]:
                self.assertTrue(entry["scroll_moved"])
                self.assertEqual(entry["scroll_streak"], 0)
                self.assertNotIn("stagnation", entry["flags"])
            self.assertTrue(moving_logs[-1]["at_scroll_edge"])

            for attempt in range(1, 9):
                step += 1
                scroll_act = {"action": "scroll", "pixels": -1200}
                sb = _scroll_axis_state(page, "scroll")
                act(page, scroll_act)
                page.wait_for_timeout(40)
                meta = _compute_scroll_meta(page, scroll_act, sb)
                after_bytes = capture_screenshot(page)
                flags, diff = mon.check(
                    step, 50, scroll_act, page.url, prev_bytes, after_bytes,
                    before_url=page.url, action_meta=meta,
                )
                lvl, _ = ctrl.decide(step, flags, context={
                    "action": scroll_act, "url": page.url, "before_url": page.url,
                    "before_img": prev_bytes, "after_img": after_bytes,
                    "diff_score": diff, "error": None, "action_meta": meta,
                })
                boundary_logs.append({
                    "attempt": attempt, "step": step, **meta,
                    "scroll_streak": mon.scroll_streak,
                    "flags": [f for f, _ in flags], "level": lvl,
                })
                prev_bytes = after_bytes

            browser.close()

        self.assertEqual(len(boundary_logs), 8)
        for idx, entry in enumerate(boundary_logs, start=1):
            self.assertFalse(entry["scroll_moved"])
            self.assertEqual(entry["scroll_delta"], 0.0)
            self.assertTrue(entry["at_scroll_edge"])
            self.assertEqual(entry["scroll_streak"], idx)
            if idx < 6:
                self.assertEqual(entry["flags"], [])
                self.assertEqual(entry["level"], CONTINUE)
        self.assertEqual(boundary_logs[5]["flags"], ["stagnation"])
        self.assertEqual(boundary_logs[5]["level"], REPLAN)
        self.assertEqual(boundary_logs[6]["level"], RESTART)


class TestBoundaryAndHttp400Handling(unittest.TestCase):
    def test_stationary_bottom_scroll_accumulates_to_stagnation_without_premature_unchanged_screen(self):
        mon = Monitor(max_scroll_streak=6)
        ctrl = Controller(mode="full")
        img = solid_img(90)
        scroll_act = {"action": "scroll", "pixels": -846}
        boundary_meta = {"scroll_before": 4038.4, "scroll_after": 4038.4, "scroll_moved": False, "scroll_delta": 0.0, "at_scroll_edge": True}

        for s in range(1, 6):
            flags, _ = mon.check(
                s, 50, scroll_act, "http://127.0.0.1/test.html",
                img, img, before_url="http://127.0.0.1/test.html", action_meta=boundary_meta,
            )
            self.assertEqual(flags, [])
            lvl, _ = ctrl.decide(s, flags, context={
                "action": scroll_act, "url": "http://127.0.0.1/test.html",
                "before_url": "http://127.0.0.1/test.html", "after_img": img,
                "diff_score": 0.0, "error": None, "action_meta": boundary_meta,
            })
            self.assertEqual(lvl, CONTINUE)
            self.assertEqual(mon.scroll_streak, s)

        flags6, _ = mon.check(
            6, 50, scroll_act, "http://127.0.0.1/test.html",
            img, img, before_url="http://127.0.0.1/test.html", action_meta=boundary_meta,
        )
        self.assertEqual([f for f, _ in flags6], ["stagnation"])
        lvl6, _ = ctrl.decide(6, flags6, context={
            "action": scroll_act, "url": "http://127.0.0.1/test.html",
            "before_url": "http://127.0.0.1/test.html", "after_img": img,
            "diff_score": 0.0, "error": None, "action_meta": boundary_meta,
        })
        self.assertEqual(lvl6, REPLAN)
        self.assertEqual(ctrl.last_outcome["failure_category"], "repeated_loop")

    def test_boundary_scroll_category_reaches_replan_prompt_and_override(self):
        ctrl = Controller(mode="full")
        img = solid_img(100)
        scroll_act = {"action": "scroll", "pixels": -700}
        boundary_meta = {"scroll_moved": False, "scroll_delta": 0.0, "at_scroll_edge": True}
        lvl, _ = ctrl.decide(6, [("unchanged_screen", "Stationary at page boundary")], context={
            "action": scroll_act, "url": "https://a.com", "before_url": "https://a.com",
            "after_img": img, "diff_score": 0.0, "error": None, "action_meta": boundary_meta,
        })
        self.assertEqual(lvl, REPLAN)
        cat = ctrl.last_outcome["failure_category"]
        self.assertEqual(cat, "repeated_loop")

        failures = ["step 6 (scroll): stagnation: Excessive scrolling at page boundary"]
        prompt = build_replan_prompt("Read footer", [], failures, failure_category=cat)
        fb = fallback_plan([], failures, failure_category=cat, task="Read footer")
        override = build_replan_override("Read footer", fb, [], failures, failure_category=cat)
        self.assertIn("stop repeating the unsuccessful scrolling operation", prompt.lower())
        self.assertIn("Stop repeating the unsuccessful scrolling operation", fb)
        self.assertIn("stop repeating the unsuccessful scrolling operation", override.lower())

    def test_http_400_fallback_deduplication_and_clean_agent_error_shutdown(self):
        import io
        import json
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch

        import httpx2 as httpx
        from openai import BadRequestError
        import agent

        def make_400(msg: str) -> BadRequestError:
            req = httpx.Request("POST", "http://127.0.0.1:1234/v1/chat/completions")
            resp = httpx.Response(400, request=req, json={"error": {"message": msg}})
            return BadRequestError(msg, response=resp, body={"error": {"message": msg}})

        def jpeg_bytes(shade: int) -> bytes:
            buf = io.BytesIO()
            Image.new("RGB", (1152, 720), (shade, shade, shade)).save(buf, format="JPEG", quality=85)
            return buf.getvalue()

        seen_sigs = []
        hist = [
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,A"}}, {"type": "text", "text": "Task"}]},
            {"role": "assistant", "content": "a1"},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,B"}}, {"type": "text", "text": "s2"}]},
            {"role": "assistant", "content": "a2"},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,C"}}, {"type": "text", "text": "s3"}]},
        ]

        def fake_create(**kwargs):
            msgs = kwargs["messages"][1:]
            sig = agent._payload_signature(msgs, kwargs["max_tokens"])
            self.assertNotIn(sig, seen_sigs, "Exact same invalid request must never be retried")
            seen_sigs.append(sig)
            if len(seen_sigs) == 1:
                raise make_400("Prompt exceeds context length n_ctx=8192")
            choice = SimpleNamespace(message=SimpleNamespace(content="<tool_call>{\"name\":\"computer_use\",\"arguments\":{\"action\":\"wait\",\"time\":1}}</tool_call>"), finish_reason="stop")
            return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=900, completion_tokens=20))

        with patch.object(agent.client.chat.completions, "create", side_effect=fake_create):
            out_txt = agent.ask_model(hist)
        self.assertIn("wait", out_txt)
        self.assertEqual(len(seen_sigs), 2)

        closed_flag = {"closed": False}
        call_count = {"n": 0}
        seen_step2_sigs = []

        class FakePage:
            def __init__(self):
                self.url = "https://example.org"
                self.context = type("Ctx", (), {"pages": [self]})()
                self.mouse = type("Mouse", (), {"wheel": lambda *a, **k: None})()

            def on(self, event, cb):
                pass

            def goto(self, url, **kw):
                self.url = url

            def screenshot(self, **kw):
                return jpeg_bytes(100)

            def evaluate(self, js, arg=None):
                return [0, 1000] if "scrollY" in js else {}

            def wait_for_timeout(self, ms):
                pass

            def wait_for_load_state(self, state, timeout=3000):
                pass

            def title(self):
                return "Example"

        class FakePW:
            def __enter__(self):
                page = FakePage()

                class Browser:
                    def new_page(self, viewport=None):
                        return page

                    def close(self):
                        closed_flag["closed"] = True

                return type("P", (), {"chromium": type("C", (), {"launch": lambda self, **kw: Browser()})()})()

            def __exit__(self, *args):
                pass

        def fake_create_fail_step2(**kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                choice = SimpleNamespace(
                    message=SimpleNamespace(content='<tool_call>\n{"name": "computer_use", "arguments": {"action": "wait", "time": 1}}\n</tool_call>'),
                    finish_reason="stop",
                )
                return SimpleNamespace(choices=[choice], usage=SimpleNamespace(prompt_tokens=1000, completion_tokens=30))
            msgs = kwargs["messages"][1:]
            sig = agent._payload_signature(msgs, kwargs["max_tokens"])
            self.assertNotIn(sig, seen_step2_sigs)
            seen_step2_sigs.append(sig)
            raise make_400("Context size exceeded at step 2")

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", lambda: FakePW()), \
                     patch.object(agent.client.chat.completions, "create", side_effect=fake_create_fail_step2):
                    agent.run("Test HTTP 400 recovery", mode="full", max_steps=10)

                run_dirs = list(Path(tmp, "runs").iterdir())
                self.assertEqual(len(run_dirs), 1)
                result = json.loads((run_dirs[0] / "result.json").read_text(encoding="utf-8"))
                steps = [
                    json.loads(line)
                    for line in (run_dirs[0] / "steps.jsonl").read_text(encoding="utf-8").splitlines()
                ]
            finally:
                os.chdir(old_cwd)

        self.assertTrue(closed_flag["closed"])
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["failed_step"], 2)
        self.assertIsNotNone(result["error_details"])
        self.assertEqual(result["error_details"]["status_code"], 400)
        self.assertEqual(result["error_details"]["cause"], "context_size")
        self.assertEqual(len(steps), 1)
        self.assertEqual(steps[0]["step"], 1)
        self.assertEqual(steps[0]["flags"], [])


class TestActionSpecificReplanAndRestartSemantics(unittest.TestCase):
    def test_repeated_click_produces_click_specific_replan_without_scroll_text(self):
        ctrl = Controller(mode="full")
        img = solid_img(90)
        click_act = {"action": "left_click", "coordinate": [493, 186]}
        task = "Log in with standard_user and report cart items."
        lvl, _ = ctrl.decide(5, [("revisited_screen", "Screen matches step 1 on same URL (diff=0.000)")], context={
            "action": click_act, "url": "https://example.test/login",
            "before_url": "https://example.test/login", "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl, REPLAN)
        self.assertEqual(ctrl.last_outcome["failure_category"], "repeated_loop")
        self.assertEqual(ctrl.last_outcome["failed_action"], click_act)

        failures = ["step 5 ({'action': 'left_click', 'coordinate': [493, 186]}): revisited_screen: Screen matches step 1"]
        prompt = build_replan_prompt(task, [], failures, failure_category="repeated_loop", failed_action=click_act)
        fb = fallback_plan([], failures, failure_category="repeated_loop", task=task, failed_action=click_act)
        override = build_replan_override(
            task, fb, [], failures, failure_category="repeated_loop",
            failed_action=click_act, failure_reason=ctrl.last_outcome["failure_reason"],
        )
        for text in (prompt, fb, override):
            self.assertIn("Stop clicking the same ineffective location", text)
            self.assertNotIn("unsuccessful scrolling", text.lower())
            self.assertIn(task, text)
        self.assertIn("[493, 186]", prompt)
        self.assertIn("[493, 186]", override)

    def test_repeated_scroll_produces_scroll_specific_instructions(self):
        task = "Scroll down to read the footer."
        scroll_act = {"action": "scroll", "pixels": -800}
        failures = ["step 6 (scroll): stagnation: Excessive scrolling (6 consecutive scrolls at page boundary) without scroll progress"]
        prompt = build_replan_prompt(task, [], failures, failure_category="repeated_loop", failed_action=scroll_act)
        fb = fallback_plan([], failures, failure_category="repeated_loop", task=task, failed_action=scroll_act)
        override = build_replan_override(task, fb, [], failures, failure_category="repeated_loop", failed_action=scroll_act)
        for text in (prompt, fb, override):
            self.assertIn("Stop repeating the unsuccessful scrolling operation", text)
            self.assertIn("page boundary", text)
            self.assertIn(task, text)

    def test_unfocused_typing_produces_typing_specific_instructions(self):
        task = "Enter username into search field."
        type_act = {"action": "type", "text": "standard_user"}
        failures = ["step 4 ({'action': 'type', 'text': 'standard_user'}): unchanged_screen: Typed text with no input element focused"]
        prompt = build_replan_prompt(task, [], failures, failure_category="transient_delay", failed_action=type_act)
        fb = fallback_plan([], failures, failure_category="transient_delay", task=task, failed_action=type_act)
        override = build_replan_override(task, fb, [], failures, failure_category="transient_delay", failed_action=type_act)
        for text in (prompt, fb, override):
            self.assertIn("focus", text.lower())
            self.assertIn("typing", text.lower())
            self.assertNotIn("scrolling", text.lower())
            self.assertIn(task, text)

    def test_navigation_failure_produces_navigation_specific_instructions(self):
        task = "Open target article page."
        nav_act = {"action": "visit_url", "url": "https://bad.example/404"}
        failures = ["step 3 (visit_url): page_error: HTTP 404 navigation error"]
        prompt = build_replan_prompt(task, [], failures, failure_category="navigation_failure", failed_action=nav_act)
        fb = fallback_plan([], failures, failure_category="navigation_failure", task=task, failed_action=nav_act)
        override = build_replan_override(task, fb, [], failures, failure_category="navigation_failure", failed_action=nav_act)
        for text in (prompt, fb, override):
            self.assertIn("URL and navigation state", text)
            self.assertNotIn("scrolling", text.lower())
            self.assertIn(task, text)

    def test_generic_repeated_loop_does_not_assume_scroll_instructions(self):
        task = "Complete checkout workflow."
        failures = ["step 5: repeated_action: same step repeated without progress"]
        prompt = build_replan_prompt(task, [], failures, failure_category="repeated_loop")
        fb = fallback_plan([], failures, failure_category="repeated_loop", task=task)
        override = build_replan_override(task, fb, [], failures, failure_category="repeated_loop")
        for text in (prompt, fb, override):
            self.assertNotIn("scroll", text.lower())
            self.assertIn("ineffective action loop", text.lower())
            self.assertIn(task, text)

    def test_browser_restart_recovery_distinct_from_original_task_progress(self):
        img1, img2, img3 = solid_img(20), solid_img(80), solid_img(150)

        ctrl_a = Controller(mode="full")
        ctrl_a.decide(5, [("revisited_screen", "Loop")], context={
            "action": {"action": "left_click", "coordinate": [493, 186]},
            "url": "https://target.test/", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        lvl_r, _ = ctrl_a.decide(6, [("revisited_screen", "Loop again")], context={
            "action": {"action": "left_click", "coordinate": [463, 185]},
            "url": "https://target.test/", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl_r, RESTART)
        ctrl_a.update_pending_after_restart("https://www.bing.com/", img1)
        lvl_after_a, _ = ctrl_a.decide(7, [], context={
            "action": {"action": "scroll", "pixels": -500},
            "url": "https://www.bing.com/", "before_url": "https://www.bing.com/",
            "after_img": img2, "diff_score": 40.0, "error": None,
            "action_meta": {"scroll_moved": True},
        })
        self.assertEqual(lvl_after_a, CONTINUE)
        self.assertEqual(ctrl_a.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl_a.last_outcome["browser_recovery_status"], "passed")
        self.assertEqual(ctrl_a.last_outcome["task_progress_status"], "start_page_only")
        self.assertIn("original task progress not yet verified", ctrl_a.last_outcome["verification_reason"])
        self.assertIsNone(ctrl_a.pending_recovery)

        ctrl_b = Controller(mode="full")
        ctrl_b.decide(5, [("revisited_screen", "Loop")], context={
            "action": {"action": "left_click", "coordinate": [493, 186]},
            "url": "https://target.test/", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        ctrl_b.decide(6, [("revisited_screen", "Loop again")], context={
            "action": {"action": "left_click", "coordinate": [463, 185]},
            "url": "https://target.test/", "after_img": img1, "diff_score": 0.0, "error": None,
        })
        ctrl_b.update_pending_after_restart("https://www.bing.com/", img1)
        lvl_after_b, _ = ctrl_b.decide(7, [], context={
            "action": {"action": "visit_url", "url": "https://target.test/"},
            "url": "https://target.test/", "before_url": "https://www.bing.com/",
            "after_img": img3, "diff_score": 120.0, "error": None,
        })
        self.assertEqual(lvl_after_b, CONTINUE)
        self.assertEqual(ctrl_b.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl_b.last_outcome["browser_recovery_status"], "passed")
        self.assertEqual(ctrl_b.last_outcome["task_progress_status"], "progressed")
        self.assertIn("advanced original task state", ctrl_b.last_outcome["verification_reason"])
        self.assertIsNone(ctrl_b.pending_recovery)


class TestBrowserFocusFeedbackAndTabNavigation(unittest.TestCase):
    def test_focused_username_and_password_fields_produce_clear_observations(self):
        obs_user = format_focus_observation(
            {"input_focused": True, "focus_changed": True, "field_label": "Username"}
        )
        self.assertEqual(
            obs_user,
            "Browser observation: The Username input is currently focused and ready for typing. Enter the required text without clicking it again.",
        )

        obs_pass = format_focus_observation(
            {"input_focused": True, "focus_changed": True, "field_label": "Password"}
        )
        self.assertEqual(
            obs_pass,
            "Browser observation: The Password input is currently focused and ready for typing. Enter the required text without clicking it again.",
        )

        self.assertIsNone(format_focus_observation({"input_focused": True, "value_changed": True}))

    def test_ordinary_non_editable_clicks_do_not_produce_false_focus_observations(self):
        self.assertIsNone(format_focus_observation(None))
        self.assertIsNone(format_focus_observation({}))
        self.assertIsNone(format_focus_observation({"input_focused": False, "focus_changed": True}))
        self.assertIsNone(format_focus_observation({"input_focused": False, "focus_changed": False}))

        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0'>"
            "<input id='user-name' placeholder='Username' style='position:absolute;left:100px;top:50px;width:200px;height:30px;outline:none;border:none'>"
            "<input id='password' type='password' placeholder='Password' style='position:absolute;left:100px;top:110px;width:200px;height:30px;outline:none;border:none'>"
            "<button id='login-btn' style='position:absolute;left:100px;top:180px;width:200px;height:35px'>Login</button>"
            "</body></html>"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")

            page.evaluate("() => { window.__faraPrevActive = document.activeElement; }")
            page.mouse.click(200, 65)
            m_user = _inspect_click_focus(
                page, {"action": "left_click", "coordinate": [int(200 * 1000 / 1440), int(65 * 1000 / 900)]}
            )
            self.assertEqual(m_user, {"input_focused": True, "focus_changed": True, "field_label": "Username", "is_empty": True})

            self.assertTrue(_is_tab_key_action({"action": "key", "keys": ["Tab"]}))
            self.assertFalse(_is_tab_key_action({"action": "key", "keys": ["Enter"]}))
            page.evaluate("() => { window.__faraPrevActive = document.activeElement; }")
            page.keyboard.down("Tab")
            page.keyboard.up("Tab")
            m_tab = _inspect_click_focus(page, {"action": "key", "keys": ["Tab"]})
            self.assertEqual(m_tab, {"input_focused": True, "focus_changed": True, "field_label": "Password", "is_empty": True, "is_password": True})

            page.evaluate("() => { window.__faraPrevActive = document.activeElement; }")
            page.mouse.click(200, 195)
            m_btn = _inspect_click_focus(
                page, {"action": "left_click", "coordinate": [int(200 * 1000 / 1440), int(195 * 1000 / 900)]}
            )
            self.assertFalse(m_btn["input_focused"])
            self.assertNotIn("field_label", m_btn)
            self.assertIsNone(format_focus_observation(m_btn))

            browser.close()

    def test_tab_focus_change_suppresses_unchanged_screen_and_updates_observation(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img = solid_img(100)
        tab_act = {"action": "key", "keys": ["Tab"]}
        tab_meta = {"input_focused": True, "focus_changed": True, "field_label": "Password"}

        flags, diff = mon.check(
            5, 50, tab_act, "https://example.test/login", img, img,
            before_url="https://example.test/login", action_meta=tab_meta,
        )
        self.assertEqual(diff, 0.0)
        self.assertEqual(flags, [])
        lvl, _ = ctrl.decide(5, flags, context={
            "action": tab_act, "url": "https://example.test/login",
            "before_url": "https://example.test/login", "after_img": img,
            "diff_score": diff, "error": None, "action_meta": tab_meta,
        })
        self.assertEqual(lvl, CONTINUE)
        obs = format_focus_observation(tab_meta)
        self.assertIn("Password input is currently focused", obs)

    def test_replan_explicitly_recommends_typing_when_focus_is_confirmed(self):
        task = "Open https://example.test/, log in with username standard_user and password secret_sauce."
        click_act = {"action": "left_click", "coordinate": [493, 186]}
        tab_act = {"action": "key", "keys": ["Tab"]}
        user_meta = {"input_focused": True, "focus_changed": False, "field_label": "Username"}
        pass_meta = {"input_focused": True, "focus_changed": True, "field_label": "Password"}

        for act, meta, expected_label in (
            (click_act, user_meta, "Username"),
            (tab_act, pass_meta, "Password"),
        ):
            failures = [f"step 5 ({act}): revisited_screen: Screen matches step 1"]
            prompt = build_replan_prompt(task, [], failures, failure_category="repeated_loop", failed_action=act, action_meta=meta)
            fb = fallback_plan([], failures, failure_category="repeated_loop", task=task, failed_action=act, action_meta=meta)
            override = build_replan_override(
                task, fb, [], failures, failure_category="repeated_loop",
                failed_action=act, failure_reason="Screen matches step 1", action_meta=meta,
            )
            for text in (prompt, fb, override):
                self.assertIn("type", text.lower())
                self.assertIn(expected_label, text)
                self.assertIn(task, text)
                self.assertIn("standard_user", text)
                self.assertIn("secret_sauce", text)
                self.assertNotIn("if an input field is already focused", text.lower())
                self.assertNotIn("click links, buttons, or inputs", text.lower())

    def test_agent_run_sends_focus_observation_and_clears_stale_focus_after_navigation_and_restart(self):
        import io
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch

        import agent

        def jpeg_bytes(shade: int) -> bytes:
            buf = io.BytesIO()
            Image.new("RGB", (1152, 720), (shade, shade, shade)).save(buf, format="JPEG", quality=85)
            return buf.getvalue()

        class FakePage:
            def __init__(self):
                self.url = "https://www.bing.com/"
                self.shade = 100
                self.next_focus = {}
                self.context = type("Ctx", (), {"pages": [self]})()
                self.mouse = type("Mouse", (), {"click": lambda *a, **k: None})()
                self.keyboard = type("KB", (), {"down": lambda *a: None, "up": lambda *a: None})()

            def on(self, event, cb):
                pass

            def goto(self, url, **kw):
                self.url = url
                self.shade = 40 if "bing" in url else (160 if "other" in url else 100)

            def screenshot(self, **kw):
                return jpeg_bytes(self.shade)

            def evaluate(self, js, arg=None):
                if "__faraPrevActive =" in js:
                    return None
                return self.next_focus

            def wait_for_timeout(self, ms):
                pass

            def wait_for_load_state(self, state, timeout=3000):
                pass

            def title(self):
                return "Mock Login"

        class FakePW:
            def __init__(self, pg):
                self.pg = pg

            def __enter__(self):
                pg = self.pg

                class Browser:
                    def new_page(self, viewport=None):
                        return pg

                    def close(self):
                        pass

                return type("P", (), {"chromium": type("C", (), {"launch": lambda self, **kw: Browser()})()})()

            def __exit__(self, *args):
                pass

        fake_page = FakePage()
        prompts = []
        replies = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "visit_url", "url": "https://login.test/"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [493, 186]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Tab"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "visit_url", "url": "https://other.test/"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [200, 200]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [200, 200]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [200, 200]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
        ])

        def fake_ask_model(history, usage_out=None, **kwargs):
            txt = " ".join(c["text"] for c in history[-1]["content"] if c.get("type") == "text")
            prompts.append(txt)
            step_idx = len(prompts)
            if step_idx == 2:
                fake_page.next_focus = {"input_focused": True, "focus_changed": True, "field_label": "Username"}
            elif step_idx == 3:
                fake_page.next_focus = {"input_focused": True, "focus_changed": True, "field_label": "Password"}
            else:
                fake_page.next_focus = {"input_focused": False, "focus_changed": False}
            return next(replies)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", lambda: FakePW(fake_page)), \
                     patch.object(agent, "ask_model", fake_ask_model), \
                     patch.object(agent, "ask_text", lambda prompt, **kw: "1. Avoid dead clicks. 2. Click elsewhere. 3. Finish."):
                    agent.run("Log in with standard_user", mode="full", max_steps=12)
            finally:
                os.chdir(old_cwd)

        self.assertTrue(prompts[2].endswith("Last action result: Username input is focused and ready for typing. Enter the username."))
        self.assertTrue(prompts[3].endswith("Last action result: Password input is focused and ready for typing. Enter the password."))
        self.assertNotIn("Username input is focused", prompts[3])
        self.assertNotIn("Last action result:", prompts[4])
        for p_txt in prompts[5:]:
            self.assertNotIn("is focused", p_txt)


class TestTypingProgressRevisitAndVerification(unittest.TestCase):
    def test_productive_typing_with_tiny_visual_diff_does_not_trigger_revisited_screen(self):
        mon = Monitor()
        ctrl = Controller(mode="full")
        img_empty = solid_img(250)
        img_typed = solid_img(250)

        mon.check(1, 50, {"action": "visit_url", "url": "https://login.test/"}, "https://login.test/", solid_img(20), img_empty, before_url="https://www.bing.com/")
        for s in (2, 3, 4):
            mon.check(s, 50, {"action": "left_click", "coordinate": [490, 180 + s]}, "https://login.test/", img_empty, img_empty, before_url="https://login.test/", action_meta={"input_focused": True, "focus_changed": True})

        type_act = {"action": "type", "text": "secret_sauce"}
        type_meta = {"input_focused": True, "value_changed": True}
        flags, diff = mon.check(
            6, 50, type_act, "https://login.test/", img_empty, img_typed,
            before_url="https://login.test/", action_meta=type_meta,
        )
        self.assertLess(diff, mon.diff_threshold)
        self.assertEqual(flags, [])

        lvl, _ = ctrl.decide(6, flags, context={
            "action": type_act, "url": "https://login.test/", "before_url": "https://login.test/",
            "after_img": img_typed, "diff_score": diff, "error": None, "action_meta": type_meta,
        })
        self.assertEqual(lvl, CONTINUE)

    def test_typing_without_value_change_still_flags_revisited_and_unchanged_screen(self):
        mon = Monitor()
        img = solid_img(240)
        mon.check(1, 50, {"action": "visit_url", "url": "https://login.test/"}, "https://login.test/", solid_img(10), img, before_url="https://www.bing.com/")
        for s in (2, 3, 4):
            mon.check(s, 50, {"action": "wait", "time": 1}, "https://login.test/", img, img, before_url="https://login.test/")

        flags, _ = mon.check(
            5, 50, {"action": "type", "text": "secret_sauce"}, "https://login.test/", img, img,
            before_url="https://login.test/", action_meta={"input_focused": True, "value_changed": False},
        )
        self.assertIn("unchanged_screen", [f for f, _ in flags])
        self.assertIn("revisited_screen", [f for f, _ in flags])

    def test_replan_for_revisited_screen_passes_verification_on_productive_type(self):
        ctrl = Controller(mode="full")
        img = solid_img(240)

        lvl1, _ = ctrl.decide(5, [("revisited_screen", "Screen matches step 1 on same URL (diff=0.000)")], context={
            "action": {"action": "left_click", "coordinate": [463, 185]},
            "url": "https://login.test/", "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, REPLAN)

        lvl2, _ = ctrl.decide(6, [], context={
            "action": {"action": "type", "text": "standard_user"},
            "url": "https://login.test/", "after_img": img, "diff_score": 0.017, "error": None,
            "action_meta": {"input_focused": True, "value_changed": True},
        })
        self.assertEqual(lvl2, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")
        self.assertFalse(ctrl.restarted)

    def test_replan_when_type_already_changed_value_guides_to_next_control_not_reclick(self):
        task = "Log in with standard_user and secret_sauce."
        act = {"action": "type", "text": "secret_sauce"}
        meta = {"input_focused": True, "value_changed": True}
        failures = ["step 11 (type): revisited_screen"]
        prompt = build_replan_prompt(task, [], failures, failure_category="repeated_loop", failed_action=act, action_meta=meta)
        fb = fallback_plan([], failures, failure_category="repeated_loop", task=task, failed_action=act, action_meta=meta)
        override = build_replan_override(task, fb, [], failures, failure_category="repeated_loop", failed_action=act, action_meta=meta)
        for text in (prompt, fb, override):
            self.assertIn("proceed to", text.lower())
            self.assertIn("login button", text.lower())
            self.assertNotIn("before retrying typing", text.lower())


class TestPhase4InteractionOutcomeAwareness(unittest.TestCase):
    def test_1_input_focus_and_typing_feedback_without_leaking_secrets(self):
        click_act = {"action": "left_click", "coordinate": [493, 186]}
        fb_empty = format_action_feedback(
            click_act,
            {"input_focused": True, "focus_changed": True, "field_label": "Username", "is_empty": True},
        )
        self.assertEqual(
            fb_empty,
            "Last action result: Username input is focused and currently empty. Enter the username.",
        )

        type_act = {"action": "type", "text": "super_secret_pw_123"}
        fb_pw = format_action_feedback(
            type_act,
            {"input_focused": True, "value_changed": True, "field_label": "Password", "is_password": True},
        )
        self.assertEqual(fb_pw, "Last action result: Password field now contains the entered text.")
        self.assertNotIn("super_secret_pw_123", fb_pw)

        self.assertIsNone(
            format_action_feedback(
                click_act,
                {"input_focused": False, "focus_changed": True},
                before_url="https://example.test/a",
                after_url="https://example.test/b",
            )
        )
        self.assertIsNone(format_action_feedback({"action": "visit_url", "url": "https://example.test"}, {"focus_changed": False}))

    def test_2_and_3_button_transition_and_cart_count_change_via_headless_dom(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0'>"
            "<div id='hdr' style='position:relative;height:40px'>"
            "<a class='shopping_cart_link'><span id='badge' class='shopping_cart_badge'></span></a>"
            "</div>"
            "<button id='atc' style='position:absolute;left:100px;top:120px;width:160px;height:40px' "
            "onclick=\"this.textContent='Remove'; document.getElementById('badge').textContent='1';\">Add to cart</button>"
            "<select id='sort' aria-label='Product sort' style='position:absolute;left:100px;top:200px;width:220px;height:36px'>"
            "<option value='az'>Name (A to Z)</option>"
            "<option value='lohi'>Price (low to high)</option>"
            "<option value='hilo'>Price (high to low)</option>"
            "</select>"
            "</body></html>"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")

            cx, cy = 180, 140
            coord = [int(cx * 1000 / 1440), int(cy * 1000 / 900)]
            page.evaluate(
                """([px, py]) => {
                    window.__faraPrevActive = document.activeElement;
                    const badgeNodes = document.querySelectorAll("[aria-label*='cart' i], [class*='badge' i], [class*='cart' i], [data-test*='cart' i]");
                    let cartCount = null;
                    let countLabel = 'Counter';
                    for (const node of badgeNodes) {
                        if (!node || (node.offsetWidth === 0 && node.offsetHeight === 0)) continue;
                        const txt = (node.textContent || '').trim();
                        if (/^\\d{1,3}$/.test(txt)) { cartCount = txt; countLabel = 'Cart count'; break; }
                    }
                    const hit = document.elementFromPoint(px, py);
                    const ctrl = hit ? (hit.closest("button, a, input, select, textarea, [role='button']") || hit) : null;
                    window.__faraPreClick = {
                        ctrl, hadCtrl: Boolean(ctrl),
                        ctrlText: ctrl ? ctrl.textContent.trim() : '',
                        ctrlPressed: '', selectVal: null,
                        hadBadgeCheck: true, cartCount, countLabel,
                    };
                }""",
                [cx, cy],
            )
            page.mouse.click(cx, cy)
            btn_act = {"action": "left_click", "coordinate": coord}
            meta_btn = _inspect_click_focus(page, btn_act)
            self.assertTrue(meta_btn.get("button_changed"))
            self.assertEqual(meta_btn.get("after_button_label"), "Remove")
            self.assertTrue(meta_btn.get("count_changed"))
            self.assertEqual(meta_btn.get("cart_count"), "1")
            self.assertEqual(meta_btn.get("count_label"), "Cart count")

            fb_btn = format_action_feedback(btn_act, meta_btn)
            self.assertIn("A button changed to Remove.", fb_btn)
            self.assertIn("Subject could not be identified reliably.", fb_btn)
            self.assertIn("Cart count is 1.", fb_btn)

            sx, sy = 200, 218
            s_coord = [int(sx * 1000 / 1440), int(sy * 1000 / 900)]
            page.evaluate(
                "() => { window.__faraPrevActive = document.activeElement; window.__faraPreClick = {hadCtrl: false, hadBadgeCheck: true, cartCount: '1'}; }"
            )
            page.mouse.click(sx, sy)
            sel_act = {"action": "left_click", "coordinate": s_coord}
            meta_sel = _inspect_click_focus(page, sel_act)
            self.assertFalse(meta_sel.get("input_focused"))
            self.assertTrue(meta_sel.get("select_focused"))
            self.assertEqual(
                meta_sel.get("select_options"),
                ["Name (A to Z)", "Price (low to high)", "Price (high to low)"],
            )
            fb_sel = format_action_feedback(sel_act, meta_sel)
            self.assertIn("Product sort dropdown is focused.", fb_sel)
            self.assertIn("Available options: Name (A to Z), Price (low to high), Price (high to low).", fb_sel)
            self.assertIn("Select the required option.", fb_sel)
            self.assertNotIn("text input", fb_sel.lower())

            browser.close()

    def test_4_no_unchanged_screen_on_real_interaction_progress(self):
        mon = Monitor()
        img = solid_img(100)
        url = "https://shop.test/inventory"
        flags1, diff1 = mon.check(
            2, 50, {"action": "left_click", "coordinate": [300, 400]}, url, img, img,
            before_url=url, action_meta={"input_focused": False, "focus_changed": True, "button_changed": True, "after_button_label": "Remove", "count_changed": True, "cart_count": "1"},
        )
        self.assertEqual(diff1, 0.0)
        self.assertEqual(flags1, [])

        flags2, _ = mon.check(
            3, 50, {"action": "left_click", "coordinate": [800, 120]}, url, img, img,
            before_url=url, action_meta={"input_focused": False, "focus_changed": True, "select_focused": True, "field_label": "Sort"},
        )
        self.assertEqual(flags2, [])

        flags3, _ = mon.check(
            4, 50, {"action": "key", "keys": ["ArrowDown"]}, url, img, img,
            before_url=url, action_meta={"select_changed": True, "selected_option": "Price (low to high)"},
        )
        self.assertEqual(flags3, [])

    def test_5_no_revisited_screen_on_productive_focus_change(self):
        mon = Monitor()
        img = solid_img(240)
        url = "https://login.test/"
        mon.check(1, 50, {"action": "visit_url", "url": url}, url, solid_img(40), img, before_url="https://bing.com")
        flags, _ = mon.check(
            6, 50, {"action": "key", "keys": ["Tab"]}, url, img, img,
            before_url=url, action_meta={"input_focused": True, "focus_changed": True, "field_label": "Password"},
        )
        self.assertEqual(flags, [])

    def test_6_stale_screen_history_does_not_trigger_false_recovery_after_progress(self):
        mon = Monitor()
        img_pre = solid_img(120)
        img_post = solid_img(123)
        url = "https://shop.test/inventory"
        mon.check(1, 50, {"action": "visit_url", "url": url}, url, solid_img(20), img_pre, before_url="https://bing.com")
        mon.check(
            2, 50, {"action": "left_click", "coordinate": [250, 400]}, url, img_pre, img_post,
            before_url=url, action_meta={"input_focused": False, "focus_changed": True, "button_changed": True, "count_changed": True, "cart_count": "1"},
        )
        # Step 6 sees a frame similar to step 1 (120), but step 1 was pruned so only post-progress step 2 (123) is compared -> no false revisited_screen!
        flags, _ = mon.check(
            6, 50, {"action": "scroll", "pixels": -500}, url, img_post, img_pre,
            before_url=url, action_meta={"scroll_moved": True},
        )
        self.assertNotIn("revisited_screen", [f for f, _ in flags])

    def test_7_replan_preserves_successful_progress_without_negative_failure_banner(self):
        hist = [
            {"role": "user", "content": [{"type": "text", "text": "Log in and add item"}]},
            {"role": "assistant", "content": '<tool_call>{"action": "type", "text": "standard_user"}</tool_call>'},
            {"role": "user", "content": [{"type": "text", "text": "screen 2"}]},
        ]
        compacted = compact_history_for_replan(
            hist,
            ["step 4 (left_click): unchanged_screen"],
            completed_actions=["navigated to https://shop.test", "entered Username"],
        )
        self.assertEqual(len(compacted), 2)
        msg = compacted[1]["content"]
        self.assertIn("Completed progress so far:", msg)
        self.assertIn("navigated to https://shop.test", msg)
        self.assertIn("entered Username", msg)
        self.assertNotIn("My previous approach failed", msg)
        self.assertNotIn("abandoning that failed loop", msg.lower())

    def test_8_positive_replan_wording_has_no_contradictory_negative_instructions(self):
        task = "Open login page and sign in."
        click_act = {"action": "left_click", "coordinate": [493, 250]}
        pass_meta = {"input_focused": True, "focus_changed": True, "field_label": "Password", "is_empty": True, "is_password": True}
        failures = ["step 7: revisited_screen"]
        prompt = build_replan_prompt(task, [], failures, failure_category="repeated_loop", failed_action=click_act, action_meta=pass_meta)
        fb = fallback_plan([], failures, failure_category="repeated_loop", task=task, failed_action=click_act, action_meta=pass_meta)
        override = build_replan_override(task, fb, [], failures, failure_category="repeated_loop", failed_action=click_act, action_meta=pass_meta)
        for text in (prompt, fb, override):
            self.assertIn("Password input is", text)
            self.assertIn("type", text.lower())
            self.assertNotIn("do not click it again or press tab", text.lower())
            self.assertNotIn("without clicking it again", text.lower())
            self.assertNotIn("my previous approach failed", text.lower())

    def test_9_and_10_select_feedback_and_replan_not_treated_as_text_input(self):
        sel_meta = {
            "input_focused": False,
            "focus_changed": True,
            "select_focused": True,
            "field_label": "Product sort",
            "select_options": ["Name (A to Z)", "Price (low to high)", "Price (high to low)"],
            "selected_option": "Name (A to Z)",
        }
        click_act = {"action": "left_click", "coordinate": [910, 145]}
        fb = format_action_feedback(click_act, sel_meta)
        self.assertEqual(
            fb,
            "Last action result: Product sort dropdown is focused. Current option: Name (A to Z). Available options: Name (A to Z), Price (low to high), Price (high to low). Select the required option.",
        )
        replan = build_replan_prompt(
            "Sort by price low to high.",
            [],
            ["step 15: unchanged_screen"],
            failure_category="repeated_loop",
            failed_action=click_act,
            action_meta=sel_meta,
        )
        self.assertIn("Product sort dropdown is", replan)
        self.assertIn("Price (low to high)", replan)
        self.assertNotIn("editable text input", replan.lower())
        self.assertNotIn("ready for typing", replan.lower())

    def test_11_scroll_stagnation_and_repeated_action_detection_preserved(self):
        mon = Monitor(max_scroll_streak=6)
        img = solid_img(150)
        url = "https://long.test/page"
        scroll_act = {"action": "scroll", "pixels": -800}

        flags = []
        for step in range(1, 7):
            flags, _ = mon.check(
                step, 50, scroll_act, url, img, img, before_url=url,
                action_meta={"scroll_before": 2000, "scroll_after": 2000, "scroll_delta": 0, "scroll_moved": False, "at_scroll_edge": True},
            )
        self.assertIn("stagnation", [f for f, _ in flags])

        mon2 = Monitor()
        dead_click = {"action": "left_click", "coordinate": [500, 500]}
        for step in range(1, 4):
            flags2, _ = mon2.check(
                step, 50, dead_click, url, img, img, before_url=url,
                action_meta={"input_focused": False, "focus_changed": False},
            )
        self.assertIn("repeated_action", [f for f, _ in flags2])

    def test_agent_end_of_prompt_feedback_placement_and_no_password_in_logs(self):
        import io
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = (
            "<html><body style='margin:0'>"
            "<input id='user-name' placeholder='Username' style='position:absolute;left:100px;top:60px;width:220px;height:32px;outline:none;border:none'>"
            "<input id='password' type='password' placeholder='Password' style='position:absolute;left:100px;top:110px;width:220px;height:32px;outline:none;border:none'>"
            "<button id='atc' style='position:absolute;left:100px;top:170px;width:160px;height:36px' "
            "onclick=\"this.textContent='Remove'; document.getElementById('cart').textContent='1';\">Add to cart</button>"
            "<span id='cart' class='shopping_cart_badge' style='position:absolute;left:1000px;top:20px'></span>"
            "</body></html>"
        )
        data_url = "data:text/html," + quote(html)
        prompts = []

        def to_coord(px, py):
            return [int(px * 1000 / 1440), int(py * 1000 / 900)]

        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {to_coord(200, 75)}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "standard_user"}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {to_coord(200, 125)}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "secret_sauce"}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {to_coord(180, 188)}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}</tool_call>',
        ])

        def fake_ask_model(history, usage_out=None, **kwargs):
            txt = " ".join(c["text"] for c in history[-1]["content"] if c.get("type") == "text")
            prompts.append(txt)
            return next(replies)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", fake_ask_model), \
                     patch.object(agent, "ask_text", lambda *a, **kw: "1. Proceed."), \
                     patch.object(agent, "START_URL", data_url):
                    agent.run("Login and add product to cart", mode="full", max_steps=12)
                run_dirs = list((Path(tmp) / "runs").iterdir())
                res = json.loads((run_dirs[0] / "result.json").read_text(encoding="utf-8"))
                steps_lines = (run_dirs[0] / "steps.jsonl").read_text(encoding="utf-8").splitlines()
                records = [json.loads(ln) for ln in steps_lines]
            finally:
                os.chdir(old_cwd)

        self.assertEqual(res["status"], "success")
        for rec in records:
            self.assertEqual(rec["failure_flags"], [])
            self.assertEqual(rec["controller_level"], CONTINUE)
            if rec.get("last_action_feedback"):
                self.assertNotIn("secret_sauce", rec["last_action_feedback"])
        self.assertNotIn("Last action result:", prompts[0])
        self.assertTrue(prompts[1].endswith("Last action result: Username input is focused and currently empty. Enter the username."))
        self.assertTrue(prompts[2].endswith("Last action result: Username field now contains the entered text."))
        self.assertTrue(prompts[3].endswith("Last action result: Password input is focused and currently empty. Enter the required password."))
        self.assertTrue(prompts[4].endswith("Last action result: Password field now contains the entered text."))
        self.assertNotIn("secret_sauce", prompts[4])
        self.assertTrue(prompts[5].endswith("Last action result: A button changed to Remove. Subject could not be identified reliably. Cart count is 1."))


class TestPhase5PersistentStateAndReliableVerification(unittest.TestCase):
    def test_1_button_add_to_remove_survives_replan_history_compaction(self):
        ledger = InteractionLedger()
        act = {"action": "left_click", "coordinate": [397, 350]}
        meta = {
            "button_changed": True,
            "control_kind": "button",
            "control_subject": "Sauce Labs Onesie",
            "subject_reliable": True,
            "before_button_label": "Add to cart",
            "after_button_label": "Remove",
            "count_changed": True,
            "cart_count": "1",
            "count_label": "Cart count",
        }
        entry = ledger.record(4, act, meta)
        self.assertIsNotNone(entry)
        self.assertEqual(entry["prev_state"], "Add to cart")
        self.assertEqual(entry["current_state"], "Remove")
        self.assertTrue(entry["subject_reliable"])

        fb = format_action_feedback(act, meta)
        self.assertEqual(
            fb,
            "Last action result: Sauce Labs Onesie button changed to Remove. Cart count is 1.",
        )

        hist = [
            {"role": "user", "content": [{"type": "text", "text": "Task"}]},
            {"role": "assistant", "content": "<tool_call>step 2</tool_call>"},
            {"role": "user", "content": [{"type": "text", "text": "screen 2"}]},
        ]
        compacted = compact_history_for_replan(
            hist,
            ["step 6 (left_click): repeated_action"],
            completed_actions=["updated page state (Sauce Labs Onesie -> Remove, cart count=1)"],
            state_summary=ledger.format_summary(),
        )
        msg = compacted[1]["content"]
        self.assertIn("Confirmed interaction state:", msg)
        self.assertIn("- Sauce Labs Onesie button: Remove", msg)

    def test_2_same_button_toggle_back_updates_ledger_without_duplicate_entries(self):
        ledger = InteractionLedger()
        act = {"action": "left_click", "coordinate": [397, 350]}
        ledger.record(
            5,
            act,
            {
                "button_changed": True,
                "control_kind": "button",
                "control_subject": "Sauce Labs Onesie",
                "subject_reliable": True,
                "before_button_label": "Add to cart",
                "after_button_label": "Remove",
            },
        )
        updated = ledger.record(
            8,
            act,
            {
                "button_changed": True,
                "control_kind": "button",
                "control_subject": "Sauce Labs Onesie",
                "subject_reliable": True,
                "before_button_label": "Remove",
                "after_button_label": "Add to cart",
            },
        )
        self.assertEqual(len(ledger.entries), 1)
        self.assertEqual(updated["prev_state"], "Remove")
        self.assertEqual(updated["current_state"], "Add to cart")
        self.assertEqual(ledger.format_summary(), ["- Sauce Labs Onesie button: Add to cart"])

    def test_3_unidentified_controls_do_not_receive_fabricated_subject_labels(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0'>"
            "<div class='wrapper-list' style='position:relative'>"
            "  <h2>Alpha Heading</h2>"
            "  <h2>Beta Heading</h2>"
            "  <button id='ambig' style='position:absolute;left:50px;top:120px;width:140px;height:36px' "
            "   onclick=\"this.textContent='Expanded'; this.setAttribute('aria-expanded','true');\">Collapsed</button>"
            "</div>"
            "<article class='item-card' style='position:absolute;left:50px;top:240px;width:300px;height:140px'>"
            "  <h3 style='margin:0 0 8px 0'>Portable Widget</h3>"
            "  <button id='good' style='position:absolute;left:10px;top:40px;width:140px;height:36px' onclick=\"this.textContent='Remove'\">Add to cart</button>"
            "</article>"
            "</body></html>"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")

            def eval_pre(cx, cy):
                page.evaluate(
                    """([px, py]) => {
                        window.__faraPrevActive = document.activeElement;
                        const hit = document.elementFromPoint(px, py);
                        const ctrl = hit ? (hit.closest("button, a, input, select, textarea, [role='button']") || hit) : null;
                        window.__faraPreClick = {
                            ctrl, hadCtrl: Boolean(ctrl),
                            ctrlText: ctrl ? ctrl.textContent.trim() : '',
                            ctrlPressed: '', ctrlExpanded: ctrl ? (ctrl.getAttribute('aria-expanded') || '') : '',
                            ctrlSelected: '', ctrlDisabled: false,
                            ctrlKey: ctrl && ctrl.id ? ('#' + ctrl.id) : '',
                            selectVal: null, hadBadgeCheck: false,
                        };
                    }""",
                    [cx, cy],
                )

            eval_pre(100, 135)
            page.mouse.click(100, 135)
            act_ambig = {"action": "left_click", "coordinate": [int(100 * 1000 / 1440), int(135 * 1000 / 900)]}
            meta_ambig = _inspect_click_focus(page, act_ambig)
            self.assertTrue(meta_ambig.get("button_changed"))
            self.assertFalse(meta_ambig.get("subject_reliable"))
            self.assertNotIn("control_subject", meta_ambig)
            fb_ambig = format_action_feedback(act_ambig, meta_ambig)
            self.assertEqual(
                fb_ambig,
                "Last action result: A button changed to Expanded. Subject could not be identified reliably.",
            )

            ledger = InteractionLedger()
            entry_ambig = ledger.record(2, act_ambig, meta_ambig)
            self.assertFalse(entry_ambig["subject_reliable"])
            self.assertIsNone(entry_ambig["subject"])
            self.assertEqual(ledger.format_summary(), ["- Unidentified button: Expanded"])

            eval_pre(100, 295)
            page.mouse.click(100, 295)
            act_good = {"action": "left_click", "coordinate": [int(100 * 1000 / 1440), int(295 * 1000 / 900)]}
            meta_good = _inspect_click_focus(page, act_good)
            self.assertTrue(meta_good.get("button_changed"))
            self.assertTrue(meta_good.get("subject_reliable"))
            self.assertEqual(meta_good.get("control_subject"), "Portable Widget")
            self.assertEqual(
                format_action_feedback(act_good, meta_good),
                "Last action result: Portable Widget button changed to Remove.",
            )
            browser.close()

    def test_4_tab_action_does_not_verify_recovery_from_repeated_action(self):
        ctrl = Controller(mode="full")
        img = solid_img(100)
        rep_act = {"action": "left_click", "coordinate": [938, 47]}
        lvl1, _ = ctrl.decide(20, [("repeated_action", "Action 'left_click' repeated 3 times in last 5 steps")], context={
            "action": rep_act, "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, REPLAN)
        self.assertIsNotNone(ctrl.pending_recovery)

        lvl2, _ = ctrl.decide(21, [], context={
            "action": {"action": "key", "keys": ["Tab"]}, "url": "https://shop.test/inventory",
            "before_url": "https://shop.test/inventory", "after_img": img, "diff_score": 0.002, "error": None,
            "action_meta": {"input_focused": False, "focus_changed": True},
        })
        self.assertEqual(lvl2, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "pending")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "MONITOR_RECOVERY_WINDOW")
        self.assertIsNotNone(ctrl.pending_recovery)
        self.assertEqual(ctrl.escalation, 2)

    def test_5_unrelated_button_toggle_and_sort_flip_do_not_verify_recovery(self):
        img_a, img_b = solid_img(100), solid_img(150)
        rep_act = {"action": "left_click", "coordinate": [938, 47]}

        ctrl1 = Controller(mode="full")
        ctrl1.decide(26, [("repeated_action", "Repeated 3 times")], context={
            "action": rep_act, "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img_a, "diff_score": 0.0, "error": None,
        })
        lvl_btn, _ = ctrl1.decide(27, [], context={
            "action": {"action": "left_click", "coordinate": [392, 624]},
            "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img_a, "diff_score": 0.03, "error": None,
            "action_meta": {"button_changed": True, "after_button_label": "Add to cart", "count_changed": True, "cart_count": "3"},
        })
        self.assertEqual(lvl_btn, CONTINUE)
        self.assertEqual(ctrl1.last_outcome["verification_status"], "pending")
        self.assertIsNotNone(ctrl1.pending_recovery)

        ctrl2 = Controller(mode="full")
        ctrl2.decide(40, [("repeated_action", "Repeated 3 times")], context={
            "action": rep_act, "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img_a, "diff_score": 0.0, "error": None,
        })
        lvl_sort, _ = ctrl2.decide(41, [], context={
            "action": {"action": "key", "keys": ["ArrowDown", "Enter"]},
            "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img_b, "diff_score": 11.4, "error": None,
            "action_meta": {"select_changed": True, "selected_option": "Price (high to low)"},
        })
        self.assertEqual(lvl_sort, CONTINUE)
        self.assertEqual(ctrl2.last_outcome["verification_status"], "pending")
        self.assertIsNotNone(ctrl2.pending_recovery)

    def test_6_two_consecutive_clean_non_repeating_actions_verify_recovery(self):
        ctrl = Controller(mode="full")
        img = solid_img(100)
        rep_act = {"action": "left_click", "coordinate": [938, 47]}
        ctrl.decide(20, [("repeated_action", "Repeated 3 times")], context={
            "action": rep_act, "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img, "diff_score": 0.0, "error": None,
        })

        ctrl.decide(21, [], context={
            "action": {"action": "key", "keys": ["Tab"]}, "url": "https://shop.test/inventory",
            "before_url": "https://shop.test/inventory", "after_img": img, "diff_score": 0.002, "error": None,
            "action_meta": {"focus_changed": True},
        })
        self.assertEqual(ctrl.last_outcome["verification_status"], "pending")

        lvl3, _ = ctrl.decide(22, [], context={
            "action": {"action": "scroll", "pixels": 600}, "url": "https://shop.test/inventory",
            "before_url": "https://shop.test/inventory", "after_img": solid_img(180), "diff_score": 80.0, "error": None,
        })
        self.assertEqual(lvl3, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")
        self.assertIsNone(ctrl.pending_recovery)
        self.assertEqual(ctrl.failed_strategies, set())

    def test_7_recurrence_of_original_pattern_within_window_resumes_escalation(self):
        ctrl = Controller(mode="full")
        img = solid_img(100)
        rep_act = {"action": "left_click", "coordinate": [938, 47]}

        lvl1, _ = ctrl.decide(34, [("repeated_action", "Repeated 3 times")], context={
            "action": rep_act, "url": "https://shop.test/inventory", "before_url": "https://shop.test/inventory",
            "after_img": img, "diff_score": 0.0, "error": None,
        })
        self.assertEqual(lvl1, REPLAN)

        lvl2, _ = ctrl.decide(35, [], context={
            "action": {"action": "key", "keys": ["Tab"]}, "url": "https://shop.test/inventory",
            "before_url": "https://shop.test/inventory", "after_img": img, "diff_score": 0.002, "error": None,
            "action_meta": {"focus_changed": True},
        })
        self.assertEqual(lvl2, CONTINUE)

        lvl3, _ = ctrl.decide(36, [], context={
            "action": {"action": "left_click", "coordinate": [935, 47]}, "url": "https://shop.test/inventory",
            "before_url": "https://shop.test/inventory", "after_img": img, "diff_score": 0.002, "error": None,
            "action_meta": {"select_focused": True, "field_label": "Sort"},
        })
        self.assertEqual(lvl3, RESTART)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "ESCALATE_REPLAN_TO_RESTART")
        self.assertIn("REPLAN", ctrl.failed_strategies)

    def test_8_modes_none_and_fixed_and_other_strategies_remain_compatible(self):
        c_none = Controller(mode="none")
        self.assertEqual(c_none.decide(1, [("repeated_action", "x")], context={"action": {"action": "left_click", "coordinate": [10, 10]}, "url": "https://a.com"})[0], CONTINUE)
        c_fixed = Controller(mode="fixed")
        lvl, _ = c_fixed.decide(1, [("repeated_action", "Repeated 3 times")], context={
            "action": {"action": "left_click", "coordinate": [10, 10]}, "url": "https://a.com", "after_img": solid_img(50), "diff_score": 0.0,
        })
        self.assertEqual(lvl, RETRY)
        c_full = Controller(mode="full")
        img1, img2 = solid_img(20), solid_img(150)
        self.assertEqual(c_full.decide(1, [("unchanged_screen", "diff=0")], context={"action": {"action": "left_click", "coordinate": [10, 10]}, "url": "https://a.com", "after_img": img1, "diff_score": 0.0})[0], RETRY)
        self.assertEqual(c_full.decide(2, [], context={"action": {"action": "scroll", "pixels": -400}, "url": "https://a.com", "after_img": img2, "diff_score": 90.0})[0], CONTINUE)
        self.assertEqual(c_full.last_outcome["verification_status"], "passed")

    def test_9_interaction_ledger_remains_bounded_across_long_runs(self):
        ledger = InteractionLedger(max_entries=10)
        for step in range(1, 60):
            ledger.record(
                step,
                {"action": "left_click", "coordinate": [300, 300]},
                {
                    "button_changed": True,
                    "control_kind": "button",
                    "control_subject": f"Item {step}",
                    "subject_reliable": True,
                    "before_button_label": "Add to cart",
                    "after_button_label": "Remove",
                },
            )
        self.assertEqual(len(ledger.entries), 10)
        summary = ledger.format_summary(limit=8)
        self.assertEqual(len(summary), 8)
        self.assertEqual(summary[-1], "- Item 59 button: Remove")
        self.assertNotIn("Item 1 button", "\n".join(summary))


class TestPhase51ProvenanceScrollSelectAndCleanup(unittest.TestCase):
    def test_retry_failed_visit_url_replan_then_dropdown_interaction_succeeds(self):
        ctrl = Controller(mode="full")
        img = solid_img(120)

        lvl1, _ = ctrl.decide(9, [("unchanged_screen", "Screen barely changed after left_click (diff=0.000)")], context={
            "action": {"action": "left_click", "coordinate": [974, 89]},
            "url": "https://shop.test/inventory.html",
            "before_url": "https://shop.test/inventory.html",
            "after_img": img,
            "diff_score": 0.0,
            "error": None,
        })
        self.assertEqual(lvl1, RETRY)

        lvl2, _ = ctrl.decide(10, [("unchanged_screen", "Screen barely changed after visit_url (diff=0.000)")], context={
            "action": {"action": "visit_url", "url": "https://shop.test/inventory.html?sort=price-asc"},
            "url": "https://shop.test/inventory.html?sort=price-asc",
            "before_url": "https://shop.test/inventory.html",
            "after_img": img,
            "diff_score": 0.0,
            "error": None,
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertEqual(ctrl.episode_origin["category"], "transient_delay")

        lvl3, _ = ctrl.decide(11, [], context={
            "action": {"action": "left_click", "coordinate": [914, 90]},
            "url": "https://shop.test/inventory.html?sort=price-asc",
            "before_url": "https://shop.test/inventory.html?sort=price-asc",
            "after_img": img,
            "diff_score": 0.0,
            "error": None,
            "action_meta": {"input_focused": False, "focus_changed": True, "select_focused": True, "field_label": "Sort products"},
        })
        self.assertEqual(lvl3, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")
        self.assertFalse(ctrl.restarted)

    def test_genuine_navigation_failure_still_escalates_correctly(self):
        ctrl = Controller(mode="full")
        img = solid_img(80)

        lvl1, _ = ctrl.decide(1, [("page_error", "HTTP 404 navigation error on https://shop.test/missing")], context={
            "action": {"action": "visit_url", "url": "https://shop.test/missing"},
            "url": "https://shop.test/missing",
            "before_url": "https://shop.test/",
            "after_img": img,
            "diff_score": 40.0,
            "error": None,
        })
        self.assertEqual(lvl1, RETRY)

        lvl2, _ = ctrl.decide(2, [("unchanged_screen", "Screen barely changed after visit_url (diff=0.000)")], context={
            "action": {"action": "visit_url", "url": "https://shop.test/missing"},
            "url": "https://shop.test/missing",
            "before_url": "https://shop.test/missing",
            "after_img": img,
            "diff_score": 0.0,
            "error": None,
        })
        self.assertEqual(lvl2, REPLAN)

        lvl3, _ = ctrl.decide(3, [], context={
            "action": {"action": "left_click", "coordinate": [200, 120]},
            "url": "https://shop.test/missing",
            "before_url": "https://shop.test/missing",
            "after_img": img,
            "diff_score": 0.0,
            "error": None,
            "action_meta": {"focus_changed": True},
        })
        self.assertEqual(lvl3, RESTART)
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")

    def test_scroll_offset_feedback_on_unsuccessful_top_click_and_no_hint_at_top(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0;height:2000px'>"
            "<header style='height:60px;background:#eee'>Header</header>"
            "<main style='padding:20px'>Content</main>"
            "</body></html>"
        )
        top_miss_act = {"action": "left_click", "coordinate": [950, 30]}
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")

            page.evaluate("() => { window.scrollTo(0, 0); window.__faraPrevActive = document.activeElement; window.__faraPreClick = {hadCtrl: false, hadBadgeCheck: false}; }")
            meta_top = _inspect_click_focus(page, top_miss_act)
            self.assertNotIn("scroll_y", meta_top)
            fb_top = format_action_feedback(top_miss_act, meta_top) or ""
            self.assertNotIn("scrolled down", fb_top.lower())

            page.evaluate("() => { window.scrollTo(0, 80); window.__faraPrevActive = document.activeElement; window.__faraPreClick = {hadCtrl: false, hadBadgeCheck: false}; }")
            page.mouse.click(950 * 1440 // 1000, 30 * 900 // 1000)
            meta_scrolled = _inspect_click_focus(page, top_miss_act)
            self.assertEqual(meta_scrolled.get("scroll_y"), 80)
            self.assertTrue(meta_scrolled.get("clicked_top_area"))
            meta_scrolled["scrolled_top_miss"] = True
            fb = format_action_feedback(top_miss_act, meta_scrolled)
            self.assertEqual(
                fb,
                "Last action result: The page is currently scrolled down. Top navigation controls may be outside the viewport. Scroll up to access them.",
            )
            browser.close()

    def test_keyboard_based_select_changes_recorded_in_ledger_and_prompt(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = (
            "<html><body style='margin:0'>"
            "<select id='sort' aria-label='Sort products' style='position:absolute;left:100px;top:60px;width:200px;height:32px'>"
            "  <option value='az'>Name (A to Z)</option>"
            "  <option value='za'>Name (Z to A)</option>"
            "  <option value='lohi'>Price (low to high)</option>"
            "</select>"
            "</body></html>"
        )
        data_url = "data:text/html," + quote(html)
        prompts = []
        sel_coord = [int(180 * 1000 / 1440), int(75 * 1000 / 900)]
        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {sel_coord}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["ArrowDown", "ArrowDown", "Enter"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}</tool_call>',
        ])

        def fake_ask_model(history, usage_out=None, **kwargs):
            txt = " ".join(c["text"] for c in history[-1]["content"] if c.get("type") == "text")
            prompts.append(txt)
            return next(replies)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", fake_ask_model), \
                     patch.object(agent, "START_URL", data_url):
                    agent.run("Sort products by Price (low to high)", mode="full", max_steps=6)
                run_dirs = list((Path(tmp) / "runs").iterdir())
                res = json.loads((run_dirs[0] / "result.json").read_text(encoding="utf-8"))
                records = [json.loads(ln) for ln in (run_dirs[0] / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        self.assertEqual(res["status"], "success")
        self.assertIn("Sort products dropdown selection changed to Price (low to high).", records[1]["last_action_feedback"])
        self.assertIn("Confirmed interaction state:\n- Sort products dropdown: Price (low to high)", prompts[2])
        self.assertTrue(prompts[2].endswith("Last action result: Sort products dropdown selection changed to Price (low to high)."))

    def test_stale_input_state_cleanup_after_navigation_preserves_valid_state(self):
        ledger = InteractionLedger()
        ledger.record(2, {"action": "type", "text": "standard_user"}, {"input_focused": True, "value_changed": True, "field_label": "Username"})
        ledger.record(3, {"action": "type", "text": "secret_sauce"}, {"input_focused": True, "value_changed": True, "field_label": "Password", "is_password": True})
        ledger.record(4, {"action": "key", "keys": ["ArrowDown"]}, {"select_changed": True, "field_label": "Sort products", "selected_option": "Price (low to high)"})

        ledger.on_navigation("https://shop.test/", "https://shop.test/")
        self.assertEqual(len(ledger.entries), 3)

        ledger.on_navigation("https://shop.test/", "https://shop.test/inventory.html")
        summary = ledger.format_summary()
        self.assertEqual(summary, ["- Sort products dropdown: Price (low to high)"])


class TestConsolidatedGuiRecoverySystem(unittest.TestCase):
    def test_1_click_whitespace_identifies_miss_and_nearby_visible_controls(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0'>"
            "<div style='width:900px;height:400px;position:relative'>"
            "  <button id='open-nav' style='position:absolute;left:500px;top:40px;width:140px;height:40px'>Open Summary</button>"
            "  <a href='/reports' style='position:absolute;left:680px;top:40px;width:140px;height:40px;display:inline-block'>View Reports</a>"
            "  <button id='unnamed-btn' style='position:absolute;left:500px;top:110px;width:40px;height:40px'></button>"
            "</div>"
            "</body></html>"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")
            miss_coord = [int(200 * 1000 / 1440), int(200 * 1000 / 900)]
            page.evaluate("() => { window.__faraPrevActive = document.activeElement; window.__faraPreClick = {hadCtrl: false, hadBadgeCheck: false}; }")
            page.mouse.click(200, 200)
            miss_act = {"action": "left_click", "coordinate": miss_coord}
            meta = _inspect_click_focus(page, miss_act)

            self.assertEqual(meta["hit_target"]["kind"], "whitespace")
            vis = meta.get("visible_controls", [])
            names = [c["name"] for c in vis]
            self.assertIn("Open Summary", names)
            self.assertIn("View Reports", names)
            unnamed = [c for c in vis if c["name"] == ""]
            self.assertTrue(len(unnamed) >= 1)

            fb = format_action_feedback(miss_act, meta)
            self.assertIn("non-interactive whitespace", fb)
            self.assertIn("Open Summary", fb)
            self.assertIn("unnamed button", fb)
            browser.close()

    def test_2_svg_click_inside_button_identifies_parent_button_control(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0'>"
            "<button id='inbox-btn' aria-label='Notifications' "
            "style='position:absolute;left:300px;top:60px;width:60px;height:60px;padding:10px'>"
            "  <svg width='40' height='40' viewBox='0 0 40 40'><circle cx='20' cy='20' r='16' fill='#333'/></svg>"
            "</button>"
            "</body></html>"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")
            cx, cy = 330, 90
            coord = [int(cx * 1000 / 1440), int(cy * 1000 / 900)]
            page.evaluate(
                "() => { window.__faraPrevActive = document.activeElement; window.__faraPreClick = {hadCtrl: false, hadBadgeCheck: false}; }"
            )
            page.mouse.click(cx, cy)
            act = {"action": "left_click", "coordinate": coord}
            meta = _inspect_click_focus(page, act)
            hit = meta.get("hit_target", {})
            self.assertEqual(hit.get("kind"), "interactive")
            self.assertEqual(hit.get("tag"), "button")
            self.assertIn(hit.get("raw_tag"), ("svg", "circle"))
            self.assertTrue(hit.get("via_ancestor"))
            self.assertEqual(hit.get("name"), "Notifications")
            self.assertTrue(hit.get("enabled"))
            self.assertEqual(len(hit.get("bbox", [])), 4)
            fb = format_action_feedback(act, meta)
            self.assertIn("button named 'Notifications'", fb)
            browser.close()

    def test_3_and_4_repeated_failed_clicks_prevent_same_coord_and_inject_controls_into_replan(self):
        ctrl = Controller(mode="full")
        img = solid_img(100)
        url = "https://portal.test/workspace"
        c1 = {"action": "left_click", "coordinate": [200, 120]}
        c2 = {"action": "left_click", "coordinate": [240, 150]}
        meta = {
            "hit_target": {"kind": "whitespace"},
            "visible_controls": [{"role": "button", "name": "Continue Workflow", "coord": [600, 300], "bbox": [550, 280, 650, 320], "sticky": False}],
        }

        lvl1, _ = ctrl.decide(1, [("unchanged_screen", "diff=0")], context={
            "action": c1, "url": url, "before_url": url, "after_img": img, "diff_score": 0.0, "action_meta": meta,
        })
        self.assertEqual(lvl1, RETRY)

        lvl2, _ = ctrl.decide(2, [("unchanged_screen", "diff=0")], context={
            "action": c2, "url": url, "before_url": url, "after_img": img, "diff_score": 0.0, "action_meta": meta,
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertTrue(ctrl.is_replan_banned_coord(c1, url))
        self.assertTrue(ctrl.is_replan_banned_coord(c2, url))
        self.assertFalse(ctrl.is_replan_banned_coord({"action": "left_click", "coordinate": [600, 300]}, url))

        # Step 3: another exploratory click at a new coord c3 ([310, 180]) also has diff=0 ->
        # does NOT escalate to RESTART merely for no visual change; refines REPLAN!
        c3 = {"action": "left_click", "coordinate": [310, 180]}
        lvl3, _ = ctrl.decide(3, [("unchanged_screen", "diff=0")], context={
            "action": c3, "url": url, "before_url": url, "after_img": img, "diff_score": 0.0, "action_meta": meta,
        })
        self.assertEqual(lvl3, REPLAN)
        self.assertFalse(ctrl.restarted)

        prompt = build_replan_prompt(
            "Complete the task.", [], ["step 3: unchanged_screen"],
            failure_category="transient_delay", failed_action=c3, action_meta=meta, failed_coords=ctrl.failed_coords,
        )
        override = build_replan_override(
            "Complete the task.", "Click Continue Workflow.", [], ["step 3: unchanged_screen"],
            failure_category="transient_delay", failed_action=c3, action_meta=meta, failed_coords=ctrl.failed_coords,
        )
        for txt in (prompt, override):
            self.assertIn("Continue Workflow", txt)
            self.assertIn("[600, 300]", txt)
            self.assertIn("[200, 120]", txt)
            self.assertIn("Do not repeat the same unsuccessful coordinate", txt)

    def test_5_and_6_offscreen_vs_visible_missed_and_sticky_controls(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        html = (
            "<html><body style='margin:0;height:2400px'>"
            "<div style='position:sticky;top:0;height:50px;background:#fff;z-index:10'>"
            "  <button id='sticky-nav' style='position:absolute;right:40px;top:8px;width:120px;height:34px'>Sticky Menu</button>"
            "</div>"
            "<div id='top-row' style='position:relative;height:80px'>"
            "  <button id='top-filter' style='position:absolute;left:40px;top:15px;width:120px;height:34px'>Top Filter</button>"
            "</div>"
            "<div style='height:1500px;position:relative'>"
            "  <button id='mid-action' style='position:absolute;left:220px;top:400px;width:130px;height:36px'>Middle Action</button>"
            "</div>"
            "<div style='height:200px;position:relative'>"
            "  <button id='bottom-action' style='width:140px;height:36px'>Footer Submit</button>"
            "</div>"
            "</body></html>"
        )
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.goto("data:text/html," + quote(html), wait_until="domcontentloaded")

            page.evaluate("() => { window.scrollTo(0, 350); window.__faraPrevActive = document.activeElement; window.__faraPreClick = {hadCtrl: false, hadBadgeCheck: false}; }")
            top_miss = {"action": "left_click", "coordinate": [60, 40]}
            meta = _inspect_click_focus(page, top_miss)

            sticky_items = [c for c in meta.get("visible_controls", []) if c.get("sticky")]
            self.assertEqual([c["name"] for c in sticky_items], ["Sticky Menu"])
            vis_names = [c["name"] for c in meta.get("visible_controls", [])]
            self.assertIn("Middle Action", vis_names)
            self.assertNotIn("Top Filter", vis_names)
            self.assertNotIn("Footer Submit", vis_names)

            off_dirs = {c["name"]: c["direction"] for c in meta.get("offscreen_controls", [])}
            self.assertEqual(off_dirs.get("Top Filter"), "above")
            self.assertEqual(off_dirs.get("Footer Submit"), "below")
            self.assertGreaterEqual(meta["offscreen_counts"]["above"], 1)
            self.assertGreaterEqual(meta["offscreen_counts"]["below"], 1)

            fb = format_action_feedback(top_miss, meta)
            self.assertIn("sticky button 'Sticky Menu'", fb)
            self.assertIn("above viewport", fb)
            self.assertIn("below viewport", fb)
            browser.close()

    def test_7_and_8_unrelated_changes_do_not_reset_while_relevant_progress_verifies(self):
        img_a, img_b = solid_img(100), solid_img(180)
        url = "https://portal.test/form"

        ctrl_type = Controller(mode="full")
        type_act = {"action": "type", "text": "alice"}
        lvl1, _ = ctrl_type.decide(1, [("unchanged_screen", "Typed text with no input element focused")], context={
            "action": type_act, "url": url, "before_url": url, "after_img": img_a, "diff_score": 0.0,
            "action_meta": {"input_focused": False, "value_changed": False},
        })
        self.assertEqual(lvl1, RETRY)
        lvl2, _ = ctrl_type.decide(2, [], context={
            "action": {"action": "key", "keys": ["Tab"]}, "url": url, "before_url": url,
            "after_img": img_a, "diff_score": 0.0, "action_meta": {"input_focused": False, "focus_changed": True},
        })
        self.assertEqual(lvl2, REPLAN)
        self.assertEqual(ctrl_type.last_outcome["verification_status"], "failed")

        ctrl_click = Controller(mode="full")
        ctrl_click.decide(1, [("unchanged_screen", "diff=0")], context={
            "action": {"action": "left_click", "coordinate": [50, 50]}, "url": url, "before_url": url,
            "after_img": img_a, "diff_score": 0.0, "action_meta": {"hit_target": {"kind": "whitespace"}},
        })
        lvl_tab, _ = ctrl_click.decide(2, [], context={
            "action": {"action": "key", "keys": ["Tab"]}, "url": url, "before_url": url,
            "after_img": img_a, "diff_score": 0.0, "action_meta": {"input_focused": False, "focus_changed": True},
        })
        self.assertEqual(lvl_tab, REPLAN)
        self.assertEqual(ctrl_click.last_outcome["verification_status"], "failed")

        ctrl_ok = Controller(mode="full")
        ctrl_ok.decide(1, [("unchanged_screen", "Typed text with no input element focused")], context={
            "action": type_act, "url": url, "before_url": url, "after_img": img_a, "diff_score": 0.0,
            "action_meta": {"input_focused": False, "value_changed": False},
        })
        lvl_pass, _ = ctrl_ok.decide(2, [], context={
            "action": type_act, "url": url, "before_url": url, "after_img": img_b, "diff_score": 5.0,
            "action_meta": {"input_focused": True, "value_changed": True, "field_label": "Email"},
        })
        self.assertEqual(lvl_pass, CONTINUE)
        self.assertEqual(ctrl_ok.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl_ok.last_outcome["escalation_decision"], "RESET_TO_CONTINUE")

    def test_9_task_termination_requires_destination_observation(self):
        ledger = InteractionLedger()
        ledger.record(2, {"action": "left_click", "coordinate": [300, 300]}, {
            "button_changed": True, "control_kind": "button", "control_subject": "Starter Plan",
            "subject_reliable": True, "before_button_label": "Select", "after_button_label": "Selected",
        })
        history_no_nav = [
            {"step": 1, "action": "visit_url", "url_changed": True, "diff_score": 90.0},
            {"step": 2, "action": "left_click", "url_changed": False, "diff_score": 0.03},
        ]
        ok1, reason1 = check_termination_readiness(
            task="Select the plan, open the summary page, and report the total.",
            answer="Starter Plan is selected.",
            current_url="https://app.test/plans",
            start_url="https://www.bing.com",
            state_history=history_no_nav,
            visited_urls=["https://www.bing.com", "https://app.test/plans"],
            ledger=ledger,
        )
        self.assertFalse(ok1)
        self.assertIn("final view/destination has not been opened", reason1)

        history_opened = history_no_nav + [{"step": 3, "action": "left_click", "url_changed": True, "diff_score": 45.0}]
        ok2, reason2 = check_termination_readiness(
            task="Select the plan, open the summary page, and report the total.",
            answer="Summary page shows Starter Plan selected.",
            current_url="https://app.test/summary",
            start_url="https://www.bing.com",
            state_history=history_opened,
            visited_urls=["https://www.bing.com", "https://app.test/plans", "https://app.test/summary"],
            ledger=ledger,
        )
        self.assertTrue(ok2)
        self.assertIsNone(reason2)

    def test_10_agent_blocks_premature_terminate_until_destination_observed(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        dest_url = "data:text/html," + quote("<html><body><h1>Summary Page</h1><p>Selected: Item A</p></body></html>")
        list_url = "data:text/html," + quote(
            "<html><body style='margin:0'>"
            "<article class='card'><h3>Item A</h3>"
            "<button id='sel' style='position:absolute;left:100px;top:120px;width:120px;height:36px' "
            "onclick=\"this.textContent='Selected'\">Select</button></article>"
            "<a id='go-summary' href='#summary' "
            "onclick=\"document.body.innerHTML='<div style=padding:40px;min-height:900px;background:#1e293b;color:#fff><h1>Summary Page</h1><p>Selected: Item A</p></div>'; return false;\" "
            "style='position:absolute;left:400px;top:20px;width:140px;height:36px;display:inline-block'>Open Summary</a>"
            "</body></html>"
        )
        prompts = []
        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(150 * 1000 / 1440), int(138 * 1000 / 900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Selected Item A."}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(470 * 1000 / 1440), int(38 * 1000 / 900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Opened Summary Page: Item A."}}\n</tool_call>',
        ])

        def fake_ask_model(history, usage_out=None, **kwargs):
            txt = " ".join(c["text"] for c in history[-1]["content"] if c.get("type") == "text")
            prompts.append(txt)
            return next(replies)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", fake_ask_model), \
                     patch.object(agent, "ask_text", lambda *a, **kw: "1. Open Summary."), \
                     patch.object(agent, "START_URL", list_url):
                    agent.run("Select Item A, open the summary page, and report its details.", mode="full", max_steps=8)
                run_dirs = list((Path(tmp) / "runs").iterdir())
                res = json.loads((run_dirs[0] / "result.json").read_text(encoding="utf-8"))
                records = [json.loads(ln) for ln in (run_dirs[0] / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        self.assertTrue(records[1]["blocked"])
        self.assertIn("destination", records[1]["block_reason"])
        self.assertEqual(records[2]["failure_flags"], [])
        self.assertEqual(res["status"], "success")
        self.assertIn("Summary Page", res["final_answer"])


class TestFixedRecoveryModeAndCli(unittest.TestCase):
    def test_fixed_mode_escalates_retry_replan_restart_stop_ignoring_category(self):
        img = solid_img(100)
        url = "https://shop.test/page"
        for flags, ctx_extra in (
            ([("invalid_action", "Ctrl+F")], {"action": {"action": "key", "keys": ["Control", "f"]}}),
            ([("repeated_action", "Repeated 3 times")], {"action": {"action": "left_click", "coordinate": [200, 200]}}),
            ([("action_error", "Target closed")], {"action": {"action": "visit_url", "url": "https://bad.test"}, "url": "chrome-error://chromewebdata/", "error": "Target closed"}),
            ([("unchanged_screen", "diff=0.0")], {"action": {"action": "left_click", "coordinate": [300, 300]}}),
        ):
            ctrl = Controller(mode="fixed")
            lvl1, hint1 = ctrl.decide(1, flags, context={"url": url, "after_img": img, "diff_score": 0.0, "error": None, **ctx_extra})
            self.assertEqual(lvl1, RETRY, f"Expected RETRY first in fixed mode for {flags}")
            self.assertIsNotNone(hint1)

            lvl2, _ = ctrl.decide(2, flags, context={"url": url, "after_img": img, "diff_score": 0.0, "error": None, **ctx_extra})
            self.assertEqual(lvl2, REPLAN)
            self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
            self.assertIn("RETRY", ctrl.failed_strategies)

            lvl3, _ = ctrl.decide(3, flags, context={"url": url, "after_img": img, "diff_score": 0.0, "error": None, **ctx_extra})
            self.assertEqual(lvl3, RESTART)
            self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
            self.assertTrue(ctrl.restarted)
            self.assertIn("REPLAN", ctrl.failed_strategies)

            lvl4, reason4 = ctrl.decide(4, flags, context={"url": url, "after_img": img, "diff_score": 0.0, "error": None, **ctx_extra})
            self.assertEqual(lvl4, STOP)
            self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
            self.assertIn("Restart already used", reason4)

    def test_fixed_mode_resets_sequence_on_verified_recovery_and_respects_restart_budget(self):
        ctrl = Controller(mode="fixed")
        img1, img2 = solid_img(40), solid_img(180)
        act_bad = {"action": "left_click", "coordinate": [200, 200]}

        # Episode 1: RETRY -> passes on visible scroll -> resets fixed sequence cleanly
        lvl1, _ = ctrl.decide(1, [("invalid_action", "Ctrl+F")], context={
            "action": {"action": "key", "keys": ["Control", "f"]}, "url": "https://a.com", "after_img": img1, "diff_score": 0.0,
        })
        self.assertEqual(lvl1, RETRY)
        lvl2, _ = ctrl.decide(2, [], context={
            "action": {"action": "visit_url", "url": "https://a.com/next"}, "url": "https://a.com/next", "after_img": img2, "diff_score": 90.0,
        })
        self.assertEqual(lvl2, CONTINUE)
        self.assertEqual(ctrl.last_outcome["verification_status"], "passed")
        self.assertEqual(ctrl.failed_strategies, set())

        # Episode 2: starts back at RETRY -> REPLAN -> RESTART (uses the 1 allowed restart)
        self.assertEqual(ctrl.decide(3, [("invalid_action", "Ctrl+T")], context={"action": {"action": "key", "keys": ["Control", "t"]}, "url": "https://a.com/next", "after_img": img1, "diff_score": 0.0})[0], RETRY)
        self.assertEqual(ctrl.decide(4, [("invalid_action", "Ctrl+T")], context={"action": {"action": "key", "keys": ["Control", "t"]}, "url": "https://a.com/next", "after_img": img1, "diff_score": 0.0})[0], REPLAN)
        self.assertEqual(ctrl.decide(5, [("invalid_action", "Ctrl+T")], context={"action": {"action": "key", "keys": ["Control", "t"]}, "url": "https://a.com/next", "after_img": img1, "diff_score": 0.0})[0], RESTART)
        ctrl.update_pending_after_restart("https://www.bing.com", img1)

        # Post-restart verification succeeds
        self.assertEqual(ctrl.decide(6, [], context={"action": {"action": "visit_url", "url": "https://a.com"}, "url": "https://a.com", "after_img": img2, "diff_score": 90.0})[0], CONTINUE)
        self.assertTrue(ctrl.restarted)

        # Episode 3 after restart is spent: fixed sequence is RETRY -> REPLAN -> STOP (no second RESTART)
        self.assertEqual(ctrl.decide(7, [("unchanged_screen", "diff=0")], context={"action": act_bad, "url": "https://a.com", "after_img": img1, "diff_score": 0.0})[0], RETRY)
        self.assertEqual(ctrl.decide(8, [("unchanged_screen", "diff=0")], context={"action": act_bad, "url": "https://a.com", "after_img": img1, "diff_score": 0.0})[0], REPLAN)
        self.assertEqual(ctrl.decide(9, [("unchanged_screen", "diff=0")], context={"action": act_bad, "url": "https://a.com", "after_img": img1, "diff_score": 0.0})[0], STOP)

    def test_fixed_mode_full_run_compatibility_and_none_mode_disabled(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html_url = "data:text/html," + quote("<html><body><button id='b' style='width:120px;height:40px'>Go</button></body></html>")
        replies_fixed = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "t"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "w"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
        ])
        replies_none = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
        ])

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies_fixed)), \
                     patch.object(agent, "ask_text", lambda *a, **kw: "1. Try another way."), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Test fixed escalation", mode="fixed", max_steps=6)
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies_none)), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Test none mode", mode="none", max_steps=6)
                run_dirs = sorted((Path(tmp) / "runs").iterdir())
                fixed_rec = [json.loads(ln) for ln in (run_dirs[0] / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
                none_rec = [json.loads(ln) for ln in (run_dirs[-1] / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
                if fixed_rec[0]["mode"] == "none":
                    fixed_rec, none_rec = none_rec, fixed_rec
            finally:
                os.chdir(old_cwd)

        self.assertEqual([r["recovery_strategy"] for r in fixed_rec], ["RETRY", "REPLAN", "RESTART", "STOP"])
        self.assertIsNone(none_rec[0]["recovery_strategy"])
        self.assertEqual(none_rec[0]["controller_level"], CONTINUE)

    def test_full_adaptive_mode_unchanged_versus_fixed_mode(self):
        img = solid_img(100)
        act_invalid = {"action": "key", "keys": ["Control", "f"]}
        c_full = Controller(mode="full")
        c_fixed = Controller(mode="fixed")
        self.assertEqual(c_full.decide(1, [("invalid_action", "Ctrl+F")], context={"action": act_invalid, "url": "https://a.com", "after_img": img, "diff_score": 0.0})[0], REPLAN)
        self.assertEqual(c_fixed.decide(1, [("invalid_action", "Ctrl+F")], context={"action": act_invalid, "url": "https://a.com", "after_img": img, "diff_score": 0.0})[0], RETRY)

    def test_fair_mode_comparison_passive_feedback_parity_and_recovery_divergence(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0;height:2000px;font-family:sans-serif">
          <input id="u" aria-label="Username" type="text" style="position:absolute;left:40px;top:30px;width:240px;height:40px" />
          <select id="s" aria-label="Sort products" style="position:absolute;left:40px;top:90px;width:240px;height:40px">
            <option value="az">Name (A to Z)</option>
            <option value="lohi">Price (low to high)</option>
          </select>
          <div class="product-card" style="position:absolute;left:40px;top:150px">
            <h3 style="margin:0 0 8px 0">Sauce Labs Onesie</h3>
            <button id="add" style="width:160px;height:40px" onclick="this.textContent='Remove';document.getElementById('badge').textContent='1'">Add to cart</button>
          </div>
          <span class="shopping_cart_badge" id="badge" aria-label="cart" style="position:absolute;left:400px;top:30px"></span>
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        def make_replies():
            return iter([
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [111, 56]}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [111, 122]}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["ArrowDown", "Enter"]}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [83, 228]}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "pixels": -300}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
                '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
            ])

        def user_texts(hist):
            texts = []
            for m in hist:
                if m.get("role") != "user":
                    continue
                c = m.get("content")
                if isinstance(c, list):
                    texts.append("\n".join(str(x.get("text", "")) for x in c if x.get("type") == "text"))
                else:
                    texts.append(str(c or ""))
            return texts

        observed_prompts = {}
        observed_records = {}
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                for m in ("none", "fixed", "full"):
                    replies = make_replies()
                    captured = []

                    def fake_ask(history, *a, _cap=captured, _rep=replies, **kw):
                        _cap.append(user_texts(history))
                        return next(_rep)

                    with patch.object(agent, "sync_playwright", HeadlessPW), \
                         patch.object(agent, "ask_model", fake_ask), \
                         patch.object(agent, "ask_text", lambda *a, **kw: "1. Click the target directly."), \
                         patch.object(agent, "START_URL", html_url):
                        agent.run("Check passive observations cleanly", mode=m, max_steps=10)

                    observed_prompts[m] = captured
                    latest = sorted((Path(tmp) / "runs").iterdir())[-1]
                    observed_records[m] = [
                        json.loads(ln) for ln in (latest / "steps.jsonl").read_text(encoding="utf-8").splitlines()
                    ]
                    # Prevent same-second run directory timestamp collisions between fast consecutive runs.
                    if m != "full":
                        import time
                        time.sleep(1.1)
            finally:
                os.chdir(old_cwd)

        # Normal steps 1..6 must emit identical passive feedback, scroll stats, and VLM user prompts across all 3 modes.
        for idx in range(6):
            for m in ("none", "fixed"):
                self.assertEqual(
                    observed_records[m][idx].get("last_action_feedback"),
                    observed_records["full"][idx].get("last_action_feedback"),
                    f"Mismatch in last_action_feedback at step {idx+1} for mode={m}",
                )
            self.assertEqual(observed_prompts["none"][idx + 1], observed_prompts["full"][idx + 1])
            self.assertEqual(observed_prompts["fixed"][idx + 1], observed_prompts["full"][idx + 1])

        fb_none = [r.get("last_action_feedback", "") for r in observed_records["none"][:6]]
        self.assertIn("Username input is focused", fb_none[0])
        self.assertIn("Username field now contains the entered text", fb_none[1])
        self.assertIn("Sort products dropdown is focused", fb_none[2])
        self.assertIn("Sort products dropdown selection changed", fb_none[3])
        self.assertIn("Sauce Labs Onesie button changed to Remove. Cart count is 1.", fb_none[4])

        # Scroll step 6 records identical scroll progress metadata across all modes.
        for m in ("none", "fixed", "full"):
            srec = observed_records[m][5]
            self.assertTrue(srec["scroll_moved"])
            self.assertGreater(srec["scroll_delta"], 0)
            self.assertIsNotNone(srec["scroll_before"])
            self.assertIsNotNone(srec["scroll_after"])
            self.assertIsNotNone(srec["at_scroll_edge"])

        # Ledger confirmed interaction state reaches prompts equally in all modes before Ctrl+F.
        self.assertIn("Confirmed interaction state:", observed_prompts["none"][6][-1])
        self.assertEqual(observed_prompts["none"][6][-1], observed_prompts["full"][6][-1])

        # Step 7 (Ctrl+F failure): only recovery interventions diverge across modes.
        self.assertFalse(observed_records["none"][6]["blocked"])
        self.assertEqual(observed_records["none"][6]["controller_level"], CONTINUE)
        self.assertIsNone(observed_records["none"][6]["recovery_strategy"])

        self.assertTrue(observed_records["fixed"][6]["blocked"])
        self.assertEqual(observed_records["fixed"][6]["recovery_strategy"], "RETRY")

        self.assertTrue(observed_records["full"][6]["blocked"])
        self.assertEqual(observed_records["full"][6]["recovery_strategy"], "REPLAN")


class TestDeterministicFailureInjection(unittest.TestCase):
    def test_fault_injection_disabled_by_default_and_cli_configurable(self):
        import agent

        parser = agent.build_arg_parser()
        ns_default = parser.parse_args(["Check page"])
        self.assertIsNone(ns_default.inject_fault)

        ns_custom = parser.parse_args(["--inject-fault", '{"step":2,"kind":"noop"}', "Check page"])
        self.assertEqual(ns_custom.inject_fault, '{"step":2,"kind":"noop"}')

        fi_disabled = agent.FaultInjector(None)
        self.assertFalse(fi_disabled.enabled)
        self.assertIsNone(fi_disabled.match_and_consume(1, {"action": "left_click", "coordinate": [10, 10]}))

        with self.assertRaises(ValueError):
            agent.FaultInjector({"step": 1, "kind": "unknown_kind"})

    def test_identical_injected_error_diverges_across_none_fixed_full_and_logs_all_fields(self):
        import json
        import os
        import tempfile
        import time
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0">
          <input id="u" aria-label="Username" type="text" style="position:absolute;left:40px;top:30px;width:240px;height:40px" />
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        fault_cfg = {"step": 2, "action": "type", "kind": "error", "error": "Target closed during typing"}
        results = {}
        steps_by_mode = {}

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                for m in ("none", "fixed", "full"):
                    step_idx = {"n": 0}

                    def fake_ask(history, *a, _idx=step_idx, **kw):
                        _idx["n"] += 1
                        c = history[-1].get("content")
                        txt = " ".join(str(x.get("text", "")) for x in c if x.get("type") == "text") if isinstance(c, list) else str(c or "")
                        if _idx["n"] == 1:
                            return '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [111, 56]}}\n</tool_call>'
                        if _idx["n"] == 2:
                            return '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>'
                        if "FRESH BROWSER SESSION (RESTARTED):" in txt:
                            return '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [111, 56]}}\n</tool_call>'
                        if "Username input is focused" in txt:
                            return '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>'
                        if _idx["n"] == 3:
                            return '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>'
                        return '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Completed after handling fault"}}\n</tool_call>'

                    with patch.object(agent, "sync_playwright", HeadlessPW), \
                         patch.object(agent, "ask_model", fake_ask), \
                         patch.object(agent, "ask_text", lambda *a, **kw: "1. Focus input and retry."), \
                         patch.object(agent, "START_URL", html_url):
                        agent.run("Type username cleanly", mode=m, max_steps=7, fault_config=fault_cfg)

                    latest = sorted((Path(tmp) / "runs").iterdir())[-1]
                    results[m] = json.loads((latest / "result.json").read_text(encoding="utf-8"))
                    steps_by_mode[m] = [
                        json.loads(ln) for ln in (latest / "steps.jsonl").read_text(encoding="utf-8").splitlines()
                    ]
                    if m != "full":
                        time.sleep(1.1)
            finally:
                os.chdir(old_cwd)

        expected_action = {"action": "type", "text": "alice"}
        for m in ("none", "fixed", "full"):
            step2 = steps_by_mode[m][1]
            self.assertEqual(step2["action"], expected_action)
            self.assertEqual(step2["error"], "Target closed during typing")
            self.assertEqual(
                step2["injected_failure"],
                {
                    "step": 2,
                    "kind": "error",
                    "action": expected_action,
                    "error": "Target closed during typing",
                },
            )
            self.assertIsNone(steps_by_mode[m][0]["injected_failure"])
            self.assertEqual(len(results[m]["injected_failures"]), 1)
            self.assertEqual(results[m]["injected_failures"][0]["step"], 2)
            self.assertEqual(results[m]["injected_failures"][0]["action"], expected_action)
            self.assertEqual(results[m]["status"], "success")
            self.assertEqual(results[m]["final_answer"], "Completed after handling fault")

        # Mode none: does not detect/recover; fixed: starts with RETRY; full: jumps straight to RESTART for lost_state.
        self.assertEqual(steps_by_mode["none"][1]["failure_flags"], [])
        self.assertEqual(steps_by_mode["none"][1]["controller_level"], CONTINUE)
        self.assertIsNone(steps_by_mode["none"][1]["recovery_strategy"])

        self.assertEqual(steps_by_mode["fixed"][1]["failure_flags"], ["action_error", "unchanged_screen"])
        self.assertEqual(steps_by_mode["fixed"][1]["failure_category"], "lost_state")
        self.assertEqual(steps_by_mode["fixed"][1]["recovery_strategy"], "RETRY")
        self.assertEqual(results["fixed"]["restarts"], 0)

        self.assertEqual(steps_by_mode["full"][1]["failure_flags"], ["action_error", "unchanged_screen"])
        self.assertEqual(steps_by_mode["full"][1]["failure_category"], "lost_state")
        self.assertEqual(steps_by_mode["full"][1]["recovery_strategy"], "RESTART")
        self.assertEqual(results["full"]["restarts"], 1)

    def test_noop_fault_injection_suppresses_real_click_identically_across_modes(self):
        import json
        import os
        import tempfile
        import time
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0">
          <input id="u" aria-label="Username" type="text" style="position:absolute;left:40px;top:30px;width:240px;height:40px" />
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        fault_cfg = {"step": 1, "action": "left_click", "kind": "noop"}
        steps_by_mode = {}
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                for m in ("none", "fixed", "full"):
                    replies = iter([
                        '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [111, 56]}}\n</tool_call>',
                        '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [111, 56]}}\n</tool_call>',
                        '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
                    ])
                    with patch.object(agent, "sync_playwright", HeadlessPW), \
                         patch.object(agent, "ask_model", lambda *a, _r=replies, **kw: next(_r)), \
                         patch.object(agent, "START_URL", html_url):
                        agent.run("Focus input", mode=m, max_steps=5, fault_config=fault_cfg)
                    latest = sorted((Path(tmp) / "runs").iterdir())[-1]
                    steps_by_mode[m] = [
                        json.loads(ln) for ln in (latest / "steps.jsonl").read_text(encoding="utf-8").splitlines()
                    ]
                    if m != "full":
                        time.sleep(1.1)
            finally:
                os.chdir(old_cwd)

        # In step 1, real click was suppressed in all modes (diff=0.0, no focus gained); step 2 real click succeeds.
        for m in ("none", "fixed", "full"):
            self.assertEqual(steps_by_mode[m][0]["injected_failure"]["kind"], "noop")
            self.assertEqual(steps_by_mode[m][0]["diff_score"], 0.0)
            self.assertIn("Username input is focused", steps_by_mode[m][1]["last_action_feedback"])
        self.assertIsNone(steps_by_mode["none"][0]["recovery_strategy"])
        self.assertEqual(steps_by_mode["fixed"][0]["recovery_strategy"], "RETRY")
        self.assertEqual(steps_by_mode["full"][0]["recovery_strategy"], "RETRY")

    def test_fixed_mode_context_and_no_context_consistency(self):
        # Legacy 2-arg no-context calls in fixed mode must also escalate RETRY -> REPLAN -> RESTART -> STOP.
        flags = [("invalid_action", "Ctrl+F")]
        fixed_no_ctx = Controller(mode="fixed")
        self.assertEqual(fixed_no_ctx.decide(1, flags)[0], RETRY)
        self.assertEqual(fixed_no_ctx.decide(2, flags)[0], REPLAN)
        self.assertEqual(fixed_no_ctx.decide(3, flags)[0], RESTART)
        self.assertIsNotNone(fixed_no_ctx.pending_recovery)
        self.assertEqual(fixed_no_ctx.decide(4, flags)[0], STOP)

        # Clean recovery window without context resets fixed sequence back to RETRY while keeping restarted=True.
        fixed_recover_no_ctx = Controller(mode="fixed")
        self.assertEqual(fixed_recover_no_ctx.decide(1, flags)[0], RETRY)
        self.assertEqual(fixed_recover_no_ctx.decide(2, flags)[0], REPLAN)
        self.assertEqual(fixed_recover_no_ctx.decide(3, flags)[0], RESTART)
        for s in (4, 5, 6):
            self.assertEqual(fixed_recover_no_ctx.decide(s, [])[0], CONTINUE)
        self.assertEqual(fixed_recover_no_ctx.decide(7, flags)[0], RETRY)
        self.assertEqual(fixed_recover_no_ctx.decide(8, flags)[0], REPLAN)
        self.assertEqual(fixed_recover_no_ctx.decide(9, flags)[0], STOP)

        # Context-bearing calls in fixed mode verify each attempt and reset immediately after passed verification.
        img1, img2 = solid_img(40), solid_img(180)
        fixed_ctx = Controller(mode="fixed")
        self.assertEqual(fixed_ctx.decide(1, flags, context={"action": {"action": "key", "keys": ["Control", "f"]}, "url": "https://a.com", "after_img": img1, "diff_score": 0.0})[0], RETRY)
        self.assertEqual(fixed_ctx.decide(2, [], context={"action": {"action": "visit_url", "url": "https://b.com"}, "url": "https://b.com", "after_img": img2, "diff_score": 90.0})[0], CONTINUE)
        self.assertEqual(fixed_ctx.decide(3, flags, context={"action": {"action": "key", "keys": ["Control", "f"]}, "url": "https://b.com", "after_img": img2, "diff_score": 0.0})[0], RETRY)

        # Full mode legacy 2-arg behavior stays intact.
        full_no_ctx = Controller(mode="full")
        unchanged = [("unchanged_screen", "No visual change")]
        self.assertEqual(full_no_ctx.decide(1, unchanged)[0], RETRY)
        self.assertEqual(full_no_ctx.decide(2, unchanged)[0], REPLAN)
        self.assertEqual(full_no_ctx.decide(3, unchanged)[0], RESTART)
        self.assertEqual(full_no_ctx.decide(4, unchanged)[0], RETRY)

    def test_cli_accepts_none_fixed_full_and_rejects_retry(self):
        import io
        from contextlib import redirect_stderr
        import agent

        parser = agent.build_arg_parser()
        for valid_mode in ("none", "fixed", "full"):
            ns = parser.parse_args(["--mode", valid_mode, "Check page"])
            self.assertEqual(ns.mode, valid_mode)
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                parser.parse_args(["--mode", "retry", "Check page"])
            self.assertNotEqual(cm.exception.code, 0)


class TestRepeatedKeyProgressAndTerminationState(unittest.TestCase):
    def test_repeated_key_with_visual_or_select_progress_not_flagged_as_repeated_action(self):
        mon = Monitor()
        url = "https://shop.test/inventory"
        imgs = [solid_img(v) for v in (20, 80, 140, 200)]
        arrow_down = {"action": "key", "keys": ["ArrowDown"]}
        click_dd = {"action": "left_click", "coordinate": [900, 50]}

        flags1, _ = mon.check(11, 50, arrow_down, url, imgs[0], imgs[1], before_url=url, action_meta={})
        self.assertEqual(flags1, [])
        flags2, _ = mon.check(12, 50, arrow_down, url, imgs[1], imgs[2], before_url=url, action_meta={})
        self.assertEqual(flags2, [])
        mon.check(13, 50, click_dd, url, imgs[2], imgs[2], before_url=url, action_meta={"select_focused": True})
        flags4, diff4 = mon.check(14, 50, arrow_down, url, imgs[2], imgs[3], before_url=url, action_meta={})
        self.assertGreater(diff4, 1.5)
        self.assertNotIn("repeated_action", [f for f, _ in flags4])

        # Also verify explicit select_changed / focus_changed exempts repeated key presses.
        mon_sel = Monitor()
        for step in range(1, 5):
            fl, _ = mon_sel.check(
                step, 50, {"action": "key", "keys": ["Tab"]}, url, imgs[0], imgs[0],
                before_url=url, action_meta={"focus_changed": True, "input_focused": True},
            )
            self.assertNotIn("repeated_action", [f for f, _ in fl])

    def test_genuine_repeated_key_loop_still_triggers_repeated_action(self):
        url = "https://shop.test/inventory"
        img_same = solid_img(60)
        arrow_down = {"action": "key", "keys": ["ArrowDown"]}

        # Case A: Stuck at boundary with unchanged screen and no focus/select progress.
        mon_stuck = Monitor()
        flags = []
        for step in range(1, 4):
            flags, _ = mon_stuck.check(step, 50, arrow_down, url, img_same, img_same, before_url=url, action_meta={})
        self.assertIn("unchanged_screen", [f for f, _ in flags])
        self.assertIn("repeated_action", [f for f, _ in flags])

        # Case B: Wrapping/oscillating back onto an already-seen screen thumbnail.
        mon_wrap = Monitor()
        img_a, img_b = solid_img(30), solid_img(150)
        mon_wrap.check(1, 50, arrow_down, url, img_a, img_b, before_url=url, action_meta={})
        mon_wrap.check(2, 50, arrow_down, url, img_b, img_a, before_url=url, action_meta={})
        flags_wrap, _ = mon_wrap.check(3, 50, arrow_down, url, img_a, img_b, before_url=url, action_meta={})
        self.assertIn("repeated_action", [f for f, _ in flags_wrap])

    def test_termination_readiness_rejects_contradictory_browser_state_and_accepts_verified_state(self):
        ledger = InteractionLedger()
        ledger.record(5, {"action": "left_click", "coordinate": [100, 200]}, {
            "button_changed": True, "control_subject": "Alpha Widget", "after_button_label": "Remove", "subject_reliable": True,
        })
        history = [{"step": 5, "action": "left_click", "url_changed": False, "diff_score": 0.03},
                   {"step": 6, "action": "left_click", "url_changed": True, "diff_score": 45.0}]
        visited = ["https://www.bing.com", "https://shop.test/items", "https://shop.test/basket"]
        task = "Open https://shop.test/items, add the two cheapest products to the basket, open the basket, and report their names and prices."
        answer_two = "Report:\n- Alpha Widget — $5.00\n- Beta Gadget — $7.00"

        # 5 items in actual DOM vs 2 requested -> must fail cleanly.
        ok_bad_cnt, reason_cnt = check_termination_readiness(
            task=task, answer=answer_two, current_url="https://shop.test/basket", start_url="https://www.bing.com",
            state_history=history, visited_urls=visited, ledger=ledger,
            page_state={
                "badge_count": 5,
                "remove_button_count": 5,
                "displayed_item_count": 5,
                "page_text": "Your Basket Alpha Widget $5.00 Remove Beta Gadget $7.00 Remove Gamma Tool $10.00 Remove",
            },
        )
        self.assertFalse(ok_bad_cnt)
        self.assertIn("5 item(s)", reason_cnt)

        # Claiming an unconfirmed item title absent from destination page_text -> must fail cleanly.
        ok_missing_title, reason_title = check_termination_readiness(
            task=task, answer=answer_two, current_url="https://shop.test/basket", start_url="https://www.bing.com",
            state_history=history, visited_urls=visited, ledger=ledger,
            page_state={
                "badge_count": 2,
                "remove_button_count": 2,
                "displayed_item_count": 2,
                "page_text": "Your Basket Alpha Widget $5.00 Remove Delta Cable $12.00 Remove",
            },
        )
        self.assertFalse(ok_missing_title)
        self.assertIn("Beta Gadget", reason_title)

        # Exact match (badge=2, remove_buttons=2, displayed=2, both titles present) -> must pass.
        ok_good, reason_good = check_termination_readiness(
            task=task, answer=answer_two, current_url="https://shop.test/basket", start_url="https://www.bing.com",
            state_history=history, visited_urls=visited, ledger=ledger,
            page_state={
                "badge_count": 2,
                "remove_button_count": 2,
                "displayed_item_count": 2,
                "page_text": "Your Basket Alpha Widget $5.00 Remove Beta Gadget $7.00 Remove",
            },
        )
        self.assertTrue(ok_good)
        self.assertIsNone(reason_good)

    def test_agent_blocks_false_termination_and_completes_only_after_removing_extra_item(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0;font-family:sans-serif">
          <div id="hdr" style="height:50px">
            <button id="basket-btn" style="position:absolute;left:1200px;top:10px;width:160px;height:36px" onclick="showBasket()">
              Basket <span class="badge" id="badge">0</span>
            </button>
          </div>
          <div id="catalog">
            <article class="card" style="position:absolute;left:40px;top:80px"><h3>Alpha Item</h3>
              <button style="width:140px;height:36px" onclick="toggleItem('Alpha Item', this)">Add to cart</button></article>
            <article class="card" style="position:absolute;left:40px;top:170px"><h3>Beta Item</h3>
              <button style="width:140px;height:36px" onclick="toggleItem('Beta Item', this)">Add to cart</button></article>
            <article class="card" style="position:absolute;left:40px;top:260px"><h3>Gamma Item</h3>
              <button style="width:140px;height:36px" onclick="toggleItem('Gamma Item', this)">Add to cart</button></article>
          </div>
          <div id="basket" style="display:none;padding:60px 40px;min-height:900px;background:#1e293b;color:#fff"></div>
          <script>
            window.basket = [];
            function updateBadge() { document.getElementById('badge').textContent = String(window.basket.length); }
            function toggleItem(name, btn) {
              const idx = window.basket.indexOf(name);
              if (idx >= 0) { window.basket.splice(idx, 1); btn.textContent = 'Add to cart'; }
              else { window.basket.push(name); btn.textContent = 'Remove'; }
              updateBadge();
            }
            function showBasket() {
              document.getElementById('catalog').style.display = 'none';
              const b = document.getElementById('basket');
              b.style.display = 'block';
              b.innerHTML = '<h2>Basket</h2>' + window.basket.map((n, i) =>
                `<div class="basket-item" style="margin:12px 0"><span>${n}</span> ` +
                `<button id="rem-${i}" style="position:absolute;left:300px;top:${80 + i*60}px;width:120px;height:36px" onclick="removeAt('${n}')">Remove</button></div>`
              ).join('');
            }
            function removeAt(name) {
              window.basket = window.basket.filter(x => x !== name);
              updateBadge();
              showBasket();
            }
          </script>
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(142*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(232*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(322*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(1280*1000/1440), int(28*1000/900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Selected two items:\\n- Alpha Item\\n- Beta Item"}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(360*1000/1440), int(218*1000/900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Verified two items in the basket:\\n- Alpha Item\\n- Beta Item"}}\n</tool_call>',
        ])

        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies)), \
                     patch.object(agent, "ask_text", lambda *a, **kw: "1. Remove the extra unintended item from the basket."), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run(
                        "Add the two cheapest items to the basket, open the basket, and report them.",
                        mode="full",
                        max_steps=10,
                    )
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                res = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        # Step 5 attempted premature/false terminate with 3 items in basket -> blocked cleanly.
        self.assertTrue(records[4]["blocked"])
        self.assertIn("3 item(s)", records[4]["block_reason"])
        # Step 6 removed the 3rd item (badge 3 -> 2), step 7 terminate succeeded cleanly.
        self.assertEqual(res["status"], "success")
        self.assertIn("Alpha Item", res["final_answer"])

        # Also ensure persistent contradictory terminate after max rejection budget cannot report status='success'.
        replies_fail = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(142*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(232*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(322*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(1280*1000/1440), int(28*1000/900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Selected:\\n- Alpha Item\\n- Beta Item"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Selected:\\n- Alpha Item\\n- Beta Item"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Selected:\\n- Alpha Item\\n- Beta Item"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies_fail)), \
                     patch.object(agent, "ask_text", lambda *a, **kw: "1. Remove the extra item."), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run(
                        "Add the two cheapest items to the basket, open the basket, and report them.",
                        mode="full",
                        max_steps=10,
                    )
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                res_fail = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
                fail_recs = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)
        self.assertTrue(fail_recs[4]["blocked"])
        self.assertIn("3 item(s)", fail_recs[4]["block_reason"])
        self.assertEqual(res_fail["status"], "incomplete")
        self.assertIn("contradicts the requested 2", res_fail["reason"])


class TestComprehensiveAuditFixes(unittest.TestCase):
    def test_01_click_miss_blocks_chained_and_single_unfocused_type(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0">
          <input id="u" aria-label="Username" type="text" style="position:absolute;left:200px;top:200px;width:220px;height:36px" />
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        replies = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [20, 20]}}\n</tool_call>\n'
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "left_click", "coordinate": [215, 242]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "alice"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies)), \
                     patch.object(agent, "ask_text", lambda *a, **kw: "1. Click inside Username first."), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Type alice into Username", mode="full", max_steps=8)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        # Step 1: missed click broke chain before running type.
        self.assertEqual(len(records[0]["actions"]), 1)
        self.assertEqual(records[0]["actions"][0]["action"], "left_click")
        self.assertIn("whitespace", records[0]["last_action_feedback"])
        # Step 2: standalone unfocused type did not blindly send keys and surfaced visible controls.
        self.assertIn("did not execute", records[1]["last_action_feedback"])
        self.assertIn("Username", records[1]["last_action_feedback"])
        # Step 4: after focus established, typing succeeded cleanly.
        self.assertIn("Username field now contains the entered text", records[3]["last_action_feedback"])

    def test_02_checkbox_and_radio_toggles_tracked_without_false_unchanged_screen(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0;font-family:sans-serif">
          <label style="position:absolute;left:40px;top:40px">
            <input id="cb1" type="checkbox" aria-label="Accept Terms" /> Accept Terms
          </label>
          <label style="position:absolute;left:40px;top:100px">
            <input id="r1" type="radio" name="plan" value="pro" aria-label="Pro Plan" /> Pro Plan
          </label>
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(46*1000/1440), int(46*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(46*1000/1440), int(106*1000/900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Toggled"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies)), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Toggle checkbox and radio", mode="full", max_steps=6)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        self.assertEqual(records[0]["failure_flags"], [])
        self.assertEqual(records[0]["controller_level"], CONTINUE)
        self.assertIn("Accept Terms checkbox changed to Checked", records[0]["last_action_feedback"])
        self.assertEqual(records[1]["failure_flags"], [])
        self.assertIn("Pro Plan radio button changed to Checked", records[1]["last_action_feedback"])

    def test_03_custom_dropdown_combobox_state_and_existing_text_feedback(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0;font-family:sans-serif">
          <div id="dd" role="combobox" tabindex="0" aria-label="State Filter" aria-expanded="false" aria-controls="dd-list"
               style="position:absolute;left:40px;top:40px;width:200px;height:36px;border:1px solid #888;line-height:36px;padding:0 8px"
               onclick="const l=document.getElementById('dd-list');const open=this.getAttribute('aria-expanded')==='true';this.setAttribute('aria-expanded',String(!open));l.style.display=open?'none':'block';">California</div>
          <ul id="dd-list" role="listbox" style="display:none;position:absolute;left:40px;top:80px;width:200px;list-style:none;padding:0;margin:0">
            <li role="option" style="padding:4px 8px">Nevada</li>
            <li role="option" style="padding:4px 8px">Oregon</li>
          </ul>
          <input id="city" aria-label="City" value="OldCity" type="text" style="position:absolute;left:40px;top:200px;width:200px;height:36px" />
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(120*1000/1440), int(58*1000/900)]}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(120*1000/1440), int(218*1000/900)]}}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "a"]}}\n</tool_call>\n'
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "type", "text": "Reno"}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Updated"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies)), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Open custom combobox and replace City", mode="full", max_steps=6)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        # Custom combobox reports expanded state and visible options without unchanged_screen failure.
        self.assertEqual(records[0]["failure_flags"], [])
        self.assertIn("State Filter combobox is focused (expanded)", records[0]["last_action_feedback"])
        self.assertIn("Nevada", records[0]["last_action_feedback"])
        self.assertIn("Oregon", records[0]["last_action_feedback"])
        # Pre-filled text field warns about existing text and replacement shortcut.
        self.assertIn("already contains 'OldCity'", records[1]["last_action_feedback"])
        self.assertIn("Control", records[1]["last_action_feedback"])
        # Chained Ctrl+A + type preserves metadata & feedback cleanly.
        self.assertEqual(len(records[2]["actions"]), 2)
        self.assertIn("action_metas", records[2])
        self.assertIn("City field now contains the entered text", records[2]["last_action_feedback"])

    def test_04_offscreen_negative_coordinates_blocked_and_filtered(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        for bad in (
            {"action": "left_click", "coordinate": [962, -11]},
            {"action": "left_click", "coordinate": [1050, 200]},
            {"action": "mouse_move", "coordinate": [-5, 50]},
            {"action": "left_click_drag", "coordinate": [100, 100]},
            {"action": "left_click_drag", "start_coordinate": [100, 100], "coordinate": [100, 100]},
            {"action": "left_click_drag", "start_coordinate": [0, 0], "coordinate": [200, 200]},
        ):
            ok, reason = validate_action(bad)
            self.assertFalse(ok, f"Expected {bad} to fail validation")
            self.assertTrue(reason)

        ok_drag, _ = validate_action({"action": "left_click_drag", "start_coordinate": [100, 100], "coordinate": [400, 200]})
        self.assertTrue(ok_drag)

        # Partially off-top sticky element whose center would be negative must be excluded from visible_controls.
        html = "<html><body style='margin:0;height:2000px'><button id='top' style='position:absolute;left:1300px;top:-40px;width:100px;height:60px'>TopBtn</button><button id='ok' style='position:absolute;left:200px;top:200px;width:100px;height:40px'>OkBtn</button></body></html>"
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True)
            try:
                pg = br.new_page(viewport={"width": 1440, "height": 900})
                pg.goto("data:text/html," + quote(html))
                meta = agent._inspect_click_focus(pg, {"action": "left_click", "coordinate": [500, 500]})
                vis = meta.get("visible_controls") or []
                for c in vis:
                    self.assertGreater(c["coord"][0], 0)
                    self.assertGreater(c["coord"][1], 0)
                    self.assertLess(c["coord"][0], 1000)
                    self.assertLess(c["coord"][1], 1000)
                names = [c["name"] for c in vis]
                self.assertIn("OkBtn", names)
                self.assertNotIn("TopBtn", names)
            finally:
                br.close()

    def test_05_chained_action_metadata_preservation(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright

        import agent

        html = """<!doctype html><html><body style="margin:0">
          <button id="cb" role="checkbox" aria-checked="false" aria-label="Opt In"
                  style="position:absolute;left:40px;top:40px;width:140px;height:40px"
                  onclick="this.setAttribute('aria-checked', this.getAttribute('aria-checked')==='true'?'false':'true')">Opt In</button>
        </body></html>"""
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "left_click", "coordinate": {[int(110*1000/1440), int(60*1000/900)]}}}}}\n</tool_call>\n'
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Tab"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda *a, **kw: next(replies)), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Opt in", mode="full", max_steps=5)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        metas = records[0]["action_metas"]
        self.assertEqual(len(metas), 2)
        self.assertTrue(metas[0]["meta"]["checked_changed"])
        self.assertIn("Opt In checkbox changed to Checked", records[0]["last_action_feedback"])

    def test_06_inner_scroll_container_tracking_and_boundary(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        rows = "".join(f"<div style='height:40px'>Row {i}</div>" for i in range(40))
        html = (
            "<html><body style='margin:0;overflow:hidden'>"
            f"<div id='pane' style='position:absolute;left:40px;top:40px;width:400px;height:200px;overflow-y:auto;border:1px solid #000'>{rows}</div>"
            "</body></html>"
        )
        coord = [int(200 * 1000 / 1440), int(140 * 1000 / 900)]
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True)
            try:
                pg = br.new_page(viewport={"width": 1440, "height": 900})
                pg.goto("data:text/html," + quote(html))
                scroll_act = {"action": "scroll", "coordinate": coord, "pixels": -250}
                b1 = agent._scroll_axis_state(pg, "scroll", action=scroll_act)
                agent.act(pg, scroll_act)
                pg.wait_for_timeout(120)
                m1 = agent._compute_scroll_meta(pg, scroll_act, b1)
                self.assertTrue(m1["scroll_moved"])
                self.assertGreater(m1["scroll_delta"], 50)

                pg.evaluate("document.getElementById('pane').scrollTop = 99999")
                b2 = agent._scroll_axis_state(pg, "scroll", action=scroll_act)
                agent.act(pg, scroll_act)
                pg.wait_for_timeout(120)
                m2 = agent._compute_scroll_meta(pg, scroll_act, b2)
                self.assertFalse(m2["scroll_moved"])
                self.assertTrue(m2["at_scroll_edge"])

                # Clicking scrollbar edge on scrollable container surfaces scrollable_container guidance without crowding visible controls.
                edge_coord = [int(436 * 1000 / 1440), int(140 * 1000 / 900)]
                edge_meta = agent._inspect_click_focus(pg, {"action": "left_click", "coordinate": edge_coord})
                self.assertIn("scrollable_container", edge_meta)
                fb_edge = format_action_feedback({"action": "left_click", "coordinate": edge_coord}, edge_meta)
                self.assertIn("scrollable inner container", fb_edge)
                self.assertIn("scroll(coordinate=", fb_edge)
                self.assertIn("pixels=-500", fb_edge)
                self.assertNotIn("Visible enabled controls:", fb_edge)
            finally:
                br.close()

    def test_07_drag_and_drop_executes_distinct_source_and_destination(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        html = """<!doctype html><html><body style="margin:0">
          <div id="src" style="position:absolute;left:40px;top:40px;width:80px;height:80px;background:#ccc"></div>
          <div id="dst" style="position:absolute;left:400px;top:40px;width:80px;height:80px;background:#eee"></div>
          <div id="log" style="position:absolute;left:40px;top:160px">idle</div>
          <script>
            let downOn = null;
            document.getElementById('src').addEventListener('mousedown', () => { downOn = 'src'; });
            document.getElementById('dst').addEventListener('mouseup', () => {
              if (downOn === 'src') document.getElementById('log').textContent = 'dropped';
            });
          </script>
        </body></html>"""
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True)
            try:
                pg = br.new_page(viewport={"width": 1440, "height": 900})
                pg.goto("data:text/html," + quote(html))
                drag_act = {
                    "action": "left_click_drag",
                    "start_coordinate": [int(80 * 1000 / 1440), int(80 * 1000 / 900)],
                    "coordinate": [int(440 * 1000 / 1440), int(80 * 1000 / 900)],
                }
                agent.act(pg, drag_act)
                self.assertEqual(pg.inner_text("#log").strip(), "dropped")
            finally:
                br.close()

    def test_08_restart_uses_task_url_reconciles_stale_ledger_and_handles_closed_tab_or_crash(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest.mock import patch
        import agent

        # 8a: Closed active tab switches to remaining open page without crashing capture_screenshot; dead browser shuts down cleanly.
        closed_pg = SimpleNamespace(is_closed=lambda: True)
        alive_pg = SimpleNamespace(is_closed=lambda: False)
        closed_pg.context = SimpleNamespace(pages=[alive_pg])
        alive_pg.context = closed_pg.context
        dead_browser = SimpleNamespace(is_connected=lambda: False)
        ok_browser = SimpleNamespace(is_connected=lambda: True)
        self.assertEqual(agent._recover_live_page(ok_browser, closed_pg), (alive_pg, True))
        self.assertEqual(agent._recover_live_page(dead_browser, closed_pg), (None, False))

        # 8b: Stale ledger reconciliation marks prior sort/button unconfirmed or updates to live select value on return.
        ledger = InteractionLedger()
        ledger.record(4, {"action": "key", "keys": ["ArrowDown"]}, {
            "select_changed": True, "field_label": "Sort products", "selected_option": "Price (low to high)",
        }, before_url="https://shop.test/inv", after_url="https://shop.test/inv")
        ledger.record(5, {"action": "left_click", "coordinate": [10, 10]}, {
            "button_changed": True, "control_subject": "Onesie", "after_button_label": "Remove", "subject_reliable": True,
        }, before_url="https://shop.test/inv", after_url="https://shop.test/inv")
        # Return from /cart back to /inv where DOM sort reset to Name (A to Z):
        ledger.on_navigation(
            "https://shop.test/cart",
            "https://shop.test/inv",
            action_name="history_back",
            page_dropdowns={"label:sort products": "Name (A to Z)"},
        )
        summary = "\n".join(ledger.format_summary())
        self.assertIn("Sort products dropdown: Name (A to Z)", summary)
        self.assertIn("(unconfirmed after navigation)", summary)

        # 8c: RESTART navigates to extracted task URL (not START_URL=bing) and includes honest auth loss notice.
        visited = []

        class StubMouse:
            def click(self, *a, **k): pass
            def move(self, *a, **k): pass

        class StubPage:
            def __init__(self):
                self.url = "https://www.bing.com/"
                self.mouse = StubMouse()
                self.context = SimpleNamespace(pages=[self])

            def is_closed(self): return False
            def on(self, *a): pass
            def goto(self, url, **k):
                visited.append(url)
                self.url = url
            def screenshot(self, **k): return JPEG_B
            def evaluate(self, *a): return {}
            def wait_for_timeout(self, *a): pass
            def wait_for_load_state(self, *a, **k): pass
            def title(self): return "Stub"

        JPEG_B = Image.new("RGB", (64, 64), (90, 90, 90))
        import io
        buf = io.BytesIO()
        JPEG_B.save(buf, format="JPEG")
        jpg_bytes = buf.getvalue()
        pg = StubPage()
        pg.screenshot = lambda **k: jpg_bytes

        class StubPW:
            def __enter__(self):
                return SimpleNamespace(chromium=SimpleNamespace(launch=lambda **k: SimpleNamespace(
                    is_connected=lambda: True,
                    new_page=lambda **kw: pg,
                    close=lambda: None,
                )))
            def __exit__(self, *a): pass

        prompts = []
        replies = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "pixels": -400}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Done"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", StubPW), \
                     patch.object(agent, "ask_model", lambda h, **k: (prompts.append(str(h[-1]["content"])), next(replies))[1]), \
                     patch.object(agent, "ask_text", lambda p, **k: (prompts.append("REPLAN:" + p), "1. Reassess")[1]):
                    agent.run("Open https://example.org/shop and check price", mode="full", max_steps=5)
            finally:
                os.chdir(old_cwd)

        # Visited bing first, then REPLAN failed -> RESTART went to https://example.org/shop directly!
        self.assertEqual(visited[0], agent.START_URL)
        self.assertIn("https://example.org/shop", visited[1:])
        self.assertTrue(any("Current URL:" in p for p in prompts if p.startswith("REPLAN:")))
        self.assertTrue(any("did NOT survive this restart" in p for p in prompts))

    def test_09_notification_badges_ignored_mouse_move_and_budget_verification(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        # Notification bell badge with count=3 must NOT trigger cart count_changed or reject 2-item termination.
        html = """<!doctype html><html><body style="margin:0">
          <div class="notification-badge" aria-label="unread notifications" style="position:absolute;left:900px;top:10px">3</div>
          <div style="padding:20px">Two Selected Items: Alpha Item, Beta Item</div>
        </body></html>"""
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True)
            try:
                pg = br.new_page(viewport={"width": 1440, "height": 900})
                pg.goto("data:text/html," + quote(html))
                st = agent._collect_termination_page_state(pg)
                self.assertIsNone(st["badge_count"])
            finally:
                br.close()

        ok, _ = check_termination_readiness(
            task="Add two items to the cart, open the cart, and report them.",
            answer="Two items in the cart:\n- Alpha Item\n- Beta Item",
            current_url="https://app.test/cart",
            start_url="https://www.bing.com",
            page_state=st,
        )
        self.assertTrue(ok)

        # Single mouse_move hover with tiny diff shouldn't trigger unchanged_screen, whereas repeated identical mouse_move does.
        mon = Monitor()
        img = solid_img(80)
        f1, _ = mon.check(1, 50, {"action": "mouse_move", "coordinate": [200, 200]}, "https://a.com", img, img, before_url="https://a.com")
        self.assertEqual(f1, [])
        f2, _ = mon.check(2, 50, {"action": "mouse_move", "coordinate": [200, 200]}, "https://a.com", img, img, before_url="https://a.com")
        self.assertEqual([x for x, _ in f2], ["unchanged_screen"])

    def test_10_scrollbar_mouse_move_and_document_scroll_preservation(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        rows = "".join(f"<div style='height:45px'>Employee {i}</div>" for i in range(40))
        html = (
            "<html><body style='margin:0;height:2500px'>"
            "<a href='#top' style='position:absolute;left:40px;top:10px'>Home</a>"
            f"<div id='tbl' style='position:absolute;left:100px;top:80px;width:500px;height:260px;overflow-y:auto;border:1px solid #000'>{rows}</div>"
            "</body></html>"
        )
        html_url = "data:text/html," + quote(html)

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()
                self._p = None

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        edge_coord = [int(596 * 1000 / 1440), int(180 * 1000 / 900)]
        center_coord = [int(350 * 1000 / 1440), int(210 * 1000 / 900)]
        prompts = []
        replans = []
        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "mouse_move", "coordinate": {edge_coord}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "mouse_move", "coordinate": {edge_coord}}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {center_coord}, "pixels": -500}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "pixels": -400}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Scrolled both inner container and document"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda h, **k: (prompts.append(str(h[-1]["content"])), next(replies))[1]), \
                     patch.object(agent, "ask_text", lambda p, **k: (replans.append(p), "1. Use scroll with container coordinate.")[1]), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Scroll table container and inspect rows", mode="full", max_steps=8)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
            finally:
                os.chdir(old_cwd)

        # Step 1: mouse_move on scrollbar is NOT treated as progress -> triggers unchanged_screen + scroll(coordinate=...) guidance.
        self.assertIn("unchanged_screen", records[0]["failure_flags"])
        self.assertEqual(records[0]["recovery_strategy"], "RETRY")
        self.assertIn("scroll(coordinate=[244, 234], pixels=-500)", records[0]["last_action_feedback"])

        # Step 2: repeated mouse_move toward scrollbar escalates to REPLAN, preserving [244, 234] without unrelated Home link.
        self.assertEqual(records[1]["recovery_strategy"], "REPLAN")
        self.assertTrue(replans)
        self.assertIn("[244, 234]", replans[0])
        self.assertNotIn("Visible enabled controls", replans[0])
        self.assertNotIn("Home", replans[0].split("Failure category:", 1)[1])
        self.assertIn("[244, 234]", records[1]["hint"])

        # Step 3: inner-container wheel scroll actually scrolls #tbl and passes REPLAN verification.
        self.assertTrue(records[2]["scroll_moved"])
        self.assertGreater(records[2]["scroll_delta"], 50)
        self.assertEqual(records[2]["verification_status"], "passed")

        # Step 4: normal document scroll without coordinate still scrolls window normally.
        self.assertTrue(records[3]["scroll_moved"])
        self.assertGreater(records[3]["scroll_delta"], 50)


class TestMultiViewportInspectionAndCompletion(unittest.TestCase):
    def test_all_rows_task_blocks_before_boundary_and_rejects_skipped_gaps(self):
        task = "Inspect all rows in the table and report every member from Austin."
        mid_state = {
            "has_inner_scroll_region": True,
            "inner_scroll": {
                "scroll_top": 600.0,
                "scroll_max": 1800.0,
                "viewport_height": 200,
                "at_bottom": False,
                "coord": [450, 500],
            },
            "doc_scroll_y": 0.0,
            "doc_scroll_max": 0.0,
            "rows_below_viewport": False,
        }
        hist_partial = [
            {
                "step": 1, "action": "scroll", "url_changed": False, "diff_score": 8.0,
                "scroll_target": "inner_container", "scroll_before": 0.0, "scroll_after": 600.0,
                "scroll_max": 1800.0, "scroll_viewport": 200.0, "scroll_moved": True, "at_scroll_edge": False,
            }
        ]
        ok_mid, reason_mid = check_termination_readiness(
            task=task,
            answer="Found Alice ($90,000).",
            current_url="https://example.test/table",
            start_url="https://www.bing.com",
            state_history=hist_partial,
            visited_urls=["https://www.bing.com", "https://example.test/table"],
            page_state=mid_state,
        )
        self.assertFalse(ok_mid)
        self.assertIn("33%", reason_mid)
        self.assertIn("bottom boundary", reason_mid)
        self.assertIn("scroll(coordinate=[450, 500]", reason_mid)

        # Reaching the bottom boundary via large jumps that skipped unseen middle rows is also caught.
        end_state = dict(mid_state, inner_scroll=dict(mid_state["inner_scroll"], scroll_top=1800.0, at_bottom=True))
        hist_jumped = [
            {
                "step": 1, "action": "scroll", "url_changed": False, "diff_score": 12.0,
                "scroll_target": "inner_container", "scroll_before": 0.0, "scroll_after": 900.0,
                "scroll_max": 1800.0, "scroll_viewport": 200.0, "scroll_moved": True, "at_scroll_edge": False,
            },
            {
                "step": 2, "action": "scroll", "url_changed": False, "diff_score": 12.0,
                "scroll_target": "inner_container", "scroll_before": 900.0, "scroll_after": 1800.0,
                "scroll_max": 1800.0, "scroll_viewport": 200.0, "scroll_moved": True, "at_scroll_edge": True,
            },
        ]
        ok_jump, reason_jump = check_termination_readiness(
            task=task,
            answer="All Austin members listed.",
            current_url="https://example.test/table",
            start_url="https://www.bing.com",
            state_history=hist_jumped,
            visited_urls=["https://www.bing.com", "https://example.test/table"],
            page_state=end_state,
        )
        self.assertFalse(ok_jump)
        self.assertIn("skipped unseen rows", reason_jump)

        # Continuous incremental scrolls covering all viewports to the boundary pass cleanly.
        hist_smooth = [
            {
                "step": idx + 1, "action": "scroll", "url_changed": False, "diff_score": 8.0,
                "scroll_target": "inner_container", "scroll_before": float(pos), "scroll_after": float(pos + 180),
                "scroll_max": 1800.0, "scroll_viewport": 200.0, "scroll_moved": True,
                "at_scroll_edge": (pos + 180) >= 1800,
            }
            for idx, pos in enumerate(range(0, 1800, 180))
        ]
        ok_done, reason_done = check_termination_readiness(
            task=task,
            answer="All Austin members across every row listed.",
            current_url="https://example.test/table",
            start_url="https://www.bing.com",
            state_history=hist_smooth,
            visited_urls=["https://www.bing.com", "https://example.test/table"],
            page_state=end_state,
        )
        self.assertTrue(ok_done)
        self.assertIsNone(reason_done)

    def test_maximum_value_task_and_scroll_boundary_feedback(self):
        mid_fb = format_action_feedback(
            {"action": "scroll", "coordinate": [571, 458], "pixels": -785},
            {
                "scroll_before": 450.0,
                "scroll_after": 1157.0,
                "scroll_delta": 707.0,
                "scroll_max": 2140.0,
                "scroll_viewport": 200.0,
                "scroll_moved": True,
                "at_scroll_edge": False,
                "scroll_target": "inner_container",
                "scroll_coord": [571, 458],
            },
        )
        self.assertIn("NOT the scroll boundary", mid_fb)
        self.assertIn("983px still remains below", mid_fb)
        self.assertIn("skipped rows", mid_fb)
        self.assertIn("pixels=-", mid_fb)

        end_fb = format_action_feedback(
            {"action": "scroll", "coordinate": [571, 458], "pixels": -190},
            {
                "scroll_before": 1960.0,
                "scroll_after": 2140.0,
                "scroll_delta": 180.0,
                "scroll_max": 2140.0,
                "scroll_viewport": 200.0,
                "scroll_moved": True,
                "at_scroll_edge": True,
                "scroll_target": "inner_container",
                "scroll_coord": [571, 458],
            },
        )
        self.assertIn("end boundary", end_fb)
        self.assertIn("100%", end_fb)

        ok_max_mid, reason_max = check_termination_readiness(
            task="Find the highest-paid employee in Tokyo.",
            answer="Lael Greer ($103,500)",
            current_url="https://example.test/employees",
            start_url="https://www.bing.com",
            state_history=[],
            visited_urls=["https://www.bing.com", "https://example.test/employees"],
            page_state={
                "has_inner_scroll_region": True,
                "inner_scroll": {
                    "scroll_top": 1157.0,
                    "scroll_max": 2140.0,
                    "viewport_height": 200,
                    "at_bottom": False,
                    "coord": [571, 458],
                },
                "doc_scroll_max": 1200.0,
                "rows_below_viewport": False,
            },
        )
        self.assertFalse(ok_max_mid)
        self.assertIn("bottom boundary", reason_max)

    def test_ordinary_and_filtered_tasks_do_not_require_bottom_scroll(self):
        unscrolled_overflow = {
            "has_inner_scroll_region": True,
            "inner_scroll": {
                "scroll_top": 0.0,
                "scroll_max": 2140.0,
                "viewport_height": 200,
                "at_bottom": False,
                "coord": [571, 458],
            },
            "doc_scroll_y": 0.0,
            "doc_scroll_max": 1500.0,
            "doc_viewport_height": 900,
            "doc_at_bottom": False,
            "rows_below_viewport": True,
        }
        for task in (
            "Open the table page and report the first column header shown.",
            "Scroll down once and report the currently visible section heading.",
            "Find the login button and report whether it is enabled.",
        ):
            ok, reason = check_termination_readiness(
                task=task,
                answer="Verified.",
                current_url="https://example.test/page",
                start_url="https://www.bing.com",
                state_history=[],
                visited_urls=["https://www.bing.com", "https://example.test/page"],
                page_state=unscrolled_overflow,
            )
            self.assertTrue(ok, msg=f"Ordinary task unexpectedly blocked: {task} -> {reason}")

        # Filtered table where all matching rows fit in one screen (inner_scroll=None) even if page footer extends below.
        ok_filtered, reason_filtered = check_termination_readiness(
            task="Inspect the table and identify the highest-paid employee in Tokyo.",
            answer="Rhona Davidson ($327,900).",
            current_url="https://example.test/employees",
            start_url="https://www.bing.com",
            state_history=[],
            visited_urls=["https://www.bing.com", "https://example.test/employees"],
            page_state={
                "has_inner_scroll_region": True,
                "inner_scroll": None,
                "doc_scroll_y": 200.0,
                "doc_scroll_max": 1400.0,
                "doc_viewport_height": 900,
                "doc_at_bottom": False,
                "rows_below_viewport": False,
            },
        )
        self.assertTrue(ok_filtered)
        self.assertIsNone(reason_filtered)

    def test_end_to_end_preserves_memorized_facts_and_blocks_premature_terminate(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        rows_html = "".join(
            f"<div style='height:45px;line-height:45px;'>Person {i} | {'Tokyo' if i in (1, 14) else 'London'} | ${100 + i * 20}</div>"
            for i in range(16)
        )
        html_url = "data:text/html," + quote(
            "<html><body style='margin:0;'>"
            "<div id='tbl' style='position:absolute;left:100px;top:60px;width:520px;height:180px;overflow-y:auto;border:1px solid #000;'>"
            f"{rows_html}"
            "</div></body></html>"
        )

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        tbl_coord = [int(360 * 1000 / 1440), int(150 * 1000 / 900)]
        prompts = []
        replies = iter([
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "pause_and_memorize_fact", "fact": "Viewport 1 Tokyo candidate: Person 1 ($120)"}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Person 1 ($120)"}}\n</tool_call>',
            # After blocked terminate (REPLAN), model memorizes current observation cleanly before continuing scrolls (must NOT escalate to RESTART).
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "pause_and_memorize_fact", "fact": "Mid scan in progress; continuing to container bottom"}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Highest-paid in Tokyo is Person 14 ($380)"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda h, **k: (prompts.append(str(h[-1]["content"])), next(replies))[1]), \
                     patch.object(agent, "ask_text", lambda p, **k: "1. Save findings with pause_and_memorize_fact. 2. Scroll down inside table to end boundary. 3. Terminate with overall max."), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Inspect all rows in the table and identify the highest-paid employee in Tokyo.", mode="full", max_steps=12)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
                res = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
            finally:
                os.chdir(old_cwd)

        self.assertEqual(res["status"], "success")
        self.assertEqual(res["restarts"], 0)
        # Step 2 (scroll): Memorised fact from Step 1 is preserved in next turn prompt, and feedback marks non-boundary.
        self.assertIn("Person 1 ($120)", prompts[2])
        self.assertIn("NOT the scroll boundary", records[1]["last_action_feedback"])
        # Step 3 (premature terminate at ~144/540px): blocked and sets REPLAN.
        self.assertTrue(records[2]["blocked"])
        self.assertIn("bottom boundary", records[2]["block_reason"])
        self.assertEqual(records[2]["recovery_strategy"], "REPLAN")
        # Step 4 (pause_and_memorize_fact) remains pending rather than restarting; Step 5 scroll passes verification.
        self.assertEqual(records[3]["verification_status"], "pending")
        self.assertEqual(records[4]["verification_status"], "passed")
        # Final step reaches boundary before successful terminate.
        self.assertTrue(any(r.get("at_scroll_edge") is True for r in records if r.get("scroll_moved")))

    def test_low_diff_inner_container_scroll_does_not_false_flag_revisited_screen(self):
        from PIL import Image, ImageDraw
        mon = Monitor(diff_threshold=1.5)
        img_top = Image.new("RGB", (64, 64), color=(245, 245, 245))
        d = ImageDraw.Draw(img_top)
        d.rectangle([20, 35, 44, 48], fill=(210, 210, 210))
        img_scrolled = img_top.copy()
        d2 = ImageDraw.Draw(img_scrolled)
        d2.rectangle([20, 35, 44, 48], fill=(208, 208, 208))

        # Populate step 1 thumbnail on same URL.
        mon.check(1, 20, {"action": "visit_url", "url": "https://example.test/table"}, "https://example.test/table", after_img=img_top)
        # Productive inner_container scroll 5 steps later with tiny visual diff (<1.5) to unseen offset 450px.
        flags_new, diff_new = mon.check(
            6, 20,
            {"action": "scroll", "coordinate": [571, 687], "pixels": -500},
            "https://example.test/table",
            before_img=img_top,
            after_img=img_scrolled,
            before_url="https://example.test/table",
            action_meta={
                "scroll_before": 0.0,
                "scroll_after": 450.0,
                "scroll_moved": True,
                "scroll_delta": 450.0,
                "scroll_max": 2100.0,
                "scroll_viewport": 200.0,
                "scroll_target": "inner_container",
                "at_scroll_edge": False,
            },
        )
        self.assertLess(diff_new, 1.5)
        self.assertNotIn("revisited_screen", [f for f, _ in flags_new])

        # Subsequent non-scroll action after inner_container scrolled must NOT match pre-scroll thumbnail from step 1.
        flags_after_click, _ = mon.check(
            7, 20,
            {"action": "left_click", "coordinate": [602, 543]},
            "https://example.test/table",
            before_img=img_scrolled,
            after_img=img_top,
            before_url="https://example.test/table",
            action_meta={},
        )
        self.assertNotIn("revisited_screen", [f for f, _ in flags_after_click])

        # Genuine oscillation back to offset ~450px 5 steps later still flags revisited_screen.
        flags_loop, _ = mon.check(
            11, 20,
            {"action": "scroll", "coordinate": [571, 687], "pixels": 200},
            "https://example.test/table",
            before_img=img_scrolled,
            after_img=img_scrolled,
            before_url="https://example.test/table",
            action_meta={
                "scroll_before": 650.0,
                "scroll_after": 455.0,
                "scroll_moved": True,
                "scroll_delta": 195.0,
                "scroll_max": 2100.0,
                "scroll_viewport": 200.0,
                "scroll_target": "inner_container",
                "at_scroll_edge": False,
            },
        )
        self.assertIn("revisited_screen", [f for f, _ in flags_loop])

    def test_document_scroll_hints_visible_inner_container_and_blocks_false_pass(self):
        fb = format_action_feedback(
            {"action": "scroll", "pixels": -680},
            {
                "scroll_before": 0.0,
                "scroll_after": 612.0,
                "scroll_delta": 612.0,
                "scroll_max": 2805.0,
                "scroll_viewport": 900.0,
                "scroll_moved": True,
                "at_scroll_edge": False,
                "scroll_target": "document",
                "visible_inner_scroll": {"coord": [571, 210], "pos": 0.0, "max": 2125.0, "viewport": 200.0},
            },
        )
        self.assertIn("NOT scrolled by window scroll", fb)
        self.assertIn("scroll(coordinate=[571, 210], pixels=-189)", fb)

        ctrl = Controller(mode="full")
        flags_term = [(
            "invalid_action",
            "Cannot terminate yet: this task requires inspecting the full dataset, but the inner scrollable container is only at 0% (0/2125px). call scroll(coordinate=[571, 140], pixels=-189)",
        )]
        ctrl.decide(10, flags_term, context={"action": {"action": "terminate", "answer": "partial"}, "url": "https://example.test"})
        # First outer document scroll stays pending; repeated outer document scroll fails verification.
        lvl1, _ = ctrl.decide(11, [], context={
            "action": {"action": "scroll", "pixels": -500},
            "url": "https://example.test",
            "diff_score": 5.0,
            "action_meta": {"scroll_moved": True, "scroll_target": "document"},
        })
        self.assertEqual(ctrl.last_outcome["verification_status"], "pending")
        self.assertEqual(lvl1, 0)
        lvl2, _ = ctrl.decide(12, [], context={
            "action": {"action": "scroll", "pixels": -500},
            "url": "https://example.test",
            "diff_score": 5.0,
            "action_meta": {"scroll_moved": True, "scroll_target": "document"},
        })
        self.assertEqual(ctrl.last_outcome["verification_status"], "failed")
        self.assertEqual(lvl2, 3)

        # Pending recovery from inner scrollbar hit must NOT pass on PageDown/unrelated window actions.
        ctrl_in = Controller(mode="full")
        ctrl_in.decide(1, [("unchanged_screen", "Screen barely changed after hovering scrollbar does not scroll")], context={
            "action": {"action": "mouse_move", "coordinate": [869, 591]},
            "url": "https://example.test",
            "diff_score": 0.0,
            "action_meta": {"scrollable_container": [571, 687]},
        })
        lvl_pd, _ = ctrl_in.decide(2, [], context={
            "action": {"action": "key", "keys": ["PageDown"]},
            "url": "https://example.test",
            "diff_score": 7.0,
            "action_meta": {},
        })
        self.assertEqual(ctrl_in.last_outcome["verification_status"], "failed")
        self.assertEqual(lvl_pd, 2)

    def test_restart_clears_pre_restart_scroll_coverage_against_premature_terminate(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        rows_html = "".join(
            f"<div style='height:45px;line-height:45px;'>Person {i} | {'Tokyo' if i in (1, 10) else 'London'} | ${100 + i * 20}</div>"
            for i in range(12)
        )
        html_url = "data:text/html," + quote(
            "<html><body style='margin:0;'>"
            "<div id='tbl' style='position:absolute;left:100px;top:60px;width:520px;height:180px;overflow-y:auto;border:1px solid #000;'>"
            f"{rows_html}"
            "</div></body></html>"
        )

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        tbl_coord = [int(360 * 1000 / 1440), int(150 * 1000 / 900)]
        replies = iter([
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            # Trigger RESTART: Ctrl+F -> Ctrl+T
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "f"]}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["Control", "t"]}}\n</tool_call>',
            # Pass RESTART verification with a partial scroll (~144/360px), then attempt premature terminate BEFORE bottom boundary.
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Person 1 ($120)"}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -160}}}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Highest in Tokyo is Person 10 ($300)"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda h, **k: next(replies)), \
                     patch.object(agent, "ask_text", lambda p, **k: "1. Scroll table to bottom."), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Inspect all rows and identify the highest-paid Tokyo employee.", mode="full", max_steps=14)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
                res = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
            finally:
                os.chdir(old_cwd)

        self.assertEqual(res["restarts"], 1)
        self.assertEqual(res["status"], "success")
        # Step 7 (post-restart terminate at 40%) MUST be blocked even though steps 1-3 reached bottom pre-restart.
        self.assertTrue(records[6]["blocked"])
        self.assertIn("bottom boundary", records[6]["block_reason"])

        # Blocked skipped-row terminate preserves inner container coordinate + positive scroll-up pixels in REPLAN.
        ov = build_replan_override(
            task="Inspect all rows",
            plan="1. Scroll up with coordinate.",
            facts=[],
            failures=[],
            failure_category="invalid_action",
            failed_action={"action": "terminate", "answer": "partial"},
            failure_reason=(
                "Cannot terminate yet: earlier scroll jumps skipped unseen rows between 200px and 633px "
                "inside the scrollable container. call scroll(coordinate=[571, 687], pixels=189) to inspect those skipped rows."
            ),
            action_meta={"scrollable_container": [571, 687]},
        )
        self.assertIn("scroll(coordinate=[571, 687], pixels=189)", ov)
        self.assertNotIn("Visible enabled controls", ov)

        # Memorizing findings after revisiting/inner-scroll recovery stays pending rather than failing immediately,
        # and returning to a previous inner-scroll offset after memorizing new rows does not false-flag a loop.
        mon = Monitor(diff_threshold=1.5)
        img_plain = Image.new("RGB", (64, 64), color=(240, 240, 240))
        mon.check(1, 20, {"action": "scroll", "coordinate": [571, 540], "pixels": -189}, "https://example.test", after_img=img_plain, action_meta={"scroll_after": 2125.0, "scroll_moved": True, "scroll_target": "inner_container"})
        mon.check(2, 20, {"action": "pause_and_memorize_fact", "fact": "Saved Shou Itou"}, "https://example.test", after_img=img_plain)
        fl_after_mem, _ = mon.check(6, 20, {"action": "scroll", "coordinate": [571, 540], "pixels": -300}, "https://example.test", after_img=img_plain, action_meta={"scroll_after": 2125.0, "scroll_moved": True, "scroll_target": "inner_container"})
        self.assertNotIn("revisited_screen", [f for f, _ in fl_after_mem])

        ctrl_mem = Controller(mode="full")
        ctrl_mem.decide(1, [("unchanged_screen", "non-interactive cell")], context={"action": {"action": "left_click", "coordinate": [613, 724]}, "url": "https://example.test", "diff_score": 0.0, "action_meta": {"scrollable_container": [571, 540]}})
        ctrl_mem.decide(2, [], context={"action": {"action": "pause_and_memorize_fact", "fact": "Saved row"}, "url": "https://example.test", "diff_score": 0.0, "action_meta": {}})
        self.assertEqual(ctrl_mem.last_outcome["verification_status"], "pending")
        ctrl_mem.decide(3, [], context={"action": {"action": "scroll", "coordinate": [571, 540], "pixels": -189}, "url": "https://example.test", "diff_score": 4.0, "action_meta": {"scroll_moved": True, "scroll_target": "inner_container"}})
        self.assertEqual(ctrl_mem.last_outcome["verification_status"], "passed")

    def test_scroll_axis_details_skips_sticky_header_and_detects_visible_inner_with_explicit_coord(self):
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        rows_html = "".join(f"<div style='height:45px;'>Row {i}</div>" for i in range(20))
        html_url = "data:text/html," + quote(
            "<html><body style='margin:0;height:2600px;'>"
            "<div style='position:fixed;left:0;top:0;width:100%;height:120px;background:#224;z-index:50;'>Sticky Header</div>"
            "<div id='tbl' style='position:absolute;left:200px;top:60px;width:500px;height:220px;overflow-y:auto;'>"
            f"{rows_html}</div></body></html>"
        )
        with sync_playwright() as p:
            br = p.chromium.launch(headless=True)
            try:
                pg = br.new_page(viewport={"width": 1440, "height": 900})
                pg.goto(html_url, wait_until="domcontentloaded")
                # Even with an explicit coordinate outside #tbl, _scroll_axis_details reports unoccluded visible_inner below the 120px sticky header.
                det = agent._scroll_axis_details(pg, "scroll", {"action": "scroll", "coordinate": [800, 600], "pixels": -500})
                self.assertEqual(det["target"], "document")
                vis_in = det.get("visible_inner")
                self.assertIsInstance(vis_in, dict)
                c = vis_in["coord"]
                self.assertGreater(c[1] * 900 / 1000.0, 120.0)
            finally:
                br.close()

    def test_outer_scroll_drift_and_page_nav_keys_after_inner_scroll_trigger_replan_to_inner_coord(self):
        import json
        import os
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from urllib.parse import quote
        from playwright.sync_api import sync_playwright
        import agent

        rows_html = "".join(
            f"<div style='height:45px;line-height:45px;'>Employee {i} | {'Tokyo' if i in (1, 16) else 'London'} | ${100 + i * 25}</div>"
            for i in range(18)
        )
        html_url = "data:text/html," + quote(
            "<html><body style='margin:0;height:2600px;'>"
            "<div style='height:520px;'>Header spacer</div>"
            "<div id='tbl' style='margin-left:150px;width:540px;height:360px;overflow-y:auto;border:1px solid #000;'>"
            f"{rows_html}"
            "</div></body></html>"
        )

        class HeadlessPW:
            def __init__(self):
                self._ctx = sync_playwright()

            def __enter__(self):
                self._p = self._ctx.__enter__()
                real_chromium = self._p.chromium

                class HeadlessChromium:
                    def launch(self, **kw):
                        kw["headless"] = True
                        kw.pop("channel", None)
                        return real_chromium.launch(**kw)

                return type("PW", (), {"chromium": HeadlessChromium()})()

            def __exit__(self, *args):
                return self._ctx.__exit__(*args)

        tbl_coord = [int(420 * 1000 / 1440), int(700 * 1000 / 900)]
        below_coord = [int(420 * 1000 / 1440), 700]
        replans = []
        replies = iter([
            # Step 1: scroll inside #tbl cleanly
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {tbl_coord}, "pixels": -180}}}}\n</tool_call>',
            # Step 2: drift to PageDown -> scrolls document (~765px), leaving bottom ~115px of #tbl visible at top -> warns with exact new inner coordinate
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "key", "keys": ["PageDown"]}}\n</tool_call>',
            # Step 3: drift to outer document scroll at [below_coord] -> 2nd consecutive outer drift triggers REPLAN with inner coord [292, 31]
            f'<tool_call>\n{{"name": "computer_use", "arguments": {{"action": "scroll", "coordinate": {below_coord}, "pixels": -40}}}}\n</tool_call>',
            # Step 4-6: after REPLAN, resume scrolling inside #tbl at its updated viewport coordinate [292, 31] until bottom boundary
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "coordinate": [292, 31], "pixels": -200}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "scroll", "coordinate": [292, 31], "pixels": -200}}\n</tool_call>',
            '<tool_call>\n{"name": "computer_use", "arguments": {"action": "terminate", "answer": "Employee 16 ($500)"}}\n</tool_call>',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(agent, "sync_playwright", HeadlessPW), \
                     patch.object(agent, "ask_model", lambda h, **k: next(replies)), \
                     patch.object(agent, "ask_text", lambda p, **k: (replans.append(p), "1. Scroll inner table with coordinate.")[1]), \
                     patch.object(agent, "START_URL", html_url):
                    agent.run("Inspect all rows in the table and find highest-paid Tokyo employee.", mode="full", max_steps=10)
                run_dir = list((Path(tmp) / "runs").iterdir())[0]
                records = [json.loads(ln) for ln in (run_dir / "steps.jsonl").read_text(encoding="utf-8").splitlines()]
                res = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
            finally:
                os.chdir(old_cwd)

        self.assertEqual(res["status"], "success")
        # Step 2 (PageDown) detects document movement + reports untouched inner container feedback.
        self.assertEqual(records[1]["scroll_target"], "document")
        self.assertTrue(records[1]["scroll_moved"])
        self.assertIn("NOT the inner scrollable container", records[1]["last_action_feedback"])
        # Step 3 (2nd consecutive outer drift) triggers REPLAN with inner container coordinate preserved.
        self.assertEqual(records[2]["scroll_target"], "document")
        self.assertIn("repeated_action", records[2]["failure_flags"])
        self.assertEqual(records[2]["recovery_strategy"], "REPLAN")
        self.assertTrue(replans)
        self.assertIn("inner_scroll", replans[0])
        self.assertNotIn("PageDown/Home", records[3].get("verification_reason") or "")
        # Step 4 passes REPLAN verification immediately on inner_container scroll.
        self.assertEqual(records[3]["scroll_target"], "inner_container")
        self.assertEqual(records[3]["verification_status"], "passed")


if __name__ == "__main__":
    unittest.main()
