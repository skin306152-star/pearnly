"""已有物料的票面单位对不上、出库没有成本（`express_rules.push.line_basis`，12-22）：共用写账规则与卡片的契约，不连库、不依赖 Frappe。

- 有人在开始前判定里才问；没答过、又不在判定里的照旧写，不停；答过的写单时照用；
- 单位：选项是这件物料的各单位加「填换算」，不预选，按「账套 × 方向 × 物料 × 票面单位」记；
- 成本：没有成本基础才问，账套不许负库存的不问，只管这一张；代录不问也不写；
- 存货题答成哪一件，两题就只对那一件成立。
"""
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps/pearnly_core"))

from pearnly_core.express_rules.push import book_questions, choices, line_basis, question_context  # noqa: E402
from pearnly_core.write_precheck import contracts as card, guide  # noqa: E402

TAX, NAME = "0105550000001", "Synthetic Customer"


def item(code, name, balance="0", **more):
    return {"code": code, "name": name, "kind": "stock", "unit": "ชน", "balance": balance, "std_cost": "0", "negallow": "", **more}


def book(*products, negallow="Y", **settings):
    data = {"products": list(products), "units": [{"code": "ชน", "name": "ชิ้น"}, {"code": "กล", "name": "กล่อง"}, {"code": "ถง", "name": "ถุง"}],
            "settings": {"negallow": negallow, "negauth": "", "chkneglev": "0", **settings}}
    return {"reported_products": [{key: row[key] for key in ("code", "name", "kind")} for row in products],
            "reported_accounts": [{"code": "41-01"}], "reported_units": data["units"], "book_facts": book_questions.facts_of(data)}


ICE = item("ICE", "Ice", "5", sale_unit="กล", sale_factor="12")
MUG = item("MUG", "Mug")
ASK = {"asking": True, "cost": "ask", "document": "REC1"}


def resolve(rows, config, remembered=None, direction="sales", asks=ASK, **more):
    side = "buyer" if direction == "sales" else "seller"
    fields = {f"{side}_name": NAME, f"{side}_tax": TAX, "payment_status": "unpaid",
              "items": [{"qty": "1", "subtotal": "10", "posting_kind": "stock", **row} for row in rows]}
    return choices.resolve(fields, direction=direction, posting_kind=None, config=config, remembered=remembered or {}, book="B1",
                           line_asks=asks, **more)


def of(out, kind):
    return [row for row in out["needed"] if row["kind"] == kind]


def written(out, *items):
    payload = {"direction": "sales", "payload_version": 1, "items": [{"item_mode": "stock_sale", **row} for row in items]}
    return choices.apply_to_payload(payload, out["applied"])["items"]


class Unit(unittest.TestCase):
    SUBJECT = "B1|unit|sales|ICE|ถุง"

    def test_a_unit_that_is_none_of_the_items_units_is_asked_with_its_units_and_a_factor(self):
        for row in ({"name": "Ice", "unit": "ถุง"}, {"name": "Printed ice", "code": "ICE", "unit": "ถุง"}):
            asked = of(resolve([row, row], book(ICE)), "unit")
            self.assertEqual([(q["subject"], q["current"], [o["code"] for o in q["options"]]) for q in asked],
                             [(self.SUBJECT, "", ["ชน", "กล", "per", "factor"])])
            self.assertEqual([o["name"] for o in asked[0]["options"][2:]], ["1 ชิ้น = ? ถุง", "1 ถุง = ? ชิ้น"])
            self.assertEqual(asked[0]["options"][1]["name"], "กล่อง × 12")

    def test_a_unit_of_the_item_no_unit_or_a_source_factor_is_not_asked(self):
        for row in ({"unit": "กล่อง"}, {"unit": "ชิ้น"}, {"unit": ""}, {"unit": "ถุง", "factor": "6"}):
            self.assertEqual(of(resolve([{"name": "Ice", **row}], book(ICE)), "unit"), [], row)

    def test_the_answer_is_written_to_the_lines_with_that_unit_only(self):
        for value, wanted in (("กล", {"unit_code": "กล"}), ("factor:6", {"factor": "6"})):
            out = resolve([{"name": "Ice", "unit": "ถุง"}, {"name": "Ice", "unit": "ชิ้น"}], book(ICE), {"unit": {self.SUBJECT: value}})
            self.assertEqual(of(out, "unit"), [])
            first, second = written(out, {"name": "Ice", "unit": "ถุง"}, {"name": "Ice", "unit": "ชิ้น"})
            self.assertEqual({k: v for k, v in first.items() if k in ("unit_code", "factor")}, wanted)
            self.assertEqual({k for k in second if k in ("unit_code", "factor")}, set())

    def test_so_many_of_the_printed_unit_in_one_stock_unit_is_written_in_the_stock_unit(self):
        """填「1 ชิ้น = 3 ถุง」：换算率多半除不尽，直接换成库存单位的数量、金额不变；放不下的抛出、不悄悄舍掉（D-97）。"""
        out = resolve([{"name": "Ice", "unit": "ถุง"}], book(ICE), {"unit": {self.SUBJECT: "per:3"}})
        self.assertEqual(of(out, "unit"), [])
        row = {"name": "Ice", "unit": "ถุง", "qty": "24.00", "unit_price": "10.0000", "amount": "240.00"}
        first, = written(out, dict(row))
        self.assertEqual({key: first.get(key) for key in ("qty", "unit", "unit_price", "amount", "factor", "unit_code")},
                         {"qty": "8", "unit": "ชน", "unit_price": "30.0000", "amount": "240.00", "factor": None, "unit_code": None})
        with self.assertRaises(line_basis.QuantityUnfit) as caught:
            written(out, {**row, "qty": "25.00"})
        self.assertEqual(book_questions.unfit_line(str(caught.exception)), ["1", "25", "ถุง", "8.333333", "ชน", "Ice"])
        # 除得尽的（1 ÷ 4）也换：代录照数量输入、不看换算率
        out = resolve([{"name": "Ice", "unit": "ถุง"}], book(ICE), {"unit": {self.SUBJECT: "per:4"}})
        first, = written(out, dict(row))
        self.assertEqual((first["qty"], first["unit"], first["unit_price"], first.get("factor")), ("6", "ชน", "40.0000", None))
        # 换算率放得下、换成的数放不下（3.5 ÷ 16 = 0.21875）：停下；填「1 票面单位 = 几个」的一样核
        for value in ("per:16", "factor:0.0625"):
            out = resolve([{"name": "Ice", "unit": "ถุง"}], book(ICE), {"unit": {self.SUBJECT: value}})
            with self.assertRaises(line_basis.QuantityUnfit) as caught:
                written(out, {**row, "qty": "3.50"})
            self.assertEqual(book_questions.unfit_line(str(caught.exception)), ["1", "3.5", "ถุง", "0.21875", "ชน", "Ice"])

    def test_a_remembered_unit_the_item_no_longer_has_is_asked_again(self):
        out = resolve([{"name": "Ice", "unit": "ถุง"}], book(ICE), {"unit": {self.SUBJECT: "XX"}})
        self.assertEqual((len(of(out, "unit")), "line_units" in out["applied"]), (1, False))

    def test_every_line_of_the_item_gets_the_answer_and_same_named_items_keep_their_own(self):
        out = resolve([{"name": "Ice A", "code": "ICE", "unit": "ถุง"}, {"name": "Ice B", "code": "ICE", "unit": "ถุง"}], book(ICE),
                      {"unit": {self.SUBJECT: "factor:6"}})
        rows = written(out, {"name": "Ice A", "code": "ICE", "unit": "ถุง"}, {"name": "Ice B", "code": "ICE", "unit": "ถุง"})
        self.assertEqual([row.get("factor") for row in rows], ["6", "6"])
        twin = item("MG2", "Mug")
        rows = [{"name": "Mug", "code": code, "unit": "ชิ้น"} for code in ("MUG", "MG2")]
        out = resolve(rows, book(MUG, twin), {"cost_basis": {"cost|REC1|mug|MUG": "given:5", "cost|REC1|mug|MG2": "given:9"}})
        self.assertEqual([row.get("cost") for row in written(out, *rows)], ["5", "9"])

    def test_an_empty_unit_table_asks_nothing(self):
        config = book(ICE)
        config["book_facts"] = {**config["book_facts"], "units": []}
        self.assertEqual(of(resolve([{"name": "Ice", "unit": "กล่อง"}], config), "unit"), [])

    def test_purchases_are_asked_too_and_remembered_apart(self):
        asked = of(resolve([{"name": "Ice", "unit": "ถุง"}], book(ICE), direction="purchase"), "unit")
        self.assertEqual([q["subject"] for q in asked], ["B1|unit|purchase|ICE|ถุง"])


class Cost(unittest.TestCase):
    def test_a_sale_without_a_cost_is_asked_once_per_item_for_this_document(self):
        asked = of(resolve([{"name": "Mug", "unit": "ชิ้น"}] * 2, book(MUG)), "cost_basis")
        self.assertEqual([(q["subject"], [o["code"] for o in q["options"]]) for q in asked], [("cost|REC1|mug|MUG", ["none", "given"])])
        self.assertEqual(asked[0]["options"][1]["note"], "/ ชิ้น")   # 填的是每个库存单位的成本

    def test_stock_on_hand_a_standard_cost_or_a_purchase_is_not_asked(self):
        for product in (item("MUG", "Mug", "3"), item("MUG", "Mug", std_cost="4")):
            self.assertEqual(of(resolve([{"name": "Mug"}], book(product)), "cost_basis"), [])
        self.assertEqual(of(resolve([{"name": "Mug"}], book(MUG), direction="purchase"), "cost_basis"), [])

    def test_a_sale_the_ledger_refuses_anyway_is_not_asked(self):
        for config in (book(MUG, negallow="N"), book(MUG, negauth="BOSS"), book(item("MUG", "Mug", negallow="N"))):
            self.assertEqual(of(resolve([{"name": "Mug"}], config), "cost_basis"), [])
        self.assertEqual(len(of(resolve([{"name": "Mug"}], book(item("MUG", "Mug", negallow="Y"), negallow="N")), "cost_basis")), 1)

    def test_a_new_item_is_asked_when_it_may_go_negative(self):
        key = choices.item_subject("sales", TAX, NAME, "Cup")
        new = {"item": {key: choices.NEW}, "unit": {key: "ชน"}}
        self.assertEqual([q["when"]["value"] for q in of(resolve([{"name": "Cup"}], book(MUG), new), "cost_basis")], [choices.NEW])
        refused = book(MUG, negallow="N")
        self.assertEqual(of(resolve([{"name": "Cup"}], refused, new), "cost_basis"), [])
        self.assertEqual(len(of(resolve([{"name": "Cup"}], refused, {**new, "negallow": {key: "Y"}}), "cost_basis")), 1)

    def test_the_answer_is_written_and_belongs_to_this_document_only(self):
        for value, wanted in (("none", {"cost_choice": "none"}), ("given:7.5", {"cost_choice": "given", "cost": "7.5"})):
            memory = {"cost_basis": {"cost|REC1|mug|MUG": value}}
            for asks in (ASK, {**ASK, "asking": False}):
                out = resolve([{"name": "Mug"}], book(MUG), memory, asks=asks)
                row = written(out, {"name": "Mug"})[0]
                self.assertEqual(({k: v for k, v in row.items() if k.startswith("cost")}, of(out, "cost_basis")), (wanted, []))
            self.assertEqual(len(of(resolve([{"name": "Mug"}], book(MUG), memory, asks={**ASK, "document": "REC2"}), "cost_basis")), 1)

    def test_operator_tasks_neither_ask_nor_write_a_cost(self):
        out = resolve([{"name": "Mug"}], book(MUG), {"cost_basis": {"cost|REC1|mug|MUG": "none"}}, asks={**ASK, "cost": ""})
        self.assertEqual((of(out, "cost_basis"), out["applied"].get("costs")), ([], None))


class Everywhere(unittest.TestCase):
    ROWS = [{"name": "Ice", "unit": "ถุง"}, {"name": "Mug"}]

    def test_outside_the_judgement_nothing_new_stops(self):
        for asks in (None, {**ASK, "asking": False}):
            out = resolve(self.ROWS, book(ICE, MUG), asks=asks)
            self.assertEqual((of(out, "unit"), of(out, "cost_basis")), ([], []))
            self.assertEqual({"line_units", "costs"} & set(out["applied"]), set())
        self.assertEqual(of(resolve(self.ROWS, {**book(ICE, MUG), "book_facts": None}), "unit"), [])

    def test_an_open_item_question_binds_the_others_to_its_answer(self):
        config, key = book(ICE, MUG), choices.item_subject("sales", TAX, NAME, "Cup")
        out = resolve([{"name": "Cup", "unit": "ถุง"}], config)
        self.assertEqual([q["when"] for q in of(out, "cost_basis")], [{"kind": "item", "subject": key, "value": choices.NEW}])
        self.assertEqual(of(out, "unit"), [])   # 单位认得出，新物料不问；还不知道是不是已有物料
        out = resolve([{"name": "Cup", "unit": "ถุง"}], config, {"item": {key: "ICE"}})
        self.assertEqual([(q["subject"], q["when"]["value"]) for q in of(out, "unit")], [("B1|unit|sales|ICE|ถุง", "ICE")])

    def test_a_unit_question_shared_by_two_documents_does_not_follow_one_documents_item(self):
        config, key = book(ICE, MUG), choices.item_subject("sales", TAX, NAME, "Cup")
        bound = of(resolve([{"name": "Cup", "unit": "ถุง"}], config, {"item": {key: "ICE"}}), "unit")
        plain = of(resolve([{"name": "Ice", "unit": "ถุง"}], config), "unit")
        docs = [{"doc_id": name, "ref": name, "direction": "sales", "state": card.CHECK, "items": [{**row, "value": "", "source": ""} for row in rows]}
                for name, rows in (("D1", bound), ("D2", plain))]
        found = card.items_of(card.merge(docs))
        self.assertEqual([(row["docs"], "when" in row) for row in found], [(["D1", "D2"], False)])

    def test_the_card_keeps_the_number_entry_and_says_why(self):
        found = {"buyer_name": NAME, "buyer_tax": TAX, "items": self.ROWS}
        out = resolve(self.ROWS, book(ICE, MUG))
        needed = [row for row in out["needed"] if row["kind"] in ("unit", "cost_basis")]
        contexts = {row["kind"]: question_context.question_context(row, found, "sales") for row in needed}
        self.assertEqual([(contexts[kind]["why"], contexts[kind]["scope"], contexts[kind]["line"]["row"]) for kind in ("unit", "cost_basis")],
                         [("choice.why.unit_existing", "book", 1), ("choice.why.cost_basis", "ticket", 2)])
        items = [{**row, "value": "", "source": "", "direction": "sales"} for row in needed]
        built = card.merge([{"doc_id": "D1", "ref": "1", "direction": "sales", "state": card.CHECK, "items": items}])
        asked = {q["kind"]: q for q in guide.build(built)["questions"]}
        self.assertEqual({kind: [o["code"] for o in q["options"] if o.get("entry")] for kind, q in asked.items()},
                         {"unit": ["per", "factor"], "cost_basis": ["given"]})
        self.assertEqual({q["preselected"] for q in asked.values()}, {""})
        saved, errors = card.expand(built, [{"key": asked["unit"]["key"], "value": "factor:6"},
                                            {"key": asked["cost_basis"]["key"], "value": "given:7.50"}])
        self.assertEqual((errors, [(row["value"], row["remember"]) for row in saved["D1"]]), ([], [("factor:6", True), ("given:7.50", True)]))
        self.assertEqual(card.expand(built, [{"key": asked["unit"]["key"], "value": "factor"}])[1][0]["code"], card.ERR_NOT_OFFERED)



class RateTests(unittest.TestCase):
    def test_a_rate_kept_to_six_decimals_is_the_division_it_came_from(self):
        """单位表、库存流水只存六位：1 ÷ 12 存成 0.083333，24 个仍是 2 箱；25 个仍放不下；人填的四位以内照填的算。"""
        for qty, rate, wanted in (("24", "0.083333", "2"), ("-23", "0.083333", None), ("25", "0.083333", None), ("7", "0.142857", "1"),
                                  ("144", "0.006944", "1"), ("2", "0.3333", "0.6666"), ("2", "1.5", "3"), ("48", "0.291667", "14")):
            got = book_questions.times(qty, rate)
            self.assertEqual(format(got.normalize(), "f") if book_questions.storable(got) else None, wanted, (qty, rate))
        out = resolve([{"name": "Ice", "unit": "ถุง"}], book(ICE), {"unit": {Unit.SUBJECT: "factor:0.083333"}})
        first, = written(out, {"name": "Ice", "unit": "ถุง", "qty": "24.00", "unit_price": "10.0000", "amount": "240.00"})
        self.assertEqual((first["qty"], first["unit"], first.get("factor")), ("2", "ชน", None))


class ExtractedDecimalsTests(unittest.TestCase):
    """写账件明细不把换算出来的数取成两位（D-97）：换成库存单位的数量、两位写不下的换算率原样带；票面数量照旧两位。"""

    def row(self, **extra):
        from decimal import Decimal

        from pearnly_core.express_rules.push import common

        item = {"name": "A", "qty": "0.625", "unit": "กล่อง", "price": "320", "subtotal": "200.00", "code": "A1", **extra}
        return common.extract_line_items({"items": [item]}, Decimal("200"), item_mode=common.ITEM_MODE_STOCK)["items"][0]

    def test_a_converted_quantity_is_kept_whole(self):
        self.assertEqual(self.row(converted=True)["qty"], "0.625")
        self.assertEqual(self.row(converted=True, qty="2.00")["qty"], "2")
        self.assertEqual(self.row(converted=True, qty="3")["unit_price"], "66.6667")
        self.assertEqual(self.row(qty="2")["qty"], "2.00")

    def test_a_factor_two_decimals_cannot_hold_is_kept_whole(self):
        self.assertEqual(self.row(factor="0.0625")["factor"], "0.0625")
        self.assertEqual(self.row(factor="12")["factor"], "12.00")


if __name__ == "__main__":
    unittest.main()
