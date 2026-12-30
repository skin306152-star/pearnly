"""随单新建到 MR.ERP 的物料用哪个单位（`pearnly_core.mrerp.new_units`，用户 12-22「让人选一次」）：两产品共用的纯规则，不连库、不联网。

- 票面单位在这份账套的单位表里（按代码或名称）：用它，不问；没写、表里没有、同一件几行不一样：问，不预选，选过就用；
- MR.ERP 已有的（同名、以前自动建过、已对到代码的）不问；没读到过单位表或物料清单：判不了，不问；
- 单位表只有一个单位：就是它；选过的单位后来没了：再问。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push.choices import item_subject  # noqa: E402
from pearnly_core.mrerp import item_units, masters, needs, new_units  # noqa: E402

TAX, NAME = "0105550000001", "Synthetic Supplier"
UNITS = [{"code": "PCS", "name": "ชิ้น"}, {"code": "BOX", "name": "กล่อง"}]
LISTED = {"inpdupdata": [[1, "X-9", "Known item"], [2, new_units.product_code("Renamed"), "Something else"], [3, "L-1", "n" * 50]]}


def observed(units=UNITS, payload=LISTED):
    return {"unit": units, masters.ITEMS: new_units.item_marks(payload)}


def judge(*rows, direction="purchase", seen=None, remembered=None, mapped=()):
    side = "seller" if direction == "purchase" else "buyer"
    fields = {f"{side}_tax": TAX, f"{side}_name": NAME, "items": [{"name": name, "unit": unit} for name, unit in rows]}
    return new_units.judge(fields, direction, observed=observed() if seen is None else seen, remembered=remembered or {}, mapped=mapped)


def labels(needed):
    return [item["label"] for item in needed]


class Judge(unittest.TestCase):
    def test_each_new_item_keeps_the_unit_on_its_own_line(self):
        units, needed = judge(("Mug", "กล่อง"), ("Cup", "pcs"))
        self.assertEqual((units, needed), ({new_units.product_code("Mug"): "BOX", new_units.product_code("Cup"): "PCS"}, []))

    def test_a_missing_or_unknown_unit_is_asked_once_from_the_whole_table_with_nothing_preselected(self):
        for direction in ("purchase", "sales"):
            units, needed = judge(("Mug", ""), ("mug", ""), ("Cup", "โหล"), direction=direction)
            self.assertEqual((units, labels(needed)), ({}, ["Mug", "Cup"]), direction)
            key = item_subject(direction, TAX, NAME, "Mug")
            self.assertEqual((needed[0]["kind"], needed[0]["subject"], needed[0]["current"], needed[0]["options"]), ("unit", key, "", UNITS))
            units, needed = judge(("Mug", ""), direction=direction, remembered={key: "BOX"})
            self.assertEqual((units, needed), ({new_units.product_code("Mug"): "BOX"}, []))
            self.assertEqual(labels(judge(("Mug", ""), direction=direction, remembered={key: "GONE"})[1]), ["Mug"])

    def test_lines_of_one_item_that_disagree_are_asked(self):
        """用户 12-30：都在表里的建成一件，用第一行的单位；第二行问一次换算，答过照用。有一行没写的照旧请人选。"""
        units, needed = judge(("Mug", "กล่อง"), ("Mug", "ชิ้น"))
        self.assertEqual((list(units), needed), ([new_units.product_code("Mug")], []))
        items = [{"name": "Mug", "unit": unit, "qty": "2"} for unit in ("กล่อง", "ชิ้น")]
        rows = new_units.rows_of(items, units, UNITS)
        answers, asked = item_units.judge(rows, "purchase", {})
        self.assertEqual((answers, [question["label"] for question in asked]), ({}, ["Mug"]))
        self.assertEqual(item_units.judge(rows, "purchase", {asked[0]["subject"]: "per:12"}), ({asked[0]["subject"]: "per:12"}, []))
        self.assertEqual(labels(judge(("Mug", "กล่อง"), ("Mug", ""))[1]), ["Mug"])

    def test_items_mrerp_already_has_are_not_asked(self):
        rows = (("KNOWN ITEM", ""), ("Renamed", ""), ("n" * 60, ""), ("Linked", ""))
        self.assertEqual(judge(*rows, mapped=[{"item_name": "Linked", "erp_code": "A1"}]), ({}, []))

    def test_what_was_never_read_is_not_asked(self):
        for seen in ({}, {"unit": UNITS}, {"unit": [], masters.ITEMS: ""}, {masters.ITEMS: ""}):
            self.assertEqual(judge(("Mug", ""), seen=seen), ({}, []))
        self.assertEqual(labels(judge(("Mug", ""), seen=observed(payload={}))[1]), ["Mug"])   # 读到了、一件物料都没有：都是新的

    def test_a_unit_already_chosen_goes_along_even_before_this_book_was_read(self):
        """12-23 审查：别的年度那本选过单位、这本还没读过——不问，但选过的带上，导入那一步按读到的单位表核；不带会停在没得选的「要人选」。"""
        key = item_subject("purchase", TAX, NAME, "Mug")
        for seen in ({}, {"unit": UNITS}):
            self.assertEqual(judge(("Mug", ""), seen=seen, remembered={key: "BOX"}), ({new_units.product_code("Mug"): "BOX"}, []))
        self.assertEqual(new_units.subjects({"seller_tax": TAX, "seller_name": NAME, "items": [{"name": "Mug"}, {"name": "Mug"}, {"name": ""}]},
                                            "purchase"), [key])

    def test_a_table_with_one_unit_leaves_nothing_to_choose(self):
        self.assertEqual(judge(("Mug", "โหล"), seen=observed(UNITS[:1])), ({new_units.product_code("Mug"): "PCS"}, []))


class Known(unittest.TestCase):
    def test_the_list_survives_being_stored_and_only_that_part_changes(self):
        stored = masters.observe(None, "6:1", observed(), at="t1")
        stored = masters.observe(stored, "6:1", {"unit": UNITS[:1]}, at="t2")
        kept = masters.observed_for(stored, "6:1")
        self.assertEqual((kept[masters.ITEMS], kept["unit"]), (observed()[masters.ITEMS], UNITS[:1]))
        self.assertNotIn(masters.ITEMS, masters.view(None, stored, "6:1")["fields"])   # 不进选择弹窗

    def test_an_existing_item_is_used_under_its_own_code(self):
        rows = [{"code": new_units.product_code(name), "name": name} for name in ("known ITEM", "Renamed", "n" * 60, "Mug")]
        self.assertEqual(new_units.existing(LISTED, rows), {rows[0]["code"]: "X-9", rows[1]["code"]: rows[1]["code"], rows[2]["code"]: "L-1"})

    def test_the_account_default_unit_is_only_asked_after_an_expense_import_stopped_on_it(self):
        self.assertNotIn("unit", masters.FIELDS_FOR_DIRECTION["sales"])
        needed = lambda stored: needs.needed({"known": True, "kinds": {}, "defaults": masters.view(None, stored, "6:1")}, "purchase")["defaults"]  # noqa: E731
        stored = masters.observe(None, "6:1", observed(), at="t1")
        self.assertNotIn("unit", needed(stored))                       # 货品单用不上，不问
        stored = masters.observe(stored, "6:1", {masters.EXPENSE_UNIT: "1"}, at="t2")
        self.assertIn("unit", needed(stored))
        chosen = masters.choose(None, "6:1", "unit", "BOX", stored, actor="a", at="t3")
        self.assertFalse(masters.view(chosen, stored, "6:1")["fields"]["unit"]["needed"])


if __name__ == "__main__":
    unittest.main()
