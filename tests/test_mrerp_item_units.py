"""写进 MR.ERP 的数量按那件物料的进货 / 销售单位交（`pearnly_core.mrerp.item_units`，D-80）：两产品共用的纯规则，不连库、不联网。"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.mrerp import item_units as rules  # noqa: E402

NAMES = {"PCS": "ชิ้น", "BOX": "กล่อง", "PAK": "แพ็ค", "DOZ": "โหล"}


def units(std="PCS", buy="PCS", buy_factor="1", sell=None, sell_factor=None):
    sell, sell_factor = sell or buy, sell_factor or buy_factor
    return {"std": std, "buy": buy, "buy_factor": buy_factor, "sell": sell, "sell_factor": sell_factor,
            "names": {code: NAMES[code] for code in {std, buy, sell}}}


BOX_ONLY, BOX_OF_12, PIECES = units("BOX", "BOX"), units("PCS", "BOX", "12"), units()


def boxes(qty="2", factor="12"):
    """ERP 行：票面 qty กล่อง，1 กล่อง = factor ชิ้น；交过来时已换成基本单位。"""
    base = str(int(qty) * int(factor))
    return {"qty": base, "unit_price": "10.0000", "amount": "240.00", "unit": "ชิ้น", "printed": {"qty": qty, "unit": "กล่อง"},
            "unit_table": [["ชิ้น", "1"], ["กล่อง", factor]]}


def pieces(qty="24", table=(("ชิ้น", "1"), ("กล่อง", "12"))):
    return {"qty": qty, "unit_price": "10.0000", "amount": "240.00", "unit": "ชิ้น", "unit_table": [list(row) for row in table]}


def written(item, there, direction="purchase", answer=""):
    value = rules.ratio(item, there, direction, answer)
    if value is None or not rules.fits(rules.printed(item)[1], value):
        return None
    out = dict(item)
    rules.apply(out, value, out.get("amount"))
    return out["qty"], out["unit_price"], out["amount"]


class Quantity(unittest.TestCase):
    def test_the_quantity_is_the_one_of_the_unit_mrerp_records_and_the_amount_stays(self):
        for there, expected in ((BOX_ONLY, ("2", "120.0000", "240.00")), (BOX_OF_12, ("2", "120.0000", "240.00")), (PIECES, ("24", "10.0000", "240.00"))):
            self.assertEqual(written(boxes(), there), expected)
            self.assertEqual(written(pieces(), there), expected)

    def test_purchases_go_by_the_buying_unit_and_sales_by_the_selling_unit(self):
        there = units("PCS", "BOX", "12", "PAK", "6")
        self.assertEqual(written(boxes(), there, "purchase")[0], "2")
        self.assertEqual(written(boxes(), there, "sales"), ("4", "60.0000", "240.00"))

    def test_mrerps_own_conversion_wins_over_the_one_in_the_erp(self):
        self.assertEqual(written(pieces("20"), units("PCS", "BOX", "10"))[0], "2")

    def test_a_line_without_a_unit_is_left_as_it_is(self):
        self.assertEqual(written({"qty": "3", "unit_price": "80", "amount": "240.00"}, BOX_OF_12)[0], "3")

    def test_a_quantity_mrerp_cannot_hold_in_two_decimals_is_not_written(self):
        self.assertIsNone(written(pieces("1"), BOX_ONLY))
        self.assertIsNone(written(pieces("125"), units("BOX", "BOX") | {"names": {"BOX": "กล่อง"}}, "purchase"))
        self.assertEqual(written(pieces("6"), BOX_ONLY)[0], "0.5")
        self.assertEqual(written({"qty": "0.333", "unit": "กล่อง", "amount": "240.00"}, PIECES | {"buy": "PCS"} | {"names": {"PCS": "ชิ้น"}}, answer="factor:12")[0], "4")

    def test_a_price_that_does_not_divide_keeps_the_line_amount(self):
        item = pieces("24") | {"amount": "100.00"}
        self.assertEqual(written(item, units("PCS", "BOX", "8")), ("3", "33.3333", "100.00"))


class Question(unittest.TestCase):
    ROW = {"qty": "24", "unit": "ชิ้น", "unit_price": "10", "amount": "240.00"}

    def ask(self, item=None, there=BOX_ONLY, remembered=None, direction="purchase"):
        return rules.judge([(item or self.ROW, "A1", "Mug", there)], direction, remembered or {})

    def test_units_with_nothing_between_them_are_asked_once_and_remembered(self):
        answers, needed = self.ask()
        self.assertEqual((answers, len(needed), needed[0]["kind"], needed[0]["existing"], needed[0]["current"]), ({}, 1, "unit", True, ""))
        self.assertEqual([(row["code"], row["name"]) for row in needed[0]["options"]],
                         [("BOX", "กล่อง"), ("per", "1 กล่อง = ? ชิ้น"), ("factor", "1 ชิ้น = ? กล่อง")])
        key = needed[0]["subject"]
        self.assertEqual(self.ask(remembered={key: "per:12"}), ({key: "per:12"}, []))
        self.assertEqual(written(self.ROW, BOX_ONLY, answer="per:12"), ("2", "120.0000", "240.00"))
        self.assertEqual(written(self.ROW, BOX_ONLY, answer="BOX")[0], "24")
        self.assertEqual(len(self.ask(remembered={key: "GONE"})[1]), 1)

    def test_the_answer_belongs_to_the_item_the_printed_unit_and_the_stock_unit_not_the_direction(self):
        key = self.ask()[1][0]["subject"]
        self.assertNotEqual(self.ask(self.ROW | {"unit": "โหล"})[1][0]["subject"], key)
        self.assertNotEqual(self.ask(there=units("PAK", "PAK"))[1][0]["subject"], key)
        self.assertEqual(self.ask(direction="sales")[1][0]["subject"], key)

    def test_what_can_be_worked_out_is_not_asked(self):
        for item in (pieces(), boxes(), {"qty": "2", "amount": "240.00"}, self.ROW | {"unit": "กล่อง"}):
            self.assertEqual(self.ask(item), ({}, []))
        self.assertEqual(self.ask(there={}), ({}, []))

    def test_the_answer_reads_as_a_sentence(self):
        self.assertEqual(rules.accepted(self.ask()[1][0], "per:12"), ("per:12", "1 กล่อง = 12 ชิ้น"))
        self.assertEqual(rules.accepted(self.ask()[1][0], "BOX"), ("BOX", "กล่อง"))


class Record(unittest.TestCase):
    def test_the_item_record_and_the_export_row_give_the_same_units(self):
        record = [""] * 54
        record[38], record[39], record[41], record[43], record[44], record[45] = "PCS", "ชิ้น", "BOX", "PCS", "12.00", "1.00"
        table = [{"code": code, "name": name} for code, name in NAMES.items()]
        found = rules.of_record(record, table)
        self.assertEqual((found["std"], found["buy"], found["buy_factor"], found["sell"], found["names"]), ("PCS", "BOX", "12", "PCS", {"PCS": "ชิ้น", "BOX": "กล่อง"}))
        row = {"unit": "PCS", "purchase_unit": "BOX", "purchase_factor": "12.00", "sale_unit": "PCS", "sale_factor": "1", "names": NAMES}
        self.assertEqual(rules.of_product(row), found)

    def test_a_full_read_replaces_the_units_kept_for_an_item(self):
        products = [{"code": "A1", "name": "Mug", "unit": "PCS", "purchase_unit": "BOX", "purchase_factor": "12", "sale_unit": "PCS", "sale_factor": "1"},
                    {"code": "A2", "name": "Cup", "unit": "PCS", "purchase_unit": "PCS", "purchase_factor": "1", "sale_unit": "PCS", "sale_factor": "1"}]
        table = [{"code": code, "name": name} for code, name in NAMES.items()]
        found = rules.refreshed({"A1": BOX_ONLY, "GONE": BOX_ONLY}, products, table)
        self.assertEqual((list(found), found["A1"]["buy_factor"], found["A1"]["names"]["BOX"], found["A1"]["name"]), (["A1"], "12", "กล่อง", "Mug"))
        self.assertEqual(rules.refreshed(None, products, table), {})

    def test_an_unreadable_record_gives_nothing(self):
        for record in (None, [], [""] * 54, ["x"] * 30):
            self.assertEqual(rules.of_record(record), {})


if __name__ == "__main__":
    unittest.main()
