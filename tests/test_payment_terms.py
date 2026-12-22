"""票面付款方式 / 账期（``tax_documents.payment_terms``，12-22）：写法取自真实语料的读出原文（去掉名称与单号）与虚构票样。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/pearnly_core"))
from pearnly_core.tax_documents.payment_terms import method, printed, settled  # noqa: E402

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
                ("โอนเงิน", "เงื่อนไขการชำระเงิน: credit 30 วัน; บัญชี", None),)):  # 印的是请客户转账的账户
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

    def test_a_receipt_with_terms_stays_with_the_document_kind(self):
        doc = {"date": DAY, "payment_method": "เครดิต 30 วัน"}
        self.assertEqual([settled(doc, kind) for kind in ("receipt", "tax_invoice")], ["", "credit"])
        self.assertEqual(settled({"payment_method": "เงินสด"}, "receipt"), "cash")

    def test_methods_an_entry_does_not_offer_become_other(self):
        self.assertEqual([method(code, ("cash", "transfer")) for code in ("cash", "cheque")], ["cash", "other"])


if __name__ == "__main__":
    unittest.main()
