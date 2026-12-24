#!/usr/bin/env python3
"""不是付现金的现购 / 现销用账套里的哪种付款方式（`express_rules.push.pay_method`，12-24 D-56）。纯函数，不连站点。"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork", "pearnly_erp_portal"):
    sys.path.insert(0, str(ROOT / "apps" / app))

from pearnly_core.cc_desktop.wire import report_rules  # noqa: E402
from pearnly_core.express_operator import contracts as operator_contracts  # noqa: E402
from pearnly_core.express_rules.push import choices, common, pay_method as P, question_context  # noqa: E402

TYPES = [{"prefix": "CS", "code": "17", "name": "เงินสด", "account": "1100", "account_class": "cash"},
         {"prefix": "QP", "code": "01", "name": "เช็คจ่ายล่วงหน้า", "account": "2100", "account_class": "other"},
         {"prefix": "TN", "code": "03", "name": "เงินโอน", "account": "1112", "account_class": "bank",
          "bank_account": {"code": "BB", "short": "กรุงเทพ", "number": "123-4-56789-0"}},
         {"prefix": "SA", "code": "04", "name": "ตัดจากบัญชี SA", "account": "1113", "account_class": "bank"},
         {"prefix": "XX", "code": "05", "name": "ไม่มีบัญชี", "account": "", "account_issue": "missing", "account_class": "bank"},
         {"prefix": "WH", "code": "06", "name": "ภาษีหัก ณ ที่จ่าย", "account": "2101", "account_class": "bank"},
         {"prefix": "CE", "code": "09", "name": "ค่าธรรมเนียม", "account": "5302", "account_class": "other"}]
def reported(purchase, sales=()):
    return report_rules.pay_reported({"payment_types": purchase, "receipt_types": list(sales), "cash_account": "1100"})


CONFIG = reported(TYPES, TYPES[2:4])
TN = {"prefix": "TN", "account": "1112"}
TICKET = {"document_type": "tax_invoice", "invoice_number": "A1", "seller_name": "S", "seller_tax": "0105546015062", "buyer_tax": "0105500000127",
          "vat": "7.00", "subtotal": "100.00", "total_amount": "107.00", "items": []}


def resolve(config=CONFIG, remembered=None, direction="purchase", **fields):
    found = choices.resolve({**TICKET, **fields}, direction=direction, posting_kind=None, config=config, remembered=remembered or {}, account_resolved=True)
    return found["applied"].get(P.KIND), [item for item in found["needed"] if item["kind"] == P.KIND]


class WhenToAsk(unittest.TestCase):
    def test_how_the_document_says_it_was_paid(self):
        for text, method in (("โอนเงิน", "transfer"), ("PromptPay", "promptpay"), ("เช็ค", "cheque"), ("บัตรเครดิต VISA", "card"), ("เงินสด", ""),
                             ("", ""), ("จ่ายแล้ว", ""), ("เครดิต 30 วัน", ""), ("unpaid", ""), ("โอน หรือ เช็ค ภายใน 30 วัน เครดิต 30 วัน", "")):
            with self.subTest(text=text):
                self.assertEqual(P.paid_by({**TICKET, "payment_method": text}), method)
        self.assertEqual(P.paid_by({**TICKET, "payment_method": "โอนเงิน", "posting_payment_manual": "cash"}), "")  # 人选了现金
        self.assertEqual(P.paid_by({**TICKET, "payment_method": "โอนเงิน", "paid_by": ""}), "")  # 产品的单据说了算
        self.assertEqual(P.paid_by({**TICKET, "paid_by": "cheque"}), "cheque")
        receipt = {**TICKET, "document_type": "receipt", "date": "2026-12-01", "due_date": "2026-12-15", "payment_method": "โอนเงิน"}
        self.assertEqual(len(resolve(**{key: receipt[key] for key in ("document_type", "date", "due_date", "payment_method")})[1]), 1)  # 收据印着更晚的到期日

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
                               (reported(TYPES[:2]), {"payment_method": "โอนเงิน"})):  # 只有现金与支票
            with self.subTest(fields=fields):
                self.assertEqual(resolve(config, **fields), (None, []))

    def test_one_answer_is_kept_per_book_and_way_of_paying(self):
        kept = {P.KIND: {"purchase|paid|transfer": "TN"}}
        self.assertEqual(resolve(remembered=kept, payment_method="โอนเงิน"), (TN, []))
        self.assertEqual(len(resolve(remembered=kept, payment_method="เช็ค")[1]), 1)
        self.assertEqual(len(resolve(remembered={P.KIND: {"purchase|paid|transfer": "ZZ"}}, payment_method="โอนเงิน")[1]), 1)  # 账套里没有了
        self.assertEqual(resolve(reported(TYPES[:3]), payment_method="โอนเงิน"), (TN, []))
        # 同一个户头两种方式只列用得多的那种；选过的那种没列出来也照用，不换成另一种
        busy = {**TYPES[2], "prefix": "TB", "code": "08", "uses": "9"}
        self.assertEqual(resolve(reported([TYPES[2], busy]), remembered=kept, payment_method="โอนเงิน"), (TN, []))
        self.assertEqual(resolve(reported([TYPES[2], busy]), payment_method="โอนเงิน")[0]["prefix"], "TB")
        self.assertEqual(P.subject("sales", "cheque", "BK"), "BK|sales|paid|cheque")


class Payload(unittest.TestCase):
    def test_only_a_plain_cash_document_carries_it(self):
        for doctype, extra, carried in (("HP", {}, True), ("HS", {"direction": "sales"}, True), ("RR", {}, False), ("IV", {"direction": "sales"}, False),
                                        ("HS", {"direction": "sales", "pos": {}}, False), ("HS", {"direction": "sales", "refund": {}}, False)):
            payload = common.finalize_payload(choices.apply_to_payload({"doctype": doctype, "items": [], **extra}, {P.KIND: TN, "department": "D1"}))
            with self.subTest(doctype=doctype, extra=extra):
                self.assertEqual((payload.get("pay_method"), payload["payload_version"]),
                                 ({**TN, "otherwise": 2}, common.PAY_METHOD_PAYLOAD_VERSION) if carried else (None, 2))

    def test_a_cash_document_without_an_answer_is_unchanged(self):
        self.assertEqual(choices.apply_to_payload({"doctype": "HP", "items": []}, {}), {"doctype": "HP", "items": []})

    def test_operator_entry_carries_the_same_answer(self):
        """12-24 主会话定：代录也在付款页选方式。旧版 CC 桌面版不会选，所以盖 30。"""
        batch = {"id": "B", "index": 1, "total": 1}
        for kind in ("HP", "HS"):
            payload = common.finalize_payload(choices.apply_to_payload({"doctype": kind, "items": []}, {P.KIND: TN}))
            sent = operator_contracts.for_operator(payload, batch)
            self.assertEqual((sent[P.PAYLOAD_KEY], sent["payload_version"]), (TN, common.PAY_METHOD_PAYLOAD_VERSION))
            self.assertIn("otherwise", payload[P.PAYLOAD_KEY])  # 直写那份不动
        self.assertEqual((P.PAYLOAD_KEY, common.PAY_METHOD_PAYLOAD_VERSION, P.CASH_DOCTYPES),
                         (operator_contracts.PAY_METHOD_KEY, operator_contracts.PAY_METHOD_PAYLOAD_VERSION, operator_contracts.CASH_DOCTYPES))

    def test_operator_entry_of_other_documents_is_unchanged(self):
        batch = {"id": "B", "index": 1, "total": 1}
        paid = common.finalize_payload(choices.apply_to_payload({"doctype": "HP", "items": []}, {P.KIND: TN}))
        cash = {"doctype": "HP", "items": []}
        self.assertEqual(operator_contracts.for_operator(cash, batch)["payload_version"], operator_contracts.OPERATOR_PAYLOAD_VERSION)
        self.assertNotIn(P.PAYLOAD_KEY, operator_contracts.for_operator(cash, batch))
        web = operator_contracts.for_operator(paid, batch, target="mrerp")  # MR.ERP 没有这一步：不带、不盖 30
        self.assertNotIn(P.PAYLOAD_KEY, web)
        self.assertEqual(web["payload_version"], operator_contracts.MRERP_OPERATOR_PAYLOAD_VERSION)
        for broken in ({**paid, "doctype": "RR"}, {**paid, P.PAYLOAD_KEY: {"prefix": "TN"}}, {**paid, P.PAYLOAD_KEY: ["TN"]}):
            with self.assertRaises(ValueError):
                operator_contracts.for_operator(broken, batch)

    def test_the_read_back_expects_the_account_of_that_method(self):
        from pearnly_cowork.readback import diff

        item = {"direction": "purchase", "doctype": "HP", "lines": [{"acc": "5000", "side": "D", "amount": "107"}, {"acc": "2100", "side": "C", "amount": "107"}]}
        self.assertEqual([options for options, _value in diff._written({**item, "pay_account": "1112"}, {}, {"cash": "1100"})], [("5000",), ("1112", "2100")])
        self.assertEqual([options for options, _value in diff._written(item, {}, {"cash": "1100"})], [("5000",), ("1100", "2100")])


class Reported(unittest.TestCase):
    def test_what_the_desktop_reports_is_cleaned(self):
        self.assertEqual(report_rules.pay_reported({"receipt_types": TYPES, "cash_account": "1100"}), {})  # 旧版只报收款方式：不问
        got = report_rules.pay_reported({"payment_types": [{"prefix": " TN ", "account": 1112, "junk": "x"}, {"name": "no prefix"}, "x"]})
        self.assertEqual(got, {"reported_payment_types": [{"prefix": "TN", "account": "1112"}], "reported_receipt_types": [], "reported_cash_account": ""})

    def test_a_kept_answer_reads_as_words(self):
        self.assertEqual(P.subject_parts(P.subject("purchase", "transfer", "BK")), ("purchase", "transfer"))
        self.assertEqual(P.subject_parts("sales|paid|cheque"), ("sales", "cheque"))
        self.assertEqual(P.subject_parts("purchase|name:x"), ("", ""))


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
