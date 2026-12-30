"""随单新建的库存物料用哪个单位（12-22 用户「让人选一次」）：共用写账规则与各入口同一题的契约，不连库、不依赖 Frappe。

- 票面单位在单位表里：不问、载荷不带键；没写、或写了表里没有：问，选项是整张单位表、不预选；
- 存货题这一轮正在问的行同时出单位题，带 ``when``（答「新建」才成立）；已有物料、服务行、行上带码的不问；
- 人选过（且还在单位表里）→ 同名的新建行都带 ``unit_code``、盖 21，两个方向一样；单位表没报上来不问；
- 卡片：单位题排在物料题后面，物料答了别的就不留单、答了也不记。
"""
import pathlib
import sys
import unittest
from datetime import date

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import choices, common, line_basis, question_context  # noqa: E402
from pearnly_core.express_rules.push.mapper import build_express_payload  # noqa: E402
from pearnly_core.write_precheck import contracts as card, guide  # noqa: E402

TAX, NAME = "0105550000001", "Synthetic Supplier"
UNITS = [{"code": "ชน", "name": "ชิ้น", "short": "ชิ้น"}, {"code": "กล", "name": "กล่อง"}]
CONFIG = {"reported_products": [{"code": "ICE01", "name": "Ice", "kind": "stock"}, {"code": "FRT01", "name": "Freight", "kind": "service"}],
          "reported_accounts": [{"code": "53-01"}], "reported_units": UNITS}


def fields(*rows, side="seller"):
    return {f"{side}_name": NAME, f"{side}_tax": TAX,
            "items": [{"name": name, "unit": unit, "qty": "1", "subtotal": "10"} for name, unit in rows]}


def key(name, direction="purchase"):
    return choices.item_subject(direction, TAX, NAME, name)


def resolve(found, remembered=None, config=CONFIG, posting_kind="stock", direction="purchase", **more):
    return choices.resolve(found, direction=direction, posting_kind=posting_kind, config=config, remembered=remembered or {}, **more)


def units_of(out):
    return [item for item in out["needed"] if item["kind"] == "unit"]


class Resolve(unittest.TestCase):
    def new(self, *names, direction="purchase"):
        return {"item": {key(name, direction): choices.NEW for name in names}}

    def test_a_new_item_without_a_usable_unit_is_asked_once_from_the_whole_unit_table(self):
        out = resolve(fields(("Box", ""), ("Box", ""), ("Mug", "箱")), self.new("Box", "Mug"))
        asked = units_of(out)
        self.assertEqual([(q["subject"], q["label"], q["current"]) for q in asked], [(key("Box"), "Box", ""), (key("Mug"), "Mug", "")])
        self.assertEqual([row["code"] for row in asked[0]["options"]], ["ชน", "กล"])
        self.assertNotIn("when", asked[0])
        self.assertNotIn("units", out["applied"])

    def test_a_unit_printed_on_the_document_and_in_the_table_is_used_without_asking(self):
        out = resolve(fields(("Box", "กล่อง"), ("Mug", "pcs")), self.new("Box", "Mug"))
        self.assertEqual((units_of(out), out["applied"].get("units")), ([], None))
        # 同一件新物料几行里有一行认不出：电脑逐行核会停，所以问
        self.assertEqual(len(units_of(resolve(fields(("Box", "กล่อง"), ("Box", "")), self.new("Box")))), 1)

    def test_a_printed_unit_the_book_does_not_have_is_made_with_the_item(self):
        """用户 12-30：按票面新建，单位用票面的，账套里没有就连单位一起建；不让人从现有单位里硬选一个、数量照抄。"""
        ticket = fields(("Mug", "โหล"), ("Mug", "โหล"))
        out = resolve(ticket, self.new("Mug"))
        self.assertEqual((units_of(out), out["applied"]["new_units"]), ([], {choices.item_norm("Mug"): "โหล"}))
        payload = {"direction": "purchase", "items": [{"name": "Mug", "unit": "โหล", "qty": "2", "amount": "24", "item_mode": "stock_item"}]}
        made = common.finalize_payload(choices.apply_to_payload(payload, out["applied"]))
        self.assertEqual((made["items"][0]["unit_new"], made["items"][0]["unit"], made["items"][0]["qty"], made["payload_version"]), (True, "โหล", "2", 32))
        self.assertEqual(units_of(resolve(fields(("Mug", "โหล")))), [])   # 物料题还没答：单位也不用问

    def test_a_unit_that_cannot_be_made_is_picked_and_then_converted(self):
        """账套写不进去的单位（泰文码页没有的字、太长）：选了别的单位还要填换算，数量不照抄。"""
        for unit in ("箱", "กล่องใหญ่พิเศษมาก"):
            with self.subTest(unit=unit):
                ticket, told = fields(("Mug", unit)), self.new("Mug")
                self.assertEqual([q["subject"] for q in units_of(resolve(ticket, told))], [key("Mug")])
                told["unit"] = {key("Mug"): "ชน"}
                question, = units_of(resolve(ticket, told))
                self.assertEqual([option["code"] for option in question["options"]], ["per", "factor"])
                told["unit"][question["subject"]] = "factor:6"
                out = resolve(ticket, told)
                self.assertEqual(units_of(out), [])
                payload = {"direction": "purchase", "items": [{"name": "Mug", "unit": unit[:10], "qty": "2", "amount": "24", "item_mode": "stock_item"}]}
                item = choices.apply_to_payload(payload, out["applied"])["items"][0]
                self.assertEqual((item["unit_code"], item["unit"], item["qty"], item.get("factor")), ("ชน", "ชน", "12", None))

    def test_two_lines_of_one_new_item_in_different_units_ask_the_conversion_once(self):
        """用户 12-30：建成一件，第一行的单位当它的单位，第二行问一次换算、按换算记数量。"""
        ticket, told = fields(("Mug", "ชิ้น"), ("Mug", "กล่อง"), ("Mug", "กล่อง")), self.new("Mug")
        question, = units_of(resolve(ticket, told))
        self.assertEqual([option["name"] for option in question["options"]], ["1 ชิ้น = ? กล่อง", "1 กล่อง = ? ชิ้น"])
        self.assertEqual(units_of(resolve(ticket))[0]["when"], {"kind": "item", "subject": key("Mug"), "value": choices.NEW})
        told["unit"] = {question["subject"]: "factor:12"}
        out = resolve(ticket, told)
        rows = [{"name": "Mug", "unit": unit, "qty": "2", "amount": "24", "item_mode": "stock_item"} for unit in ("ชิ้น", "กล่อง", "กล่อง")]
        items = choices.apply_to_payload({"direction": "purchase", "items": rows}, out["applied"])["items"]
        self.assertEqual([(item["qty"], item.get("factor")) for item in items], [("2", None), ("24", None), ("24", None)])
        self.assertEqual({item["unit"] for item in items[1:]}, {"ชน"})
        self.assertEqual(line_basis.unit_answer({"products": {}}, question["subject"], "factor:12"), "factor:12")   # Cowork 收答案那处
        self.assertEqual(line_basis.unit_answer({"products": {}}, question["subject"], "กล"), "")

    def test_it_comes_with_the_item_question_and_only_stands_when_new_is_picked(self):
        out = resolve(fields(("Box", "")))
        self.assertEqual([item["kind"] for item in out["needed"] if item["kind"] in ("item", "unit")], ["item", "unit"])
        self.assertEqual(units_of(out)[0]["when"], {"kind": "item", "subject": key("Box"), "value": choices.NEW})

    def test_existing_items_services_coded_lines_and_unknown_tables_are_not_asked(self):
        self.assertEqual(units_of(resolve(fields(("Ice", ""), ("Cup", "")), {"item": {key("Cup"): "ICE01"}})), [])
        self.assertEqual(units_of(resolve(fields(("Box", "")), posting_kind="service")), [])
        coded = fields(("Box", ""))
        coded["items"][0]["code"] = "BOX01"
        self.assertEqual(units_of(resolve(coded)), [])
        for units in (None, []):
            self.assertEqual(units_of(resolve(fields(("Box", "")), self.new("Box"), config={**CONFIG, "reported_units": units})), [])

    def test_a_line_kept_off_stock_needs_no_unit_and_does_not_ask_for_its_stock_namesake(self):
        """12-23：销售行写明只记账的，物料题只列非库存品，答「新建」建的是服务品：不问单位；同名的库存行写了认得的单位也不因它多问。"""
        found = fields(("Setup", ""), side="buyer")
        found["items"][0]["posting_kind"] = "service"
        asked = resolve(found, direction="sales", posting_kind=None)
        item = next(row for row in asked["needed"] if row["kind"] == "item")
        self.assertTrue(item[choices.SERVICE_ONLY])
        self.assertEqual(units_of(asked), [])
        picked = resolve(found, {"item": {item["subject"]: choices.NEW}}, direction="sales", posting_kind=None)
        self.assertEqual((units_of(picked), picked["applied"].get("units")), ([], None))
        both = fields(("Box", "กล่อง"), ("Box", ""), side="buyer")
        both["items"][0]["posting_kind"], both["items"][1]["posting_kind"] = "stock", "service"
        self.assertEqual(units_of(resolve(both, self.new("Box", direction="sales"), direction="sales", posting_kind=None)), [])

    def test_an_empty_item_table_means_every_item_is_new(self):
        self.assertEqual(len(units_of(resolve(fields(("Box", "")), config={**CONFIG, "reported_products": []}))), 1)
        self.assertEqual(units_of(resolve(fields(("Box", "")), config={**CONFIG, "reported_products": None})), [])   # 没报上来：判不了

    def test_a_name_only_the_server_matches_carries_the_item_code(self):
        """电脑照名找只去空白、大小写；这里去标点才对上的把那件的码带上，不然电脑当成新物料停在「单位要人选」、又没有题可选。"""
        config = {**CONFIG, "reported_products": [{"code": "ICE02", "name": "Ice (Bag)", "kind": "stock"}]}
        for more in ({}, {"posting_kind": None, "undeclared_lines": True}):
            out = resolve(fields(("Ice Bag", "")), config=config, **more)
            self.assertEqual((units_of(out), out["applied"].get("items")), ([], {"icebag": "ICE02"}), more)
        out = resolve(fields(("ice  (bag)", "")), config=config)
        self.assertEqual((units_of(out), out["applied"].get("items")), ([], None))                     # 电脑自己找得到：不带

    def test_the_answer_rides_on_every_new_line_and_a_removed_unit_is_asked_again(self):
        for direction, side in (("purchase", "seller"), ("sales", "buyer")):
            memory = {**self.new("Box", direction=direction), "unit": {key("Box", direction): "กล"}}
            out = resolve(fields(("Box", ""), side=side), memory, direction=direction)
            self.assertEqual((units_of(out), out["applied"]["units"]), ([], {"box": "กล"}), direction)
        gone = resolve(fields(("Box", "")), {**self.new("Box"), "unit": {key("Box"): "XX"}})
        self.assertEqual((len(units_of(gone)), gone["applied"].get("units")), (1, None))

    def test_unattended_writes_stop_as_well(self):
        self.assertEqual(len(units_of(resolve(fields(("Box", "")), self.new("Box"), unattended=True))), 1)

    def test_the_payload_line_carries_the_unit_code(self):
        payload = {"direction": "purchase", "payload_version": 1, "items": [
            {"name": "Box", "item_mode": "stock_item"}, {"name": "Box", "item_mode": "stock_item", "code": "B1"},
            {"name": "Box", "item_mode": "nonstock_item"}]}
        choices.apply_to_payload(payload, {"units": {"box": "กล"}})
        self.assertEqual([item.get("unit_code") for item in payload["items"]], ["กล", None, None])

    def test_the_context_names_the_line_and_says_why(self):
        found = fields(("Box", ""))
        context = question_context.question_context(units_of(resolve(found))[0], found, "purchase")
        self.assertEqual((context["ask"], context["why"], context["line"]["name"], context["scope"]),
                         ("unit", "choice.why.unit", "Box", "party"))


class Card(unittest.TestCase):
    def setUp(self):
        needed = resolve(fields(("Box", ""), ("Mug", "")))["needed"]
        items = [{**item, "value": "", "source": "", "direction": "purchase",
                  "options": item.get("options") or [{"code": "ICE01", "name": "Ice"}, {"code": choices.NEW, "name": ""}]}
                 for item in needed if item["kind"] in ("item", "unit")]
        self.card = card.merge([{"doc_id": "D1", "ref": "1", "direction": "purchase", "state": card.CHECK, "items": items}])

    def test_each_unit_question_follows_its_item(self):
        asked = guide.build(self.card)["questions"]
        self.assertEqual([q["kind"] for q in asked], ["item", "unit", "item", "unit"])
        self.assertEqual([q["when"]["key"] for q in asked if q["kind"] == "unit"], [q["key"] for q in asked if q["kind"] == "item"])

    def test_the_unit_counts_only_when_new_is_picked(self):
        box, box_unit, mug, mug_unit = (q["key"] for q in guide.build(self.card)["questions"])
        answers = [{"key": box, "value": choices.NEW}, {"key": mug, "value": "ICE01"}, {"key": mug_unit, "value": "กล"}]
        self.assertEqual(card.held_back(self.card, answers), ["D1"])       # Box 选了新建、单位还没选
        answers.append({"key": box_unit, "value": "ชน"})
        self.assertEqual(card.held_back(self.card, answers), [])
        saved, errors = card.expand(self.card, answers)
        self.assertEqual((errors, [(row["kind"], row["value"]) for row in saved["D1"]]),
                         ([], [("item", choices.NEW), ("item", "ICE01"), ("unit", "ชน")]))


if __name__ == "__main__":
    unittest.main()
