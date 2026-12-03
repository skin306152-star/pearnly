#!/usr/bin/env python3
"""ERP 小票 / 简易税票的税额抵不抵进项挪到提交前问（用户 12-03，评估 docs/work/2026-12-03-precheck-vat-history-评估.md 4.2）。不连库。

- 识别（`purchasing.recognition`）：要问的带 ``slip_vat``；按答案重算 —— 抵按税票记（不补「不可抵扣的增值税」行），记费用照旧；
- 收单组提交参数（`integrations.intake.build_payload`）：答过（按供应商记住）就按答案，没答的带着「要问」；
- 提交前的写账判定（`express.contracts.document` / `pages`）：没答的按票面的票种与税额出共用那道题，答完不再出。
"""
import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal")]

import cc_desktop_fake as fake  # noqa: E402

frappe = fake.install()
for _name in ("pearnly_erp_portal.purchasing.files", "pearnly_erp_portal.recognition.billing",
              "pearnly_erp_portal.recognition.originals", "pearnly_erp_portal.recognition.policy",
              "pearnly_erp_portal.recognition.progress", "pearnly_core.originals.registered"):
    sys.modules.setdefault(_name, types.ModuleType(_name))  # 同 test_erp_recognised_numbers：识别外围不进本测试
if not hasattr(type(frappe.db), "get_single_value"):  # 「不可抵扣的增值税」行按站点语言取名
    type(frappe.db).get_single_value = lambda self, *args, **kwargs: "th"

from pearnly_core.express_rules.push import choices as choice_rules  # noqa: E402
from pearnly_erp_portal.express import choices as express_choices, contracts  # noqa: E402
from pearnly_erp_portal.purchasing import recognition  # noqa: E402

recognition._ = lambda text, *args, **kwargs: text  # 替身的 _() 不收 lang

STATION = "0105500000999"  # 虚构的油站


def slip(**overrides):
    """一张不含税价另加 VAT 的简易税票（识别出口的形状）。"""
    result = {"supplier_name": "ปั๊ม ก", "supplier_tax_id": STATION, "document_type": "simplified_tax_invoice",
              "has_vat": True, "read_has_vat": True, "price_mode": "exclusive",
              "printed": {"subtotal": "940.65", "vat": "65.85", "total": "1006.50"},
              "lines": [{"item_type": "service", "description": "ดีเซล", "qty": 30, "unit_price": 31.355}]}
    result.update(overrides)
    return result


class Recognition(unittest.TestCase):
    def finished(self, **overrides):
        result = slip(**overrides)
        recognition._finish(result)
        return result

    def test_an_unanswered_slip_is_marked_to_ask_and_kept_as_not_claimed(self):
        result = self.finished()
        self.assertEqual(result[recognition.SLIP_VAT], {"document_type": "simplified_tax_invoice", "vat": "65.85"})
        self.assertFalse(result["has_vat"])
        self.assertTrue(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in result["lines"]))

    def test_claim_records_it_as_a_tax_invoice_and_expense_stays_as_today(self):
        result = self.finished()
        claimed = recognition.with_vat_choice(result, recognition.VAT_CLAIM)
        self.assertTrue(claimed["has_vat"])
        self.assertFalse(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in claimed["lines"]))
        self.assertEqual(claimed[recognition.VAT_CHOICE], "claim")
        expensed = recognition.with_vat_choice(result, recognition.VAT_EXPENSE)
        self.assertFalse(expensed["has_vat"])
        self.assertTrue(any(row.get(recognition.NON_CLAIMABLE_VAT) for row in expensed["lines"]))
        self.assertFalse(result.get(recognition.VAT_CHOICE))  # 原结果不动
        self.assertIs(recognition.with_vat_choice(result, ""), result)

    def test_no_question_without_a_13_digit_seller_tax_printed_vat_or_on_a_full_tax_invoice(self):
        self.assertNotIn(recognition.SLIP_VAT, self.finished(supplier_tax_id="12345"))
        self.assertNotIn(recognition.SLIP_VAT, self.finished(printed={"total": "1006.50"}, has_vat=False,
                                                              read_has_vat=False))
        full = self.finished(document_type="tax_invoice", buyer_tax_id="0105500000123")
        self.assertNotIn(recognition.SLIP_VAT, full)
        self.assertTrue(full["has_vat"])

    def test_the_question_is_the_shared_one(self):
        self.assertTrue(choice_rules.slip_vat_question("simplified_tax_invoice", "1.00", STATION))
        self.assertTrue(choice_rules.slip_vat_question("receipt", "1.00", STATION))
        self.assertFalse(choice_rules.slip_vat_question("tax_invoice", "1.00", STATION))
        self.assertFalse(choice_rules.slip_vat_question("receipt", "0", STATION))


class Remembered(unittest.TestCase):
    def setUp(self):
        fake.STATE.db = fake.DB()

    def test_the_answer_is_remembered_per_supplier(self):
        result = slip()
        recognition._finish(result)
        self.assertEqual(express_choices.slip_answer("CO-1", result), "")
        subject = express_choices.slip_subject(result)
        self.assertEqual(subject, choice_rules.supplier_subject("purchase", STATION, ""))
        with mock.patch.object(express_choices, "chosen", lambda company, kind, key: "claim" if key == subject else ""):
            self.assertEqual(express_choices.slip_answer("CO-1", result), "claim")
            self.assertEqual(express_choices.slip_answer("", result), "")
            self.assertEqual(express_choices.slip_answer("CO-1", {**result, recognition.SLIP_VAT: None}), "")

    def test_the_web_suggests_claim_only_on_a_consistent_express_history(self):
        result = {"supplier_tax_id": STATION, "supplier_branch_type": "head_office", "doc_date": "2026-11-01"}
        rows = [{"code": "P-002", "tax_id": STATION, "branch": "00000", "ivt": "Y"}]
        from pearnly_erp_portal.express import book_match, facts
        for history, expected in (("Y", "claim"), ("NY", ""), ("0", "")):
            with mock.patch.object(book_match, "book_for", lambda company, day: {"key": "BOOK"}), \
                    mock.patch.object(facts, "load", lambda key: {"read": True}), \
                    mock.patch.object(facts, "reported", lambda data: {"reported_suppliers": [{**rows[0], "ivt": history}]}):
                self.assertEqual(express_choices.slip_suggestion("CO-1", result), expected)
        with mock.patch.object(book_match, "book_for", lambda company, day: None):
            self.assertEqual(express_choices.slip_suggestion("CO-1", result), "")


class Precheck(unittest.TestCase):
    def body(self, slip_vat, has_vat=False):
        return contracts.document(ref="preflight", direction="purchase", doc_date="2026-11-01", number="TI-1",
                                  company={"tax_id": "0105500000123", "branch": "00000"},
                                  party={"code": "", "name": "ปั๊ม ก", "tax_id": STATION, "branch": "00000"},
                                  paid=True, has_vat=has_vat, total="1006.50", vat="0",
                                  lines=[{"name": "ดีเซล", "qty": "30", "amount": "1006.50"}], slip=slip_vat)

    def test_an_unanswered_slip_asks_the_shared_question_before_submitting(self):
        body = contracts.checked(self.body({"document_type": "simplified_tax_invoice", "vat": "65.85"}))
        fields = contracts.pages(body)[0]["fields"]
        self.assertEqual((fields["document_type"], fields["vat"], fields["subtotal"], fields["total_amount"]),
                         ("simplified_tax_invoice", "65.85", "940.65", "1006.50"))
        result = choice_rules.resolve(fields, direction="purchase", posting_kind="service", config={}, remembered={},
                                      account_resolved=True)
        self.assertIn("vat", [item["kind"] for item in result["needed"]])

    def test_no_slip_no_question(self):
        fields = contracts.pages(contracts.checked(self.body(None)))[0]["fields"]
        self.assertEqual((fields["document_type"], fields["vat"]), ("receipt", "0.00"))


class Intake(unittest.TestCase):
    def test_build_payload_carries_the_question_or_applies_the_answer(self):
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/intake.py").read_text()
        self.assertIn("recognition.with_vat_choice(result, express_choices.slip_answer(doc.company, result))", source)
        self.assertIn("payload[recognition.SLIP_VAT] = result[recognition.SLIP_VAT]", source)
        recognise = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/purchasing/recognition.py").read_text()
        self.assertIn("_answered(doc, company, prefill)", recognise)  # 网页（prefill）才按 Express 历史预选


if __name__ == "__main__":
    unittest.main()
