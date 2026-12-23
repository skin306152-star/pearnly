"""票面付款方式 / 账期（``tax_documents.payment_terms``，12-22）：写法取自真实语料的读出原文（去掉名称与单号）与虚构票样。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_core"))
from pearnly_core.tax_documents.payment_terms import contradicts, days, due, is_cash, method, printed, settled, ticked, unclear  # noqa: E402

DAY, LATER = "2026-12-15", "2027-01-14"


def read(method=None, notes=None, due=None):
    return printed({"date": DAY, "due_date": due, "payment_method": method, "notes": notes})


class Printed(unittest.TestCase):
    def test_credit(self):
        for method, notes, due in (
                ("เครดิต 30 วัน", None, None), (None, "เงื่อนไขการชำระเงิน: เครดิต 30 วัน; เอกสารมีชื่อ ใบส่งของ", None),
                (None, "เงื่อนไขการชำระเงิน: credit 30 วัน; ชื่อบัญชี", None), (None, "Payment Terms: Net 30 days", None),
                (None, "ใบกำกับภาษี / ใบส่งของ; เงื่อนไข: 60 วัน", None), (None, "กำหนดชำระ 30 days net; ไม่มีการพัก", None),
                (None, "credit term 30 Day; salesman", None), (None, "TRANS Sales, เครดิตเทอม E030 วัน", None),
                (None, "Term of Payment 15 วัน; Salesman", None), (None, "Term of payment -30 DAYS; Packing", None),
                (None, "Payment condition: Invoice, 60 days (until", None), (None, "Payment Terms: Net 30; Sales Order", None),
                ("เครดิต", None, None), ("เงินเชื่อ", None, None), ("Credit", None, None),
                ("โอนเงิน", "เงื่อนไขการชำระเงิน: credit 30 วัน; บัญชี", None)):  # 印的是请客户转账的账户
            self.assertEqual(read(method, notes, due), "credit", (method, notes, due))

    def test_paid(self):
        for method, code in (("เงินสด", "cash"), ("สด", "cash"), ("CASH", "cash"), ("cash 2,000 / bank transfer 1,049", "cash"),
                             ("transfer (เงินโอน ธนาคารกสิกรไทย)", "transfer"), ("โอนผ่าน App", "transfer"), ("Bank Transfer", "transfer"),
                             ("Thai QR Payment (PromptPay)", "promptpay"), ("cheque", "cheque"), ("เช็คธนาคาร", "cheque"),
                             ("บัตรเครดิต VISA xxxx-1234", "other"), ("Credit Cards", "other"), ("Master card", "other")):
            self.assertEqual(read(method), code, method)
        self.assertEqual(read(None, "ใบกำกับภาษี / ใบส่งของ; Payment Terms: CASH"), "cash")
        self.assertEqual(read("เงินสด", None, LATER), "cash")  # 写明现金的不看到期日栏
        self.assertEqual(read("เงินสด", None, DAY), "cash")

    def test_no_conclusion(self):
        for method, notes, due in (
                (None, None, None), (None, None, DAY), (None, None, LATER), ("BANK TRANSFER", None, LATER), (None, "Credit terms 0 days; HYUNDAI", DAY), (None, "Term of Payment 0 วัน", DAY),
                ("ธ.กสิกรไทย", None, None), ("PDC", "Terms 60 installments", None), ("ภาษี", None, None),
                ("หัก ณ ที่จ่าย", None, None), ("ชำระผ่านช่องทางอิเล็กทรอนิกส์ของธนาคาร/ตัวแทนรับชำระ", None, None),
                (None, "Total net weight(kg): 93,19. Freight", None), (None, "Net amount after withholding net 19,400.00", None),
                (None, "ช่องเงินสด/เช็คว่าง", None), (None, "Printed as ใบส่งของ; payment method boxes are unchecked.", None),
                (None, "no payment method box checked", None), (None, "กรุณาโอนเงินเข้าบัญชี ธ.กรุงเทพ", None),
                (None, "fee amount in case of credit fail 0.00", None), (None, "warranty 30 วัน", None),
                (None, "Payment terms: 30% advance on signing the quotation", None), (None, "ชำระโดย เงินสด หรือ เช็ค", None)):
            self.assertEqual(read(method, notes, due), "", (method, notes, due))

    def test_return_and_warranty_days_are_not_payment_terms(self):
        for notes in ("เงื่อนไขการคืนสินค้า ภายใน 7 วัน", "เงื่อนไข: รับประกัน 30 วัน", "terms: return within 7 days",
                      "credit card refund 14 days", "บัตรเครดิต คืนเงินภายใน 30 วัน", "Credit note issued within 30 days"):
            self.assertEqual((read(None, notes), read("เงินสด", notes)), ("", "cash"), notes)

    def test_what_was_received_beats_the_terms(self):
        doc = {"date": DAY, "payment_method": "โอนเงิน", "notes": "เครดิต 30 วัน"}
        self.assertEqual((printed(doc), printed({**doc, "payment_received": "1,605.00"})), ("credit", "transfer"))
        self.assertEqual(read("เงินสด", "เงื่อนไขการชำระเงิน: เครดิต 30 วัน"), "cash")

    def test_cash_words(self):
        self.assertEqual([is_cash(text) for text in ("สด", "ชำระโดยเงินสด", "Cash", "โอนเงิน", "เช็ค / เงินสด", "")],
                         [True, True, True, False, False, False])

    def test_only_the_ticked_box_counts(self):
        # 12-23：读法把整排选项抄下来；原来按第一个出现的词认，没勾的也算
        for text, code in (("[ ] cash [x] transfer", "transfer"), ("☐ เงินสด ☑ โอนเงิน", "transfer"), ("( ) เงินสด (/) เงินโอน", "transfer"),
                           ("☑ เงินสด ☐ เครดิต", "cash"), ("☐ เงินสด ☑ เครดิต 30 วัน", "credit"), ("เงินสด ☑ โอน ☐", "cash"),
                           ("ชำระโดย: □ เงินสด ■ เช็ค", "cheque"), ("□ เงินสด □ เช็ค □ โอน", ""), ("เงินสด [ ] โอน [ ]", ""),
                           ("☑ เงินสด ☑ เครดิต", "")):
            self.assertEqual(read(text), code, text)
        self.assertEqual([ticked("cheque (CA-SCB 1234)"), is_cash("☐ เงินสด ☑ โอน"), is_cash("☑ เงินสด ☐ โอน")],
                         ["cheque (CA-SCB 1234)", False, True])

    def test_not_paid_and_not_this_way(self):
        for text in ("unpaid", "UNPAID", "not paid", "ยังไม่ได้ชำระเงินสด", "ค้างชำระ"):
            self.assertEqual(read(text), "credit", text)
        for text in ("ไม่ใช่เงินสด", "not cash", "เงินสด / เครดิต", "cash on delivery", "discount cash 2%", "cheque (โปรดจ่ายเช็คในนามบริษัท)",
                     "กรุณาโอนเงินเข้าบัญชี"):  # 「不是现金」不推成赊；请对方开支票 / 转账、货到付款还没付
            self.assertEqual((read(text), unclear({"payment_method": text}, "tax_invoice")), ("", True), text)
        self.assertEqual([read(text) for text in ("ไม่ใช่เงินสด โอนเงิน", "Paid", "ชำระเงินแล้ว", "Master", "petty cash")],
                         ["transfer", "other", "other", "other", "cash"])
        self.assertFalse(unclear({"payment_method": " "}))

    def test_a_receipt_that_says_unpaid_contradicts_itself(self):
        self.assertEqual([contradicts({"payment_method": text}, kind) for text, kind in
                          (("unpaid", "receipt"), ("unpaid", "tax_invoice"), ("☐ unpaid ☑ paid", "receipt"), ("เครดิต 30 วัน", "receipt"))],
                         [True, False, False, False])

    def test_due_date(self):
        def at(method=None, notes=None, printed_due=None, day=DAY):
            return due({"date": day, "due_date": printed_due, "payment_method": method, "notes": notes})
        self.assertEqual(at("เครดิต 30 วัน"), LATER)
        self.assertEqual(at(None, "Term of Payment 15 วัน; Salesman"), "2026-12-30")
        self.assertEqual(at(None, "เครดิต 30 วัน", "2027-01-20"), "2027-01-20")  # 印了到期日就是它
        self.assertEqual(at(None, None, DAY), DAY)
        for args in ((None, None, None), (None, "เงื่อนไขการคืนสินค้า ภายใน 7 วัน", None), (None, None, "2026-12-01"), (None, None, "2569-12-20"),
                     ("เครดิต 0 วัน", None, None), ("เครดิต 30 วัน", None, None, None), ("เครดิต 900 วัน", None, None)):
            self.assertEqual(at(*args), "", args)
        self.assertEqual(at(None, "เครดิต 30 วัน", "2569-01-14"), LATER)  # 到期日年份读错：按天数算
        self.assertEqual([days({"notes": n}) for n in ("Net 45", "30 days net", "E030 วัน", "เครดิตเทอม E030 วัน")], [45, 30, 0, 30])

    def test_a_receipt_with_terms_stays_with_the_document_kind(self):
        doc = {"date": DAY, "payment_method": "เครดิต 30 วัน"}
        self.assertEqual([settled(doc, kind) for kind in ("receipt", "tax_invoice")], ["", "credit"])
        self.assertEqual(settled({"payment_method": "เงินสด"}, "receipt"), "cash")

    def test_methods_an_entry_does_not_offer_become_other(self):
        self.assertEqual([method(code, ("cash", "transfer")) for code in ("cash", "cheque")], ["cash", "other"])


if __name__ == "__main__":
    unittest.main()
