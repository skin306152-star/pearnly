"""一行写成账本里的哪一件，答案跟着那一行的 ERP 物料走，不跟品名走（12-30 物料身份，`express/item_codes.py`）。

写账准备走真的 `prepare.prepare`，两本账套资料、记住的选择是替身（同 `test_erp_item_codes_by_book`）。
"""
import unittest

import test_erp_express_direct as base
from test_erp_item_codes_by_book import COMPANY, FILE, HERE, THERE, WRENCH, Books, choices, fake

from pearnly_erp_portal.express import book_match, book_switch, facts, item_codes  # noqa: E402

C, E = base.C, base.E
CO, NICK, SAW = COMPANY["name"], "ของตามบิล", "เลื่อย LX1"
UNITS = [{"code": "ชน", "name": "ชิ้น"}, {"code": "หล", "name": "โหล"}, {"code": "กล", "name": "กล่อง"}]


def stock(code, name, unit="ชน", **more):
    return {"code": code, "name": name, "kind": "stock", "unit": unit, **more}


class Lines(Books, base.Base):
    def setUp(self):
        super().setUp()
        self.two_books()
        self.read(stock("PN00090", WRENCH), stock("PN00091", FILE), stock("PN00092", SAW))

    def read(self, *rows, **more):
        self.masters(self.here, **{**HERE, "units": UNITS, "products": [stock("PN00090", FILE), stock("PN00092", SAW)]})
        self.masters(self.there, **{**THERE, "units": UNITS, "products": list(rows), "facts": {"accounts": base.ACCOUNTS, "mapping": base.MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}}, **more})

    def line(self, product, name="", said=NICK, local=False, unit="ชิ้น", qty="10", **more):
        """一行挂着 ERP 物料 ``product``，在要写的那本里没有编码。"""
        return {"name": said, "code": "", "unit": unit, "qty": qty, "price": "10", "amount": "100.00", "loccod": "01", "stock": True, "code_name": name,
                "code_product": product, "code_base": "ชิ้น", "code_qty": qty, "code_unit": unit, **({"code_local": "1"} if local else {}), **more}

    def bill(self, *lines):
        body = self.ticket()
        body["items"] = list(lines)
        total = E.d(100 * len(lines))
        body.update(subtotal=f"{total:.2f}", vat=f"{total * 7 / 100:.2f}", total=f"{total * 107 / 100:.2f}")
        return body

    def face(self, said=NICK):
        return C.item_subject("purchase", "", "ร้านลุงดำ", said)

    def told(self, key, value, label="", kind="item"):
        choices.remember(CO, kind, key, value, label, book=self.there)

    def written(self, *lines):
        result = self.into(self.there, self.bill(*lines))
        self.assertIn("payload", result, result)
        return [(item.get("code") or "", item["name"], item["qty"], item["unit"]) for item in result["payload"]["items"]]

    def asked(self, *lines):
        return [question["subject"] for question in self.into(self.there, self.bill(*lines)).get("needed") or [] if question["kind"] == "item"]

    def test_two_lines_of_one_name_ask_for_themselves(self):
        """同一叫法的两行是两件东西：各出各的题，答了各写各的。"""
        lines = self.line("PRD-1", "ตะไบเก่า"), self.line("PRD-2", "เลื่อยเก่า")
        self.assertEqual(self.asked(*lines), [item_codes.subject("PRD-1"), item_codes.subject("PRD-2")])
        self.told(item_codes.subject("PRD-1"), "PN00091")
        self.assertEqual(self.asked(*lines), [item_codes.subject("PRD-2")])
        self.told(item_codes.subject("PRD-2"), "PN00092")
        self.assertEqual([row[0] for row in self.written(*lines)], ["PN00091", "PN00092"])

    def test_an_answer_that_belongs_to_another_item_is_not_taken(self):
        """后一张票把同一叫法改选成另一件：前一张还没写的，不跟着改，重新问；问的时候答案同时记在它自己名下。"""
        self.told(self.face(), "PN00092")
        self.assertEqual(self.written(self.line("PRD-1", "ตะไบเก่า"))[0][0], "PN00092")   # 只记过品名的旧答案照旧认
        self.told(item_codes.subject("PRD-2"), "PN00092")   # 那个编码是另一件的
        question, = self.into(self.there, self.bill(self.line("PRD-1", "ตะไบเก่า")))["needed"]
        self.assertEqual((question["subject"], question["also"]), (self.face(), [item_codes.subject("PRD-1")]))
        self.told(question["subject"], "PN00091")
        item_codes.keep(CO, question, "PN00091", FILE, self.there)
        self.assertEqual(self.written(self.line("PRD-1", "ตะไบเก่า"))[0][0], "PN00091")
        self.told(self.face(), "PN00092")   # 又被别的票改了
        self.assertEqual(self.written(self.line("PRD-1", "ตะไบเก่า"))[0][0], "PN00091")

    def test_new_said_of_another_line_does_not_make_an_existing_item_new(self):
        """品名答过「新建」：随单新建的那件照用；ERP 里早有、在别的账套有编码的那件重新问。"""
        self.told(self.face(), C.NEW)
        self.assertEqual(self.asked(self.line("PRD-9", NICK, local=True)), [])
        self.assertEqual(self.asked(self.line("PRD-1", "ตะไบเก่า")), [self.face()])
        lines = self.line("PRD-1", "ตะไบเก่า"), self.line("PRD-9", NICK, local=True)
        self.assertEqual(self.asked(*lines), [item_codes.subject("PRD-1")])
        self.told(item_codes.subject("PRD-1"), C.NEW)   # 也新建：各按各的名称，不并成一件
        self.assertEqual([row[1] for row in self.written(*lines)], ["ตะไบเก่า", NICK])

    def test_the_negative_stock_tick_goes_with_the_line_it_was_given_on(self):
        """同一叫法的两行分开问的：「允许负库存」记在物料名下，建那一件时照带。"""
        lines = self.line("PRD-9", NICK, local=True), self.line("PRD-1", "ตะไบเก่า")
        self.told(item_codes.subject("PRD-9"), C.NEW)
        self.told(item_codes.subject("PRD-9"), "Y", kind="negallow")
        self.told(item_codes.subject("PRD-1"), "PN00091")
        items = self.into(self.there, self.bill(*lines))["payload"]["items"]
        self.assertEqual([item.get("negallow") for item in items], ["Y", None])

    def test_a_code_given_to_something_else_is_asked_again(self):
        """记下的编码后来删了、又给了另一件：不照旧用。账本自己改名的照用。"""
        self.told(item_codes.subject("PRD-1"), "PN00092", "ตะไบเก่า")
        line = self.line("PRD-1", "ตะไบเก่า")
        self.assertEqual(self.written(line)[0][0], "PN00092")
        data = facts.load(self.there)
        facts.save(self.there, {**data, book_switch.GONE: {"products": {"PN00092": ["ตะไบเก่า"]}}})
        self.assertEqual(self.asked(line), [self.face()])

    def test_a_pack_the_erp_knows_is_not_asked(self):
        """账本那件只有 ชิ้น、票面写 โหล：ERP 里这一件写着 1 โหล = 12，照用；没有的停下问，绝不照票面数写。"""
        self.told(item_codes.subject("PRD-1"), "PN00091")
        self.product("PRD-1", "ตะไบเก่า", "PN00090", base_unit="ชิ้น", unit="ชิ้น")
        line = self.line("PRD-1", "ตะไบเก่า", unit="โหล", qty="2")
        self.assertEqual(self.into(self.there, self.bill(line))["hold"], E.CHOICE + ":unit")
        fake.STATE.db.table("ERP Product Unit")["U1"] = {"name": "U1", "parenttype": "ERP Product", "parent": "PRD-1", "unit_name": "โหล", "factor_to_base": 12}
        item, = self.into(self.there, self.bill(line))["payload"]["items"]
        self.assertEqual((item["code"], item["qty"], E.d(item["factor"])), ("PN00091", "2.00", 12))

    def test_a_local_item_answered_as_a_book_item_in_another_unit_is_asked_for_the_conversion(self):
        """网页没认出叫法，随单建了按 โหล 记的本地档；写账时才答是按 ชิ้น 记的那件：2 โหล 不写成 2 ชิ้น。"""
        self.told(self.face(), "PN00091")
        line = self.line("PRD-9", NICK, local=True, unit="โหล", qty="2", code_base="โหล")
        question, = self.into(self.there, self.bill(line))["needed"]
        self.assertEqual(question["kind"], "unit")
        self.told(question["subject"], "factor:12", kind="unit")
        self.assertEqual(E.d(self.into(self.there, self.bill(line))["payload"]["items"][0]["factor"]), 12)

    def test_a_long_document_reads_the_database_as_often_as_a_short_one(self):
        """单位对不上的行原来一行查三十几次，200 行要 4.6 秒，别的公司数据多了再慢几倍（12-31 实测）。"""
        from unittest import mock

        from pearnly_erp_portal.express import facts as book_facts

        def reads(count):
            self.read(*(stock(f"PN{i:05d}", f"ของ {i}") for i in range(count)))
            items = [{**self.line(f"PRD-{i}", f"ของ {i}", said=f"ของ {i}", unit="กล่อง"), "code": f"PN{i:05d}" if i % 2 else "", "posting_kind": "stock", "subtotal": "100.00"}
                     for i in range(count)]
            asked, real, one = [], item_codes.frappe.get_all, item_codes.frappe.db.get_value
            with mock.patch.object(item_codes.frappe, "get_all", lambda *a, **k: asked.append(a) or real(*a, **k)), \
                    mock.patch.object(item_codes.frappe.db, "get_value", lambda *a, **k: asked.append(a) or one(*a, **k)):
                item_codes.settle(CO, self.there, book_facts.load(self.there), {"direction": "purchase", "seller_name": "ร้านลุงดำ", "seller_tax": "", "items": items}, {})
            return len(asked)

        few, many = reads(2), reads(60)
        self.assertTrue(0 < few == many < 20, (few, many))

    def test_what_the_other_book_has_can_be_picked(self):
        """要写的不是现用那本：那本里有、ERP 没有在用档的列进物料题；现用那本的不列。"""
        fake.STATE.db.table("DefaultValue")["L"] = {"name": "L", "parent": "__global", "defkey": f"erp_express_landed:{CO}", "defvalue": self.here}
        there = {"key": self.there}
        self.assertEqual([row["code"] for row in book_match.shelf(CO, there, "เลื่อย")], ["ledger:PN00092"])
        self.product("PRD-7", SAW, "X")
        self.assertEqual(book_match.shelf(CO, there, "เลื่อย"), [])
        self.assertEqual(book_match.shelf(CO, {"key": self.here}), [])
        self.assertEqual((book_match.take(CO, there, "PRD-7"), book_match.take(CO, there, "ไม่มี"), book_match.take(CO, there, "ledger:ไม่มี")), ("PRD-7", None, None))


if __name__ == "__main__":
    unittest.main()
