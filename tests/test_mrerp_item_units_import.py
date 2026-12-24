"""数量按 MR.ERP 那件物料的进货 / 销售单位交，走完整条导入、读生成的导入表（D-80）：采购 / 赊销 / 现销 × 新建 / 挂了代码 / 没挂代码的同名 ×
有没有换算，两个产品的票面都测；出入库按标准单位。假站点与 `test_cowork_mrerp_push` 同一个（不联网、不连库）。"""
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_cowork_mrerp_push as base  # noqa: E402  （缺 requests / openpyxl 时整份跳过，同那一份）

from pearnly_core.mrerp import item_units, masters, new_units  # noqa: E402

NAME, CODE = "กระดาษ A4", "OLD-7"
TABLE = [[1, "PCS", "ชิ้น"], [2, "BOX", "กล่อง"], [3, "DOZ", "โหล"]]
NAMES = {code: name for _id, code, name in TABLE}
DOCS = {"purchase": ("purchase", {"posting_item_type_manual": "goods"}, "impaptran"),
        "credit sale": ("sales", {"posting_payment_manual": "credit"}, "impartran"),
        "cash sale": ("sales", {"posting_payment_manual": "cash"}, "imparse")}
MAPPED = {"products": [{"item_name": NAME, "erp_code": CODE}]}
LINE = {"name": NAME, "amount": "1000.00"}
# ERP 的行：票面 2 กล่อง，ERP 定了 1 กล่อง = 12 ชิ้น
PACKED = {**LINE, "qty": "2", "unit_price": "500.00", "unit": "กล่อง", "unit_table": [["ชิ้น", "1"], ["กล่อง", "12"]]}
FRESH = {**PACKED, "unit": "ชิ้น", "printed": {"qty": "2", "unit": "กล่อง"}}  # 没挂代码的：建档用基本单位
PIECES = {**LINE, "qty": "24", "unit_price": "41.6667", "unit": "ชิ้น", "unit_table": PACKED["unit_table"]}


def site(std="PCS", buy="PCS", buy_factor="1.00", sell="PCS", sell_factor="1.00", there=True, record=True):
    row = lambda unit: [5, CODE, NAME, 1, NAMES[unit], CODE, NAME, 1, NAMES[std]]  # noqa: E731 — 单据页的物料列表那一行
    kept = [""] * 54
    kept[2], kept[38], kept[39], kept[41], kept[43], kept[44], kept[45] = "01", std, NAMES[std], buy, sell, buy_factor, sell_factor
    lists = {"stkmas": {**base.LISTS["stkmas"], "txtunit_usell": TABLE, "inpdupdata": [[5, CODE, NAME]] if there else []},
             "aptran": {"txtcode[]": [row(buy)] if there else []},
             "artran": {**base.LISTS["artran"], "txtcode[]": [row(sell)] if there else []}}
    return base.FakeMrErp(lists=lists, records={("stkmas", "5"): kept} if record else {})


def imported(doc, line, fake, mappings=None):
    """→ (导入表里那一行的 (物料码, 数量, 单价, 金额) 或 None, 停下的原因, 观测)。"""
    direction, fields, module = DOCS[doc]
    histories = [getattr(base, direction)(items=[dict(line)], **fields)]
    importer, result = base.push(fake, histories, mappings)
    seen = importer.account_defaults.observed
    if result.failed:
        return None, result.failed[0].reasons[0], seen
    row = base.sheet_rows(dict(fake.files)[module], 1)[0]
    return (row[1], float(row[5]), float(row[6]), float(row[7])), "", seen


class Table(unittest.TestCase):
    """一张表：MR.ERP 那件物料按什么单位买卖 → 该交多少。"""

    def test_every_document_and_every_kind_of_item(self):
        two, pieces = (CODE, 2.0, 500.0, 1000.0), (CODE, 24.0, 41.6667, 1000.0)
        units = {"boxes only": (dict(std="BOX", buy="BOX", sell="BOX"), two), "pieces only": ({}, pieces),
                 "bought and sold by the box of 12": (dict(buy="BOX", buy_factor="12.00", sell="BOX", sell_factor="12.00"), two)}
        for doc in DOCS:
            for item, mappings in (("linked", MAPPED), ("same name", {})):
                for line in (PACKED, PIECES) if item == "linked" else (FRESH, PIECES):
                    for there, (spec, expected) in units.items():
                        with self.subTest(doc=doc, item=item, printed=item_units.printed(line), mrerp=there):
                            self.assertEqual(imported(doc, line, site(**spec), mappings)[:2], (expected, ""))
            with self.subTest(doc=doc, item="new"):
                mapping = {new_units.MAPPING: {new_units.product_code(NAME): "PCS"}}
                self.assertEqual(imported(doc, FRESH, site(there=False), mapping)[0], (new_units.product_code(NAME), 24.0, 41.6667, 1000.0))

    def test_a_new_item_is_created_with_the_price_of_the_unit_it_is_created_in(self):
        for line, price in ((FRESH, 41.6667), ({**LINE, "qty": "24", "unit_price": "41.6667", "unit": "ชิ้น"}, 41.6667)):
            with self.subTest(printed=item_units.printed(line)):
                fake = site(there=False)
                imported("purchase", line, fake, {new_units.MAPPING: {new_units.product_code(NAME): "PCS"}})
                made = base.sheet_rows(dict(fake.files)["impstkmas"])[0]
                self.assertEqual((float(made[8]), made[11]), (price, "PCS"))

    def test_purchases_and_sales_of_one_item_use_their_own_unit(self):
        spec = dict(buy="BOX", buy_factor="12.00")
        self.assertEqual(imported("purchase", PIECES, site(**spec), MAPPED)[0][1], 2.0)
        self.assertEqual(imported("credit sale", PACKED, site(**spec), MAPPED)[0][1], 24.0)

    def test_a_cowork_ticket_says_only_what_is_printed(self):
        box = {**LINE, "qty": "2", "unit_price": "500.00", "unit": "กล่อง"}
        spec = dict(buy="BOX", buy_factor="12.00")
        self.assertEqual(imported("purchase", box, site(**spec))[0][1:], (2.0, 500.0, 1000.0))
        self.assertEqual(imported("credit sale", box, site(**spec))[0][1:], (24.0, 41.6667, 1000.0))
        self.assertEqual(imported("purchase", {**LINE, "qty": "2", "unit_price": "500.00"}, site(**spec))[0][1], 2.0)  # 没写单位：照旧

    def test_the_stock_entries_go_by_the_stock_unit(self):
        self.assertEqual([str(item_units.in_stock_unit(*row)) for row in (("2", "12"), ("2", None), ("1.5", "1"))], ["24", "2", "1.5"])


class Stops(unittest.TestCase):
    LINE = {**LINE, "qty": "2", "unit_price": "500.00", "unit": "โหล"}

    def test_a_unit_nothing_can_convert_stops_before_the_import_and_can_be_asked_next_time(self):
        fake = site()
        row, reason, seen = imported("purchase", self.LINE, fake, MAPPED)
        self.assertEqual((row, reason), (None, new_units.STOP))
        self.assertNotIn("impaptran", {module for module, _menu in fake.uploads})
        units = seen[item_units.ITEM_UNITS][CODE]
        stored = masters.observe(None, "15:1", seen, at="now")["15:1"]["fields"][item_units.ITEM_UNITS]
        rows = item_units.rows_of([self.LINE], lambda name: "", stored)  # 没挂代码的按同名认
        _answers, (asked,) = item_units.judge(rows, "purchase", {})
        self.assertEqual([o["name"] for o in asked["options"]], ["ชิ้น", "1 ชิ้น = ? โหล", "1 โหล = ? ชิ้น"])
        answers, needed = item_units.judge(rows, "purchase", {asked["subject"]: "factor:12"})
        self.assertEqual(needed, [])
        self.assertEqual(imported("purchase", self.LINE, site(), {**MAPPED, item_units.ANSWERS: answers})[0][1:], (24.0, 41.6667, 1000.0))
        self.assertEqual(units["name"], NAME)

    def test_what_cannot_be_read_or_does_not_fit_is_not_written(self):
        self.assertEqual(imported("purchase", self.LINE, site(record=False), MAPPED)[1], masters.UNREADABLE)
        one = {**PIECES, "qty": "1"}
        why = imported("purchase", one, site(std="BOX", buy="BOX", sell="BOX"), MAPPED)[1]
        self.assertEqual(why.partition(":")[0], item_units.QTY_UNFIT)
        row, qty, unit, converted, _base, name = item_units.rules.unfit_line(why)  # 哪一行、哪个数、换成了多少
        self.assertEqual((row, qty, unit, converted, name), ("1", "1", "ชิ้น", "0.083333", NAME))

    def test_a_quantity_written_with_commas_or_words_or_left_out_is_converted_as_the_import_reads_it(self):
        spec = dict(buy="BOX", buy_factor="12.00", sell="BOX", sell_factor="12.00")
        for qty, price, expected in (("1,200", "", 100.0), ("", "41.6667", 2.0), ("24 ชิ้น", "41.6667", 2.0)):
            line = {**LINE, "qty": qty, "unit_price": price, "unit": "ชิ้น"}
            for doc in DOCS:
                with self.subTest(doc=doc, qty=qty):
                    got = imported(doc, line, site(**spec), MAPPED)
                    self.assertEqual((got[0][1], got[0][3]), (expected, 1000.0), got)

                    self.assertEqual(imported(doc, {**line, "qty": "ยี่สิบ", "unit_price": ""}, site(**spec), MAPPED)[1], "ERR_QTY_UNREADABLE")

    def test_an_answer_given_before_the_direction_is_known_fits_either(self):
        seen = imported("purchase", self.LINE, site(), MAPPED)[2]
        rows = item_units.rows_of([self.LINE], lambda name: CODE, seen[item_units.ITEM_UNITS])
        answers, _needed = item_units.judge(rows, "sales", {item_units.judge(rows, "sales", {})[1][0]["subject"]: "factor:12"})
        self.assertEqual(imported("purchase", self.LINE, site(), {**MAPPED, item_units.ANSWERS: answers})[0][1], 24.0)

    def test_a_code_mrerp_does_not_list_is_left_to_mrerp(self):
        fake = site()
        fake.lists["aptran"]["txtcode[]"][0][1] = "OTHER"
        self.assertEqual(imported("purchase", PIECES, fake, MAPPED)[:2], ((CODE, 24.0, 41.6667, 1000.0), ""))
        fake = site()
        fake.lists.pop("aptran")
        self.assertEqual(imported("purchase", PIECES, fake, MAPPED)[1], masters.UNREADABLE)

    def test_only_the_item_whose_unit_differs_is_read_again(self):
        fake = site()
        imported("purchase", PIECES, fake, MAPPED)
        self.assertNotIn(("POST", "/stkmas/component/dupdata.php"), fake.calls)

    def test_only_the_latest_items_are_kept(self):
        many = {item_units.ITEM_UNITS: {f"A{i}": {"std": "PCS"} for i in range(masters.ITEM_UNITS_MAX)}}
        raw = masters.observe(None, "k", many, at="1")
        kept = masters.observe(raw, "k", {item_units.ITEM_UNITS: {"NEW": {"std": "BOX"}}}, at="2")["k"]["fields"][item_units.ITEM_UNITS]
        self.assertEqual((len(kept), "A0" in kept, "NEW" in kept), (masters.ITEM_UNITS_MAX, False, True))


if __name__ == "__main__":
    unittest.main()
