#!/usr/bin/env python3
"""识别的标准结果（``pearnly_core.recognition_job.outcome``，2026-12-22 识别共用框架第 1 步）。只用标准库，不连站点。"""
import ast
import copy
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPS = ROOT / "apps"
sys.path.insert(0, str(APPS / "pearnly_core"))

from pearnly_core.recognition_job import outcome  # noqa: E402
from pearnly_core.tax_documents import codes, payment_terms  # noqa: E402

SELLER, OWN = "0105546015062", "0105500000127"  # 虚构税号，校验位成立
# 票面规则只在共用层按一个次序用：产品里不得再直接调
RULES = {"with_own_buyer", "settle", "document_type", "settled", "reading_stages"}
CONVERTERS = ("pearnly_cowork/pearnly_cowork/ocr/execution/claude.py", "pearnly_erp_portal/pearnly_erp_portal/recognition/claude.py")


def doc(**changes):
    return {"page": 1, "invoice_number": "A1", "date": "2026-12-01", "seller_name": "ร้านตัวอย่าง", "seller_tax": SELLER,
            "seller_branch": "สาขาที่ 3", "buyer_name": "ชื่อที่พิมพ์", "buyer_tax": OWN, "buyer_branch": "สำนักงานใหญ่", "total": "107.00",
            "vat": "7.00", "subtotal": "100.00", "payment_method": "เงินสด", "notes": None,
            "lines": [{"description": "น้ำแข็ง", "qty": "1", "unit": "ถุง", "amount": "100.00"}, {"description": "", "qty": "0"}]} | changes


def answer(*docs, **changes):
    return {"read": {"doc_kind": "tax_invoice", "entry": "enter", "copy_marking": "none", "documents": list(docs), "uncertain": []},
            "stages": [{"model": "haiku"}, {"model": "opus"}, {"model": "haiku", "purpose": "lines"}], "escalated": True, "why": ["w"],
            "usd": 0.1, "seconds": 3, "where": "oracle"} | changes


class Standard(unittest.TestCase):
    def test_the_printed_rules_are_applied_once_in_order(self):
        given = answer(doc())
        before = copy.deepcopy(given)
        got = outcome.of(given, OWN, "บริษัท ของเรา จำกัด")
        [one] = got.documents
        self.assertEqual((one.doc["buyer_name"], one.doc["seller_branch"], one.doc["buyer_branch"], one.doc["seller_branch_text"]),
                         ("บริษัท ของเรา จำกัด", "00003", "00000", "สาขาที่ 3"))
        self.assertEqual(len(one.doc["lines"]), 1)  # 全空行去掉
        self.assertEqual(one.doc["lines"][0]["unit"], "ถุง")  # 字段一个不少
        self.assertEqual((one.document_type, one.page), (codes.TAX_INVOICE, 1))
        self.assertEqual(one.paid, payment_terms.settled(one.doc, one.document_type))
        self.assertEqual((got.models, got.why, got.escalated, got.usd, got.where), (("haiku", "opus"), ("w",), True, 0.1, "oracle"))
        self.assertEqual(given, before)  # 不改识别的原话

    def test_a_missed_vat_is_filled_only_when_the_figures_prove_it(self):
        """税前与总额恰好差 7%、只有税额没读到：补上差额（12-24 D-51）。别的都不动：票上没有税的正式税票很多，不能按 7% 拆。"""
        for given, vat in (({"vat": None}, "7.00"), ({"vat": " "}, "7.00"), ({"vat": None, "currency": "THB"}, "7.00"),
                           ({"vat": None, "subtotal": "1,234.56", "total": "1,320.98"}, "86.42"),
                           ({"vat": None, "subtotal": "110.00", "discount": "10.00"}, "7.00"),   # 小计是折扣前
                           ({"vat": None, "discount": "10.00"}, "7.00"),                          # 小计是折扣后
                           ({"vat": "0.00"}, "0.00"), ({"vat": None, "subtotal": None}, None), ({"vat": None, "subtotal": "107.00"}, None),
                           ({"vat": None, "subtotal": "98.00"}, None), ({"vat": None, "currency": "USD"}, None),
                           ({"vat": None, "subtotal": "NaN"}, None), ({"vat": None, "total": "-107.00", "subtotal": "-100.00"}, None)):
            with self.subTest(given=given):
                self.assertEqual(outcome.of(answer(doc(**given))).documents[0].doc.get("vat"), vat)

    def test_which_documents_get_the_missed_vat(self):
        """只有税票、有卖方税号、没写免税的才补；补了的带记号，含税 / 未税照明细再定一次。"""
        def one(kind="tax_invoice", **changes):
            given = answer(doc(vat=None, **changes))
            given["read"]["doc_kind"] = kind
            [got] = outcome.of(given).documents
            return got.doc.get("vat"), got.vat_filled
        self.assertEqual(one(), ("7.00", True))
        self.assertEqual(one("receipt_tax_invoice"), ("7.00", True))
        for kind, changes in (("receipt", {}), ("credit_note", {}), ("debit_note", {}), ("quotation", {}), ("tax_invoice", {"seller_tax": None}),
                              ("tax_invoice", {"notes": "ยกเว้นภาษีมูลค่าเพิ่ม"}), ("tax_invoice", {"lines": [{"description": "Non-VAT fee", "amount": "100.00"}]})):
            with self.subTest(kind=kind, changes=changes):
                self.assertEqual(one(kind, **changes), (None, False))
        self.assertFalse(outcome.of(answer(doc())).documents[0].vat_filled)
        for amount, mode in (("107.00", "inclusive"), ("100.00", "exclusive")):
            [got] = outcome.of(answer(doc(vat=None, price_mode=None, lines=[{"description": "น้ำแข็ง", "amount": amount}]))).documents
            self.assertEqual(got.doc["price_mode"], mode)

    def test_marks_travel_with_the_document(self):
        given = answer(doc(marked_cancelled=True, unsettled={"date": "x"}), doc(page=None))
        given["read"]["copy_marking"] = "copy"
        first, second = outcome.of(given | {"pages_unread": [4, 5]}).documents
        self.assertEqual((first.cancelled, dict(first.unsettled), first.copy), (True, {"date": "x"}, True))
        self.assertEqual((second.cancelled, dict(second.unsettled), second.page), (False, {}, None))
        self.assertEqual(outcome.of(given | {"pages_unread": [4, 5]}).pages_unread, (4, 5))

    def test_unreadable_and_empty_answers(self):
        for read in (None, {}):
            got = outcome.of({"read": read})
            self.assertEqual((got.ok, got.documents, got.models, got.pages_unread), (False, (), (), ()))
        skipped = outcome.of(answer() | {"read": {"doc_kind": "quotation", "entry": "skip"}})
        self.assertEqual((skipped.ok, skipped.kind, skipped.documents), (True, "quotation", ()))


class Boundary(unittest.TestCase):
    def test_it_loads_without_the_framework_or_io(self):
        code = ("import sys; sys.path.insert(0, %r); import pearnly_core.recognition_job.outcome; "
                "print(sorted({m.split('.')[0] for m in sys.modules} & {'frappe', 'requests', 'anthropic', 'redis', 'PIL', 'pymupdf'}))"
                % str(APPS / "pearnly_core"))
        self.assertEqual(subprocess.run([sys.executable, "-S", "-c", code], capture_output=True, text=True, check=True).stdout.strip(), "[]")

    def test_products_only_rename_the_fields(self):
        for path in CONVERTERS:
            tree = ast.parse((APPS / path).read_text())
            called = {node.func.attr for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
            self.assertFalse(called & RULES, f"{path}: 票面规则只在 recognition_job.outcome 里用")
            self.assertIn("of", called, path)

    def test_no_other_product_file_applies_the_whole_sequence(self):
        """别处新写一个转换时也要从标准结果出发：同时用到「补买方税号」和「规整」的产品代码不该再出现。"""
        found = [str(path.relative_to(APPS)) for path in APPS.glob("pearnly_*/pearnly_*/**/*.py")
                 if not path.is_relative_to(APPS / "pearnly_core") and not path.name.startswith("test_")
                 and "with_own_buyer(" in path.read_text() and "printed_parties.settle(" in path.read_text()]
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
