"""一批单一起判定时复用主档（`express_rules.push.reuse`，12-22：176 张票的引导卡取一次要 50 多秒）：开不开复用、改没改索引，
判出来的都一样；共用的主档判完原样没动；范围结束什么都不留。离线。"""
import copy
import difflib
import random
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "pearnly_core"))

from pearnly_core.express_rules.push import book_questions, choices, reuse  # noqa: E402

WORDS = ["บริษัท ไทยน้ำมัน จำกัด", "ไทยน้ำมัน", "Thai Oil Co.,Ltd.", "Thai Oil", "THAI  OIL", "นาย สมชาย ใจดี", "สมชาย ใจดี", "บจก. เอบีซี",
         "ABC Trading", "ABC Tradings", "ABC", "AB", "", "Flow seller 1", "Flow seller 2"]


def masters(rng, size=120):
    def tax():
        return rng.choice(["", "0105561000021", "0105561000030", "%013d" % rng.randrange(10 ** 12, 10 ** 13)])
    party = lambda i: {"code": f"S{i:04d}", "name": rng.choice(WORDS) + rng.choice(["", " ", f" {i % 7}"]), "tax_id": tax(),  # noqa: E731
                       "branch": rng.choice(["00000", "00001", ""])}
    return {"reported_suppliers": [party(i) for i in range(size)] + [{"code": "", "name": "no code"}, "not a row"],
            "reported_customers": [party(i) for i in range(size)],
            "reported_products": [{"code": f"P{i}", "name": rng.choice(["น้ำมันดีเซล", "Diesel B7", "diesel b7", "Ice", "ค่าบริการ", ""]),
                                   "kind": rng.choice(["stock", "service", None])} for i in range(size)],
            "reported_accounts": [{"code": f"{5000 + i}", "name": f"Account {i}", "group": "5", "level": 4} for i in range(20)],
            "reported_units": [{"code": "01", "name": "ชิ้น", "short": "PC"}, {"code": "02", "name": "", "short": "BOX"}, {"code": "03"}]}


def ticket(rng):
    return {"seller_name": rng.choice(WORDS), "seller_tax": rng.choice(["", "0105561000021", "0105561000030", "0105561000048"]),
            "seller_branch": "00000", "buyer_name": rng.choice(WORDS), "buyer_tax": "0105561000021", "document_type": "tax_invoice",
            "subtotal": "100", "vat": "7", "total_amount": "107", "date": "2026-06-09",
            "items": [{"name": rng.choice(["Diesel B7", "Ice", "new thing", "ค่าบริการ"]), "qty": "1", "subtotal": "100",
                       "unit": rng.choice(["", "PC", "ชิ้น", "03", "ลังใหญ่"]),
                       "posting_kind": rng.choice(["", "stock", "service"])} for _ in range(rng.randrange(0, 3))]}


def plain_duplicates(rows, tax, name):
    """改索引以前的写法（逐档现算），当对照。"""
    wanted = choices.digits(tax)
    rows = [row for row in rows or () if isinstance(row, dict) and str(row.get("code") or "").strip()]
    if wanted and any(choices.digits(row.get("tax_id")) == wanted for row in rows):
        return []
    core = choices._norm_space(choices._strip_prename(name))
    if core and any(choices._norm_space(row.get("name")) == core or choices._norm_space(choices._strip_prename(row.get("name"))) == core
                    for row in choices.same_entity_possible(rows, tax)):
        return []
    target = choices._norm_match(name)
    if len(target) < 3:
        return []
    return [row for row in rows if (cand := choices._norm_match(row.get("name")))
            and (cand == target or difflib.SequenceMatcher(None, target, cand).ratio() >= choices.DUP_RATIO)]


class Batch(unittest.TestCase):
    def test_similar_parties_are_the_same_as_scanning_every_row(self):
        rng = random.Random(7)
        for _ in range(60):
            rows = masters(rng, 60)["reported_suppliers"]
            for _ in range(8):
                tax, name = rng.choice(["", "0105561000021", "0105561000048"]), rng.choice(WORDS)
                wanted = plain_duplicates(rows, tax, name)
                self.assertEqual(choices.suspected_duplicates(rows, tax, name), wanted, (tax, name))
                with reuse.reading():
                    self.assertEqual(choices.suspected_duplicates(rows, tax, name), wanted)
                    self.assertEqual(choices.suspected_duplicates(rows, tax, name), wanted)

    def test_a_batch_judges_every_document_as_it_would_alone_and_leaves_the_masters_alone(self):
        rng = random.Random(11)
        for direction in ("purchase", "sales"):
            for _ in range(12):
                config = masters(rng)
                before = copy.deepcopy(config)
                tickets = [ticket(rng) for _ in range(10)]
                judge = lambda fields: choices.resolve(copy.deepcopy(fields), direction=direction, posting_kind=None,  # noqa: E731,B023
                                                       config=dict(config), remembered={}, guided=True)
                alone = [judge(fields) for fields in tickets]
                with reuse.reading():
                    together = [judge(fields) for fields in tickets]
                self.assertEqual(together, alone)
                self.assertEqual(config, before)

    def test_tickets_whose_tax_id_has_several_records_keep_their_own_answers_in_a_batch(self):
        """同税号几个对方档（12-22 按这一张单记）：一批一起判与逐张判一样；同一批、同一个税号、同一个票号的两张各用各选的，没答的照样问。"""
        tax = "0105561000021"
        for direction, side, reported in (("purchase", "seller", "reported_suppliers"), ("sales", "buyer", "reported_customers")):
            config = {**masters(random.Random(3), 0),
                      reported: [{"code": code, "name": f"Twin {code}", "tax_id": tax, "branch": "00000"} for code in ("T-1", "T-2")]}
            face = {f"{side}_name": "Twin", f"{side}_tax": tax, f"{side}_branch": "00000", "document_type": "tax_invoice",
                    "subtotal": "100", "vat": "7", "total_amount": "107", "date": "2026-06-09", "payment_status": "unpaid", "items": []}
            tickets = [choices.ticket_fields({**face, "invoice_number": number}, name)
                       for name, number in (("H-1", "IV-1"), ("H-2", "IV-1"), ("H-3", ""), ("H-4", ""))]
            keys = [choices.party_document_subject(fields, direction) for fields in tickets]
            self.assertEqual(len(set(keys)), 4)
            remembered = {"party": {keys[0]: "T-1", keys[1]: "T-2", keys[2]: "T-2"}}
            judge = lambda fields: choices.resolve(copy.deepcopy(fields), direction=direction, posting_kind="service",  # noqa: E731,B023
                                                   config=dict(config), remembered=remembered, guided=True)  # noqa: B023
            alone = [judge(fields) for fields in tickets]
            with reuse.reading():
                together = [judge(fields) for fields in tickets]
            self.assertEqual(together, alone)
            self.assertEqual([found["applied"].get("party") for found in together[:3]], ["T-1", "T-2", "T-2"])
            self.assertFalse(together[3]["applied"].get("party"))
            asked = [[item["record_subject"] for item in found["needed"] if item["kind"] == "party"] for found in together]
            self.assertEqual(asked, [[], [], [], [keys[3]]])

    def test_the_unit_and_cost_of_existing_items_are_asked_the_same_in_a_batch_and_alone(self):
        """已有物料的单位、出库成本两题（`line_basis`）：整份主档整理一次、各张共用，判出来与逐张一样；成本各张各答。"""
        data = {"products": [{"code": "P1", "name": "Ice", "kind": "stock", "unit": "01", "sale_unit": "02", "sale_factor": "12",
                              "balance": "0", "std_cost": "0", "negallow": "Y"}],
                "units": [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "กล่อง"}],
                "settings": {"negallow": "Y", "negauth": "", "chkneglev": "0"}}
        config = {"reported_products": data["products"], "reported_accounts": [{"code": "41-01"}], "reported_units": data["units"]}
        before = copy.deepcopy(data)
        tickets = [("LI-%d" % i, {"buyer_name": "ABC", "buyer_tax": "0105561000021", "payment_status": "unpaid",
                                  "items": [{"name": "Ice", "code": "P1", "unit": unit, "qty": "1", "subtotal": "10", "posting_kind": "stock"}]})
                   for i, unit in enumerate(("ถุง", "ชิ้น", "ถุง", "กล่อง"))]

        def judge(name, fields):
            facts = reuse.derived(data, "book_facts", lambda: book_questions.facts_of(data))
            return choices.resolve(copy.deepcopy(fields), direction="sales", posting_kind=None, config={**config, "book_facts": facts},
                                   remembered={"cost_basis": {"cost|LI-2|ice|P1": "none"}}, book="B1", guided=True,
                                   line_asks={"asking": True, "cost": "ask", "document": name})

        alone = [judge(*row) for row in tickets]
        with reuse.reading():
            together = [judge(*row) for row in tickets]
        self.assertEqual(together, alone)
        self.assertEqual([[row["kind"] for row in made["needed"] if row["kind"] in ("unit", "cost_basis")] for made in alone],
                         [["unit", "cost_basis"], ["cost_basis"], ["unit"], ["cost_basis"]])
        self.assertEqual(data, before)

    def test_a_new_item_without_a_usable_unit_is_asked_the_same_in_a_batch_and_alone(self):
        config = masters(random.Random(3))
        before = copy.deepcopy(config)
        head = {"seller_name": "ABC", "seller_tax": "0105561000021", "seller_branch": "00000", "document_type": "tax_invoice",
                "subtotal": "100", "vat": "7", "total_amount": "107", "date": "2026-06-09"}
        line = {"name": "ของใหม่ 1", "qty": "1", "subtotal": "100", "posting_kind": "stock"}
        tickets = [{**head, "items": [{**line, "unit": unit}]} for unit in ("", "箱", "ชิ้น", "箱")]
        key = choices.item_subject("purchase", head["seller_tax"], head["seller_name"], line["name"])
        for remembered in ({}, {"item": {key: choices.NEW}}, {"item": {key: choices.NEW}, "unit": {key: "02"}}):
            judge = lambda fields: choices.resolve(copy.deepcopy(fields), direction="purchase", posting_kind=None,  # noqa: E731,B023
                                                   config=dict(config), remembered=copy.deepcopy(remembered), guided=True)
            alone = [judge(fields) for fields in tickets]
            with reuse.reading():
                self.assertEqual([judge(fields) for fields in tickets], alone)
            asked = [[row["options"] for row in made["needed"] if row["kind"] == "unit"] for made in alone]
            if remembered.get("unit"):
                self.assertEqual([[len(rows) for rows in one] for one in asked], [[], [2], [], [2]])   # 箱 建不进这本账：选了 BOX 还要填换算
                self.assertEqual([list(made["applied"].get("units", {}).values()) for made in alone], [["02"], ["02"], [], ["02"]])
            else:
                rows = [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "BOX"}, {"code": "03", "name": ""}]
                self.assertEqual(asked, [[rows], [rows], [], [rows]])
        self.assertEqual(config, before)

    def test_nothing_outlives_the_batch_and_a_failure_is_not_remembered(self):
        calls = []

        def load():
            calls.append(1)
            if len(calls) == 1:
                raise ValueError("first time")
            return len(calls)

        with reuse.reading():
            with self.assertRaises(ValueError):
                reuse.once(("k", 1), load)
            self.assertEqual([reuse.once(("k", 1), load), reuse.once(("k", 1), load)], [2, 2])
            reuse.forget("k")
            self.assertEqual(reuse.once(("k", 1), load), 3)
            with reuse.reading():
                self.assertEqual(reuse.once(("k", 1), load), 3)   # 里面一层共用外面的
        self.assertFalse(reuse.active())
        self.assertEqual([reuse.once(("k", 1), load), reuse.once(("k", 1), load)], [4, 5])

    def test_the_copied_endpoint_shares_only_the_masters(self):
        rows = [{"code": "S1"}]
        endpoint = {"config": {"reported_suppliers": rows, "stock": {"a": 1}}}
        with reuse.reading():
            made = reuse.copied(endpoint)
        self.assertIs(made["config"]["reported_suppliers"], rows)
        self.assertIsNot(made["config"]["stock"], endpoint["config"]["stock"])
        self.assertIsNot(reuse.copied(endpoint)["config"]["reported_suppliers"], rows)


if __name__ == "__main__":
    unittest.main()
