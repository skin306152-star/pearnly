"""写不了的票写明缺哪几项（用户 12-26；`express_rules.push.missing`）：判定收齐、两个产品与网页说同一句、四语齐，会停的票一张不变。"""
from __future__ import annotations

import csv
import re
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps" / app) for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal")]
frappe = sys.modules.setdefault("frappe", types.ModuleType("frappe"))
frappe._ = getattr(frappe, "_", lambda text, *a, **k: text)
frappe.local = getattr(frappe, "local", types.SimpleNamespace(lang="zh"))

from pearnly_core.express_rules.push import missing  # noqa: E402
from pearnly_core.express_rules.push.preflight import ExpressContext, preflight_express  # noqa: E402
from pearnly_core.write_precheck import review  # noqa: E402

OWN, OTHER = "0994000333444", "0107561000013"


def table(lang):
    out = {}
    for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal"):
        with (ROOT / f"apps/{app}/{app}/translations/{lang}.csv").open(encoding="utf-8", newline="") as handle:
            out.update({row[0]: row[1] for row in csv.reader(handle) if len(row) > 1})
    return out


class Judged(unittest.TestCase):
    ENDPOINT = {"id": "ep", "config": {"account_set": "DATAT", "fallback_acc": "A", "vat_input_acc": "V", "ap_acc": "P",
                                       "revenue_acc": "S", "vat_output_acc": "O", "ar_acc": "R"}}

    def reason(self, direction, **over):
        fields = {"seller_name": "Vendor Company", "buyer_name": "Buyer Company", "subtotal": "100", "vat": "7",
                  "seller_tax": OTHER if direction == "purchase" else OWN, "buyer_tax": OWN if direction == "purchase" else OTHER,
                  "document_type": "tax_invoice", "invoice_number": "INV1", "date": "2026-09-01", "total_amount": "107", **over}
        history = {"id": "h", "workspace_client_id": "c", "tenant_id": "t", "direction": direction, "invoice_no": fields["invoice_number"],
                   "invoice_date": fields["date"], "total_amount": fields["total_amount"], "pages": [{"fields": fields}]}
        found = preflight_express(self.ENDPOINT, history, context=ExpressContext(True, date(2026, 9, 21), OWN, "t", {}))
        return found.reason if found.blocked else ""

    def test_everything_missing_is_said_at_once(self):
        for direction, over, want in (
                ("purchase", {"seller_name": ""}, ["supplier_missing"]),
                ("sales", {"buyer_name": ""}, ["customer_missing"]),
                ("purchase", {"seller_name": "", "invoice_number": ""}, ["supplier_missing", "invoice_no_missing"]),
                ("sales", {"buyer_name": "", "invoice_number": ""}, ["customer_missing", "invoice_no_missing"]),
                ("purchase", {"invoice_number": "", "date": ""}, ["invoice_no_missing", "date_missing"]),
                ("sales", {"document_type": "receipt", "invoice_number": "", "date": ""}, ["invoice_no_missing", "date_missing"]),
                ("purchase", {"total_amount": ""}, ["total_missing"]),
                ("purchase", {"seller_name": "", "invoice_number": "", "date": "", "total_amount": ""},
                 ["supplier_missing", "invoice_no_missing", "date_missing", "total_missing"]),
                ("purchase", {"doc_kind": "tax_invoice", "subtotal": "", "vat": ""}, ["subtotal_missing", "vat_missing"])):
            with self.subTest(direction=direction, over=over):
                self.assertEqual(missing.items(self.reason(direction, **over)), want)

    def test_what_is_not_missing_keeps_its_own_sentence_and_what_was_written_still_is(self):
        self.assertEqual(self.reason("purchase", date=""), "bad_or_missing_date")
        self.assertEqual(self.reason("purchase", subtotal="90"), "amounts_not_consistent")
        self.assertEqual(self.reason("sales", buyer_name="", buyer_tax=""), "")          # 散客记现金客户
        self.assertEqual(self.reason("sales", buyer_name="เงินสด"), "")
        for kind in ("receipt", "simplified_tax_invoice", "payment_evidence"):
            self.assertEqual(self.reason("purchase", document_type=kind, invoice_number=""), "")
            # 单号没印不算缺：缺供应商时不顺带说缺单号
            self.assertEqual(missing.items(self.reason("purchase", document_type=kind, invoice_number="", seller_name="")), ["supplier_missing"])

    def test_the_line_card_knows_the_direction_declared_on_the_fields(self):
        from pearnly_core.express_rules.push import face_stop

        fields = {"document_type": "tax_invoice", "direction": "purchase", "subtotal": "100", "vat": "7", "total_amount": "107", "date": "2026-09-01"}
        said = lambda **over: missing.items(face_stop.express({"fields": {**fields, **over}}, today=date(2026, 9, 21)))  # noqa: E731
        self.assertEqual(said(), ["supplier_missing", "invoice_no_missing"])
        self.assertEqual(said(direction=""), ["invoice_no_missing"])   # 方向没定：不猜是供应商还是客户
        self.assertEqual(said(direction="expense"), ["supplier_missing", "invoice_no_missing"])   # 旧写法照推送同一个函数归一
        self.assertEqual(said(direction="income", buyer_tax=OTHER, invoice_number="A1"), ["customer_missing"])

    def test_a_line_card_offers_save_only_when_the_push_would_not_stop_on_the_face(self):
        """D-122：只缺对方 / 单号的票，出卡前（`face_stop`）和推送准备停在同一句；能写的照样不拦。"""
        from pearnly_core.express_rules.push import face_stop

        for direction in ("purchase", "sales"):
            party, tax = ("seller_name", "seller_tax") if direction == "purchase" else ("buyer_name", "buyer_tax")
            for kind in ("tax_invoice", "receipt", "simplified_tax_invoice", "payment_evidence", "other", ""):
                for over in ({}, {party: ""}, {"invoice_number": ""}, {party: "", "invoice_number": ""}, {party: "", tax: ""}, {party: "เงินสด"}):
                    with self.subTest(direction=direction, kind=kind, over=over):
                        fields = {"seller_name": "Vendor Company", "buyer_name": "Buyer Company", "document_type": kind, "direction": direction,
                                  "seller_tax": OTHER if direction == "purchase" else OWN, "buyer_tax": OWN if direction == "purchase" else OTHER,
                                  "subtotal": "100", "vat": "7", "total_amount": "107", "date": "2026-09-01", "invoice_number": "INV1", **over}
                        self.assertEqual(face_stop.express({"fields": fields}, today=date(2026, 9, 21)) or "",
                                         self.reason(direction, **{"document_type": kind, **over}))

    def test_old_and_unknown_items_are_not_guessed(self):
        for reason in ("low_confidence:vendor_missing", "low_confidence", "low_confidence:", "low_confidence:duplicate_suspected",
                       "low_confidence:supplier_missing,new_thing", "amounts_not_consistent", "", None):
            self.assertEqual(missing.items(reason), [], reason)


class Said(unittest.TestCase):
    SAID = {"zh": ("缺少供应商、单号", "缺少供应商、单号，请补充后重新提交"),
            "th": ("ไม่มีข้อมูลผู้จำหน่าย, เลขที่เอกสาร", "ไม่มีข้อมูลผู้จำหน่าย, เลขที่เอกสาร กรุณาเพิ่มแล้วส่งใหม่"),
            "en": ("Missing: Supplier, Document no.", "Missing: Supplier, Document no. Add it and submit again"),
            "ja": ("仕入先、伝票番号がありません", "仕入先、伝票番号がありません。追加して再送信してください")}

    def test_both_products_in_four_languages(self):
        with mock.patch.dict(sys.modules, {"pearnly_cowork.connections": types.SimpleNamespace(service=None),
                                           "pearnly_cowork.connections.service": types.ModuleType("service")}):
            from pearnly_cowork.push import export_facts
        from pearnly_erp_portal.express import pending

        for lang, (short, full) in self.SAID.items():
            words = table(lang)
            say = lambda text, *a, words=words, **k: words.get(text, text)  # noqa: E731
            with self.subTest(lang=lang), mock.patch.object(pending, "_", say), mock.patch.object(export_facts, "_", say), \
                    mock.patch.object(frappe.local, "lang", lang, create=True):
                reason = "low_confidence:supplier_missing,invoice_no_missing"
                self.assertEqual(pending.known_label(reason), short)
                self.assertEqual(export_facts.reason_text(reason), full)
                self.assertEqual(export_facts.reason_text("low_confidence:vendor_missing"), words["intake.error.low_confidence"])
            for key in missing.WORDS.values():
                self.assertTrue(words.get(key), (lang, key))

    def test_the_web_page_has_the_same_table(self):
        page = (ROOT / "apps/pearnly_cowork/pearnly_cowork/public/desk/intake-upload.js").read_text(encoding="utf-8")
        body = page.split("const MISSING = {", 1)[1].split("};", 1)[0]
        self.assertEqual(dict(re.findall(r'(\w+):\s*"(\w+)"', body)), missing.WORDS)


class Review(unittest.TestCase):
    """复核时没填好、写入时跳过的那几张：结果卡说实际那一项。"""

    def said(self, face, direction="purchase", **over):
        words = table("zh")
        row = {"direction": direction, "face": review.face(face), "blocking": review.check(review.face(face))["blocking"], **over}
        return review.blocked_text(row, lambda text: words.get(text, text), "zh")

    def test_each_case_says_what_it_is(self):
        good = {"doc_no": "A1", "party_name": "X", "date": "2026-10-01", "subtotal": "100", "vat": "7", "total": "107"}
        for face, want in (({**good, "doc_no": ""}, "缺少单号"), ({**good, "doc_no": "", "date": ""}, "缺少单号、日期"),
                           ({**good, "date": "abc"}, "日期无效"), ({**good, "total": "abc"}, "金额无效"),
                           ({**good, "doc_no": "", "date": "abc"}, "缺少单号 · 日期无效"),
                           ({**good, "lines": [{"description": "x", "qty": "abc", "unit_price": "1"}]}, "金额无效"), (good, "")):
            with self.subTest(want=want):
                self.assertEqual(self.said(face), want)
        self.assertEqual(self.said(good, blocking=["party_name", "lines"]), "缺少供应商、明细")
        self.assertEqual(self.said(good, direction="sales", blocking=["party_name"]), "缺少客户")
        self.assertEqual(self.said(good, blocking=["printed_total"], blocking_text={"printed_total": "没有票面合计"}), "没有票面合计")


if __name__ == "__main__":
    unittest.main()
