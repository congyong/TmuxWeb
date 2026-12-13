"""Chat answers a harness dialog by moving the real terminal one verified key at a time.

The Claude screens are captures of Claude Code 2.1.345. The simulated dialog
below answers keys the way that version does, so a walk that would type into
the free-text row or confirm the wrong row fails here.
"""
import unittest

import terminal_selection as nav
from tests.fixtures.claude_ask_screens import SCREENS
from tests.test_terminal_selection import MenuBackend, viewport

RULE = "\x1b[49m" + "─" * 40
DIM, ACCENT, OFF = "\x1b[38;5;246m", "\x1b[38;5;153m", "\x1b[39m"


def frame(rows, *, caret=0, program="claude"):
    return viewport(["● earlier reply", "", *rows], cursor=caret, foreground=program, width=110)


def detect(name, **options):
    return nav.inspect(frame(SCREENS[name], **options), "%4", "123", "claude")


class AskDialog:
    """One or more questions, drawn and driven like Claude Code's AskUserQuestion."""

    def __init__(self, questions):
        self.questions = questions  # (header, text, options, multi)
        self.tab = 0
        self.row = 0
        self.ticks = [[False] * (len(q[2]) + 1) for q in questions]
        self.answers = [None] * len(questions)
        self.keys = []
        self.result = None

    @property
    def tabbed(self):
        return len(self.questions) > 1

    def rows(self):
        if self.result is not None:
            return ["● answered", "", "❯ "]
        if self.tabbed:
            names = [q[0] + (" ✔" if self.answers[i] is not None else "") for i, q in enumerate(self.questions)] + ["Submit"]
            head = "  \x1b[1mAsk\x1b[0m " + " ".join(
                f"\x1b[1;7m {name} \x1b[0m" if i == self.tab else f" {name} " for i, name in enumerate(names))
        else:
            head = f"  \x1b[1mAsk\x1b[0m{DIM} · {OFF}{self.questions[0][0]}"
        switch = "←/→ to switch · " if self.tabbed else ""
        if self.tab == len(self.questions):
            body = [f"  \x1b[1m{q[0]}:\x1b[0m  {self.answers[i]}" for i, q in enumerate(self.questions)]
            body += [""] + [("  " + ACCENT + "❯" + OFF + " " if self.row == i else "    ") + f"{DIM}{i+1}. {OFF}{label}"
                            for i, label in enumerate(("Submit answers", "Cancel"))]
            return [RULE, head, "", *body, "", f"  {DIM}↑/↓ to navigate · {switch}enter to select · esc to cancel{OFF}"]
        _, text, options, multi = self.questions[self.tab]
        labels = [*options, "Type something else"]
        body = [f"  {text}"]
        for i, label in enumerate(labels):
            pointer = "  " + ACCENT + "❯" + OFF + " " if self.row == i else "    "
            box = ("[✔] " if self.ticks[self.tab][i] else "[ ] ") if multi else ""
            body.append(f"{pointer}{DIM}{i+1}.{OFF} {box}{label}")
            if i < len(options):
                body.append(("           " if multi else "       ") + f"{DIM}about {label}{OFF}")
        action = "enter to select"
        if multi:
            last = "Next" if self.tabbed else "Submit"
            body.append(("  " + ACCENT + "❯" + OFF + "    " if self.row == len(labels) else "       ") + f"\x1b[1m{last}\x1b[0m")
            action = "enter to confirm" if self.row >= len(options) else "space to toggle"
        return [RULE, head, "", *body, "", f"  {DIM}↑/↓ to navigate · {switch}{action} · esc to cancel{OFF}"]

    def caret(self):
        """The caret shows while the free-text row is focused."""
        if self.result is not None or self.tab == len(self.questions):
            return 0
        return int(self.row == len(self.questions[self.tab][2]))

    def read(self):
        return nav.inspect(frame(self.rows(), caret=self.caret()), "%4", "123", "claude")

    def send(self, menu, key):
        nav.guarded_key_args(menu, key)  # refuses keys this menu may not receive
        self.keys.append(key)
        if self.tab == len(self.questions):
            if key in ("Up", "Down"):
                self.row = max(0, min(1, self.row + (1 if key == "Down" else -1)))
            elif key == "Enter":
                self.result = list(self.answers) if self.row == 0 else "cancelled"
            return True
        _, _, options, multi = self.questions[self.tab]
        free, last = len(options), len(options) + (1 if multi else 0)
        if key in ("Up", "Down"):
            self.row = max(0, min(last, self.row + (1 if key == "Down" else -1)))
        elif key == "Space":
            if self.row == free:
                raise AssertionError("a space was typed into the free-text answer")
            if multi and self.row < free:
                self.ticks[self.tab][self.row] = not self.ticks[self.tab][self.row]
        elif key == "Enter":
            if self.row == free:
                raise AssertionError("the empty free-text answer was submitted")
            if multi and self.row != last:
                return True
            self.answers[self.tab] = ([o for i, o in enumerate(options) if self.ticks[self.tab][i]] if multi
                                      else options[self.row])
            if self.tabbed:
                self.tab, self.row = self.tab + 1, 0
            else:
                self.result = list(self.answers)
        return True

    def answer(self, target=None, checked=None):
        menu = self.read()
        return nav.reconcile(self.read, self.send, menu.snapshot, target, checked, confirm_cache=True)


class AskBackend(MenuBackend):
    """A pane whose Claude Code shows the dialog, for tests that go through the service."""

    def __init__(self, questions):
        super().__init__()
        self.panes[0].update(command="claude", provider="claude")
        self.dialog = AskDialog(questions)

    def cursor_frame(self, target):
        assert target == "%4"
        return frame(self.dialog.rows(), caret=self.dialog.caret()).replace("%4 123 ", "%4 "+self.pid+" ")

    def position_key(self, menu, key):
        self.position_keys.append(key)
        return self.dialog.send(menu, key)


class ClaudeAskScreens(unittest.TestCase):
    def test_single_question_is_read_with_its_descriptions(self):
        menu = detect("single")
        self.assertEqual(menu.question, "Which size do you want for the new widget?")
        self.assertEqual(menu.labels, ["Small", "Medium", "Large", "Type something else"])
        self.assertEqual(menu.descriptions[:3], ["fits a phone", "fits a tablet", "fits a desktop"])
        self.assertEqual((menu.selected, menu.checked, menu.locked, menu.submit), (0, None, [3], None))
        self.assertTrue(menu.confirmable and menu.guardable)

    def test_moving_the_highlight_keeps_the_question_identity(self):
        first, second = detect("tab_single"), detect("tab_single_second")
        self.assertEqual((first.selected, second.selected), (0, 1))
        self.assertEqual(first.identity, second.identity)
        self.assertNotEqual(first.snapshot, second.snapshot)

    def test_multi_select_carries_its_confirm_row(self):
        menu = detect("multi")
        self.assertEqual(menu.labels, ["Alpha", "Beta", "Gamma", "Delta", "Type something else", "Submit"])
        self.assertEqual(menu.checked, [False] * 6)
        self.assertEqual((menu.locked, menu.submit), ([4, 5], 5))
        ticked = detect("tab_multi_ticked")
        self.assertEqual(ticked.checked, [True, False, False, False, False])
        self.assertEqual(ticked.labels[-1], "Next")

    def test_ticks_free_text_focus_and_confirm_row_are_one_dialog(self):
        plain, ticked = detect("tab_multi"), detect("tab_multi_ticked")
        typing, closing = detect("tab_multi_free_text", caret=1), detect("tab_multi_next")
        self.assertEqual(len({plain.identity, ticked.identity, typing.identity, closing.identity}), 1)
        self.assertEqual((typing.selected, closing.selected), (3, 4))

    def test_other_tab_is_another_question(self):
        self.assertNotEqual(detect("tab_single").identity, detect("tab_multi").identity)

    def test_review_tab_lists_the_answers(self):
        menu = detect("review")
        self.assertEqual(menu.labels, ["Submit answers", "Cancel"])
        self.assertEqual(menu.summary, "Color: Green\nFruits: Apple")
        self.assertTrue(menu.confirmable)

    def test_evidence_offers_confirmation_only_with_navigation(self):
        evidence = detect("multi").evidence()
        self.assertEqual(nav.from_evidence(evidence, True)["navigation"]["submit"], 5)
        self.assertTrue(nav.from_evidence(evidence, True)["navigation"]["confirm_cache"])
        self.assertNotIn("navigation", nav.from_evidence(evidence, False))

    def test_damaged_frames_are_not_a_dialog(self):
        rows = SCREENS["single"]
        cases = {"no footer": rows[:-1], "plain footer": [*rows[:-1], "  ↑/↓ to navigate · enter to select · esc to cancel"],
                 "no highlight": [r.replace("❯", " ") for r in rows],
                 "two highlights": [*rows[:6], rows[4].replace("1.", "2.").replace("Small", "Medium"), *rows[7:]],
                 "numbering gap": [r.replace("3.", "5.") for r in rows],
                 "no free-text row": [r.replace("Type something else", "Huge") for r in rows],
                 "text under the footer": [*rows, "❯ typed"]}
        for name, bad in cases.items():
            with self.subTest(name):
                self.assertIsNone(nav.inspect(frame(bad), "%4", "123", "claude"))

    def test_another_program_showing_the_same_rows_is_ignored(self):
        self.assertIsNone(nav.inspect(frame(SCREENS["single"], program="vim"), "%4", "123", "claude"))


class ConfirmWalks(unittest.TestCase):
    def test_single_choice_is_selected_then_entered(self):
        dialog = AskDialog([("Size", "Which size?", ["Small", "Medium", "Large"], False)])
        dialog.answer(target=2)
        self.assertEqual(dialog.keys, ["Down", "Down", "Enter"])
        self.assertEqual(dialog.result, ["Large"])

    def test_free_text_row_cannot_be_the_answer(self):
        dialog = AskDialog([("Size", "Which size?", ["Small", "Medium"], False)])
        with self.assertRaises(ValueError):
            dialog.answer(target=2)
        self.assertEqual(dialog.keys, [])

    def test_multi_select_ticks_then_confirms_on_its_last_row(self):
        dialog = AskDialog([("Tags", "Which tags?", ["Alpha", "Beta", "Gamma"], True)])
        dialog.answer(checked=[True, False, True, False, False])
        self.assertEqual(dialog.keys, ["Space", "Down", "Down", "Space", "Down", "Down", "Enter"])
        self.assertEqual(dialog.result, [["Alpha", "Gamma"]])

    def test_walk_crosses_the_free_text_row_without_typing(self):
        dialog = AskDialog([("Tags", "Which tags?", ["Alpha", "Beta"], True)])
        dialog.row = 3  # the person left the highlight on Submit
        dialog.answer(checked=[False, True, False, False])
        self.assertEqual(dialog.keys, ["Up", "Up", "Space", "Down", "Down", "Enter"])
        self.assertEqual(dialog.result, [["Beta"]])

    def test_several_questions_end_on_the_review_tab(self):
        dialog = AskDialog([("Color", "Which color?", ["Red", "Green", "Blue"], False),
                            ("Fruits", "Which fruits?", ["Apple", "Banana"], True)])
        dialog.answer(target=1)
        self.assertEqual((dialog.tab, dialog.result), (1, None))
        dialog.answer(checked=[False, True, False, False])
        review = dialog.read()
        self.assertEqual(review.labels, ["Submit answers", "Cancel"])
        self.assertIn("Fruits: ['Banana']", review.summary)
        dialog.answer(target=0)
        self.assertEqual(dialog.result, ["Green", ["Banana"]])

    def test_ticks_changed_in_the_terminal_stop_the_walk(self):
        dialog = AskDialog([("Tags", "Which tags?", ["Alpha", "Beta"], True)])
        stale = dialog.read().snapshot
        dialog.ticks[0][1] = True
        with self.assertRaises(nav.Changed):
            nav.reconcile(dialog.read, dialog.send, stale, None, [True, False, False, False], confirm_cache=True)
        self.assertEqual(dialog.keys, [])

    def test_plain_positioning_still_leaves_the_confirm_key_to_the_person(self):
        dialog = AskDialog([("Size", "Which size?", ["Small", "Medium"], False)])
        menu = dialog.read()
        nav.reconcile(dialog.read, dialog.send, menu.snapshot, 1, None)
        self.assertEqual((dialog.keys, dialog.result), (["Down"], None))


def kimi_switch(selected=0, *, notes=(), status=(" K3.1 Pro thinking: high  ~/work", " context: 41% (410k/1M)"),
                title="Switch model?\x1b[0m\x1b[2m  K3.1 Pro → K3.2"):
    choices = [("Start a new session", "No extra cost · best for a new task"),
               ("Compact and continue", "Lower cost and better output quality when continuing this session"),
               ("Continue as-is", "Output quality may suffer · cache loss may increase token usage"),
               ("Cancel", "Stay on the current model")]
    rows = [" " + "─" * 30, "  \x1b[1;36m" + title + "\x1b[0m", "  \x1b[2m↑↓ navigate · Enter select · Esc cancel\x1b[0m", ""]
    rows += ["  " + note for note in notes]
    for i, (label, detail) in enumerate(choices):
        rows.append(("   \x1b[36m❯ \x1b[1m" if i == selected else "     ") + label + "\x1b[0m" + " " * (24 - len(label)) + detail)
    return [*rows, "", " " + "─" * 30, *status]


class KimiSwitchDialog(unittest.TestCase):
    def detect(self, rows):
        return nav.inspect(viewport(rows, cursor=0, width=120), "%4", "123", "kimi")

    def test_model_switch_is_read_and_can_be_confirmed(self):
        menu = self.detect(kimi_switch(1))
        self.assertEqual(menu.labels, ["Start a new session", "Compact and continue", "Continue as-is", "Cancel"])
        self.assertEqual(menu.selected, 1)
        self.assertIn("K3.1 Pro → K3.2", menu.summary)
        self.assertEqual(menu.descriptions[1], "压缩后继续，保留当前话题。")
        self.assertTrue(menu.confirmable)
        self.assertEqual(self.detect(kimi_switch(3)).identity, menu.identity)
        self.assertTrue(nav.possible("\n".join(kimi_switch())))

    def test_hint_lines_above_the_choices_are_kept_as_context(self):
        menu = self.detect(kimi_switch(notes=("The new model has a smaller context window.",)))
        self.assertEqual(len(menu.labels), 4)
        self.assertIn("smaller context window", menu.summary)
        self.assertNotEqual(menu.identity, self.detect(kimi_switch()).identity)

    def test_effort_switch_uses_the_same_dialog(self):
        menu = self.detect(kimi_switch(title="Switch effort from high to low?"))
        self.assertEqual(menu.question, "Kimi 切换推理强度前需要确认")

    def test_confirm_moves_then_enters(self):
        state = {"selected": 0, "keys": []}

        def read():
            return self.detect(kimi_switch(state["selected"])) if "done" not in state else None

        def send(menu, key):
            nav.guarded_key_args(menu, key)
            state["keys"].append(key)
            if key == "Enter":
                state["done"] = state["selected"]
            else:
                state["selected"] += 1 if key == "Down" else -1
            return True

        nav.reconcile(read, send, read().snapshot, 1, None, confirm_cache=True)
        self.assertEqual((state["keys"], state["done"]), (["Down", "Enter"], 1))

    def test_dialog_must_sit_on_the_status_bar(self):
        self.assertIsNone(self.detect(kimi_switch(status=(" a reply line", " another", " third"))))
        self.assertIsNone(self.detect([r.replace("❯ ", "  ") for r in kimi_switch()]))

    def test_cache_prompt_is_read_in_the_default_permission_mode(self):
        from tests.test_kimi_cache_hint import cache_rows
        rows = [*cache_rows()[:-1], " K3.1 Pro thinking: high  …/work    /model: switch model", " context: 1% (51/1M)"]
        menu = self.detect(rows)
        self.assertEqual(menu.blocking_reason, "kimi_cache_expiry")
        self.assertTrue(menu.confirmable)


if __name__ == "__main__":
    unittest.main()
