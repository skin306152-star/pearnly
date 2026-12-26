"""交给电脑前换成 CC 桌面版写得对的单位（`express_rules.push.pack_lines.for_ledger`，12-26）：不连库、不依赖 Frappe。

1.12.49 的写法：直写销售与入库单把数量按换算率换了、单价 / 成本却照抄每包的（D-45 / D-49）；代录不看单位，单位框带出什么就记什么（D-11）。
这里用同一写法算出账里会是多少（:func:`written`、:func:`recorded`），先证明不换就错，再证明换了就对。
"""
import copy
import pathlib
import sys
import unittest
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import book_questions, pack_lines  # noqa: E402

UNITS = [{"code": "ชน", "name": "ชิ้น"}, {"code": "หล", "name": "โหล"}, {"code": "พค", "name": "แพ็ค"}, {"code": "กล", "name": "กล่อง"}]
FACTS = book_questions.facts_of({"units": UNITS, "products": [
    {"code": "P1", "name": "Tea", "kind": "stock", "unit": "ชน"},
    {"code": "P7", "name": "Tea 1x7", "kind": "stock", "unit": "ชน", "sale_unit": "พค", "sale_factor": "7", "purchase_unit": "กล", "purchase_factor": "12"}]})


def line(unit="โหล", factor="12", code="P1", qty="2.00", amount="240.00", mode="stock_sale", **more):
    price = Decimal(amount) / Decimal(qty)
    return {"name": "Tea", "code": code, "qty": qty, "unit": unit, "unit_price": f"{price:.2f}", "amount": amount, "item_mode": mode,
            **({"factor": factor} if factor else {}), **more}


def sale(*lines, **more):
    return {"direction": "sales", "doctype": "IV", "payload_version": 7, "items": list(lines), "total_amount": "256.80", **more}


def receipt(doctype="JU", **more):
    row = {"code": "P1", "name": "Tea", "qty": "2", "unit": "โหล", "loccod": "01", "factor": "12", "unit_cost": "120", **more}
    return {"direction": "stock", "doctype": doctype, "payload_version": 7, "items": [row]}


def written(row):
    """1.12.49 直写的一行 → ``(库存单位数量, 单价, 行金额)``：换数量不换单价。"""
    return Decimal(row["qty"]) * Decimal(row.get("factor") or 1), Decimal(row["unit_price"]), Decimal(row["amount"])


def recorded(row, default):
    """1.12.49 代录的一行进了几个库存单位：数量 × 单位框带出的倍数。"""
    return Decimal(row["qty"]) * default


class DirectSales(unittest.TestCase):
    def sent(self, payload, **kwargs):
        out, why = pack_lines.for_ledger(payload, FACTS, **kwargs)
        self.assertEqual(why, "")
        return out

    def test_the_price_goes_with_the_quantity(self):
        payload = sale(line())
        before = copy.deepcopy(payload)
        qty, price, amount = written(payload["items"][0])
        self.assertNotEqual(qty * price, amount)  # 原样交：24 × 120 ≠ 240
        out = self.sent(payload)
        self.assertEqual(out["items"], [{"name": "Tea", "code": "P1", "qty": "24", "unit": "ชน", "unit_price": "10.0000", "amount": "240.00", "item_mode": "stock_sale"}])
        self.assertEqual({**out, "items": None}, {**before, "items": None})  # 合计、税、版本号都不动
        self.assertEqual(payload, before)

    def test_the_line_total_stays_when_the_price_does_not_divide(self):
        for factor, qty, amount in (("12", "1.00", "100.00"), ("7", "2.00", "240.00"), ("0.5", "2.00", "99.99"), ("0.3333", "1.00", "10.00")):
            with self.subTest(factor=factor, amount=amount):
                pieces, price, total = written(self.sent(sale(line(factor=factor, qty=qty, amount=amount)))["items"][0])
                self.assertEqual((pieces, total), (Decimal(qty) * Decimal(factor), Decimal(amount)))
                self.assertLessEqual(abs(pieces * price - total), pieces * Decimal("0.00005"))

    def test_what_the_desktop_writes_right_is_left_alone(self):
        kept = [sale(line("แพ็ค", "7", "P7")), sale(line("ชิ้น", "12")), sale(line(factor="")), sale(line(factor="1")), sale(line(code="", factor="12") | {"name": "Brand new"}),
                sale(line(mode="non_stock_item")), sale(line(), refund={"against": "HS1"}), {**sale(line(mode="stock_item")), "direction": "purchase"}]
        for payload in kept:
            self.assertIs(self.sent(payload), payload)
        self.assertIs(pack_lines.for_ledger(sale(line()), None)[0]["items"][0].get("factor"), line()["factor"])  # 没有账套资料：判不了，照旧

    def test_a_code_the_catalog_does_not_have_yet_is_converted_without_naming_a_unit(self):
        row = self.sent(sale(line(code="NEW9")))["items"][0]
        self.assertEqual((row["qty"], row["unit"], row["unit_price"]), ("24", "", "10.0000"))

    def test_a_line_already_converted_is_not_converted_again(self):
        once = self.sent(sale(line()))
        self.assertIs(self.sent(once), once)

    def test_a_quantity_express_cannot_hold_stops(self):
        payload = sale(line(factor="0.3333", qty="1.25"))
        out, why = pack_lines.for_ledger(payload, FACTS)
        self.assertIs(out, payload)
        self.assertEqual(book_questions.unfit_line(why), ["1", "1.25", "โหล", "0.416625", "ชิ้น", "Tea"])


class Receipts(unittest.TestCase):
    def test_the_stock_value_is_the_cost_that_was_paid(self):
        """2 打 @120：1.12.49 按 24 个 × 每打的成本记 2,880。"""
        for qty, cost, value in (("2", "120", "240.00"), ("1", "100", "100.00")):
            payload = receipt(qty=qty, unit_cost=cost)
            self.assertNotEqual(Decimal(qty) * 12 * Decimal(cost), Decimal(value))
            row = pack_lines.for_ledger(payload, FACTS)[0]["items"][0]
            self.assertEqual((row["unit"], "factor" in row, "unit_price" in row), ("ชน", False, False))
            self.assertEqual((Decimal(row["qty"]) * Decimal(row["unit_cost"])).quantize(Decimal("0.01")), Decimal(value))

    def test_a_pack_express_has_and_the_other_stock_documents_stay(self):
        for payload in (receipt(code="P7", unit="แพ็ค", factor="7"), receipt("OU"), receipt("RL"), receipt("TK"), receipt(factor="")):
            self.assertIs(pack_lines.for_ledger(payload, FACTS)[0], payload)


class Operator(unittest.TestCase):
    """单位框带出的是物料默认的销售 / 采购单位。"""

    def both(self, direction, row):
        payload = {**sale(row), "direction": direction}
        out, why = pack_lines.for_ledger(payload, FACTS, operator=True)
        return out["items"][0], why

    def test_an_item_kept_only_in_pieces_gets_pieces_both_ways(self):
        for direction, mode in (("sales", "stock_sale"), ("purchase", "stock_item")):
            row = line(mode=mode)
            self.assertEqual(recorded(row, 1), 2)  # 原样交：2 打录成 2 个
            out, _why = self.both(direction, row)
            self.assertEqual((recorded(out, 1), out["unit_price"], out["amount"]), (24, "10.0000", "240.00"))

    def test_an_item_with_a_default_pack_gets_the_quantity_in_that_pack(self):
        """只换成库存单位会更错：单位框带出 แพ็ค × 7，24 个就录成 168 个。"""
        for direction, mode, unit, factor, qty, default, wanted in (
                ("sales", "stock_sale", "ชิ้น", "", "14.00", 7, 14), ("sales", "stock_sale", "โหล", "14", "2.00", 7, 28), ("sales", "stock_sale", "กล่อง", "12", "7.00", 7, 84),
                ("purchase", "stock_item", "ชิ้น", "", "24.00", 12, 24), ("purchase", "stock_item", "โหล", "12", "3.00", 12, 36), ("purchase", "stock_item", "แพ็ค", "7", "12.00", 12, 84)):
            with self.subTest(direction=direction, unit=unit):
                row = line(unit, factor, "P7", qty, "840.00", mode)
                out, why = self.both(direction, row)
                self.assertEqual((why, recorded(out, default), out["amount"]), ("", wanted, "840.00"))
                self.assertLessEqual(abs(Decimal(out["qty"]) * Decimal(out["unit_price"]) - 840), Decimal("0.005"))
                self.assertNotIn("factor", out)

    def test_the_default_pack_itself_and_plain_pieces_stay(self):
        for direction, row in (("sales", line("แพ็ค", "7", "P7")), ("purchase", line("กล่อง", "12", "P7", mode="stock_item")), ("sales", line("ชิ้น", "")), ("sales", line("", ""))):
            out, why = self.both(direction, row)
            self.assertIs(out, row)
            self.assertEqual(why, "")

    def test_a_chosen_unit_counts_before_the_printed_one(self):
        out, _why = self.both("sales", line("โหล", "", "P7", "14.00", "140.00", unit_code="ชน"))
        self.assertEqual((out["qty"], out["unit"], "unit_code" in out), ("2", "พค", False))

    def test_pieces_that_do_not_fill_the_default_pack_stop(self):
        """真机 RR2400197：3 ชิ้น 录成 3 包 = 21 个还报成功。放不下的不录。"""
        row = line("ชิ้น", "", "P7", "3.00", "30.00")
        out, why = self.both("sales", row)
        self.assertIs(out, row)
        self.assertEqual(book_questions.unfit_line(why), ["1", "3", "ชิ้น", "0.428571", "แพ็ค", "Tea"])


class HandOver(unittest.TestCase):
    def test_erp_converts_right_before_the_job_is_made(self):
        """ERP 交单只有这一处；写在代录批次信息与排件之前，直写、代录都经过。"""
        source = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/push.py").read_text(encoding="utf-8")
        send = source[source.index("def _send("):source.index("def operator_pay_route(")]
        order = [send.index(text) for text in ("ticket_units.in_base_units(", "in_written_units(", "operator_contracts.for_operator(", "jobs.enqueue(")]
        self.assertEqual(order, sorted(order))
        card = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py").read_text(encoding="utf-8")
        self.assertIn("push.in_written_units(", card[card.index("def legacy_row("):card.index("def with_menu(")])  # 代录开始前就判，不等交单时才停


if __name__ == "__main__":
    unittest.main()
