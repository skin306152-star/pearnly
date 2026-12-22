"""票面的到期日 / 账期一路到写账载荷（12-22，真机：票面 30 天、Express 里是对方档的 25 天）：赊账单带 ``due_date_be``、版本 21；
票面没写、现购现销、不合理的日期都不带，载荷与以前相同（沿用对方档的账期）。桌面端按同一约定收（``guided_keys.shape_problem``）。"""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "apps/pearnly_core"), str(ROOT / "companion/src")]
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

    def test_an_operator_document_is_taken_by_every_desktop_and_dated_only_for_the_ones_that_fill_it(self):
        """服务端先上、客户电脑升级有先后：排队的版本不因到期日抬高，领单那一刻按来领的电脑报的版本决定带不带。"""
        from pearnly_core.cc_desktop.wire.route_contracts import Peer, supports

        batch = {"id": "b", "index": 1, "total": 1}
        for direction in ("purchase", "sales"):
            queued = operator.queued(payload(direction, due_date="2027-01-14"), batch)
            self.assertNotIn("due_date_be", queued)
            for version in (26, 27, 30):
                self.assertTrue(supports(Peer(payload_version=version), queued["payload_version"]), version)  # 旧版照常领到
            for version in (None, 21, 26):
                old = operator.for_device(queued, version)
                self.assertNotIn("due_date_be", old)
                self.assertNotIn("due_date_be", old["operator"])
                self.assertEqual(old["payload_version"], queued["payload_version"])
            new = operator.for_device(queued, 27)
            self.assertEqual((new["due_date_be"], new["payload_version"]), ("700114", 27))
            self.assertNotIn("due_date_be", new["operator"])
            self.assertEqual(new, operator.for_operator(payload(direction, due_date="2027-01-14"), batch))
            plain = operator.queued(payload(direction), batch)
            self.assertEqual(plain, operator.for_operator(payload(direction), batch))
            self.assertIs(operator.for_device(plain, 27), plain)
        direct = payload("purchase", due_date="2027-01-14")
        self.assertIs(operator.for_device(direct, 21), direct)  # 直写原样

    def test_the_review_card_shows_it_and_marks_an_impossible_one(self):
        from pearnly_core.write_precheck import review

        row = {"doc_no": "IV-1", "party_name": "A", "date": "2026-12-15", "due_date": "2570-01-14", "total": "107.00"}
        self.assertEqual(review.face(row)["due_date"], "2027-01-14")
        changed, marks = review.edit(row, "due_date", "2569-12-01")
        self.assertEqual((changed["due_date"], marks["cells"]["due_date"], "due_date" in marks["blocking"]), ("2026-12-01", "date", False))
        self.assertNotIn("due_date", review.edit(row, "due_date", "")[1]["cells"])


if __name__ == "__main__":
    unittest.main()
