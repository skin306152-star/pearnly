"""带换算的明细行按电脑的新旧交（`express_rules.push.desktop_units`，D-45）：不连库、不依赖 Frappe。

- 报不到 28 的（含没报过版本的）换成个数：数量 × 换算、单价 = 行金额 ÷ 新数量、单位是库存单位，行金额不动；报 28 的原样；
- 主档有这个包装的、单位就是库存单位的、随单新建的、收银退货、直写的采购不换；代录两个方向都换（旧版代录不看换算）；
- 存着的写账件前后逐字节不变；同一张先给旧电脑、再给新电脑，各按各的。
"""
import json
import pathlib
import sys
import unittest
from datetime import date
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import book_questions, desktop_units  # noqa: E402
from pearnly_core.express_rules.push.common import PACK_LINES_VERSION  # noqa: E402

FACTS = book_questions.facts_of({
    "products": [{"code": "P1", "name": "Tea", "kind": "stock", "unit": "ชน", "sale_unit": "พค", "sale_factor": "7",
                  "purchase_unit": "กล", "purchase_factor": "1"}],
    "units": [{"code": "ชน", "name": "ชิ้น"}, {"code": "หล", "name": "โหล"}, {"code": "พค", "name": "แพ็ค"}, {"code": "กล", "name": "กล่อง"}]})


def line(unit="โหล", factor="12", mode="stock_sale", qty="2.00", amount="240.00", **more):
    return {"name": "Tea", "code": "P1", "qty": qty, "unit": unit, "unit_price": "120.00", "amount": amount, "item_mode": mode,
            **({"factor": factor} if factor else {}), **more}


def sale(*lines, **more):
    return desktop_units.mark({"direction": "sales", "doctype": "IV", "payload_version": 7, "items": list(lines), **more}, FACTS)


class ForDesktop(unittest.TestCase):
    def test_an_older_desktop_gets_pieces_and_the_line_total_stays(self):
        stored = sale(line())
        before = json.dumps(stored, ensure_ascii=False)
        for reported in (None, 0, 26, 27):
            sent = desktop_units.for_desktop(stored, reported)
            self.assertEqual(sent["items"], [{"name": "Tea", "code": "P1", "qty": "24", "unit": "ชน", "unit_price": "10.00",
                                              "amount": "240.00", "item_mode": "stock_sale"}], reported)
            self.assertEqual(sent["payload_version"], 7)
        self.assertEqual(json.dumps(stored, ensure_ascii=False), before)

    def test_the_same_document_goes_back_and_then_to_a_newer_desktop_as_printed(self):
        stored = sale(line())
        before = json.dumps(stored, ensure_ascii=False)
        first = desktop_units.for_desktop(stored, 26)
        second = desktop_units.for_desktop(stored, PACK_LINES_VERSION)
        again = desktop_units.for_desktop(stored, 26)
        self.assertEqual(first, again)
        self.assertEqual(second["items"], [line()])  # 票面的数量、单位、换算、单价，不带记号
        self.assertEqual(json.dumps(stored, ensure_ascii=False), before)

    def test_what_an_older_desktop_already_writes_right_is_left_alone(self):
        for made in (line("แพ็ค", "7"), line("ชิ้น", "12"), line(factor=""), line(factor="1"), line(code="", name="Brand new"),
                     line(mode="non_stock_item")):
            stored = sale(made)
            self.assertNotIn(desktop_units.BASE_UNIT, stored["items"][0])
            self.assertIs(desktop_units.for_desktop(stored, 26), stored)

    def test_a_pack_whose_own_factor_is_one_is_converted_like_the_desktop_does(self):
        self.assertEqual(desktop_units.for_desktop(sale(line("กล่อง", "6")), 26)["items"][0]["qty"], "12")

    def test_a_code_the_catalog_does_not_have_yet_is_converted_without_naming_a_unit(self):
        sent = desktop_units.for_desktop(sale(line(code="NEW9")), 26)["items"][0]
        self.assertEqual((sent["qty"], sent["unit"], sent["unit_price"]), ("24", "", "10.00"))

    def test_a_total_that_does_not_divide_keeps_the_total_and_rounds_the_price(self):
        sent = desktop_units.for_desktop(sale(line(qty="1", amount="100.00")), 26)["items"][0]
        self.assertEqual((sent["qty"], sent["unit_price"], sent["amount"]), ("12", "8.33", "100.00"))

    def test_refunds_and_direct_purchases_stay_and_the_operator_gets_pieces_both_ways(self):
        refund = sale(line(), refund={"against": "HS1"})
        self.assertEqual(desktop_units.for_desktop(refund, 26)["items"], [line()])
        bought = desktop_units.mark({"direction": "purchase", "items": [line(mode="stock_item")]}, FACTS)
        self.assertEqual(desktop_units.for_desktop(bought, 26)["items"], [line(mode="stock_item")])
        for payload in (bought, sale(line())):
            sent = desktop_units.for_desktop({**payload, "entry_mode": "operator"}, 26)["items"][0]
            self.assertEqual((sent["qty"], sent["unit_price"]), ("24", "10.00"))

    def test_nothing_is_marked_without_the_items_own_units(self):
        payload = {"direction": "sales", "items": [line()]}
        self.assertEqual(desktop_units.mark(payload, None)["items"], [line()])



class EverySourceOfAConversion(unittest.TestCase):
    """换算有三种来源，都要盖住：ERP 自己的包装单位、收单里人填的（行上带来 ``factor``）、写账规则自己问的（ERP 与账套单位不同时，
    `line_basis` 把答案写成 ``factor``）。都从两个映射器真出载荷，再看交给旧版的那一份。"""

    CONFIG = {"account_set": "S", "account_dir": "S", "ar_acc": "R", "revenue_acc": "4100", "vat_output_acc": "O", "ap_acc": "P", "fallback_acc": "A",
              "vat_input_acc": "V", "accnum00": "K", "reported_accounts": [{"code": code} for code in ("R", "4100", "O", "P", "A", "V", "K")],
              "reported_products": [{"code": "P1", "name": "Tea", "kind": "stock", "unit": "ชน"}], "book_facts": FACTS}

    def payload(self, unit, factor=None, remembered=None):
        found = self.built(unit, factor, remembered)
        self.assertTrue(found.ok, found.reason)
        return found.payload

    def built(self, unit, factor=None, remembered=None, qty="2"):
        from pearnly_core.express_rules.push import choices
        from pearnly_core.express_rules.push.sales_mapper import build_express_sales_payload

        fields = {"direction": "sales", "seller_name": "Us", "seller_tax": "0105551000001", "buyer_name": "Buyer", "buyer_tax": "0107561000013",
                  "invoice_number": "D45-1", "date": "2026-01-15", "subtotal": "240", "vat": "16.80", "total_amount": "256.80",
                  "document_type": "tax_invoice", "payment_status": "unpaid",
                  "items": [{"name": "Tea", "code": "P1", "qty": qty, "unit": unit, "price": "120", "subtotal": "240", "posting_kind": "stock",
                             **({"factor": factor} if factor else {})}]}
        decision = choices.resolve(fields, direction="sales", posting_kind="stock", config=self.CONFIG, remembered={"unit": remembered or {}},
                                   line_asks={"asking": False, "cost": ""})
        return build_express_sales_payload({"pages": [{"fields": fields}], "fields": fields}, today=date(2026, 1, 20), posting_kind="stock",
                                            config={**self.CONFIG, "choices": decision["applied"]})

    def test_a_conversion_from_the_product_or_the_ticket_and_one_the_rules_asked_for_are_both_handed_over_right(self):
        for source, payload in (("行上带来的", self.payload("โหล", "12")),
                                ("写账规则问的", self.payload("โหล", remembered={"unit|sales|P1|โหล": "factor:12"}))):
            old, new = (desktop_units.for_desktop(payload, version)["items"][0] for version in (27, 28))
            self.assertEqual((old["qty"], old["unit"], old["unit_price"], old["amount"], "factor" in old), ("24", "ชน", "10.00", "240.00", False), source)
            self.assertEqual((new["qty"], new["unit"], float(new["factor"]), new["unit_price"]), ("2.00", "โหล", 12.0, "120.00"), source)

    def test_a_small_conversion_keeps_its_decimals(self):
        for factor, qty in (("0.005", "0.01"), ("0.125", "0.25"), ("0.0625", "0.125"), ("1.3", "2.6"), ("12", "24"), ("1000", "2000")):
            payload = self.payload("โหล", factor)
            self.assertEqual((payload["items"][0]["factor"], desktop_units.for_desktop(payload, 26)["items"][0]["qty"]), (factor, qty))

    def test_a_conversion_express_cannot_hold_stops_instead_of_being_shortened(self):
        for factor, qty in (("0.333333", "2"), ("0.00005", "2"), ("0.0005", "0.05")):  # 1/3 录成六位；第三行：0.05 × 0.0005 有六位
            found = self.built("โหล", factor, qty=qty)
            self.assertEqual((found.ok, book_questions.unfit_line(found.reason)[:3]), (False, ["1", book_questions._num(Decimal(qty)), "โหล"]), factor)
        self.assertTrue(self.built("แพ็ค", "0.333333").ok)  # Express 主档自己有的包装：按它的系数写，用不到这个换算率
        options = {"options": [{"code": "factor", "entry": dict(book_questions.NUMBER_ENTRY)}]}
        self.assertEqual([book_questions.answer_problem(options, "factor:" + typed) for typed in ("0.3333", "0.33333", "12.50000")],
                         ["", "entry_out_of_range", ""])

    def test_a_line_already_turned_into_pieces_before_it_was_stored_is_not_converted_twice(self):
        # ERP 今晚这一趟在 `express/push._send` 里先换好再存（12-23 过渡做法）：没有换算率了，这里只去掉记号
        stored = {**self.payload("โหล", "12")}
        stored["items"] = [{**{key: value for key, value in stored["items"][0].items() if key != "factor"}, "qty": "24", "unit": "ชิ้น", "unit_price": "10.0000"}]
        for version in (26, 28):
            sent = desktop_units.for_desktop(stored, version)["items"][0]
            self.assertEqual((sent["qty"], sent["unit"], sent["unit_price"]), ("24", "ชิ้น", "10.0000"))
            self.assertNotIn(desktop_units.BASE_UNIT, sent)

if __name__ == "__main__":
    unittest.main()
