#!/usr/bin/env python3
"""不是付现金的现购 / 现销用账套里的哪种付款方式（`express_rules.push.pay_method`，12-24 D-56）。纯函数，不连站点。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

from pearnly_core.cc_desktop.wire import report_rules  # noqa: E402
from pearnly_core.express_rules.push import choices, common, pay_method as P, question_context  # noqa: E402

TYPES = [{"prefix": "CS", "code": "17", "name": "เงินสด", "account": "1100", "account_class": "cash"},
         {"prefix": "QP", "code": "01", "name": "เช็คจ่ายล่วงหน้า", "account": "2100", "account_class": "other"},
         {"prefix": "TN", "code": "03", "name": "เงินโอน", "account": "1112", "account_class": "bank",
          "bank_account": {"code": "BB", "short": "กรุงเทพ", "number": "123-4-56789-0"}},
         {"prefix": "SA", "code": "04", "name": "ตัดจากบัญชี SA", "account": "1113", "account_class": "bank"},
         {"prefix": "XX", "code": "05", "name": "ไม่มีบัญชี", "account": "", "account_issue": "missing", "account_class": "bank"},
         {"prefix": "WH", "code": "06", "name": "ภาษีหัก ณ ที่จ่าย", "account": "2101", "account_class": "bank"},
         {"prefix": "CE", "code": "09", "name": "ค่าธรรมเนียม", "account": "5302", "account_class": "other"}]
CONFIG = {P.CONFIG_KEY: report_rules.sanitize_pay_methods({"purchase": TYPES, "sales": TYPES[2:4], "cash_account": "1100"})}
TICKET = {"document_type": "tax_invoice", "invoice_number": "A1", "seller_name": "S", "seller_tax": "0105546015062", "buyer_tax": "0105500000127",
          "vat": "7.00", "subtotal": "100.00", "total_amount": "107.00", "items": []}


def resolve(config=CONFIG, remembered=None, direction="purchase", **fields):
    found = choices.resolve({**TICKET, **fields}, direction=direction, posting_kind=None, config=config, remembered=remembered or {}, account_resolved=True)
    return found["applied"].get(P.KIND), [item for item in found["needed"] if item["kind"] == P.KIND]


class WhenToAsk(unittest.TestCase):
    def test_how_the_document_says_it_was_paid(self):
        for text, method in (("โอนเงิน", "transfer"), ("PromptPay", "promptpay"), ("เช็ค", "cheque"), ("บัตรเครดิต VISA", "card"), ("เงินสด", ""),
                             ("", ""), ("จ่ายแล้ว", ""), ("เครดิต 30 วัน", ""), ("unpaid", "")):
            with self.subTest(text=text):
                self.assertEqual(P.paid_by({**TICKET, "payment_method": text}), method)
        self.assertEqual(P.paid_by({**TICKET, "payment_method": "โอนเงิน", "posting_payment_manual": "cash"}), "")  # 人选了现金
        self.assertEqual(P.paid_by({**TICKET, "payment_method": "โอนเงิน", "paid_by": ""}), "")  # 产品的单据说了算
        self.assertEqual(P.paid_by({**TICKET, "paid_by": "cheque"}), "cheque")

    def test_the_choices_are_the_books_own_methods(self):
        value, asked = resolve(payment_method="โอนเงิน")
        self.assertIsNone(value)
        self.assertEqual([row["code"] for row in asked[0]["options"]], ["TN", "SA"])  # 只列进出银行的，判法同收款
        self.assertEqual(asked[0]["options"][0]["name"], "กรุงเทพ ·7890")
        self.assertEqual((asked[0]["subject"], asked[0]["current"]), ("purchase|paid|transfer", ""))
        self.assertEqual(question_context.why_key(asked[0], TICKET, "purchase"), "choice.why.pay_method")

    def test_nothing_is_asked_when_it_is_not_needed(self):
        for config, fields in ((CONFIG, {"payment_method": "เงินสด"}), (CONFIG, {}), (CONFIG, {"payment_method": "เครดิต 30 วัน"}),
                               ({}, {"payment_method": "โอนเงิน"}),                                             # 旧版桌面版没报
                               ({P.CONFIG_KEY: {"purchase": TYPES[:2], "cash_account": "1100"}}, {"payment_method": "โอนเงิน"})):  # 只有现金与支票
            with self.subTest(fields=fields):
                self.assertEqual(resolve(config, **fields), (None, []))

    def test_one_answer_is_kept_per_book_and_way_of_paying(self):
        kept = {P.KIND: {"purchase|paid|transfer": "TN"}}
        self.assertEqual(resolve(remembered=kept, payment_method="โอนเงิน"), ("TN", []))
        self.assertEqual(len(resolve(remembered=kept, payment_method="เช็ค")[1]), 1)
        self.assertEqual(len(resolve(remembered={P.KIND: {"purchase|paid|transfer": "ZZ"}}, payment_method="โอนเงิน")[1]), 1)  # 账套里没有了
        one = {P.CONFIG_KEY: {"purchase": TYPES[:3], "cash_account": "1100"}}
        self.assertEqual(resolve(one, payment_method="โอนเงิน"), ("TN", []))
        self.assertEqual(P.subject("sales", "cheque", "BK"), "BK|sales|paid|cheque")


class Payload(unittest.TestCase):
    def test_only_a_plain_cash_document_carries_it(self):
        for doctype, extra, carried in (("HP", {}, True), ("HS", {"direction": "sales"}, True), ("RR", {}, False), ("IV", {"direction": "sales"}, False),
                                        ("HS", {"direction": "sales", "pos": {}}, False), ("HS", {"direction": "sales", "refund": {}}, False)):
            payload = choices.apply_to_payload({"doctype": doctype, "items": [], **extra}, {P.KIND: "TN"})
            with self.subTest(doctype=doctype, extra=extra):
                self.assertEqual((payload.get("pay_method"), payload.get("payload_version")),
                                 ({"prefix": "TN"}, common.PAY_METHOD_PAYLOAD_VERSION) if carried else (None, None))

    def test_a_cash_document_without_an_answer_is_unchanged(self):
        self.assertEqual(choices.apply_to_payload({"doctype": "HP", "items": []}, {}), {"doctype": "HP", "items": []})


class Reported(unittest.TestCase):
    def test_what_the_desktop_reports_is_cleaned(self):
        self.assertIsNone(report_rules.sanitize_pay_methods(None))
        got = report_rules.sanitize_pay_methods({"purchase": [{"prefix": " TN ", "account": 1112, "junk": "x"}, {"name": "no prefix"}, "x"], "sales": None})
        self.assertEqual(got, {"cash_account": "", "sales": [], "purchase": [{"prefix": "TN", "account": "1112"}]})


class ErpDocument(unittest.TestCase):
    def test_the_way_an_erp_document_was_paid_reaches_the_rule(self):
        """ERP 单据的付款方式（单据选项的码）→ 写账规则认的；没付的、现金、「其他」不带，不去读票面文字。"""
        from pearnly_erp_portal.express import contracts

        for method, paid, expected in (("transfer", True, "transfer"), ("bank", True, "transfer"), ("cheque", True, "cheque"), ("promptpay", True, "promptpay"),
                                       ("cash", True, ""), ("other", True, ""), ("transfer", False, "")):
            doc = contracts.document(ref="P@1", direction="purchase", doc_date="2026-12-24", number="A1", company={"tax_id": "0105500000127", "branch": "00000"},
                                     party={"name": "S", "tax_id": "0105546015062"}, paid=paid, has_vat=True, total="107", vat="7",
                                     lines=[{"name": "x", "qty": 1, "amount": "100"}], paid_by=contracts.PAID_BY.get(method, ""))
            fields = contracts.pages(contracts.checked(doc))[0]["fields"]
            with self.subTest(method=method, paid=paid):
                self.assertEqual(P.paid_by(fields), expected)


if __name__ == "__main__":
    unittest.main()
