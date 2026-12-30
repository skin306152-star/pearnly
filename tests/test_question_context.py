"""提问重做（docs/work/2026-12-16-ask-redo.md）：每道题的上下文——哪张票、哪一行、问什么、管多久——由共用层一处算出。

题直接取 `choices.resolve` 的真输出（验收用例 69SINCER IV69/11-039 的存货题、拉玛 9 Mister Donut 同税号 4 档），再加按行科目、明细、部门。

    python3 tests/test_question_context.py
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import choices  # noqa: E402
from pearnly_core.express_rules.push import question_context as qc  # noqa: E402

DONUT_TAX = "0105555555555"
CONFIG = {
    "reported_products": [{"code": "น้ำแข็ง ก้อน", "name": "004-น้ำแข็งก้อน", "kind": "stock"},
                          {"code": "น้ำแข็งหลอดใหญ่", "name": "น้ำแข็งหลอดใหญ่", "kind": "stock"}],
    "reported_accounts": [{"code": "4110-01", "name": "รายได้จากการขาย"}],
    "reported_customers": [{"code": code, "name": name, "tax_id": DONUT_TAX, "branch": branch}
                           for code, name, branch in (("ม009", "มิสเตอร์ โดนัท พระราม 9", "00009"), ("00780", "โดนัท01", "00780"),
                                                      ("00781", "เซ็น002", "00781"), ("เซ็น003", "เซ็น003", "00782"))],
    "reported_suppliers": [],
}
IV039 = {"direction": "sales", "invoice_number": "IV69/11-039", "buyer_name": "Major Bowl Esplanade",
         "buyer_tax": "0107777777777", "items": [{"name": "น้ำแข็งก้อน", "qty": 16, "unit_price": 11, "amount": 176}], "payment_status": "unpaid"}
DONUT = {"direction": "sales", "invoice_number": "IV69/11-041", "buyer_name": "มิสเตอร์ โดนัท พระราม 9", "buyer_tax": DONUT_TAX,
         "items": [{"name": "น้ำแข็งก้อน", "qty": 5, "unit_price": 11, "amount": 55}], "payment_status": "unpaid"}


def needed(fields, direction="sales", **kwargs):
    return choices.resolve(fields, direction=direction, posting_kind=None, config=CONFIG, remembered={},
                           undeclared_lines=True, **kwargs)["needed"]


class QuestionContext(unittest.TestCase):
    def test_item_question_says_ticket_line_and_party_scope(self):
        [item] = needed(IV039)
        context = qc.question_context(item, IV039, "sales", original="/files/page?x=1")
        self.assertEqual(context["doc"], {"number": "IV69/11-039", "party": "Major Bowl Esplanade",
                                          "party_tax": "0107777777777", "direction": "sales", "original": "/files/page?x=1"})
        self.assertEqual(context["line"], {"name": "น้ำแข็งก้อน", "qty": "16", "price": "11", "row": 1, "same_name": 1})
        self.assertEqual(context["ask"], "item")
        # 销项存货按「客户 × 品名」记（键带客户税号）：管这家客户
        self.assertTrue(item["subject"].startswith("sales|0107777777777|"))
        self.assertEqual(context["scope"], qc.PARTY)

    def test_a_unit_question_shows_the_line_that_has_that_unit(self):
        """同名两行、单位不同：问第二行的换算，写第二行的数量与单价（12-30 真机写成了第一行）。"""
        fields = {"items": [{"name": "Rope", "qty": "2", "unit": "กล่อง", "price": "300"}, {"name": "Rope", "qty": "3", "unit": "ชิ้น", "price": "30"}]}
        for subject, qty, row in (("BOOK|unit|purchase|new:rope|ชิ้น", "3", 2), ("BOOK|unit|purchase|new:rope|กล่อง", "2", 1), ("purchase|1|rope", "2", 1)):
            line = qc.question_context({"kind": "unit", "subject": subject, "label": "Rope"}, fields, "purchase")["line"]
            self.assertEqual((line["qty"], line["row"]), (qty, row), subject)

    def test_several_party_question_is_this_submission(self):
        party, item = needed(DONUT)
        context = qc.question_context(party, DONUT, "sales")
        self.assertEqual(party["kind"], "party")
        self.assertEqual((context["ask"], context["scope"], context["line"]), ("customer", qc.BATCH, None))
        self.assertEqual(context["doc"]["number"], "IV69/11-041")
        self.assertEqual(qc.question_context(item, DONUT, "sales")["scope"], qc.PARTY)

    def test_purchase_party_is_supplier_and_book(self):
        fields = {"seller_name": "ร้าน ก", "seller_tax": "0105555000011", "invoice_number": "RR-1"}
        item = {"kind": "party", "subject": choices.party_subject("purchase", "0105555000011", "", "ร้าน ก"), "label": "ร้าน ก"}
        context = qc.question_context(item, fields, "purchase")
        self.assertEqual((context["ask"], context["scope"], context["doc"]["party"]), ("supplier", qc.BOOK, "ร้าน ก"))

    def test_line_account_has_line_whole_ticket_account_does_not(self):
        fields = {"seller_name": "ร้าน ก", "seller_tax": "0105555000011", "invoice_number": "RR-2",
                  "items": [{"name": "ค่าขนส่ง", "qty": "1.00", "price": "50.00"}, {"name": "ค่าขนส่ง", "qty": "2", "price": "40.00"}]}
        by_line = {"kind": "account", "subject": choices.item_subject("purchase", "0105555000011", "ร้าน ก", "ค่าขนส่ง"),
                   "label": "ค่าขนส่ง"}
        context = qc.question_context(by_line, fields, "purchase")
        self.assertEqual(context["line"], {"name": "ค่าขนส่ง", "qty": "1", "price": "50.00", "row": 1, "same_name": 2})
        self.assertEqual(context["scope"], qc.PARTY)
        whole = {"kind": "account", "subject": choices.supplier_subject("purchase", "0105555000011", "ร้าน ก"), "label": "ร้าน ก"}
        context = qc.question_context(whole, fields, "purchase")
        self.assertEqual((context["line"], context["scope"]), (None, qc.PARTY))

    def test_detail_is_ticket_book_wide_kinds_are_book(self):
        fields = dict(IV039)
        detail = {"kind": "detail", "subject": "detail|sales|0107777777777|majorbowlesplanade|IV69/11-039", "label": "x"}
        self.assertEqual(qc.question_context(detail, fields, "sales")["scope"], qc.TICKET)
        for item in ({"kind": "department", "subject": "*"}, {"kind": "account", "subject": choices.REVENUE_SUBJECT},
                     {"kind": "receipt", "subject": "pos|card"}):
            self.assertEqual(qc.question_context(item, fields, "sales")["scope"], qc.BOOK, item)

    def test_book_prefixed_service_vat_is_party_and_per_document_kinds_match_contracts(self):
        from pearnly_core.write_precheck import contracts
        fields = {"seller_name": "ร้าน ก", "seller_tax": "0105555000011"}
        item = {"kind": "service_vat", "subject": choices.service_vat_subject("purchase", "0105555000011", "ร้าน ก", "BOOK1")}
        self.assertEqual(qc.question_context(item, fields, "purchase")["scope"], qc.PARTY)
        self.assertEqual(qc._PER_DOCUMENT, contracts.PER_DOCUMENT_KINDS)
        for kind in contracts.PER_DOCUMENT_KINDS:
            self.assertEqual(qc.question_context({"kind": kind, "subject": "x"}, fields, "purchase")["scope"], qc.TICKET)
        sales = {"kind": "service_vat", "subject": choices.sales_service_vat_subject("BOOK1")}
        self.assertEqual(qc.question_context(sales, IV039, "sales")["scope"], qc.BOOK)

    def test_sales_service_vat_is_not_named_or_explained_as_input_vat(self):
        """12-18 起销项服务税口径各入口都问：题名、描述句不能沿用进项的「服务品进项税 / 此赊购单」。"""
        sales = qc.question_context({"kind": "service_vat", "subject": choices.sales_service_vat_subject("BOOK1")},
                                    IV039, "sales")
        self.assertEqual((sales["ask"], sales["why"]), ("service_vat_sales", "choice.why.service_vat_sales"))
        purchase = qc.question_context({"kind": "service_vat", "subject": "x"}, {}, "purchase")
        self.assertEqual((purchase["ask"], purchase["why"]), ("service_vat", "choice.why.service_vat"))
        dialog = (ROOT / "apps/pearnly_core/pearnly_core/public/desk/choice-dialog.js").read_text(encoding="utf-8")
        self.assertIn('service_vat_sales: "guide.q.service_vat"', dialog)
        for path in ("apps/pearnly_erp_portal/pearnly_erp_portal/public/desk/transactions.js",
                     "apps/pearnly_erp_portal/pearnly_erp_portal/integrations/line_cards.py"):
            text = (ROOT / path).read_text(encoding="utf-8")
            self.assertRegex(text, r'service_vat"?: \{"?sales"?: "guide.q.service_vat", "?purchase"?: "express.kind.serviceVat"\}')

    def test_with_context_copies_and_ignores_junk(self):
        items = needed(IV039)
        out = qc.with_context([*items, None, "x"], IV039, "sales")
        self.assertEqual(len(out), 1)
        self.assertIn("context", out[0])
        self.assertNotIn("context", items[0])

    def test_missing_fields_do_not_raise(self):
        context = qc.question_context({"kind": "item", "label": "x"}, None, "purchase")
        self.assertEqual((context["line"], context["doc"]["number"], context["ask"]), (None, "", "item"))

    def test_why_names_the_reason_of_each_question_from_the_real_resolve_output(self):
        """描述句键（用户 12-17 定稿）：按 `choices.resolve` 出题时的标记认原因，各入口照它显示同一句。"""
        item = qc.with_context(needed(IV039), IV039, "sales")[0]
        self.assertEqual(item["context"]["why"], "choice.why.item")  # 销项存货题：没有「记费用」
        self.assertEqual(qc.why_key({"kind": "item", "expense": True}, {}, "purchase"), "choice.why.item_expense")
        for marks, reason in (({"record_subject": "x"}, "several"), ({"similar": True}, "similar"), ({}, "branch")):
            self.assertEqual(qc.why_key({"kind": "party", **marks}, {}, "sales"), f"choice.why.customer_{reason}")
            self.assertEqual(qc.why_key({"kind": "party", **marks}, {}, "purchase"), f"choice.why.supplier_{reason}")
        self.assertEqual(qc.why_key({"kind": "account", "subject": choices.REVENUE_SUBJECT}, {}, "sales"),
                         "choice.why.account_revenue")
        fields = {"seller_name": "ร้าน ก", "seller_tax": "0105555000011", "items": [{"name": "ค่าขนส่ง", "qty": 1, "price": 50}]}
        line = {"kind": "account", "subject": choices.supplier_subject("purchase", "0105555000011", "ร้าน ก") + "|ค่าขนส่ง",
                "label": "ค่าขนส่ง"}
        self.assertEqual(qc.why_key(line, fields, "purchase"), "choice.why.account_line")
        whole = {"kind": "account", "subject": choices.supplier_subject("purchase", "0105555000011", "ร้าน ก"), "label": "ร้าน ก"}
        self.assertEqual(qc.why_key(whole, fields, "purchase"), "choice.why.account_party")
        for kind in ("payment", "vat", "service_vat", "detail", "location", "receipt", "refund"):
            self.assertEqual(qc.why_key({"kind": kind}, {}, "purchase"), f"choice.why.{kind}")
        self.assertEqual(qc.why_key({"kind": "mrerp_menu"}, {}, "purchase"), "")
        self.assertEqual(qc.why_key({"kind": "department"}, {}, "purchase"), "")  # 部门不加描述句（用户 12-17）

    def test_a_stock_line_never_gets_the_expense_account_question(self):
        """「这一行费用还没有对应的科目」只说费用行：库存行（声明的、选了已有物料或新建的）不出科目题，物料还没定的行答了
        「记费用」才出（12-19 真机：新建的库存品也被问、写着「费用」；12-22 修）。"""
        tax, party, name = "0105555000011", "ร้าน ก", "ท่อ PVC"
        config = {**CONFIG, "reported_accounts": [{"code": "5210-01", "name": "ค่าขนส่ง"}]}
        subject = choices.item_subject("purchase", tax, party, name)

        def asked(kind=None, line=None, answer=None, extra=()):
            fields = {"document_type": "tax_invoice", "seller_name": party, "seller_tax": tax, "payment_status": "unpaid", "vat": "7",
                      "items": [{"name": name, "qty": 1, "price": 50, **({"posting_kind": line} if line else {})}, *extra]}
            found = choices.resolve(fields, direction="purchase", posting_kind=kind, config=config, undeclared_lines=not (kind or line),
                                    remembered={"item": {subject: answer}} if answer else {})["needed"]
            return [(q["label"], q.get("when"), qc.why_key(q, fields, "purchase")) for q in found if q["kind"] == "account"]

        for case in ({"kind": "stock"}, {"line": "stock"}, {"answer": choices.NEW}, {"answer": "น้ำแข็งหลอดใหญ่"}):
            with self.subTest(case=case):
                self.assertEqual(asked(**case), [])
        expense = {"name": "ค่าขนส่ง", "qty": 1, "price": 50, "posting_kind": "service"}
        self.assertEqual({label for label, _when, _why in asked(line="stock", extra=(expense,))} & {name}, set())
        for _label, when, _why in asked():
            self.assertEqual(when, {"kind": "item", "subject": subject, "value": choices.EXPENSE})
        self.assertTrue(asked(answer=choices.EXPENSE))

    def test_erp_naming_switches_the_sentence_and_every_key_is_in_the_glossary(self):
        context = {"ask": "item", "why": "choice.why.item_expense"}
        self.assertEqual(qc.with_why(context, "erp_item")["why"], "choice.why.erp_item_expense")
        self.assertEqual(qc.with_why({"ask": "party", "why": "choice.why.customer_several"}, "erp_item")["why"],
                         "choice.why.customer_several")
        glossary = (ROOT / "apps/pearnly_core/pearnly_core/i18n/messages.tsv").read_text(encoding="utf-8")
        keys = {line.rsplit("\t", 1)[-1] for line in glossary.splitlines() if line.count("\t") >= 4}
        wanted = {f"choice.why.{name}" for name in ("item", "item_expense", "erp_item", "erp_item_expense", "erp_intake",
                                                    "account_line", "account_party", "account_revenue", "payment", "vat",
                                                    "service_vat", "service_vat_sales", "detail", "location", "receipt",
                                                    "refund")}
        wanted |= {f"choice.why.{who}_{reason}" for who in ("customer", "supplier") for reason in ("several", "branch", "similar")}
        self.assertEqual(wanted - keys, set())
        self.assertIn("choice.manyTitle", keys)

    def test_prompt_translates_and_never_shows_a_bare_key(self):
        self.assertEqual(qc.prompt({"why": "choice.why.payment"}, {"choice.why.payment": "付款"}.get), "付款")
        self.assertEqual(qc.prompt({"why": "choice.why.payment"}, lambda key: key), "")
        self.assertEqual(qc.prompt(None, str), "")


if __name__ == "__main__":
    unittest.main()
