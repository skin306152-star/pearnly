"""票面的到期日 / 账期一路到写账载荷（12-22，真机：票面 30 天、Express 里是对方档的 25 天）：赊账单带 ``due_date_be``、版本 21；
票面没写、现购现销、不合理的日期都不带，载荷与以前相同（沿用对方档的账期）。桌面端按同一约定收（``guided_keys.shape_problem``）。"""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core"), str(ROOT / "apps/pearnly_erp_portal"), str(ROOT / "companion/src")]
from companion import guided_keys, payload_contract  # noqa: E402
from pearnly_core.express_operator import contracts as operator  # noqa: E402
from pearnly_core.express_rules.push.mapper import build_express_payload  # noqa: E402
from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload  # noqa: E402

CONFIG = {"account_set": "DATAT", "fallback_acc": "51-03-00-00", "vat_input_acc": "11-05-04-01", "ap_acc": "21-02-01-00",
          "revenue_acc": "41-01-01-00", "vat_output_acc": "21-03-01-00", "ar_acc": "11-02-01-00"}
TODAY = date(2026, 12, 22)


def history(direction, **fields):
    them, us = ("seller", "buyer") if direction == "purchase" else ("buyer", "seller")
    base = {"direction": direction, "date": "2026-12-15", "invoice_number": "IV-1", "document_type": "tax_invoice", "subtotal": "100.00",
            "vat": "7.00", "total_amount": "107.00", f"{them}_name": "บริษัท ทดสอบ จำกัด", f"{them}_tax": "0105546015062",
            f"{them}_branch": "00000", f"{us}_tax": "0105548082417", "posting_item_type_manual": "goods", "payment_status": "credit",
            "items": [{"name": "ปูน", "qty": "1", "price": "100.00", "subtotal": "100.00"}]}
    base.update(fields)
    return {"id": "h", "invoice_date": base["date"], "invoice_no": "IV-1", "total_amount": "107.00", "direction": direction,
            "fields": base}


def payload(direction, **fields):
    build = build_express_payload if direction == "purchase" else build_express_sales_payload
    made = build(history(direction, **fields), config=CONFIG, today=TODAY)
    assert made.ok, made
    return made.payload


class DueDate(unittest.TestCase):
    def test_a_credit_document_carries_it_and_the_desktop_accepts_it(self):
        for direction, doctype, block in (("purchase", "RR", "supplier"), ("sales", "IV", "customer")):
            made = payload(direction, due_date="2027-01-14")
            self.assertEqual((made["doctype"], made["due_date_be"], made["payload_version"]), (doctype, "700114", 21))
            self.assertIsNone(guided_keys.shape_problem(made, doctype, block))
            self.assertIn(made["payload_version"], payload_contract.SUPPORTED_PAYLOAD_VERSIONS)

    def test_nothing_changes_without_one(self):
        for direction in ("purchase", "sales"):
            plain = payload(direction)
            self.assertNotIn("due_date_be", plain)
            self.assertLess(plain["payload_version"], 21)
            for due in ("", None, "2026-12-01", "14/01/2570", "x", "2029-12-31"):
                self.assertEqual(json.dumps(payload(direction, due_date=due), default=str), json.dumps(plain, default=str), due)

    def test_a_paid_document_never_carries_it(self):
        for direction, doctype in (("purchase", "HP"), ("sales", "HS")):
            made = payload(direction, due_date="2027-01-14", payment_status="paid")
            self.assertEqual(made["doctype"], doctype)
            self.assertNotIn("due_date_be", made)

    def test_a_new_party_gets_the_printed_credit_days_only_when_they_agree_with_the_due_date(self):
        cases = ((("เครดิต 30 วัน", ""), "2027-01-14", 30), (("", "เงื่อนไขการชำระเงิน 30 วัน"), "2027-01-14", 30),
                 (("เครดิต 30 วัน", ""), "2027-01-31", None),  # 月结，或人改过到期日
                 (("เครดิต 30 วัน", ""), "", None), (("", ""), "2027-01-14", None), (("เงินเชื่อ", ""), "2027-01-14", None),
                 (("", "รับประกันสินค้า 30 วัน"), "2027-01-14", None), (("Net 30", ""), "2027-01-14", 30),
                 # 到期日是用读错的天数算出来的，两边对得上也不能信：净重、没勾的框、几个天数
                 (("", "น้ำหนัก Net 30 kg"), "2027-01-14", None), (("☐ เครดิต 30 วัน ☑ เครดิต 60 วัน", ""), "2027-01-14", None),
                 (("☐ เครดิต 15 วัน ☑ เครดิต 30 วัน", ""), "2027-01-14", 30), (("เครดิต 30 วัน / 60 วัน", ""), "2027-01-14", None))
        for direction, block, doctype in (("purchase", "supplier", "RR"), ("sales", "customer", "IV")):
            for (method, notes), due, want in cases:
                made = payload(direction, due_date=due, payment_method=method, notes=notes)
                self.assertEqual((made["doctype"], made[block].get("payterm")), (doctype, want), (direction, method, notes, due))
                self.assertEqual(made["payload_version"] >= 21, bool(due))  # 不另升版本
                if want:
                    self.assertIsNone(guided_keys.shape_problem(made, doctype, block))
                    self.assertEqual(guided_keys.party(made, block, "payterm"), want)
                    sent = operator.for_operator(made, {"id": "b", "index": 1, "total": 1})
                    self.assertNotIn("payterm", sent[block])
                    self.assertEqual((sent["due_date_be"], made[block]["payterm"]), (made["due_date_be"], want))

    def test_credit_days_that_are_not_sure_are_left_out(self):
        from pearnly_core.express_rules.push import credit_days

        for method, notes, want in (
                ("เครดิต 30 วัน", "", 30), ("Net 45", "", 45), ("2/10 net 30", "", 30), ("", "Credit term: 60 days", 60), ("", "Net 30 days", 30),
                ("เครดิต 30 วัน", "เงื่อนไขการชำระเงิน 30 วัน", 30), ("", "เครดิต 30 วัน หากเกินกำหนดชำระ 7 วัน คิดดอกเบี้ย", 30),
                ("", "☐ เครดิต 30 วัน ☑ เครดิต 60 วัน", 60), ("", "☐ เครดิต 30 วัน ☑ เงินสด", 0), ("☐ เครดิต 30 วัน ☑ เครดิต 60 วัน", "", 60),
                ("", "หากเกินกำหนดชำระ 7 วัน คิดดอกเบี้ย", 0), ("", "ไม่มีเครดิต 30 วัน", 0), ("", "Payment overdue 15 days: interest 1.5%", 0),
                ("Net 30 / 60 days", "", 0), ("Net 30, Net 60", "", 0), ("Net 30/60", "", 0), ("", "เครดิต 30 วัน / 60 วัน", 0), ("เครดิต 30 หรือ 60 วัน", "", 0),
                ("เครดิต 30 วัน", "เครดิต 60 วัน", 0), ("", "Net 50 kg", 0), ("", "Net 30 kg ส่งภายใน 30 วัน", 0), ("", "N.W. Net 12.5 kg", 0),
                ("เงินสด", "", 0), ("", "", 0), (None, None, 0)):
            self.assertEqual(credit_days.printed({"payment_method": method, "notes": notes}), want, (method, notes))

    def test_a_party_already_in_the_books_or_a_paid_document_never_carries_credit_days(self):
        printed = {"due_date": "2027-01-14", "payment_method": "เครดิต 30 วัน"}
        for direction, block in (("purchase", "supplier"), ("sales", "customer")):
            for party, want in (("A001", None), ("__new__", 30)):
                build = build_express_payload if direction == "purchase" else build_express_sales_payload
                made = build(history(direction, **printed), config={**CONFIG, "choices": {"party": party}}, today=TODAY)
                self.assertTrue(made.ok, made)
                self.assertEqual(made.payload[block].get("payterm"), want, (direction, party))
            paid = payload(direction, **{**printed, "posting_payment_manual": "cash"})
            self.assertNotIn("payterm", paid[block])

    def test_mrerp_creates_a_new_party_with_the_same_credit_days(self):
        """12-25：MR.ERP 导入单据照对方档带账期、算到期日，所以随单新建的档要带票面账期；判法与 Express 同一个（D-103）。"""
        from types import SimpleNamespace

        from pearnly_core.mrerp.push import autocreate
        from pearnly_core.mrerp.push.xlsx import customer, supplier

        def created(direction, doc_type="", **fields):
            made = []
            adapter = SimpleNamespace(module=SimpleNamespace(doc_type=doc_type), create_customers=lambda rows, m: made.extend(rows) or {},
                                      create_suppliers=lambda rows, m: made.extend(rows) or {})
            step = autocreate.provision_suppliers if direction == "purchase" else autocreate.provision_customers
            client = fields.pop("_client", "")
            step(adapter, [{**history(direction, **fields), **({"client_id": client} if client else {})}], {})
            [party] = made
            return party, (supplier.build_supplier_row(party, {})[16] if direction == "purchase" else customer.build_customer_row(party, {})[19])

        printed = {"due_date": "2027-01-14", "payment_method": "เครดิต 30 วัน"}
        for direction, credit in (("purchase", "purchase"), ("sales", "sales_credit")):
            for fields, want in ((printed, 30), ({**printed, "due_date": "2027-01-31"}, 0), ({"due_date": "2027-01-14"}, 0), ({}, 0),
                                 ({**printed, "due_date": ""}, 0), ({"due_date": "2027-01-14", "printed_credit_days": 30}, 30)):
                party, cell = created(direction, credit, **fields)
                self.assertEqual((party.get("credit_days", 0), cell), (want, want), (direction, fields))
        self.assertEqual(created("purchase", "purchase", **printed, posting_payment_manual="cash")[1], 0)
        # 没有税号：供应商按名称推码照带；客户只剩记录号，Cowork 几个买方会共用，不带，ERP 给了核过的天数才带
        self.assertEqual(created("purchase", "purchase", **printed, seller_tax="")[1], 30)
        nobody = {**printed, "buyer_tax": "", "_client": "CL-1"}
        self.assertEqual(created("sales", "sales_credit", **nobody)[1], 0)
        self.assertEqual(created("sales", "sales_credit", **nobody, printed_credit_days=30)[1], 30)
        self.assertEqual(created("sales", "sales_cash", **printed)[1], 0)

    def test_an_erp_document_gives_mrerp_its_due_date_and_credit_days(self):
        from pearnly_erp_portal.express import contracts
        from pearnly_erp_portal.mrerp import contracts as mrerp

        for days, due, want in ((30, "2027-01-14", ("2027-01-14", 30)), (0, "2027-01-14", ("2027-01-14", None)), (30, "", (None, None))):
            body = contracts.document(
                ref="PI-1", direction="purchase", doc_date="2026-12-15", number="IV-1", company={"tax_id": "0105548082417", "branch": ""},
                party={"name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105546015062", "branch": "00000"}, paid=False, has_vat=True, total="107.00",
                vat="7.00", lines=[{"name": "ปูน", "qty": 1, "amount": 100, "stock": False}], due=due, term_days=days)
            fields = mrerp.history(body, company_name="A")["fields"]
            self.assertEqual((fields.get("due_date"), fields.get("printed_credit_days")), want)

    def test_an_operator_document_with_a_due_date_waits_for_a_desktop_that_fills_it(self):
        """人在复核里确认过的到期日不许悄悄换成对方档的账期（主会话 12-22 更正）：带到期日的代录单一律带键、盖 27，旧桌面版不领、
        转人工「版本过旧」，更新后用原按钮再交；不带的版本不变，旧桌面版照常领。"""
        from pearnly_core.cc_desktop.wire.route_contracts import Peer, needs_update, supports

        batch = {"id": "b", "index": 1, "total": 1}
        for direction in ("purchase", "sales"):
            dated = operator.for_operator(payload(direction, due_date="2027-01-14"), batch)
            self.assertEqual((dated["due_date_be"], dated["payload_version"]), ("700114", 27))
            self.assertEqual([supports(Peer(payload_version=v), dated["payload_version"]) for v in (26, 27)], [False, True])
            self.assertTrue(needs_update(dated["payload_version"], ["PC"], {"PC": Peer(payload_version=26)}))
            plain = operator.for_operator(payload(direction), batch)
            self.assertNotIn("due_date_be", plain)
            self.assertEqual(plain["payload_version"], 16)
            self.assertTrue(supports(Peer(payload_version=26), plain["payload_version"]))

    def test_an_erp_purchase_sends_the_due_date_someone_typed_and_never_the_form_default(self):
        """ERP 采购单（12-23，D-01 / D-10）：表单带的默认到期日不下发；人填的随单写账，直写 21、代录 27，现结的不带。"""
        from pearnly_erp_portal.express import contracts
        from pearnly_erp_portal.purchasing import amendment

        batch = {"id": "b", "index": 1, "total": 1}
        for given, paid, want in ((1, False, "700114"), (0, False, None), (None, False, None), (1, True, None)):
            stored = amendment.with_due_mark({"due_date": "2027-01-14", **({} if given is None else {"due_given": given})})
            self.assertNotIn(amendment.DUE_GIVEN, stored)
            body = contracts.document(
                ref="PI-1", direction="purchase", doc_date="2026-12-15", number="IV-1", company={"tax_id": "0105548082417", "branch": ""},
                party={"name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105546015062", "branch": "00000"}, paid=paid, has_vat=True, total="107.00",
                vat="7.00", lines=[{"name": "ปูน", "qty": 1, "amount": 100, "stock": False}], due=amendment.due_of(stored))
            fields = contracts.pages(body)[0]["fields"]
            made = build_express_payload({"id": "h", "invoice_date": fields["date"], "invoice_no": "IV-1", "total_amount": "107.00",
                                          "direction": "purchase", "fields": fields}, config=CONFIG, today=TODAY)
            self.assertTrue(made.ok, made)
            self.assertEqual((made.payload["doctype"], made.payload.get("due_date_be")), ("HP" if paid else "RR", want))
            sent = operator.for_operator(made.payload, batch)
            self.assertEqual((sent.get("due_date_be"), sent["payload_version"]), (want, 27 if want else 16))

    def test_an_erp_document_gives_a_new_party_its_printed_credit_days(self):
        from pearnly_erp_portal.express import contracts

        for direction, block in (("purchase", "supplier"), ("sales", "customer")):
            for days, due, paid, code, want in ((30, "2027-01-14", False, "", 30), (30, "2027-01-20", False, "", None), (0, "2027-01-14", False, "", None),
                                                (30, "", False, "", None), (30, "2027-01-14", True, "", None), (30, "2027-01-14", False, "A001", None)):
                body = contracts.document(
                    ref="PI-1", direction=direction, doc_date="2026-12-15", number="IV-1", company={"tax_id": "0105548082417", "branch": ""},
                    party={"code": code, "name": "บริษัท ทดสอบ จำกัด", "tax_id": "0105546015062", "branch": "00000"}, paid=paid, has_vat=True,
                    total="107.00", vat="7.00", lines=[{"name": "ปูน", "qty": 1, "amount": 100, "stock": False}], due=due, term_days=days)
                fields = contracts.pages(body)[0]["fields"]
                build = build_express_payload if direction == "purchase" else build_express_sales_payload
                made = build({"id": "h", "invoice_date": fields["date"], "invoice_no": "IV-1", "total_amount": "107.00", "direction": direction,
                              "fields": fields}, config={**CONFIG, "choices": {"party": code} if code else {}}, today=TODAY)
                self.assertTrue(made.ok, made)
                self.assertEqual(made.payload[block].get("payterm"), want, (direction, days, due, paid, code))

    def test_a_due_date_typed_on_a_recognised_document_keeps_its_other_marks(self):
        from pearnly_erp_portal.purchasing import amendment

        review = '{"codes":["x"],"total":107.0,"due":"2027-01-14"}'
        for due, want in (("2027-02-01", {"codes": ["x"], "total": 107.0, "due": "2027-02-01"}), ("", {"codes": ["x"], "total": 107.0})):
            stored = amendment.with_due_mark({"due_date": due, "due_given": 1, "ocr_review": review})
            self.assertEqual((json.loads(stored["ocr_review"]), amendment.due_of(stored)), (want, due))

    def test_the_review_card_shows_it_and_marks_an_impossible_one(self):
        from pearnly_core.write_precheck import review

        row = {"doc_no": "IV-1", "party_name": "A", "date": "2026-12-15", "due_date": "2570-01-14", "total": "107.00"}
        self.assertEqual(review.face(row)["due_date"], "2027-01-14")
        changed, marks = review.edit(row, "due_date", "2569-12-01")
        self.assertEqual((changed["due_date"], marks["cells"]["due_date"], "due_date" in marks["blocking"]), ("2026-12-01", "date", False))
        self.assertNotIn("due_date", review.edit(row, "due_date", "")[1]["cells"])


if __name__ == "__main__":
    unittest.main()
