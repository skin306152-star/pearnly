"""ERP 档只记一个 Express 编码，同一家公司的两本账套里同一个编码可以是不同的东西（12-29 D-257）。

真机：甲本的 PN00090 是「ตะไบ TK01」，乙本的 PN00090 是「ประแจ LV27A」、TK01 在乙本是 PN00091；票录进乙本写成了 PN00090，还显示成功。
两本都报上来，走真的写账准备（采购 / 销售、出入库 / 盘点 / 调拨）、真的记忆与主档认领落库，不连库、不连电脑（替身同 `test_erp_express_direct`）。
"""
import unittest
from unittest import mock

import test_erp_express_direct as base
from test_erp_express_direct import ACCOUNTS, COMPANY, MAPPING, E, C, book, choices, doc, facts, fake, frappe, prepare

ASK = E.CHOICE + ":item"
FILE, WRENCH = "ตะไบทดสอบ TK01", "ประแจทดสอบ LV27A"
OTHER = r"S:\69EXP\TEST"
HERE = {"products": [{"code": "PN00090", "name": FILE, "kind": "stock"}, {"code": "PN00095", "name": "กล่อง", "kind": "stock"}],
        "warehouses": [{"code": "01", "name": "คลังหลัก"}, {"code": "02", "name": "สาขา"}], "settings": {"mainloc": "01"},
        "customers": [{"code": "C01", "name": "ร้านป้าแดง", "tax_id": ""}], "suppliers": [{"code": "S01", "name": "ร้านลุงดำ", "tax_id": ""}]}
THERE = {"products": [{"code": "PN00090", "name": WRENCH, "kind": "stock"}, {"code": "PN00091", "name": FILE, "kind": "stock"}],
         "warehouses": [{"code": "01", "name": "สำนักงาน"}, {"code": "02", "name": "ของเสีย"}, {"code": "03", "name": "สาขา"}], "settings": {"mainloc": "01"},
         "customers": [{"code": "C01", "name": "ร้านอื่น", "tax_id": ""}, {"code": "C02", "name": "ร้านป้าแดง", "tax_id": ""}],
         "suppliers": [{"code": "S01", "name": "ร้านอื่น", "tax_id": ""}, {"code": "S02", "name": "ร้านลุงดำ", "tax_id": ""}]}


class Books:
    def two_books(self):
        self.here, self.there = self.computer([book(), book(path=OTHER, uid="vsn:9/9")])
        for key, found in ((self.here, HERE), (self.there, THERE)):
            self.masters(key, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}}, **found)
        warehouses = fake.STATE.db.table("ERP Warehouse")
        for code, name in (("01", "คลังหลัก"), ("02", "สาขา")):
            warehouses["WH-" + code] = {"name": "WH-" + code, "company": COMPANY["name"], "warehouse_name": name, "express_code": code}
        fake.STATE.db.table("ERP Company")[COMPANY["name"]] = {**COMPANY, "express_enabled": 1}
        self.product("PRD-1", FILE, "PN00090")

    def product(self, name, title, code, **more):
        fake.STATE.db.table("ERP Product")[name] = {"name": name, "product_name": title, "express_code": code, "express_company": COMPANY["name"], "is_active": 1, **more}

    def ticket(self, direction="purchase", said=FILE, name=FILE, code="PN00090", loccod="01", **line):
        party = {"code": "S01", "name": "ร้านลุงดำ", "code_name": "ร้านลุงดำ", "tax_id": "", "branch": ""} if direction == "purchase" else \
            {"code": "C01", "name": "ร้านป้าแดง", "code_name": "ร้านป้าแดง", "tax_id": "", "branch": ""}
        return doc(direction=direction, party=party, subtotal="200.00", vat="14.00", total="214.00",
                   items=[{"name": said, "code": code, "unit": "อัน", "qty": "10", "price": "20", "amount": "200.00", "loccod": loccod, "stock": True,
                           "code_name": name, **line}])

    def into(self, key, body):
        return self.prepare({**body, E.CONVERSATION_BOOK: key})


class Documents(Books, base.Base):
    def setUp(self):
        super().setUp()
        self.two_books()

    def test_the_item_is_the_one_the_ticket_names_in_whichever_book_it_goes_into(self):
        """采购、销售；对话 / 代录指定那一本，与网页按「这一年选过的那本」直写，同一条路。"""
        for direction, party in (("purchase", ("S01", "S02")), ("sales", ("C01", "C02"))):
            for key, code, who, place in ((self.here, "PN00090", party[0], "01"), (self.there, "PN00091", party[1], "01")):
                for chosen in (False, True):
                    with self.subTest(direction=direction, code=code, chosen=chosen):
                        body = self.ticket(direction)
                        if chosen:
                            choices.remember(COMPANY["name"], choices.ACCOUNT_SET, "year:2026-01-01", key, "")
                        result = self.prepare(body) if chosen else self.into(key, body)
                        self.assertIn("payload", result, result)
                        item = result["payload"]["items"][0]
                        self.assertEqual((item["code"], item["name"]), (code, FILE))
                        self.assertEqual(result["payload"]["supplier" if direction == "purchase" else "customer"]["code"], who)
                        self.assertFalse({"code_name", "code_barcode"} & set(item))

    def test_what_the_person_attached_wins_over_the_printed_name(self):
        """票面写法两本都对不上、人在 ERP 里选了物料：按选的那件在这本里找。"""
        self.assertEqual(self.into(self.there, self.ticket(said="file TK"))["payload"]["items"][0]["code"], "PN00091")

    def test_an_item_the_book_does_not_have_is_asked_about(self):
        """这本里没有它（或有两件同名）：不带别的那本的编码，出现成的「选择物料」题；在这本里答过就用这本的，不再问。"""
        for case in ("missing", "two"):
            with self.subTest(case=case):
                rows = [row for row in THERE["products"] if row["name"] != FILE]
                if case == "two":
                    rows += [{"code": "PN00091", "name": FILE, "kind": "stock"}, {"code": "PN00092", "name": FILE, "kind": "stock"}]
                self.masters(self.there, **{**THERE, "products": rows})
                fake.STATE.db.table(choices.CHOICE).clear()
                body = self.ticket(said="file TK")
                asked = self.into(self.there, body)
                self.assertEqual(asked["hold"], ASK, asked)
                choices.remember(COMPANY["name"], "item", asked["needed"][0]["subject"], "PN00090", WRENCH)   # 人在这本里选了 PN00090
                self.assertEqual(self.into(self.there, body)["payload"]["items"][0]["code"], "PN00090")

    def test_the_same_barcode_is_the_same_item_even_under_another_name(self):
        self.masters(self.there, **{**THERE, "products": [{"code": "PN00090", "name": "FILE TK01 (ใหม่)", "kind": "stock", "barcode": "885001"}]})
        self.assertEqual(self.into(self.there, self.ticket(code_barcode="885001"))["payload"]["items"][0]["code"], "PN00090")

    def test_an_answer_given_in_the_other_book_does_not_count_here(self):
        """选过的物料、对方按公司记：在甲本选的 PN00090、S01，到乙本不拿去写成别的东西；没存名称的旧答案按 ERP 档的名称核。"""
        body = self.ticket(said="file TK", code="", name="")
        subject = self.into(self.here, body)["needed"][0]["subject"]
        for label in (FILE, "", "file TK"):
            with self.subTest(label=label):
                choices.remember(COMPANY["name"], "item", subject, "PN00090", label)
                self.assertEqual(self.into(self.here, body)["payload"]["items"][0]["code"], "PN00090")
                self.assertEqual(self.into(self.there, body)["hold"], ASK)
        body = self.ticket()
        body["party"] = {"code": "", "name": "ลุงดำ พาณิชย์", "tax_id": "", "branch": ""}
        choices.remember(COMPANY["name"], "party", C.party_subject("purchase", "", "", "ลุงดำ พาณิชย์"), "S01", "ร้านลุงดำ")
        self.assertEqual(self.into(self.here, body)["payload"]["supplier"]["code"], "S01")
        self.assertNotEqual(((self.into(self.there, body).get("payload") or {}).get("supplier") or {}).get("code"), "S01")

    def test_an_answer_being_tried_out_is_taken_as_it_is(self):
        """开始前判定里人刚答的（还没存）就是在这本里答的，不核。"""
        body = self.ticket(said="file TK", code="", name="")
        subject = self.into(self.there, body)["needed"][0]["subject"]
        choices.remember(COMPANY["name"], "item", subject, "PN00090", FILE)
        with choices.assuming(COMPANY["name"], {"item": {subject: "PN00090"}}):
            self.assertEqual(self.into(self.there, body)["payload"]["items"][0]["code"], "PN00090")

    def test_a_party_with_a_tax_id_is_known_by_it(self):
        tax = base.SUPPLIER
        for there, code in ((tax, "S01"), (base.OWN_TAX, "")):
            with self.subTest(there=there):
                self.masters(self.there, **{**THERE, "suppliers": [{"code": "S01", "name": "ชื่ออื่น", "tax_id": there}]})
                body = self.ticket()
                body["party"].update(code_tax=tax, tax_id=tax)
                result = self.into(self.there, body)
                self.assertEqual(((result.get("payload") or {}).get("supplier") or {}).get("code") or "", code, result.get("hold"))

    def test_the_warehouse_goes_by_its_name_too(self):
        """仓码 02 在甲本是分店仓、在乙本是废品仓；分店仓在乙本是 03。乙本没有的仓停下，同没挂码；两边都是主仓的算同一个。"""
        self.assertEqual(self.into(self.there, self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "03")
        self.masters(self.there, **{**THERE, "warehouses": THERE["warehouses"][:2]})
        self.assertEqual(self.into(self.there, self.ticket(loccod="02"))["hold"], E.WAREHOUSE_UNMAPPED)
        self.assertIn("payload", self.into(self.there, self.ticket(loccod="01")))
        self.masters(self.there, **{**THERE, "settings": {"mainloc": "02"}})
        self.assertEqual(self.into(self.there, self.ticket(loccod="01"))["hold"], E.WAREHOUSE_UNMAPPED)

    def test_masters_read_without_a_list_stop_the_document(self):
        """读回的资料里没有物料表 / 对方表 / 仓库表（旧版 CC 桌面版）：核不了，停下请更新，不带着别的那本的编码写。读到了、是空的不算没读。"""
        for kind in ("products", "suppliers", "warehouses"):
            with self.subTest(kind=kind):
                self.masters(self.there, **{**THERE, kind: None})
                self.assertEqual(self.into(self.there, self.ticket())["hold"], E.MASTERS_UPDATE)
        self.masters(self.there, **{**THERE, "products": []})
        self.assertNotEqual(((self.into(self.there, self.ticket()).get("payload") or {}).get("items") or [{}])[0].get("code"), "PN00090")

    def test_the_conversion_of_the_other_books_item_is_not_used(self):
        """真机同一张票：甲本的 TK01 按箱，乙本的按个，票面 24 个。按 ERP 物料换成 2 箱的，写乙本照票面 24 个，不带换算率。"""
        units = {"units": [{"code": "กล", "name": "กล่อง"}, {"code": "ชน", "name": "ชิ้น"}]}
        for key, found, rows in ((self.here, HERE, [("PN00090", FILE, "กล")]), (self.there, THERE, [("PN00090", WRENCH, "กล"), ("PN00091", FILE, "ชน")])):
            self.masters(key, **{**found, **units, "products": [{"code": code, "name": name, "kind": "stock", "unit": unit} for code, name, unit in rows]})
        asked = dict(code_base="กล่อง", code_qty="24", code_unit="ชิ้น", qty="2", unit="กล่อง", price="100", converted=True)
        for key, code, qty, unit in ((self.here, "PN00090", 2, "กล่อง"), (self.there, "PN00091", 24, "ชิ้น")):
            with self.subTest(code=code):
                item = self.into(key, self.ticket(**asked))["payload"]["items"][0]
                self.assertEqual((item["code"], float(item["qty"]), item["unit"], item.get("factor"), item["amount"]), (code, qty, unit, None, "200.00"))

    def test_an_item_renamed_after_the_other_book_is_still_the_one_on_the_ticket(self):
        """ERP 物料跟着现用那本改了名（PN00090 成了 LV27A），旧单补写回甲本：单行上写的是 TK01，仍写 PN00090，不去找甲本里叫 LV27A 的那件。"""
        self.masters(self.here, **{**HERE, "products": [*HERE["products"], {"code": "PN00077", "name": WRENCH, "kind": "stock"}]})
        self.assertEqual(self.into(self.here, self.ticket(said=FILE, name=WRENCH))["payload"]["items"][0]["code"], "PN00090")

    def test_with_one_book_nothing_is_compared(self):
        """只有一本的公司：编码照用，哪怕名称对不上（同以前），记住的答案也不核。"""
        self.there, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.assertEqual(self.prepare(self.ticket())["payload"]["items"][0]["code"], "PN00090")
        self.assertEqual(self.prepare(self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "02")
        body = self.ticket(said="file TK", code="", name="")
        choices.remember(COMPANY["name"], "item", self.prepare(body)["needed"][0]["subject"], "PN00090", FILE)
        self.assertEqual(self.prepare(body)["payload"]["items"][0]["code"], "PN00090")


class Stock(Books, base.StockEntries):
    locals().update({name: None for name in dir(base.StockEntries) if name.startswith("test_")})   # 只借它的备料，不再跑一遍它的用例

    def setUp(self):
        super().setUp()
        self.two_books()

    def test_stock_documents_follow_the_book(self):
        """出库、入库、盘点、调拨：物料与仓库都换成这本里的；这本里没有的物料出题、没有的仓停下。"""
        for doctype in ("OU", "JU", "TK", "RL"):
            for key, code, place in ((self.here, "PN00090", "02"), (self.there, "PN00091", "03")):
                with self.subTest(doctype=doctype, code=code):
                    body = {"ref": "SE-1@1", "direction": "stock", "doctype": doctype, "date": "2026-10-20", "number": "IS-1", "remark": "", "loccod": "01",
                            "lines": [{"code": "PN00090", "name": FILE, "qty": "2", "unit": "อัน", "loccod": "02", "product": "PRD-1"}],
                            E.CONVERSATION_BOOK: key, **({"to_loccod": "02"} if doctype == "RL" else {})}
                    result = self.stock.prepare(body, COMPANY, lambda *a: None)
                    self.assertIn("payload", result, result)
                    item = result["payload"]["items"][0]
                    self.assertEqual((item["code"], item["loccod"], result["payload"].get("to_loccod", place)), (code, place, place))
        # 甲本按箱、乙本按个：单上写的是箱，乙本这件没有箱，停下，不让电脑当成个数写
        fake.STATE.db.table("ERP Product")["PRD-1"]["base_unit"] = "กล่อง"
        self.masters(self.there, **{**THERE, "units": [{"code": "ชน", "name": "ชิ้น"}], "products": [{**THERE["products"][1], "unit": "ชน"}]})
        body["lines"][0].update(code="PN00090", loccod="02", unit="กล่อง", factor="12")
        body.update({"loccod": "01", "to_loccod": "02"})
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None).get("failed"), "UNIT_CODE_NOT_FOUND")
        body["lines"][0].update(code="PN00090", loccod="02", unit="ชิ้น")
        body.update({"loccod": "01", "to_loccod": "02"})
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["items"][0]["code"], "PN00091")
        self.masters(self.there, **THERE)
        body["lines"][0]["unit"] = "อัน"
        self.product("PRD-1", "ของที่ไม่มี", "PN00090")
        body["lines"][0].update(code="PN00090", name="ของที่ไม่มี", loccod="01")
        body.update({"loccod": "01", "to_loccod": "01", E.CONVERSATION_BOOK: self.there})
        asked = self.stock.prepare(body, COMPANY, lambda *a: None)
        self.assertEqual([need["kind"] for need in asked["needed"]], ["item"])
        subject = asked["needed"][0]["subject"]
        choices.remember(COMPANY["name"], "item", subject, "PN00090", FILE)     # 在甲本选过的
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["hold"], ASK)
        choices.remember(COMPANY["name"], "item", subject, "PN00090", WRENCH)   # 在这本选的
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["items"][0]["code"], "PN00090")


if __name__ == "__main__":
    unittest.main()
