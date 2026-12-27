"""旧版 CC 桌面版的代录：排队前换成 Express 单位框带出来的单位（`desktop_units.for_operator` / `pack_lines.for_ledger`）：不连库、不依赖 Frappe。

1.12.49 的代录不看单位，单位框带出什么就记什么（D-11）。这里用同一写法算出账里会是多少（:func:`recorded`），先证明不换就错，再证明换了就对。
旧版直写与入库单按电脑换，见 `test_express_desktop_units`。
"""
import pathlib
import sys
import unittest
from decimal import Decimal

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import book_questions, desktop_units, pack_lines  # noqa: E402
from pearnly_core.express_rules.push.common import PACK_LINES_VERSION  # noqa: E402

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


def recorded(row, default):
    """1.12.49 代录的一行进了几个库存单位：数量 × 单位框带出的倍数。"""
    return Decimal(row["qty"]) * default


class Operator(unittest.TestCase):
    """单位框带出的是物料默认的销售 / 采购单位。"""

    def both(self, direction, row):
        payload = {**sale(row), "direction": direction}
        out, why = pack_lines.for_ledger(payload, FACTS)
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


class ByComputer(unittest.TestCase):
    """两个产品都在钉好电脑之后、排队之前判一次（`desktop_units.for_operator`）。"""

    def test_only_an_older_desktop_gets_the_unit_express_brings_up(self):
        payload = desktop_units.mark(sale(line("โหล", "14", "P7", "2.00", "840.00")), FACTS)
        for reported in (None, 0, 26, PACK_LINES_VERSION - 1):
            out, why = desktop_units.for_operator(payload, FACTS, reported)
            job = desktop_units.for_desktop({**out, "entry_mode": "operator"}, reported)["items"][0]
            self.assertEqual((why, job["qty"], job["unit"], job["amount"]), ("", "4", "พค", "840.00"), reported)  # 2 × 14 ÷ 7，不再换第二次
            self.assertFalse({"factor", desktop_units.BASE_UNIT} & set(job))
            newer = desktop_units.for_desktop({**out, "entry_mode": "operator"}, PACK_LINES_VERSION)["items"][0]
            self.assertEqual(newer, job)  # 排着时那台升级了：仍是换好的那份
        self.assertIs(desktop_units.for_operator(payload, FACTS, PACK_LINES_VERSION)[0], payload)

    def test_what_only_an_older_desktop_cannot_enter_does_not_stop_a_newer_one(self):
        payload = sale(line("ชิ้น", "", "P7", "3.00", "30.00"))
        self.assertEqual(book_questions.unfit_line(desktop_units.for_operator(payload, FACTS, 26)[1])[3], "0.428571")
        self.assertEqual(desktop_units.for_operator(payload, FACTS, PACK_LINES_VERSION), (payload, ""))

    def test_more_than_two_decimals_are_not_entered_by_an_older_desktop(self):
        """旧版代录不核账套的数量位数（D-50）：7 个一包、录 1 个的四分之七 = 0.25 包照录，0.125 包不录。"""
        for qty, sent in (("1.75", "0.25"), ("0.875", "")):
            out, why = desktop_units.for_operator(sale(line("ชิ้น", "", "P7", qty, "30.00")), FACTS, 26)
            self.assertEqual((out["items"][0]["qty"] if sent else "", bool(why)), (sent, not sent), qty)

    def test_without_the_units_of_the_book_nothing_is_guessed(self):
        payload = sale(line())
        self.assertEqual(desktop_units.for_operator(payload, None, 26), (payload, ""))


class HandOver(unittest.TestCase):
    def test_both_products_convert_after_the_computer_is_known_and_before_the_job_is_made(self):
        push = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/push.py").read_text(encoding="utf-8")
        send = push[push.index("def _send("):push.index("def operator_pay_route(")]
        order = [send.index(text) for text in ("ticket_units.in_base_units(", "jobs.pin(", "operator_units(", "jobs.enqueue(")]
        self.assertEqual(order, sorted(order))
        card = (ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/operator.py").read_text(encoding="utf-8")
        self.assertIn("push.operator_units(", card[card.index("def legacy_row("):card.index("def with_menu(")])  # 代录开始前就判，不等交单时才停
        cowork = (ROOT / "apps/pearnly_cowork/pearnly_cowork/push/application/service.py").read_text(encoding="utf-8")
        order = [cowork.index(text) for text in ("desktop_units.for_operator(", "operator_contracts.for_operator(", "ledger.reserve(context=context, request_key=request_key, frozen_target=frozen")]
        self.assertEqual(order, sorted(order))


if __name__ == "__main__":
    unittest.main()
