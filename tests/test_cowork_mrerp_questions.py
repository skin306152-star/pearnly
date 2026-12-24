"""推往 MR.ERP 的票要人定的（`push.mrerp.questions`，12-23）：没读到买方的税票、没读到客户的税票停下问；答案写进要推的票面后分到对的菜单。"""
import sys
import types
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for app in ("pearnly_core", "pearnly_cowork"):
    sys.path.insert(0, str(ROOT / "apps" / app))


class Refused(Exception):
    pass


def refuse(message, *_a, **_k):
    raise Refused(message)


STORE = {}
SEEN = [{"code": "0105546015062", "name": "บริษัท คู่ค้า จำกัด"}, {"code": "0105546015062", "name": "ชื่อเก่า"},
        {"code": "0994000777001", "name": "Us"}]
frappe = types.ModuleType("frappe")
frappe.throw, frappe._ = refuse, lambda text, *a, **k: text
frappe.db = types.SimpleNamespace(sql=lambda *a, **k: [types.SimpleNamespace(**row) for row in SEEN])
sys.modules["frappe"] = frappe
store = types.ModuleType("pearnly_cowork.push.choices")


def _remembered(connection, account_set):
    out = {}
    for (kind, subject), (value, _label) in STORE.items():
        out.setdefault(kind, {})[subject] = value
    return out


store.remembered = _remembered
store.record = lambda connection, account_set, kind, subject, value, label="": STORE.update({(kind, subject): (value, label)}) or True
store.label = lambda connection, account_set, kind, subject: STORE.get((kind, subject), ("", ""))[1]
sys.modules["pearnly_cowork.push.choices"] = store
import pearnly_cowork.push  # noqa: E402

pearnly_cowork.push.choices = store
own = types.ModuleType("pearnly_cowork.access.own_company")
own.tax = lambda *a, **k: "0994000777001"
import pearnly_cowork.access  # noqa: E402

pearnly_cowork.access.own_company = sys.modules["pearnly_cowork.access.own_company"] = own

from pearnly_core.express_rules.push import choices as rules  # noqa: E402
from pearnly_core.mrerp.push import routing  # noqa: E402
from pearnly_cowork.push.mrerp import questions as Q  # noqa: E402

DOC = types.SimpleNamespace(workspace="W1", name="H1")
BUY = {"document_type": "tax_invoice", "vat": "7", "seller_name": "Shop", "seller_tax": "0105561000071", "payment_status": "credit"}
SELL = {"document_type": "tax_invoice", "vat": "7", "seller_tax": "0994000777001"}


class Questions(unittest.TestCase):
    def setUp(self):
        STORE.clear()

    def run_(self, fields, direction, answers=None, ticket="H1", **kwargs):
        fields = rules.ticket_fields(fields, ticket)
        found = Q.view(DOC, fields, direction, "C1", "6:1", **kwargs)
        if answers is not None:
            Q.save(DOC, fields, direction, "C1", "6:1", [{"kind": item["kind"], "subject": item["subject"], "value": answers[item["kind"]]}
                                                          for item in found["needed"]])
            found = Q.view(DOC, fields, direction, "C1", "6:1", **kwargs)
        return found, Q.apply(fields, found["applied"], "C1", "6:1", subject_of=fields)

    def menu(self, fields, direction):
        flat = {"id": "H1", "direction": direction, "invoice_number": "X", "fields": fields, "client_id": Q.named_customer(fields) or None}
        groups, failed = routing.group_by_doc_type([flat], {"_own_tax_id": "0994000777001"}, "sales_credit", today=date(2026, 12, 23))
        self.assertEqual(failed, [])
        return list(groups)[0]

    def test_a_tax_invoice_without_a_buyer_goes_where_the_person_said(self):
        for answer, menu in (("claim", "purchase"), ("expense", "purchase_expense")):
            STORE.clear()
            asked, _fields = self.run_(BUY, "purchase", fixed={"vat": "claim"})  # 任务的小票预设不套用到完整税票
            self.assertEqual([(item["kind"], item["context"]["why"], "preselect" in item) for item in asked["needed"]],
                             [("vat", "choice.why.vat_buyer", False)])
            done, fields = self.run_(BUY, "purchase", {"vat": answer})
            self.assertEqual((done["needed"], self.menu(fields, "purchase")), ([], menu))
            self.assertEqual(len(self.run_(BUY, "purchase", ticket="H2")[0]["needed"]), 1)  # 只管这一张

    def test_a_tax_invoice_made_out_to_another_company_is_asked(self):
        other = {**BUY, "buyer_tax": "0105561000071", "buyer_name": "Other Co"}
        fields = rules.ticket_fields(other, "H1", ("0105546015062",))
        asked = Q.view(DOC, fields, "purchase", "C1", "6:1")["needed"]
        self.assertEqual([(item["kind"], item["context"]["why"]) for item in asked], [("vat", "choice.why.vat_other_buyer")])

    def test_a_purchase_without_a_payment_is_asked_and_remembered_per_supplier(self):
        plain = {**BUY, "payment_status": "", "buyer_tax": "0994000777001"}
        asked = self.run_(plain, "purchase")[0]["needed"]
        self.assertEqual([(item["kind"], "preselect" in item) for item in asked], [("payment", False)])
        _done, fields = self.run_(plain, "purchase", {"payment": "cash"})
        self.assertEqual(fields["posting_payment_manual"], "cash")
        self.assertEqual(self.run_(plain, "purchase", ticket="H2")[0], {"needed": [], "applied": {"payment": "cash"}})
        for more in ({"posting_payment_manual": "credit"}, {"payment_method": "เงินสด"}):
            STORE.clear()
            self.assertEqual(self.run_({**plain, **more}, "purchase")[0]["needed"], [])

    def test_a_long_customer_name_fits_the_answer_that_is_kept(self):
        """12-24 审查：没有税号的客户拿名称当编码（最长 `NAME_MAX`），选择记忆原来只收 60 字，长名称存不下、这张票推不出去。"""
        import json
        import re

        folder = ROOT / "apps/pearnly_cowork/pearnly_cowork"
        field = next(row for row in json.loads((folder / "pearnly_cowork/doctype/cowork_express_choice/cowork_express_choice.json").read_text())["fields"]
                     if row["fieldname"] == "value")
        kept = int(re.search(r"^VALUE_MAX = (\d+)", (folder / "push/choices.py").read_text(), re.M).group(1))
        self.assertEqual(field["length"], kept)
        self.assertGreaterEqual(kept, Q.NAME_MAX)

    def test_a_slip_is_asked_once_per_supplier_and_follows_the_task(self):
        slip = {**BUY, "document_type": "simplified_tax_invoice"}
        self.assertEqual(self.run_(slip, "purchase")[0]["needed"][0]["preselect"]["value"], "expense")
        self.assertEqual(self.run_(slip, "purchase", fixed={"vat": "claim"})[0]["applied"], {"vat": "claim"})
        self.run_(slip, "purchase", {"vat": "claim"})
        self.assertEqual(self.run_(slip, "purchase", ticket="H2")[0], {"needed": [], "applied": {"vat": "claim"}})
        self.assertEqual(self.run_({**BUY, "buyer_tax": "0994000777001"}, "purchase")[0]["needed"], [])

    def test_a_sale_without_a_customer_stops_and_keeps_its_payment(self):
        asked, _fields = self.run_(SELL, "sales")
        self.assertEqual([item["kind"] for item in asked["needed"]], ["party", "payment"])  # 付款没写的税票也问（用户 12-23）
        self.assertEqual([row["name"] for row in asked["needed"][0]["options"]], ["บริษัท คู่ค้า จำกัด", "เงินสด"])  # 本公司不在内
        _done, fields = self.run_(SELL, "sales", {"party": "0105546015062", "payment": "credit"})
        self.assertEqual((fields["buyer_tax"], fields["buyer_name"], self.menu(fields, "sales")),
                         ("0105546015062", "บริษัท คู่ค้า จำกัด", "sales_credit"))
        STORE.clear()
        _done, fields = self.run_(SELL, "sales", {"party": "เงินสด", "payment": "credit"})
        self.assertEqual((fields.get("buyer_tax"), self.menu(fields, "sales")), (None, "sales_credit"))
        with self.assertRaises(Refused):
            self.run_(SELL, "sales", {"party": "-", "payment": "credit"}, ticket="H9")

    def test_a_customer_not_seen_before_can_be_typed_and_becomes_its_own_customer(self):
        for typed in ("ร้าน ใหม่", " ร้าน  ใหม่ "):
            STORE.clear()
            _done, fields = self.run_(SELL, "sales", {"party": typed, "payment": "credit"})
            self.assertEqual((fields["buyer_tax"], fields["buyer_name"], self.menu(fields, "sales")), ("", "ร้าน ใหม่", "sales_credit"))
            self.assertTrue(Q.named_customer(fields).startswith("N"))
        paid = self.run_({**SELL, "payment_method": "เงินสด"}, "sales", {"party": "ร้าน ใหม่"}, ticket="H3")[1]
        self.assertTrue(Q.named_customer(paid))  # 现销也记在人选的客户名下
        self.assertEqual(self.menu(paid, "sales"), "sales_cash")

    def test_a_customer_known_by_name_is_shown_by_name_only(self):
        """选项编码就是名称：网页、LINE、CC 按「编码 · 名称」显示时不露内部前缀，也不写两遍（ocr-b2-3 12-23）。"""
        rows = [types.SimpleNamespace(code="", name="ร้าน  ก\nSHOP A"), types.SimpleNamespace(code="0105546015062", name="บริษัท คู่ค้า จำกัด")]
        with patch.object(frappe.db, "sql", lambda *a, **k: rows):
            options = Q.customers("WS", "C1", "6:1")
            self.assertEqual({(row["code"], row["name"]) for row in options},
                             {("ร้าน  ก", "ร้าน  ก"), ("0105546015062", "บริษัท คู่ค้า จำกัด"), ("เงินสด", "เงินสด")})
            _done, fields = self.run_(SELL, "sales", {"party": "ร้าน  ก", "payment": "credit"})
        self.assertEqual((fields["buyer_tax"], fields["buyer_name"]), ("", "ร้าน  ก"))
        from pearnly_core.write_precheck import line_ask
        self.assertEqual([line_ask.option_words(row) for row in options if row["code"] == row["name"]], [row["name"] for row in options if row["code"] == row["name"]])

    def test_the_same_question_can_be_answered_again_from_another_place(self):
        slip = {**BUY, "document_type": "simplified_tax_invoice"}
        asked, _fields = self.run_(slip, "purchase")
        for value in ("claim", "expense"):
            Q.save(DOC, rules.ticket_fields(slip, "H1"), "purchase", "C1", "6:1",
                   [{"kind": "vat", "subject": asked["needed"][0]["subject"], "value": value}])
        self.assertEqual(self.run_(slip, "purchase")[0]["applied"], {"vat": "expense"})

    def test_a_named_customer_without_a_tax_id_is_not_turned_into_a_cash_sale(self):
        named = {**SELL, "buyer_name": "Somchai Jaidee"}
        found, fields = self.run_({**named, "payment_method": "เครดิต 30 วัน"}, "sales")
        self.assertEqual((found["needed"], self.menu(fields, "sales")), ([], "sales_credit"))
        asked = self.run_(named, "sales", ticket="H5")[0]["needed"]
        self.assertEqual([(item["kind"], "preselect" in item) for item in asked], [("payment", False)])
        for answer, menu in (("cash", "sales_cash"), ("credit", "sales_credit")):
            STORE.clear()
            self.assertEqual(self.menu(self.run_(named, "sales", {"payment": answer})[1], "sales"), menu)
        self.assertEqual(self.run_(named, "sales", ticket="H6")[0]["needed"], [])  # 按这家客户记住
        self.assertEqual(self.menu(self.run_({**named, "payment_method": "เงินสด"}, "sales")[1], "sales"), "sales_cash")
        self.assertEqual(Q.named_customer(named), Q.named_customer({**named, "buyer_name": "somchai  jaidee"}))
        self.assertEqual([Q.named_customer({**SELL, "buyer_name": name}) for name in ("", "เงินสด")], ["", ""])

    def test_a_supplier_that_was_not_read_is_asked_every_time(self):
        """D-87：推 MR.ERP 时第一张答了赊，下一张同样没读到供应商的不问、直接写成赊。"""
        bill = {**BUY, "seller_name": "", "seller_tax": "", "payment_status": "", "posting_item_type_manual": "goods"}
        asked = self.run_(bill, "purchase", ticket="H1")[0]["needed"]
        self.assertEqual([item["kind"] for item in asked], ["payment"])
        self.assertEqual(self.run_(bill, "purchase", {"payment": "credit"}, ticket="H1")[0]["applied"], {"payment": "credit"})
        self.assertEqual([item["kind"] for item in self.run_(bill, "purchase", ticket="H2")[0]["needed"]], ["payment"])

    def test_a_sales_receipt_does_not_take_the_payment_a_task_presets(self):
        for kind, extra, wanted in (("receipt", {}, ([], {})), ("receipt", {"payment_method": "unpaid"}, (["payment"], {})),
                                    ("tax_invoice", {}, ([], {"payment": "credit"}))):
            fields = rules.ticket_fields({**SELL, "document_type": kind, "buyer_name": "Shop", "buyer_tax": "0105561000071", **extra}, "H9")
            found = Q.view(DOC, fields, "sales", "C1", "6:1", fixed={"payment": "credit"})
            self.assertEqual(([item["kind"] for item in found["needed"]], found["applied"]), wanted, (kind, extra))

    def test_a_walk_in_receipt_is_still_a_cash_sale(self):
        for kind in ("receipt", "simplified_tax_invoice"):
            found, fields = self.run_({**SELL, "document_type": kind}, "sales")
            self.assertEqual((found["needed"], self.menu(fields, "sales")), ([], "sales_cash"))


if __name__ == "__main__":
    unittest.main()
