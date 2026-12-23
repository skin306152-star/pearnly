"""导出的 Excel 打印时不切栏（D-75，12-24）：规则只有 `pearnly_core.exports.print_setup` 一份，三个产品每一份导出都要过它。"""
from __future__ import annotations

import importlib.util
import re
import sys
import unittest
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))

MAKES = re.compile(r"\bWorkbook\(\)|\bmake_xlsx\(")
# 不给人打印的：交给 MR.ERP 导入的文件，格式要与它的模板逐字节一样
MACHINE = {"apps/pearnly_core/pearnly_core/mrerp/push/xlsx/generator.py"}
# 三种复核表都在 `theme.apply` 里统一写
THEMED = "theme.apply("


def makers():
    for path in sorted((ROOT / "apps").rglob("*.py")):
        name = path.relative_to(ROOT).as_posix()
        if path.name.startswith("test_") or "/tests/" in name:
            continue
        text = path.read_text(encoding="utf-8")
        if MAKES.search(text):
            yield name, text


class EveryExport(unittest.TestCase):
    def test_every_workbook_we_hand_out_goes_through_the_print_setup(self):
        found = dict(makers())
        self.assertGreater(len(found), 15)
        self.assertLessEqual(MACHINE, set(found))
        missing = [name for name, text in found.items() if name not in MACHINE
                   and "print_setup.fit" not in text and THEMED not in text]
        self.assertEqual(missing, [], "新的 Excel 导出：存盘前调 pearnly_core.exports.print_setup.fit，否则打印时右边几栏会切到别的页")
        theme = (ROOT / "apps/pearnly_cowork/pearnly_cowork/reconciliation/export/theme.py").read_text(encoding="utf-8")
        self.assertIn("print_setup.fit(book)", theme)

    def test_every_workbook_in_a_file_with_several_is_covered(self):
        for name, text in makers():
            if name in MACHINE or THEMED in text or "def _save(" in text:   # `_save` 一处存盘，里面写
                continue
            with self.subTest(name):
                self.assertEqual(len(MAKES.findall(text)), len(re.findall(r"print_setup\.fit(?:ted)?\(", text)))


@unittest.skipUnless(importlib.util.find_spec("openpyxl"), "openpyxl 在生产镜像里（候选检查跑）")
class Fit(unittest.TestCase):
    def book(self, *widths, rows=3):
        from openpyxl import Workbook
        from openpyxl.utils import get_column_letter

        book = Workbook()
        for _row in range(rows):
            book.active.append(["x"] * len(widths))
        for index, width in enumerate(widths, 1):
            if width:
                book.active.column_dimensions[get_column_letter(index)].width = width
        return book

    def setup(self, book, **kwargs):
        from openpyxl import load_workbook
        from pearnly_core.exports import print_setup

        print_setup.fit(book, **kwargs)
        out = BytesIO()
        book.save(out)
        sheet = load_workbook(BytesIO(out.getvalue())).active
        self.assertTrue(sheet.sheet_properties.pageSetUpPr.fitToPage)
        self.assertEqual((str(sheet.page_setup.paperSize), sheet.page_setup.fitToHeight), ("9", 0))
        return sheet

    def test_a_table_that_fits_stays_upright_and_a_wider_one_turns_and_shrinks_to_one_page(self):
        for widths, wanted in (((20, 20, 20), "portrait"), ((0,) * 10, "portrait"), ((12,) * 14, "landscape"), ((25,) * 11, "landscape")):
            with self.subTest(widths):
                sheet = self.setup(self.book(*widths))
                self.assertEqual((sheet.page_setup.orientation, sheet.page_setup.fitToWidth), (wanted, 1))
                self.assertFalse(sheet.print_title_cols)

    def test_a_table_too_wide_to_read_on_one_page_uses_the_fewest_pages_and_repeats_its_first_column(self):
        sheet = self.setup(self.book(*[18] * 43), header=1)
        self.assertEqual((sheet.page_setup.orientation, sheet.page_setup.fitToWidth), ("landscape", 3))
        self.assertEqual((sheet.print_title_rows, sheet.print_title_cols), ("$1:$1", "$A:$A"))

    def test_hidden_columns_take_no_room(self):
        book = self.book(*[20] * 12)
        for letter in "EFGHIJKL":
            book.active.column_dimensions[letter].hidden = True
        self.assertEqual(self.setup(book).page_setup.orientation, "portrait")

    def test_columns_with_a_width_but_nothing_in_them_take_no_room(self):
        book = self.book(18, 18, 18)
        for letter in "DEFGHIJK":
            book.active.column_dimensions[letter].width = 18
        sheet = self.setup(book)
        self.assertEqual((sheet.page_setup.orientation, book.active.max_column), ("portrait", 3))

    def test_the_repeated_heading_is_the_row_above_the_frozen_pane_unless_told(self):
        book = self.book(10, 10, rows=8)
        self.assertFalse(self.setup(book).print_title_rows)
        book.active.freeze_panes = "C5"
        self.assertEqual(self.setup(book).print_title_rows, "$4:$4")
        self.assertEqual(self.setup(book, header=(1, 6)).print_title_rows, "$1:$6")

    def test_a_file_already_saved_keeps_its_content(self):
        from openpyxl import load_workbook
        from pearnly_core.exports import print_setup

        out = BytesIO()
        self.book(*[14] * 12).save(out)
        sheet = load_workbook(BytesIO(print_setup.fitted(out.getvalue()))).active
        self.assertEqual((sheet["L3"].value, sheet.column_dimensions["L"].width), ("x", 14))
        self.assertEqual((sheet.page_setup.orientation, sheet.print_title_rows), ("landscape", "$1:$1"))


if __name__ == "__main__":
    unittest.main()
