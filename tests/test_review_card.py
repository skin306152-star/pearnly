"""复核卡的票面与标记（`pearnly_core.write_precheck.review`；第 2 批识别后复核卡，设计 0.2 / 0.3，主会话 11-10 审定）。

锁住：票面行的形状；标记只标不拦（税号校验位、分店位数、未税 + 税额 ≠ 合计、税额与 7% 差 1 泰铢以上、明细金额 / 明细合计），
写不进 Express 的才挡（单号空、日期不是日期、金额不是数字）；佛历日期换公历；改一格后标记重算（改对了标记消失）；不能改的格是
程序错；确认后又改过的票不写。纯函数，直接载入真模块。
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "apps/pearnly_core/pearnly_core"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


for package in ("pearnly_core", "pearnly_core.tax_documents", "pearnly_core.write_precheck"):
    sys.modules.setdefault(package, types.ModuleType(package))
_load("pearnly_core.tax_documents.amounts", CORE / "tax_documents/amounts.py")
sys.modules["pearnly_core.tax_documents"].codes = _load("pearnly_core.tax_documents.codes", CORE / "tax_documents/codes.py")
sys.modules["pearnly_core.tax_documents"].unsure = _load("pearnly_core.tax_documents.unsure", CORE / "tax_documents/unsure.py")
review = _load("pearnly_core.write_precheck.review", CORE / "write_precheck/review.py")

GOOD_TAX = "0105561077332"  # 校验位对
ROW = {"doc_no": "IV69/00751", "party_name": "บมจ.บิ๊กซี", "party_tax": GOOD_TAX, "party_branch": "00000", "date": "2026-10-01",
       "subtotal": "268.00", "vat": "18.76", "total": "286.76",
       "lines": [{"description": "น้ำแข็งหลอด", "qty": "4", "unit_price": "67.00", "amount": "268.00"}]}


class TypeCellTests(unittest.TestCase):
    """「单据类型」一格（用户 12-22：误判成借项 / 贷项单，都能改）。"""
    ROW = {"doc_id": "D1", "marks": ["amount"], "cells": {"total": "amount"}, "blocking": [], "editable": ["doc_no"]}

    def test_only_a_note_or_a_type_a_person_picked_shows_the_cell(self):
        self.assertEqual(review.with_type(self.ROW, "tax_invoice", "", str), self.ROW)
        row = review.with_type(self.ROW, "debit_note", "debit_note", lambda text: "T:" + text)
        self.assertEqual((row["blocking"], row["marks"], row["cells"]["doc_type"]), (["doc_type"], ["doc_type", "amount"], "doc_type"))
        self.assertIn("doc_type", row["editable"])
        self.assertEqual((row["doc_type"]["label"], row["doc_type"]["value"]), ("T:Document type", "debit_note"))
        self.assertIn({"code": "debit_note", "name": "T:Debit Note"}, row["doc_type"]["options"])
        self.assertEqual(len({option["code"] for option in row["doc_type"]["options"]}), len(row["doc_type"]["options"]))
        kept = review.with_type(self.ROW, "tax_invoice", "", str, chosen=True)  # 改过的留着这一格，改错了能改回去
        self.assertEqual((kept["blocking"], kept["doc_type"]["value"]), ([], "tax_invoice"))

    def test_a_value_outside_the_options_is_refused(self):
        self.assertEqual(review.picked_type("receipt"), "receipt")
        for wrong in ("", "invoice", None):
            self.assertRaises(review.ReviewError, review.picked_type, wrong)


class FaceTests(unittest.TestCase):
    def test_a_face_keeps_known_cells_and_turns_a_buddhist_date_into_gregorian(self):
        row = review.face({**ROW, "date": "2569-10-01", "pages": "x", "lines": [{**ROW["lines"][0], "other": 1}]})
        self.assertEqual(set(row), set(review.FIELDS) | {"lines"})
        self.assertEqual(row["date"], "2026-10-01")
        self.assertEqual(set(row["lines"][0]), set(review.LINE_FIELDS))

    def test_a_quantity_reads_without_trailing_zeros(self):
        shown = lambda qty: review.face({**ROW, "lines": [{**ROW["lines"][0], "qty": qty}]})["lines"][0]
        self.assertEqual([shown(qty)["qty"] for qty in ("3.00", 3.0, "1.50", "1,000.00", "0.00", "100", "", "3 ลัง", "abc")],
                         ["3", "3", "1.5", "1,000", "0", "100", "", "3 ลัง", "abc"])
        self.assertEqual(shown("3.00")["unit_price"], "67.00")   # 金额照旧

    def test_a_clean_ticket_has_no_marks(self):
        self.assertEqual(review.check(review.face(ROW)), {"marks": [], "cells": {}, "blocking": []})


class MarkTests(unittest.TestCase):
    def marks(self, **change):
        return review.check(review.face({**ROW, **change}))

    def test_tax_id_and_branch(self):
        self.assertEqual(self.marks(party_tax="0105561077333")["cells"], {"party_tax": "tax_id"})  # 校验位错
        self.assertEqual(self.marks(party_tax="010556107733")["cells"], {"party_tax": "tax_id"})  # 12 位
        self.assertEqual(self.marks(party_branch="0001")["cells"], {"party_branch": "tax_id"})
        self.assertEqual(self.marks(party_tax="", party_branch="")["marks"], [])  # 没有的不标（简易税票）

    def test_amounts_are_marked_not_blocked(self):
        out = self.marks(total="290.00")
        self.assertEqual((out["cells"], out["blocking"]), ({"total": "amount"}, []))
        self.assertEqual(self.marks(vat="25.00", total="293.00")["cells"], {"vat": "amount"})  # 与 7% 差 1 泰铢以上
        self.assertEqual(self.marks(vat="18.00", total="286.00")["marks"], [])  # 差 1 泰铢内算平
        out = self.marks(lines=[{**ROW["lines"][0], "amount": "260.00"}])
        self.assertEqual(out["cells"], {"lines.0.amount": "amount", "subtotal": "amount"})

    def test_what_cannot_go_into_express_blocks_that_ticket(self):
        out = self.marks(doc_no="", date="31/10", total="abc")
        self.assertEqual(sorted(out["blocking"]), ["date", "doc_no", "total"])
        self.assertEqual(out["marks"], ["number", "amount", "date"])  # 按 MARKS 顺序
        self.assertEqual(self.marks(date="2026-02-30")["blocking"], ["date"])
        # 明细里不是数字的格同样写不进账本（12-04 真机 E9：数量填 abc）
        out = self.marks(lines=[{"description": "x", "qty": "abc", "unit_price": "67.00", "amount": "268.00"}])
        self.assertEqual(out["blocking"], ["lines.0.qty"])
        self.assertEqual(out["cells"]["lines.0.qty"], "amount")
        self.assertEqual(self.marks(lines=[{"description": "x", "qty": "", "unit_price": "", "amount": ""}])["blocking"], [])   # 空着不算


class EditTests(unittest.TestCase):
    def test_fixing_a_cell_clears_its_mark_and_keeps_what_the_person_typed(self):
        wrong = review.face({**ROW, "total": "290.00"})
        self.assertEqual(review.check(wrong)["marks"], ["amount"])
        fixed, marks = review.edit(wrong, "total", "286.76")
        self.assertEqual((fixed["total"], marks["marks"]), ("286.76", []))
        kept, marks = review.edit(fixed, "party_tax", "123")  # 校验不过也存，只标格子
        self.assertEqual((kept["party_tax"], marks["cells"]), ("123", {"party_tax": "tax_id"}))
        dated, _marks = review.edit(fixed, "date", "2569-11-02")
        self.assertEqual(dated["date"], "2026-11-02")
        lined, marks = review.edit(fixed, "lines.0.qty", "5")
        self.assertEqual(marks["cells"], {"lines.0.amount": "amount"})

    def test_cells_that_cannot_be_changed_are_programming_errors(self):
        for field in ("pages", "lines.3.amount", "lines.0.other", "lines.x.qty", "docnum"):
            with self.assertRaises(review.ReviewError):
                review.edit(review.face(ROW), field, "1")


class LineTests(unittest.TestCase):
    """明细加一行 / 删一行（P3 手工新建的空白票、Cowork 改识别结果）：同改一格，回新票面与新标记。"""

    def test_add_appends_an_empty_line_and_remove_drops_that_line(self):
        added, _marks = review.edit(review.face(ROW), review.ADD_LINE, "")
        self.assertEqual(len(added["lines"]), len(ROW["lines"]) + 1)
        self.assertEqual(added["lines"][-1], {key: "" for key in review.LINE_FIELDS})
        filled = added
        for column, value in (("description", "Pen"), ("qty", "1"), ("unit_price", "10"), ("amount", "10")):
            filled, marks = review.edit(filled, f"lines.1.{column}", value)
        self.assertEqual(marks["cells"], {"subtotal": "amount"})      # 明细合计对不上未税：只标不拦
        removed, marks = review.edit(filled, "lines.1.remove", "")
        self.assertEqual([line["description"] for line in removed["lines"]], ["น้ำแข็งหลอด"])
        self.assertEqual(marks["cells"], {})
        self.assertEqual(review.line_op("lines.add"), ("add", -1))
        self.assertEqual(review.line_op("lines.2.remove"), ("remove", 2))
        self.assertEqual(review.line_op("lines.2.qty"), ("", -1))

    def test_a_long_invoice_keeps_every_line(self):
        # 12-15 longinv：260 行长单原先截到 200 行，后 60 行看不到、改不了，行合计按截断的算会误标、加行被拒
        rows = [{"description": f"row {n}", "qty": "1", "unit_price": "10", "amount": "10"} for n in range(260)]
        face = review.face(dict(ROW, subtotal="2600.00", vat="182.00", total="2782.00", lines=rows))
        self.assertEqual(len(face["lines"]), 260)
        self.assertNotIn("subtotal", review.check(face)["cells"])
        edited, _marks = review.edit(face, "lines.259.qty", "2")
        self.assertEqual(edited["lines"][259]["qty"], "2")
        self.assertEqual(len(review.edit(face, review.ADD_LINE, "")[0]["lines"]), 261)

    def test_removing_a_line_that_is_not_there_is_a_programming_error(self):
        for field in ("lines.9.remove", "lines.x.remove"):
            with self.assertRaises(review.ReviewError):
                review.edit(review.face(ROW), field, "")


class ConfirmTests(unittest.TestCase):
    def test_only_a_confirmed_ticket_not_changed_since_is_written(self):
        self.assertTrue(review.still_confirmed(3, 3))
        self.assertFalse(review.still_confirmed(3, 4))  # 确认后又改过
        self.assertFalse(review.still_confirmed(None, 3))  # 没确认过

class UnsettledTests(unittest.TestCase):
    """识别定不下来的栏（claude_ocr.segments.unsettle）：格里还是读出的值就标出，人改过就不标；不拦。"""

    def test_an_unsettled_number_is_marked_until_someone_changes_it(self):
        unsettled = review.unsettled_face({"invoice_number": "IV69/00751"}, "seller")
        self.assertEqual(unsettled, {"doc_no": "IV69/00751"})
        got = review.check(review.face(ROW), unsettled)
        self.assertEqual(got, {"marks": ["number"], "cells": {"doc_no": "number"}, "blocking": []})
        fixed = review.check(review.face({**ROW, "doc_no": "IV69/00757"}), unsettled)
        self.assertEqual(fixed, {"marks": [], "cells": {}, "blocking": []})

    def test_party_side_follows_direction_and_own_tax_marks_the_row_only(self):
        purchase = review.unsettled_face({"seller_tax": GOOD_TAX, "buyer_tax": ""}, "seller")
        self.assertEqual(purchase, {"party_tax": GOOD_TAX, "own_tax": ""})
        got = review.check(review.face(ROW), purchase)
        self.assertEqual(got["cells"], {"party_tax": "tax_id"})
        self.assertEqual(got["marks"], ["tax_id"])
        sales = review.unsettled_face({"buyer_tax": GOOD_TAX}, "buyer")
        self.assertEqual(sales, {"party_tax": GOOD_TAX})
        self.assertEqual(review.check(review.face(ROW), {"own_tax": ""})["marks"], ["tax_id"])
        self.assertEqual(review.check(review.face(ROW), {"own_tax": ""})["cells"], {})

    def test_a_value_filled_in_after_reading_is_not_marked(self):
        now = {"buyer_tax": GOOD_TAX, "invoice_number": "IV69/00751"}
        self.assertEqual(review.unsettled_face({"buyer_tax": "", "invoice_number": "IV69/00751"}, "seller", now),
                         {"doc_no": "IV69/00751"})

    def test_nothing_unsettled_changes_nothing(self):
        self.assertEqual(review.unsettled_face(None, "seller"), {})
        self.assertEqual(review.check(review.face(ROW), {}), review.check(review.face(ROW)))


if __name__ == "__main__":
    unittest.main()
