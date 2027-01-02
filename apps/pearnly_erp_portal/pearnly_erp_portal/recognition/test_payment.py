"""ERP 网页识别来的票的付款一栏（用户 12-23「网页空着选了才能提交」，`recognition.payment`）：有依据的带出，没有的标「要选」；服务端拒收没选的；
选了按对方记住。页面与真入账见流程 erp.web.payment。不连库；要 Frappe，在容器里跑（同 `express.test_operator_intake`）。"""
import unittest
from unittest import mock

import frappe

from pearnly_erp_portal.express import choices, operator
from pearnly_erp_portal.recognition import payment

TICKET = {"supplier_name": "ACME", "buyer_name": "ACME", "document_type": "tax_invoice", "doc_date": "2026-12-23"}


class WebPayment(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch("pearnly_erp_portal.express.book_match.answer_book", return_value=("BK", True)))   # 答案记在哪一本名下（12-29）
        self.memory = {}
        self.enterContext(mock.patch.object(payment, "_", lambda text: text))
        self.enterContext(mock.patch.object(choices, "chosen", side_effect=lambda company, kind, subject, book=None: self.memory.get(subject, "")))
        self.enterContext(mock.patch.object(choices, "remember", side_effect=lambda company, kind, subject, value, label="", book=None: self.memory.update({subject: value})))
        self.enterContext(mock.patch("pearnly_erp_portal.integrations.intake.buyer_tax", return_value=""))

    def test_only_a_basis_fills_it_in(self):
        for direction in ("purchase", "sales"):
            asked = payment.web_fields("CO", direction, TICKET)
            self.assertEqual(asked, {payment.ASK: f"erp-intake-pay:{direction}|name:ACME"})
            self.assertEqual(payment.web_fields("CO", direction, {**TICKET, "printed_payment": "credit"}), {"is_paid": 0})
        self.assertEqual(payment.web_fields("CO", "sales", {**TICKET, "document_type": "receipt"}), {"is_paid": 1, "payment_method": "cash"})
        self.assertIn(payment.ASK, payment.web_fields("CO", "purchase", {**TICKET, "document_type": "receipt"}))  # 采购收据只推荐、不预选

    def test_an_unanswered_one_is_refused(self):
        good = ({"source": "web"}, {}, {"source": "ocr", "is_paid": 1}, {"source": "ocr", "is_paid": 0}, {"source": "line", "is_paid": 0},
                {payment.ASK: "x", "is_paid": 0}, {payment.ASK: "x", "is_paid": "1", "payment_method": "cash"})
        for payload in good:
            payment.require(payload)
        for payload in ({"source": "ocr"}, {"source": "ocr", "is_paid": None}, {"source": "line", "is_paid": ""}, {"source": "web", payment.ASK: "x"},
                        {"source": "ocr", payment.ASK: "x", "is_paid": 1}, {payment.ASK: "x", "is_paid": 1, "payment_method": ""}):
            with self.assertRaises(frappe.ValidationError, msg=payload), mock.patch.object(frappe, "throw", side_effect=frappe.ValidationError):
                payment.require(payload)

    def test_the_answer_is_kept_for_the_same_party(self):
        ask = payment.web_fields("CO", "purchase", TICKET)[payment.ASK]
        payment.remember("CO", "purchase", {payment.ASK: ask, "is_paid": 1, "payment_method": "transfer"}, "ACME")
        self.assertEqual(payment.web_fields("CO", "purchase", TICKET), {"is_paid": 1, "payment_method": "transfer"})
        payment.remember("CO", "purchase", {payment.ASK: ask, "is_paid": 0})
        self.assertEqual(self.memory, {ask: operator.UNPAID})
        for other in ("", "party|x", ask.replace("purchase", "sales"), f"erp-intake-pay:purchase|name:{operator.UNREAD_CUSTOMER}"):
            payment.remember("CO", "purchase", {payment.ASK: other, "is_paid": 1, "payment_method": "cash"})
        self.assertEqual(self.memory, {ask: operator.UNPAID})

    def test_a_ticket_whose_party_was_not_read_keeps_its_answer_to_itself(self):
        nameless = {**TICKET, "supplier_name": "", "buyer_name": ""}
        for direction, kind in (("purchase", "tax_invoice"), ("purchase", "receipt"), ("sales", "tax_invoice"), ("sales", "other"), ("sales", None)):
            ticket = {**nameless, "document_type": kind}
            ask = payment.web_fields("CO", direction, ticket)[payment.ASK]
            payment.remember("CO", direction, {payment.ASK: ask, "is_paid": 1, "payment_method": "transfer"})
            self.assertEqual(payment.web_fields("CO", direction, ticket), {payment.ASK: ask})
        self.assertEqual(self.memory, {})


if __name__ == "__main__":
    unittest.main()
