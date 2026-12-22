"""LINE「选一个」共用件（``pearnly_core.line_ui.pick``，评估 docs/work/2026-12-18-line-pick-prompts-评估.md）。纯函数，不导入 Frappe。

- 12 个以内（含占名额的快捷项）直接列、不出打字那句；13 个起两行请打字；
- 打字结果列前 12 个，还有更多时末行请多输入几个字，不悄悄截断；
- 12 这个上限只在共用件定义，三个产品的 LINE「选一个」都引用它（不另写一个 12）。

    python3 tests/test_core_line_pick.py
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.line_ui import labels, pick  # noqa: E402

FIRST, SECOND, MORE = "选择仓库", "输入仓库名称或编号查找", "结果过多"


class Ask(unittest.TestCase):
    def test_the_limit_leaves_one_quick_reply_for_cancel(self):
        self.assertEqual(pick.LIMIT, 12)  # LINE 快捷回复最多 13 个
        self.assertTrue(pick.listable(12))
        self.assertFalse(pick.listable(13))

    def test_twelve_are_listed_without_the_typing_line(self):
        labels = [f"仓 {n}" for n in range(1, 13)]
        text = pick.ask(FIRST, SECOND, labels)
        self.assertEqual(text.splitlines()[0], FIRST)
        self.assertEqual(text.splitlines()[-1], "12. 仓 12")
        self.assertNotIn(SECOND, text)

    def test_thirteen_ask_to_type_with_two_lines(self):
        labels = [f"仓 {n}" for n in range(1, 14)]
        self.assertEqual(pick.ask(FIRST, SECOND, labels).splitlines(), [FIRST, SECOND])

    def test_fixed_quick_items_count_toward_the_twelve(self):
        # 「不记部门」「上次使用」这类快捷项占名额：11 个部门 + 不记部门 = 12 仍列；12 个 + 不记部门 = 13 请打字
        self.assertTrue(pick.listable(11 + 1))
        self.assertFalse(pick.listable(12 + 1))

    def test_note_extra_lines_and_unnumbered_lists(self):
        text = pick.ask(FIRST, SECOND, count=40, note="没有找到「x」", extra=["上次使用：A"])
        self.assertEqual(text.splitlines(), ["没有找到「x」", FIRST, SECOND, "上次使用：A"])
        self.assertEqual(pick.ask(FIRST, SECOND, ["A", "B"], listed=False), FIRST)  # 按钮就是全名：正文不再列编号


class Results(unittest.TestCase):
    def test_up_to_twelve_are_all_listed(self):
        labels = [f"W{n:02d}" for n in range(1, 13)]
        text = pick.results("找到 12 个", labels, False, MORE)
        self.assertEqual(text.splitlines()[-1], "12. W12")
        self.assertNotIn(MORE, text)

    def test_more_than_twelve_list_twelve_and_never_cut_silently(self):
        for count in (13, 21, 30):
            labels = [f"W{n:02d}" for n in range(1, count + 1)]
            lines = pick.results(f"找到 {count} 个", labels, False, MORE).splitlines()
            self.assertEqual(lines[0], f"找到 {count} 个")
            self.assertEqual(lines[12], "12. W12")
            self.assertEqual(lines[-1], MORE, count)  # 列不下的一定有末行那句
            self.assertEqual(len(lines), 14)
        # 调用方只多取了一个、不知道总数：``more`` 照样出末行
        self.assertEqual([pick.sure(text) for text in ("7", "๑๒", "500", "0042", "acme", "a1")], [False, False, False, True, True, True])
        self.assertEqual(pick.results("找到 12+ 个", ["A"] * 12, True, MORE).splitlines()[-1], MORE)


class FitLines(unittest.TestCase):
    """一条消息装不下全部行：列到装得下为止，末行说还有几行（限制整改 M36，原来超过 5000 字整条发不出、卡片永远不出）。"""

    def test_everything_fits_without_a_last_line(self):
        self.assertEqual(labels.fit_lines(["Choose", ""], ["1. Ice", "2. Cup"], str), "Choose\n1. Ice\n2. Cup")

    def test_what_does_not_fit_is_counted(self):
        rows = [f"{n}. {'น้ำแข็งหลอด ' * 8}" for n in range(1, 121)]
        text = labels.fit_lines(["Choose"], rows, lambda left: f"{left} more")
        lines = text.split("\n")
        self.assertLessEqual(len(text.encode("utf-16-le")) // 2, labels.MESSAGE_MAX)
        self.assertEqual(lines[1:-1], rows[:len(lines) - 2])
        self.assertEqual(lines[-1], f"{120 - (len(lines) - 2)} more")
        self.assertGreater(len(lines), 30)

    def test_wide_characters_count_twice_as_line_does(self):
        text = labels.fit_lines([], ["😀" * 30] * 100, lambda left: f"{left} more")
        self.assertLessEqual(len(text.encode("utf-16-le")) // 2, labels.MESSAGE_MAX)
        self.assertTrue(text.endswith(" more"))


class OneLimit(unittest.TestCase):
    CALLERS = ["apps/pearnly_core/pearnly_core/write_precheck/line_ask.py", "apps/pearnly_cowork/pearnly_cowork/line/flow.py",
               "apps/pearnly_cowork/pearnly_cowork/line/items.py", "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_flow.py",
               "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_collection.py",
               "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_items.py"]

    def test_callers_use_the_shared_limit_and_define_no_twelve_of_their_own(self):
        for path in self.CALLERS:
            source = (ROOT / path).read_text(encoding="utf-8")
            self.assertIn("pick", source, path)
            self.assertIsNone(re.search(r"^(MAX_CHOICES|MAX_RESULTS)\s*=\s*12\b", source, re.M), path)
            self.assertNotIn("[:12]", source, path)


if __name__ == "__main__":
    unittest.main()
