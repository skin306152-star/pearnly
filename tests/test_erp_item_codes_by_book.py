"""ERP 档只记一个 Express 编码，同一家公司的两本账套里同一个编码可以是不同的东西（12-29 D-257）。

真机：甲本的 PN00090 是「ตะไบ TK01」，乙本的 PN00090 是「ประแจ LV27A」、TK01 在乙本是 PN00091；票录进乙本写成了 PN00090，还显示成功。
两本都报上来，走真的写账准备（采购 / 销售、出入库 / 盘点 / 调拨）、真的记忆与主档认领落库，不连库、不连电脑（替身同 `test_erp_express_direct`）。
"""
import unittest
from unittest import mock

import test_erp_express_direct as base
from test_erp_express_direct import ACCOUNTS, COMPANY, MAPPING, E, C, book, choices, doc, facts, fake, frappe, prepare

from pearnly_core.express_rules.push import choices as choice_rules  # noqa: E402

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
                choices.remember(COMPANY["name"], "item", asked["needed"][0]["subject"], "PN00090", WRENCH, book=self.there)   # 人在这本里选了 PN00090
                self.assertEqual(self.into(self.there, body)["payload"]["items"][0]["code"], "PN00090")

    def test_the_item_named_like_the_ticket_is_recommended_not_taken(self):
        """D-290（12-31 真机）：ERP 里挂的那件这本里没有，票面品名却正好与这本里另一件同名：照问、不替人认成那件，它排第一、标推荐。"""
        rows = [{"code": f"A{n}", "name": f"ITEM {n}", "kind": "stock"} for n in range(7)] + [{"code": "PN00034", "name": FILE, "kind": "stock"}]
        self.masters(self.there, **{**THERE, "products": rows})
        question, = self.into(self.there, self.ticket(said=FILE, name=WRENCH))["needed"]
        self.assertEqual((question["kind"], question["first"], question["same"]), ("item", ["PN00034"], "PN00034"))
        self.masters(self.there, **{**THERE, "products": rows + [{"code": "PN00035", "name": FILE, "kind": "stock"}]})   # 两件同名：说不准，不标
        question, = self.into(self.there, self.ticket(said=FILE, name=WRENCH))["needed"]
        self.assertNotIn("first", question)
        choices.remember(COMPANY["name"], "item", question["subject"], "PN00034", FILE, book=self.there)
        payload = self.into(self.there, self.ticket(said=FILE, name=WRENCH))["payload"]
        self.assertEqual(payload["items"][0]["code"], "PN00034")
        self.assertFalse([key for key in payload["items"][0] if key.startswith("code_")])

    def test_the_same_barcode_is_the_same_item_even_under_another_name(self):
        self.masters(self.there, **{**THERE, "products": [{"code": "PN00090", "name": "FILE TK01 (ใหม่)", "kind": "stock", "barcode": "885001"}]})
        self.assertEqual(self.into(self.there, self.ticket(code_barcode="885001"))["payload"]["items"][0]["code"], "PN00090")

    def test_a_unit_the_item_in_this_book_does_not_have_is_asked_about_everywhere(self):
        """12-30 D-271 三审顺带查出：换成这本里的那件、ERP 的换算作废以后，票面的打不是它的单位。原来只在 CC 对话里问，网页、LINE、再写一次照数写，
        2 打写成 2 个。"""
        self.masters(self.there, **{**THERE, "units": [{"code": "01", "name": "อัน"}, {"code": "02", "name": "โหล"}], "products": [
            {"code": "PN00090", "name": WRENCH, "kind": "stock", "unit": "01"}, {"code": "PN00091", "name": FILE, "kind": "stock", "unit": "01"}]})
        body = self.ticket(unit="โหล", qty="2", price="100", factor="12", code_base="กล่อง", code_qty="2", code_unit="โหล")
        asked = self.into(self.there, body)
        self.assertEqual(asked["hold"], E.CHOICE + ":unit", asked)
        choices.remember(COMPANY["name"], "unit", asked["needed"][0]["subject"], "factor:12", "", book=self.there)
        item = self.into(self.there, body)["payload"]["items"][0]
        self.assertEqual((item["code"], item["qty"], item["factor"]), ("PN00091", "2.00", "12"))

    def test_an_answer_given_in_the_other_book_does_not_count_here(self):
        """在甲本选的 PN00090、S01，到乙本不拿去写成别的东西，哪怕两本里那个编码恰好同名：重新问。"""
        body = self.ticket(said="file TK", code="", name="")
        subject = self.into(self.here, body)["needed"][0]["subject"]
        for label in (FILE, "", "file TK"):
            with self.subTest(label=label):
                choices.remember(COMPANY["name"], "item", subject, "PN00090", label, book=self.here)
                self.assertEqual(self.into(self.here, body)["payload"]["items"][0]["code"], "PN00090")
                self.assertEqual(self.into(self.there, body)["hold"], ASK)
        body = self.ticket()
        body["party"] = {"code": "", "name": "ลุงดำ พาณิชย์", "tax_id": "", "branch": ""}
        choices.remember(COMPANY["name"], "party", C.party_subject("purchase", "", "", "ลุงดำ พาณิชย์"), "S01", "ร้านลุงดำ", book=self.here)
        self.assertEqual(self.into(self.here, body)["payload"]["supplier"]["code"], "S01")
        self.assertNotEqual(((self.into(self.there, body).get("payload") or {}).get("supplier") or {}).get("code"), "S01")

    def test_an_answer_being_tried_out_is_taken_as_it_is(self):
        """开始前判定里人刚答的（还没存）就是在这本里答的，不核。"""
        body = self.ticket(said="file TK", code="", name="")
        subject = self.into(self.there, body)["needed"][0]["subject"]
        choices.remember(COMPANY["name"], "item", subject, "PN00090", FILE, book=self.here)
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

    def test_two_parties_of_the_same_name_or_another_tax_id_are_not_guessed(self):
        one, two = base.SUPPLIER, base.OWN_TAX
        cases = (("two of the name", [("S02", "ร้านลุงดำ", ""), ("S03", "ร้านลุงดำ", "")], ""), ("the name with another tax id", [("S02", "ร้านลุงดำ", two)], one))
        for case, rows, tax in cases:
            with self.subTest(case=case):
                self.masters(self.there, **{**THERE, "suppliers": [{"code": "S01", "name": "ร้านอื่น", "tax_id": ""}, *({"code": c, "name": n, "tax_id": t} for c, n, t in rows)]})
                body = self.ticket()
                body["party"].update(code_tax=tax, tax_id=tax)
                fields = E.pages(body)[0]["fields"]
                prepare.book_codes.settle_party(fields, "seller", facts.load(self.there))
                self.assertEqual(fields["party_code"], "")
        # 编码在这本里是税号不同的另一家：留着，由写账规则那一关说（D-139），不在这里换成别的
        self.masters(self.there, **{**THERE, "suppliers": [{"code": "S01", "name": "ร้านอื่น", "tax_id": two}, {"code": "S02", "name": "ร้านลุงดำ", "tax_id": ""}]})
        body["party"].update(code_tax=one, tax_id=one)
        fields = E.pages(body)[0]["fields"]
        prepare.book_codes.settle_party(fields, "seller", facts.load(self.there))
        self.assertEqual(fields["party_code"], "S01")

    def test_the_warehouse_goes_by_its_name_too(self):
        """仓码 02 在甲本是分店仓、在乙本是废品仓；分店仓在乙本是 03。乙本里找不到同名的出题，按乙本记住，甲本照旧；两边都是主仓的算同一个。"""
        self.assertEqual(self.into(self.there, self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "03")
        self.masters(self.there, **{**THERE, "warehouses": THERE["warehouses"][:2]})
        asked = self.into(self.there, self.ticket(loccod="02"))
        self.assertEqual((asked["hold"], asked["needed"][0]["label"], [row["code"] for row in asked["needed"][0]["options"]]),
                         (E.CHOICE + ":location", "สาขา", ["01", "02"]))
        question = asked["needed"][0]
        self.assertEqual((question["context"]["why"], question["context"]["scope"], question["context"]["ask"]), ("choice.why.warehouse_match", "book", "location"))
        with choices.assuming(COMPANY["name"], {question["kind"]: {question["subject"]: "02"}}):   # 开始前判定里刚答的
            self.assertEqual(self.into(self.there, self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "02")
        choices.remember(COMPANY["name"], question["kind"], question["subject"], "01", "สำนักงาน", book=self.there)
        self.assertEqual(self.into(self.there, self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "01")
        self.assertEqual(self.into(self.here, self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "02")
        self.assertIn("payload", self.into(self.there, self.ticket(loccod="01")))
        self.masters(self.here, **{**HERE, "settings": {"mainloc": "02"}})      # 甲本的主仓不是 01：不是主仓对主仓
        self.assertEqual(self.into(self.there, self.ticket(loccod="01"))["hold"], E.CHOICE + ":location")
        with mock.patch.object(facts, "load", lambda key, real=facts.load: real(key) if key == self.there else None):   # 甲本还没读回：核不了，照用
            self.assertIn("payload", self.into(self.there, self.ticket(loccod="01")))

    def test_the_department_goes_by_its_name_too(self):
        table = fake.STATE.db.table("ERP Department")
        table["D1"] = {"name": "D1", "company": COMPANY["name"], "department_name": "ขาย", "express_code": "01"}
        for rows, code in (([("01", "ขาย")], "01"), ([("01", "ผลิต"), ("02", "ขาย")], "02"), ([("01", "ผลิต")], None), ([], None)):
            with self.subTest(rows=rows):
                self.masters(self.there, **{**THERE, "departments": [{"code": one, "name": name} for one, name in rows]})
                result = self.into(self.there, {**self.ticket(), "department": "01"})
                if code or not rows:
                    self.assertEqual(result["payload"].get("depcod"), code)
                else:
                    self.assertEqual((result["hold"], result["needed"][0]["label"], result["needed"][0]["context"]["why"]),
                                     (E.CHOICE + ":department", "ขาย", "choice.why.department_match"))

    def test_the_printed_name_never_picks_another_item_than_the_one_attached(self):
        """审查：人选了 TK01，乙本没有它、却有一件就叫票面写法的「file TK」：出题，不写成那一件。没挂编码的 ERP 物料同样按它自己的名称核。"""
        rows = [{"code": "PN00090", "name": WRENCH, "kind": "stock"}, {"code": "PN00077", "name": "file TK", "kind": "stock"}]
        self.masters(self.there, **{**THERE, "products": rows})
        for code in ("PN00090", ""):
            with self.subTest(code=code):
                asked = self.into(self.there, self.ticket(said="file TK", code=code))
                self.assertEqual((asked["hold"], asked["needed"][0]["label"]), (ASK, FILE))
        self.masters(self.there, **THERE)
        self.assertEqual(self.into(self.there, self.ticket(said="file TK", code=""))["payload"]["items"][0]["code"], "PN00091")

    def test_a_new_item_keeps_its_own_pack_in_a_company_with_two_books(self):
        """二审：ERP 新物料还没编码、1 กล่อง = 12 อัน，人选「新建」：两本账套的公司同样按 24 个交（12-23 D-61），写哪一本都是。"""
        units = [{"code": "กล", "name": "กล่อง"}, {"code": "อน", "name": "อัน"}]
        for key, found in ((self.here, HERE), (self.there, THERE)):
            with self.subTest(key=key[:4]):
                self.masters(key, **{**found, "units": units, "facts": {"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}}})
                body = self.ticket(said="ของใหม่", name="ของใหม่", code="", code_base="อัน", code_qty="2", code_unit="กล่อง", unit="กล่อง", qty="2", factor="12",
                                   stock_pack={"unit": "อัน", "factor": "12"})
                for need in self.into(key, body).get("needed") or []:
                    choices.remember(COMPANY["name"], need["kind"], need["subject"], C.NEW, book=key)
                item = self.into(key, body)["payload"]["items"][0]
                self.assertEqual((item["unit"], item["qty"], item.get("factor")), ("อัน", "24", None))

    def test_a_line_kept_off_the_stock_keeps_the_printed_words(self):
        """挂着库存物料、人选了只记账：照票面品名写，记住的费用科目还对得上。"""
        fields = E.pages(self.ticket(said="ค่าของตามบิล", code="", stock=False))[0]["fields"]
        prepare.book_codes.settle_items(fields["items"], facts.load(self.there))
        self.assertEqual((fields["items"][0]["name"], fields["items"][0]["code"]), ("ค่าของตามบิล", ""))

    def test_the_question_keeps_the_printed_name_unless_that_names_another_item(self):
        """票面写法在这本里不是任何一件：题照票面品名出，在这本里答过的不因为换了名称再问。"""
        self.masters(self.there, **{**THERE, "products": THERE["products"][:1]})
        self.assertEqual(self.into(self.there, self.ticket(said="file TK"))["needed"][0]["label"], "file TK")

    def test_a_book_without_a_single_warehouse_stops_with_the_reason(self):
        self.masters(self.there, **{**THERE, "warehouses": []})
        self.assertEqual(self.into(self.there, self.ticket(loccod="02"))["hold"], E.WAREHOUSE_UNMAPPED)

    def test_names_are_compared_the_way_the_book_keeps_them(self):
        """账本写不下的字（×）、50 字以后的、只差空格标点的不算不同；库存品与非库存品分开找；带前缀的对方名是同一家。"""
        long = "ก" * 50
        for erp, here in (("แผ่น 2×4", "แผ่น 24"), (long + "ขขข", long), ("TK-01 A", "tk01a")):
            with self.subTest(erp=erp):
                self.masters(self.there, **{**THERE, "products": [{"code": "PN00090", "name": here, "kind": "stock"}]})
                self.assertEqual(self.into(self.there, self.ticket(name=erp, said="x"))["payload"]["items"][0]["code"], "PN00090")
        self.masters(self.there, **{**THERE, "products": [{"code": "PN00090", "name": WRENCH, "kind": "stock"}, {"code": "SV1", "name": FILE, "kind": "service"}]})
        self.assertEqual(self.into(self.there, self.ticket(said="x"))["hold"], ASK)
        self.masters(self.there, **{**THERE, "suppliers": [{"code": "S01", "name": "ลุงดำ", "prename": "ร้าน", "tax_id": ""}]})
        self.assertEqual(self.into(self.there, self.ticket())["payload"]["supplier"]["code"], "S01")

    def test_an_item_just_made_in_this_book_is_known_before_the_next_read(self):
        facts.add_new_masters(self.there, {"products": [{"code": "PN00099", "name": "ของใหม่", "kind": "stock"}]})
        self.assertEqual(self.into(self.there, self.ticket(name="ของใหม่", said="x"))["payload"]["items"][0]["code"], "PN00099")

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
        """只有一本的公司：编码照用，哪怕名称对不上（同以前）。"""
        self.there, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.assertEqual(self.prepare(self.ticket())["payload"]["items"][0]["code"], "PN00090")
        self.assertEqual(self.prepare(self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "02")
        body = self.ticket(said="file TK", code="", name="")
        choices.remember(COMPANY["name"], "item", self.prepare(body)["needed"][0]["subject"], "PN00090", FILE, book=self.there)
        self.assertEqual(self.prepare(body)["payload"]["items"][0]["code"], "PN00090")


class RealDocuments(Books, base.PushModule):
    """从存好的单据走到载荷：编码以外的那几样真的从 ERP 档带过去了（少带一样，上面的核对就等于没有）。"""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(choices, "_prune_per_document", lambda *a: None)   # 只管一张单的答案满了才清，替身没有日期函数
        patcher.start()
        self.addCleanup(patcher.stop)
        self.two_books()

    def test_a_saved_document_carries_what_the_check_needs(self):
        from pearnly_erp_portal.products import ticket_units

        products = fake.STATE.db.table("ERP Product")
        products["PRD-1"].update(barcode="885001", base_unit="กล่อง", express_stock=1)
        fake.STATE.db.table("ERP Supplier")["SUP-1"] = {"name": "SUP-1", "supplier_name": "ร้านลุงดำ", "express_code": "S01", "ledger": "express", "tax_id": ""}
        fake.STATE.db.table("ERP Customer")["CUS-1"] = {"name": "CUS-1", "customer_name": "ร้านป้าแดง", "express_code": "C01", "ledger": "express", "tax_id": ""}
        for direction, doctype, side, code in (("purchase", self.push.PURCHASE, "supplier", "S02"), ("sales", self.push.SALES, "customer", "C02")):
            with self.subTest(direction=direction), mock.patch.object(ticket_units, "default_unit", lambda: "ชิ้น"), \
                    mock.patch.object(self.push.stock_entry, "base_unit", lambda *a, **k: ("กล่อง", E.d("0.5"))):
                saved = base.Row(name="D-1", company=COMPANY["name"], supplier="SUP-1", customer="CUS-1", supplier_name="ใบเสร็จเขียนว่าดำ", buyer_name="ใบเสร็จเขียนว่าแดง",
                                 has_vat=1, doc_date="2026-10-20",
                                 lines=[base.Row(product="PRD-1", warehouse="WH-02", description="file TK", unit="ชิ้น", qty=10, line_total=200, vat_rate=7, item_type="goods")])
                body = E.document(ref="D-1@1", direction=direction, doc_date="2026-10-20", number="IV-1", company=COMPANY, party=self.push._party(doctype, saved),
                                  paid=False, has_vat=True, total=214, vat=14, lines=self.push._lines(doctype, saved))
                payload = self.into(self.there, body)["payload"]
                self.assertEqual((payload["items"][0]["code"], payload["items"][0]["loccod"], payload[side]["code"]), ("PN00091", "03", code))
                self.assertEqual((float(payload["items"][0]["qty"]), payload["items"][0]["unit"], payload["items"][0].get("factor")),
                                 (10, "ชิ้น", "0.5"))
                products["PRD-1"]["express_code"] = "PN00090"
        self.assertEqual({key: body["items"][0].get(key) for key in E.CODE_KEYS},
                         {"code_name": FILE, "code_barcode": "885001", "code_base": "กล่อง", "code_qty": "10", "code_unit": "ชิ้น"})
        self.assertEqual(E.CODE_KEYS, prepare.book_codes.KEYS)

    def test_an_answer_carried_to_the_document_keeps_the_name_that_was_picked(self):
        """收单上答过的对方转记到单据：名称照答的时候那一项，不换成单上的写法——换了就认不出是在哪本里答的。"""
        fields = {"seller_name": "ใบเสร็จเขียนว่าดำ", "seller_tax": base.SUPPLIER, "ticket_key": "PE-1", "direction": "purchase"}
        asked = C.party_document_subject({**fields, "ticket_key": "LI-1"}, "purchase")
        choices.remember(COMPANY["name"], "party", asked, "S01", "ร้านลุงดำ", book=self.here)
        with mock.patch.object(self.push, "_face", lambda *a: (COMPANY["name"], "purchase", fields, self.here)):
            self.assertTrue(self.push.carry_party_answer("LI-1", self.push.PURCHASE, "D-1"))
        kept = C.party_document_subject(fields, "purchase")
        self.assertEqual(choices.labels_of(COMPANY["name"], "party", [kept], self.here), {("party", kept): "ร้านลุงดำ"})

    def test_the_form_shows_the_party_that_was_picked_not_the_other_one_with_its_code(self):
        table = fake.STATE.db.table("ERP Supplier")
        for name, title in (("SUP-1", "ร้านอื่น"), ("SUP-2", "ร้านลุงดำ")):
            table[name] = {"name": name, "supplier_name": title, "express_code": "S01", "express_company": COMPANY["name"], "is_active": 1, "creation": name}
        fields = {"seller_name": "x", "seller_tax": "", "ticket_key": "LI-1"}
        from pearnly_erp_portal.express import operator

        subject = C.party_document_subject(fields, "purchase")
        with mock.patch.object(operator, "intake_payload", lambda doc: {}), mock.patch.object(self.push, "form_document", lambda *a: {}), \
                mock.patch.object(self.push, "enabled", lambda company: True), mock.patch.object(self.push.contracts, "checked", lambda face: {"direction": "purchase", "date": "2026-10-20"}), \
                mock.patch.object(self.push.contracts, "pages", lambda face: [{"fields": fields}]), \
                mock.patch("pearnly_erp_portal.express.book_match.answer_key", lambda *a, **k: self.here):
            for label, shown in (("ร้านลุงดำ", "SUP-2"), ("ร้านอื่น", "SUP-1"), ("", "")):
                choices.remember(COMPANY["name"], "party", subject, "S01", label, book=self.here)
                self.assertEqual(self.push.answered_party(base.Row(direction="purchase", company=COMPANY["name"])), shown)

    def test_the_receipts_of_a_day_carry_it_too(self):
        source = (base.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/express/pos_day.py").read_text(encoding="utf-8")
        self.assertIn('"code": code, **book_codes.own(product),', source)

    def test_the_answer_kept_for_a_line_is_the_code_of_the_book_it_goes_into(self):
        """LINE / 开始前卡选了 ERP 物料：记给账本那边的编码换成要写的那本里的；那本里没有的不记。"""
        from pearnly_erp_portal.express import book_match

        product = {"express_code": "PN00090", "product_name": FILE, "express_stock": 1}
        for key, name, code in ((self.here, FILE, "PN00090"), (self.there, FILE, "PN00091"), (self.there, "ไม่มี", "")):
            with self.subTest(code=code), mock.patch.object(book_match, "book_for", lambda *a, **k: {"key": key}), \
                    mock.patch.object(book_match, "data_of", lambda found: facts.load(found["key"])):
                self.assertEqual(prepare.book_codes.code_in(COMPANY["name"], "2026-10-20", {**product, "product_name": name}), code)


class Units(Books, base.PushModule):
    """甲本按打记、乙本按个记，乙本里没有「打」（12-30 D-276）：按 ERP 那件的换算退回票面 2 打以后，电脑认不出单位会按 1 写成 2 个。
    走真的写账准备，再用 CC 桌面版真的 `stock_units.resolve` 折算到写进账本的库存单位数量。"""

    TABLE = [{"code": "กล", "name": "กล่อง"}, {"code": "หล", "name": "โหล"}, {"code": "ชน", "name": "ชิ้น"}]
    UNIT = E.CHOICE + ":unit"

    def setUp(self):
        super().setUp()
        pruned = mock.patch.object(choices, "_prune_per_document", lambda *a, **k: None)
        pruned.start()
        self.addCleanup(pruned.stop)
        self.two_books()
        self.read()

    def read(self, unit="ชน", table=TABLE, **pack):
        """乙本：TK01 按 ``unit`` 记，``pack`` 是它的包装单位。"""
        self.there_rows = [{"code": "PN00090", "name": WRENCH, "kind": "stock", "unit": "กล"}, {"code": "PN00091", "name": FILE, "kind": "stock", "unit": unit, **pack}]
        self.masters(self.here, **{**HERE, "units": self.TABLE, "products": [{"code": "PN00090", "name": FILE, "kind": "stock", "unit": "หล"}]})
        self.masters(self.there, **{**THERE, "units": table, "products": self.there_rows})

    def dozen(self, direction="purchase", **line):
        """票面 2 打；ERP 那件按打记，换算率是 1。"""
        return self.ticket(direction, **{**dict(unit="โหล", qty="2", code_base="โหล", code_qty="2", code_unit="โหล"), **line})

    def pieces(self, payload):
        """这张载荷各行写进乙本的库存单位数量。"""
        import pathlib
        import sys
        import types

        with mock.patch.dict(sys.modules, {"dbf": mock.MagicMock(), "companion.dbf_schema": types.SimpleNamespace(unit_to_tqucod=lambda text: "")}), \
                mock.patch.object(sys, "path", [str(pathlib.Path(base.ROOT) / "companion/src"), *sys.path]):
            from companion import stock_units, unit_code

            table = [(row["code"], "", row["name"]) for row in self.TABLE]
            fields = {"QUCOD": "unit", "SQUCOD": "sale_unit", "SFACTOR": "sale_factor", "PQUCOD": "purchase_unit", "PFACTOR": "purchase_factor"}

            def master(_dir, code):
                row = next(row for row in self.there_rows if row["code"] == code)
                return {name: row.get(key) for name, key in fields.items()}

            with mock.patch.object(unit_code, "_unit_rows", lambda _dir: table), mock.patch.object(unit_code, "_accept", lambda _dir, code: code), \
                    mock.patch.object(stock_units, "_master", master), mock.patch.object(stock_units, "_typable", lambda *a: True):
                return [stock_units.resolve("", row["code"], row.get("unit_code") or row.get("unit"), row["qty"], row.get("factor"), printed=True).base_qty
                        for row in payload["items"]]

    def answer(self, asked, value):
        question, = asked["needed"]
        choices.remember(COMPANY["name"], question["kind"], question["subject"], value, "", book=self.there)

    def test_a_dozen_never_becomes_two_pieces_and_the_answer_makes_it_twenty_four(self):
        """不在 CC 对话里（网页、LINE、再写一次、每分钟巡检都是这一条）：停下出单位题；答过的按这本账套记住，下一张不再问，金额不变。"""
        from pearnly_erp_portal.products import ticket_units

        for direction in ("purchase", "sales"):
            for value, wanted in (("factor:12", 24), ("per:0.5", 4), ("ชน", 2)):
                with self.subTest(direction=direction, value=value):
                    fake.STATE.db.table(choices.CHOICE).clear()
                    asked = self.into(self.there, self.dozen(direction))
                    self.assertNotEqual(self.pieces(asked["payload"]) if "payload" in asked else None, [E.d(2)])   # 绝不写成 2 个
                    self.assertEqual(asked.get("hold"), self.UNIT)
                    question, = asked["needed"]
                    self.assertEqual([row["code"] for row in question["options"]], ["ชน", "per", "factor"])
                    self.assertEqual((question["context"]["why"], question["context"]["scope"]), ("choice.why.unit_existing", "book"))
                    self.answer(asked, value)
                    for _again in range(2):
                        payload = self.into(self.there, self.dozen(direction))["payload"]
                        self.assertEqual(self.pieces(payload), [E.d(wanted)])
                        item = payload["items"][0]
                        self.assertEqual((item["amount"], E.d(item["qty"]) * E.d(item["unit_price"])), ("200.00", E.d(200)))
                        self.assertFalse({"ask_unit", "code_base"} & set(item))
                        # 交单前那一步（`push._send`）不再按 ERP 那件记过的换算改一遍：那是甲本的「几打」
                        self.assertEqual(self.pieces(ticket_units.in_base_units(payload, {0: ("โหล", E.d(3))} if item.get("factor") else {})), [E.d(wanted)])
                    self.assertIn("payload", self.into(self.here, self.dozen(direction)))   # 甲本就按打记：不问

    def test_the_operator_and_the_receipts_of_a_day_are_asked_too(self):
        with mock.patch.object(prepare.conversation, "operating", lambda: True):
            self.assertEqual(self.into(self.there, self.dozen("sales"))["hold"], self.UNIT)
        # 收银日汇总的行不带换算前的数量、单位（`pos_day`）：行上的就是小票的
        self.assertEqual(self.into(self.there, self.dozen("sales", code_qty="", code_unit=""))["hold"], self.UNIT)
        # 票面没写、ERP 补成自己那件的单位（还没挂编码的物料）：交出去的是「2 打」，同样不能照数写
        self.assertEqual(self.into(self.there, self.dozen(code="", code_unit=""))["hold"], self.UNIT)

    def test_what_the_book_knows_is_not_asked(self):
        """票面没写单位、就是库存单位、是主档填了倍数的包装：不问。"""
        for case, pack, line, wanted in (("no unit", {}, {"unit": "", "code_unit": ""}, 2), ("stock unit", {}, {"unit": "ชิ้น", "code_unit": "ชิ้น"}, 2),
                                         ("pack", {"sale_unit": "หล", "sale_factor": "12"}, {}, 24)):
            with self.subTest(case=case):
                self.read(**pack)
                self.assertEqual(self.pieces(self.into(self.there, self.dozen("sales", **line))["payload"]), [E.d(wanted)])

    def test_a_pack_without_a_number_in_it_is_asked(self):
        """主档填了包装单位、倍数却是 0 或 1：电脑不当它是包装、按 1 写，所以要问。"""
        for factor in ("0", "1"):
            with self.subTest(factor=factor):
                fake.STATE.db.table(choices.CHOICE).clear()
                self.read(sale_unit="หล", sale_factor=factor)
                asked = self.into(self.there, self.dozen("sales"))
                self.assertEqual(asked["hold"], self.UNIT)
                self.assertEqual([row["code"] for row in asked["needed"][0]["options"]], ["ชน", "per", "factor"])   # 选了它照样按 1 写，不给选
                self.answer(asked, "หล")
                self.assertEqual(self.into(self.there, self.dozen("sales")).get("hold"), self.UNIT)   # 以前记下的也不用
                self.answer(asked, "factor:12")
                self.assertEqual(self.pieces(self.into(self.there, self.dozen("sales"))["payload"]), [E.d(24)])

    def test_a_unit_table_that_was_not_read_stops_the_document(self):
        """旧版 CC 桌面版没报单位表：出不了题，停下请更新，不照数写。"""
        for table in (None, []):
            with self.subTest(table=table):
                self.read(table=table)
                self.assertEqual(self.into(self.there, self.dozen())["hold"], E.MASTERS_UPDATE)

    def told(self, body, payload):
        """交单前那一步（`push._send`）：真的 `_told_lines`，ERP 那件按个记、收单时答过 1 แพ็ค = 6 个。"""
        ticket_units = self.push.ticket_units   # 每个用例重新载入 `push`：替身要换在它手里的那一份上

        def rows(doctype, **_k):
            if doctype == self.push.LINES[self.push.PURCHASE]:
                return [base.Row(product="PRD-1", unit=line["unit"]) for line in body["items"]]
            return [base.Row(name="PRD-1", base_unit="ชิ้น", unit="ชิ้น")] if doctype == "ERP Product" else []

        with mock.patch.object(frappe, "get_all", rows), mock.patch.object(self.push, "company_of", lambda *a: COMPANY["name"]), \
                mock.patch.object(ticket_units, "posted_factor", lambda *a: E.d(6)):
            return ticket_units.in_base_units(payload, self.push._told_lines(self.push.PURCHASE, "PUR-1", payload["items"]))

    def test_one_for_one_is_not_multiplied_by_the_number_told_for_the_other_item(self):
        """ERP 按个记、收单时答过 1 แพ็ค = 6 个；乙本这件按打记，答「1 แพ็ค = 1 โหล」：写 2 打，不是 12 打。"""
        self.read(unit="หล")
        body = self.dozen(unit="แพ็ค", qty="2", code_base="ชิ้น", code_qty="2", code_unit="แพ็ค", factor="6")
        for value, wanted in (("factor:1", 2), ("factor:3", 6), ("per:2", 1)):
            with self.subTest(value=value):
                fake.STATE.db.table(choices.CHOICE).clear()
                asked = self.into(self.there, body)
                self.assertEqual(asked.get("hold"), self.UNIT)
                self.answer(asked, value)
                payload = self.into(self.there, body)["payload"]
                self.assertEqual(self.pieces(self.told(body, payload)), [E.d(wanted)])

    def test_a_book_without_items_takes_the_printed_unit(self):
        """新开的一本，一件物料都没有：随单新建，按票面单位建，不停在「请更新」。"""
        self.masters(self.there, facts={"accounts": ACCOUNTS, "mapping": MAPPING, "catalog": {"isacc_candidates": [{"code": "ST01", "desc": "Stock", "fit": True}]}},
                     **{**THERE, "units": self.TABLE, "products": []})
        for direction in ("purchase", "sales"):
            with self.subTest(direction=direction):
                made = self.into(self.there, self.dozen(direction))
                self.assertIn("payload", made, made)
                item, = made["payload"]["items"]
                self.assertEqual((item["unit"], E.d(item["qty"]), item.get("factor"), item.get("code")), ("โหล", E.d(2), None, None))

    def test_a_printed_name_of_nothing_but_marks_is_asked_too(self):
        for said in (".", "-"):
            with self.subTest(said=said):
                fake.STATE.db.table(choices.CHOICE).clear()
                asked = self.into(self.there, self.dozen(said=said))
                self.assertEqual(asked.get("hold"), self.UNIT)
                self.answer(asked, "factor:12")
                self.assertEqual(self.pieces(self.into(self.there, self.dozen(said=said))["payload"]), [E.d(24)])

    def test_a_new_item_answered_where_the_name_exists_is_that_item(self):
        """这本里有两件同名，答「新建」：电脑照名写进已有那件，所以按那一件问单位，不照数写；票面单位连单位表都没有的也只问一题。"""
        self.read()
        self.there_rows.append({**self.there_rows[1], "code": "PN00092"})
        self.masters(self.there, **{**THERE, "units": self.TABLE, "products": self.there_rows})
        for unit in ("โหล", "แพ็ค"):
            with self.subTest(unit=unit):
                fake.STATE.db.table(choices.CHOICE).clear()
                body = self.dozen(unit=unit, code_unit=unit)
                asked = self.into(self.there, body)
                self.assertEqual(asked["hold"].split(",")[0], ASK)
                choices.remember(COMPANY["name"], "item", asked["needed"][0]["subject"], choice_rules.NEW, "", book=self.there)
                asked = self.into(self.there, body)
                self.assertEqual(asked.get("hold"), self.UNIT)
                self.answer(asked, "factor:12")
                item, = self.into(self.there, body)["payload"]["items"]
                self.assertEqual((item["factor"], item.get("unit_code")), ("12", None))
                self.assertEqual(self.pieces({"items": [{**item, "code": "PN00091"}]}), [E.d(24)])

    def test_the_unit_is_asked_of_the_namesake_the_desktop_writes_into(self):
        """同名两件、答「新建」：进货电脑取第一件，卖出取有存货的那件。"""
        for direction, base_unit in (("purchase", "ชิ้น"), ("sales", "กล่อง")):
            with self.subTest(direction=direction):
                fake.STATE.db.table(choices.CHOICE).clear()
                self.read()
                self.masters(self.there, **{**THERE, "units": self.TABLE, "products": [
                    self.there_rows[1], {**self.there_rows[1], "code": "PN00092", "unit": "กล", "balance": "5"}]})
                asked = self.into(self.there, self.dozen(direction))
                choices.remember(COMPANY["name"], "item", asked["needed"][0]["subject"], choice_rules.NEW, "", book=self.there)
                question, = self.into(self.there, self.dozen(direction))["needed"]
                self.assertEqual(question["options"][0]["name"], base_unit)

    def test_a_new_item_with_a_namesake_and_no_unit_table_stops(self):
        for table in (None, []):
            with self.subTest(table=table):
                fake.STATE.db.table(choices.CHOICE).clear()
                self.read(table=table)
                self.masters(self.there, **{**THERE, "units": table, "products": [*self.there_rows, {**self.there_rows[1], "code": "PN00092"}]})
                asked = self.into(self.there, self.dozen())
                choices.remember(COMPANY["name"], "item", asked["needed"][0]["subject"], choice_rules.NEW, "", book=self.there)
                self.assertEqual(self.into(self.there, self.dozen()).get("hold"), E.MASTERS_UPDATE)

    def test_an_item_that_is_not_stock_in_the_book_is_left_to_the_desktop(self):
        """乙本里同一个编码、同一个名称是非库存品：资料读全了，不能一直停在「请更新」；电脑按编码找库存品找不到，自己停下。"""
        self.read()
        self.masters(self.there, **{**THERE, "units": self.TABLE, "products": [{"code": "PN00090", "name": FILE, "kind": "non_stock", "unit": "ชน"}]})
        self.assertNotEqual(self.into(self.there, self.dozen()).get("hold"), E.MASTERS_UPDATE)

    def test_a_name_express_cannot_hold_keeps_the_answer_given_for_the_book(self):
        """品名里有账本写不下的字（×）、同名两件、答「新建」：按那件答的 1 แพ็ค = 3 โหล 不被 ERP 那件的 6 个顶掉。"""
        self.read(unit="หล")
        rows = [{**self.there_rows[1], "code": code, "name": "ท่อ 24"} for code in ("PN00091", "PN00092")]
        self.masters(self.there, **{**THERE, "units": self.TABLE, "products": rows})
        body = self.dozen(name="ท่อ 2×4", said="ท่อ 2×4", unit="แพ็ค", code_base="ชิ้น", code_unit="แพ็ค", factor="6")
        asked = self.into(self.there, body)
        choices.remember(COMPANY["name"], "item", asked["needed"][0]["subject"], choice_rules.NEW, "", book=self.there)
        self.answer(self.into(self.there, body), "factor:3")
        item, = self.told(body, self.into(self.there, body)["payload"])["items"]
        self.assertEqual(self.pieces({"items": [{**item, "code": "PN00091"}]}), [E.d(6)])

    def test_an_item_made_in_the_book_since_the_last_read_is_asked_about_too(self):
        self.there_rows = [{"code": "PN00090", "name": WRENCH, "kind": "stock", "unit": "กล"}]
        self.masters(self.there, **{**THERE, "units": self.TABLE, "products": self.there_rows})
        facts.add_new_masters(self.there, {"products": [{"code": "PN00099", "name": FILE, "kind": "stock", "unit": "ชน"}]})
        self.assertEqual(self.into(self.there, self.dozen())["hold"], self.UNIT)

    def test_the_item_is_picked_first_and_its_unit_is_asked_next(self):
        """这本里没有那件：先出「选择物料」，选了哪件再按那件问单位。"""
        self.read()
        body = self.dozen(name="ไม่มีในเล่มนี้", said="file TK")
        asked = self.into(self.there, body)
        self.assertEqual(asked["hold"], ASK)
        self.answer(asked, "PN00091")
        asked = self.into(self.there, body)
        self.assertEqual(asked["hold"], self.UNIT)
        self.answer(asked, "factor:12")
        self.assertEqual(self.pieces(self.into(self.there, body)["payload"]), [E.d(24)])

    def test_a_company_with_one_book_or_the_same_unit_in_both_is_asked_too(self):
        """用户 12-30：单位对不上又没有换算，任何入口都停下问，绝不照票面数写——只有一本账套的、两本单位相同的也一样；答过就不再问。"""
        self.masters(self.there, **{**THERE, "units": self.TABLE, "products": [{"code": "PN00091", "name": FILE, "kind": "stock", "unit": "หล"}]})
        body = self.dozen(unit="ลัง", code_unit="ลัง")
        question, = self.into(self.there, body)["needed"]
        choices.remember(COMPANY["name"], "unit", question["subject"], "factor:4", book=self.there)
        self.assertIn("payload", self.into(self.there, body))
        self.there, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read()
        self.assertEqual(self.prepare({**self.dozen(code="PN00091"), "number": "IV-2"})["hold"], E.CHOICE + ":unit")

    def test_the_card_asks_it_with_nobody_in_a_conversation_and_keeps_the_answer(self):
        """提交前弹窗、LINE 出题、开始前卡、代录预检都走 `precheck.collect` / `save`：不在 CC 对话里也出这一题，填的数记在这一本。"""
        base.ExpressWaiting.api(self)
        from pearnly_erp_portal.express import precheck

        def judged(given=None):
            return precheck.collect(self.push.PURCHASE, COMPANY["name"], lambda: {**self.dozen(), E.CONVERSATION_BOOK: self.there}, given)

        asked, = judged()["items"]
        self.assertEqual((asked["kind"], asked["value"], [row["code"] for row in asked["options"] if row.get("entry")]), ("unit", "", ["per", "factor"]))
        answers = [{"kind": "unit", "subject": asked["subject"], "value": "factor:12"}]
        self.assertEqual(precheck.save(COMPANY["name"], judged(precheck.given_of(answers)), answers), 1)
        self.assertEqual(judged()["items"], [])
        self.assertEqual(self.pieces(self.into(self.there, self.dozen())["payload"]), [E.d(24)])

    def test_the_question_on_the_document_takes_a_number(self):
        """单据页、待处理的「选一次」：填换算交「factor:12」，记在这一本名下；没填数的不收。"""
        api = base.ExpressWaiting.api(self)
        asked = self.into(self.there, self.dozen())
        question, = asked["needed"]
        row = base.Row({"name": "PUR-1", "company": COMPANY["name"], "ledger_state": "held", "ledger_job": None, "ledger_book": self.there, "ledger_docnum": "",
                        "ledger_reason": asked["hold"], "ledger_needed": __import__("json").dumps(asked["needed"]), "ledger_target": "express", "status": "submitted"})
        with mock.patch.object(api, "_document", lambda d, n, write=False: row), mock.patch.object(api.push, "enabled", lambda company: True), \
                mock.patch.object(api, "_party_blocked", lambda *a: []), mock.patch.object(api.push, "requeue_answered", lambda *a: True), \
                mock.patch.object(frappe.db, "commit", lambda: None, create=True):
            for value in ("factor", "factor:0", "XX", "ชน:3"):
                with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
                    api._record("Purchase Document", "PUR-1", [{"kind": "unit", "subject": question["subject"], "value": value}])
            self.assertTrue(api._record("Purchase Document", "PUR-1", [{"kind": "unit", "subject": question["subject"], "value": "factor:12"}]))
        self.assertEqual(choices.labels_of(COMPANY["name"], "unit", [question["subject"]], self.there), {("unit", question["subject"]): "1 โหล = 12 ชิ้น"})
        self.assertEqual(self.pieces(self.into(self.there, self.dozen())["payload"]), [E.d(24)])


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
        # 调拨两头换成了同一个仓：重新选，不列已占的那个；这本里一个仓都没有的停下
        self.masters(self.there, **{**THERE, "warehouses": THERE["warehouses"][:2]})
        body["lines"][0].update(code="PN00090", loccod="01")
        body.update({"loccod": "01", "to_loccod": "02"})
        question = f"{self.there}|location|02"
        choices.remember(COMPANY["name"], "location", question, "01", "", book=self.there)
        asked = self.stock.prepare(body, COMPANY, lambda *a: None)
        self.assertEqual([(need["subject"], [row["code"] for row in need["options"]], need["context"]["why"]) for need in asked["needed"]],
                         [(question, ["02"], "choice.why.warehouse_match")])
        choices.remember(COMPANY["name"], "location", question, "02", "", book=self.there)
        body["lines"][0].update(code="PN00090", loccod="01")
        body.update({"loccod": "01", "to_loccod": "02"})
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["to_loccod"], "02")
        self.masters(self.there, **{**THERE, "warehouses": []})
        self.assertEqual(self.stock.prepare({**body, "loccod": "01", "to_loccod": "02"}, COMPANY, lambda *a: None)["hold"], E.WAREHOUSE_UNMAPPED)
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
        choices.remember(COMPANY["name"], "item", subject, "PN00090", FILE, book=self.here)     # 在甲本选过的
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["hold"], ASK)
        with choices.assuming(COMPANY["name"], {"item": {subject: "PN00090"}}):   # 开始前判定里刚答的，不核
            self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["items"][0]["code"], "PN00090")
        choices.remember(COMPANY["name"], "item", subject, "PN00090", WRENCH, book=self.there)   # 在这本选的
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["items"][0]["code"], "PN00090")

    def test_a_new_item_and_a_unit_name_used_twice_are_not_written_as_they_stand(self):
        """答「新建」而这本里已有同名的：电脑写进已有那件；两个单位码同名：电脑取第一个，不是这件的包装。都停下。"""
        fake.STATE.db.table("ERP Product")["PRD-1"]["base_unit"] = "โหล"
        dozen, piece = {"code": "หล", "name": "โหล"}, {"code": "ชน", "name": "ชิ้น"}
        item = {"code": "PN00091", "name": FILE, "kind": "stock", "unit": "ชน"}
        pack = {**item, "sale_unit": "หล", "sale_factor": "12"}
        for case, table, rows, new, stops in (
                ("new, two of the name", [dozen, piece], [item, {**item, "code": "PN00092"}], True, True),
                ("new, none of the name", [dozen, piece], [{**item, "name": WRENCH}], True, False),
                ("name used twice, the other first", [{"code": "ห1", "name": "โหล"}, dozen, piece], [pack], False, True),
                ("name used twice, its own first", [dozen, {"code": "ห1", "name": "โหล"}, piece], [pack], False, False)):
            with self.subTest(case=case):
                fake.STATE.db.table(choices.CHOICE).clear()
                self.masters(self.there, **{**THERE, "units": table, "products": rows})

                def go():
                    return self.stock.prepare({"ref": "SE-1@1", "direction": "stock", "doctype": "OU", "date": "2026-10-20", "number": "IS-1", "remark": "", "loccod": "01",
                                               "lines": [{"code": "PN00090", "name": FILE, "qty": "2", "unit": "โหล", "loccod": "01", "product": "PRD-1", "factor": "1"}],
                                               E.CONVERSATION_BOOK: self.there}, COMPANY, lambda *a: None)
                result = go()
                if new and result.get("needed"):
                    choices.remember(COMPANY["name"], "item", result["needed"][0]["subject"], choice_rules.NEW, "", book=self.there)
                    result = go()
                self.assertEqual(result.get("failed"), "UNIT_CODE_NOT_FOUND" if stops else None, result)
                self.assertEqual("payload" in result, not stops, result)

    def test_a_quantity_the_book_cannot_place_is_not_written_as_it_stands(self):
        """甲本按打、乙本按个，ERP 的换算不用（D-276）：乙本的包装没填倍数、同名几件认不准，都停下，不写成 2 个。"""
        fake.STATE.db.table("ERP Product")["PRD-1"]["base_unit"] = "กล่อง"
        table = [{"code": "หล", "name": "โหล"}, {"code": "ชน", "name": "ชิ้น"}]
        item = {"code": "PN00091", "name": FILE, "kind": "stock", "unit": "ชน"}
        for case, rows in (("no number", [{**item, "sale_unit": "หล", "sale_factor": "0"}]), ("two of the name", [item, {**item, "code": "PN00092"}])):
            for unit, stops in (("โหล", True), ("ชิ้น", False)):
                with self.subTest(case=case, unit=unit):
                    self.masters(self.there, **{**THERE, "units": table, "products": rows})
                    body = {"ref": "SE-1@1", "direction": "stock", "doctype": "OU", "date": "2026-10-20", "number": "IS-1", "remark": "", "loccod": "01",
                            "lines": [{"code": "PN00090", "name": FILE, "qty": "2", "unit": unit, "loccod": "01", "product": "PRD-1", "factor": "12"}],
                            E.CONVERSATION_BOOK: self.there}
                    result = self.stock.prepare(body, COMPANY, lambda *a: None)
                    self.assertEqual(result.get("failed"), "UNIT_CODE_NOT_FOUND" if stops else None, result)
                    if not stops:
                        self.assertNotIn("ask_unit", result["payload"]["items"][0])


if __name__ == "__main__":
    unittest.main()
