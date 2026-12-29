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

    def test_which_remembered_parties_count(self):
        """税号就是归类键上那个的，名称不同也算；供应商的答案只和供应商表比；这本里那一行没有名称的比不出来，算。"""
        tax, data = base.SUPPLIER, {"customers": [{"code": "S01", "name": "ก"}], "suppliers": [{"code": "S01", "name": "ข", "tax_id": base.SUPPLIER}, {"code": "S02", "name": ""},
                                                                                                {"code": "S03", "name": "ค"}], "products": []}
        for subject, value, label, kept in ((f"purchase|{tax}|00000|x", "S01", "ก", True), ("purchase|name:x|00000|x", "S01", "ก", False),
                                            ("sales|name:x|00000|x", "S01", "ก", True), ("purchase|name:x|00000|x", "S02", "ก", True), ("purchase|name:x|00000|x", "S03", "ก", False)):
            with self.subTest(subject=subject, value=value):
                found = prepare.book_codes.remembered(COMPANY["name"], {"party": {subject: value}}, {("party", subject): label}, data)
                self.assertEqual(subject in found["party"], kept)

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
        choices.remember(COMPANY["name"], question["kind"], question["subject"], "01", "สำนักงาน")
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
                    choices.remember(COMPANY["name"], need["kind"], need["subject"], C.NEW)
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
        """只有一本的公司：编码照用，哪怕名称对不上（同以前），记住的答案也不核。"""
        self.there, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.assertEqual(self.prepare(self.ticket())["payload"]["items"][0]["code"], "PN00090")
        self.assertEqual(self.prepare(self.ticket(loccod="02"))["payload"]["items"][0]["loccod"], "02")
        body = self.ticket(said="file TK", code="", name="")
        choices.remember(COMPANY["name"], "item", self.prepare(body)["needed"][0]["subject"], "PN00090", FILE)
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
        choices.remember(COMPANY["name"], "party", asked, "S01", "ร้านลุงดำ")
        with mock.patch.object(self.push, "_face", lambda *a: (COMPANY["name"], "purchase", fields)):
            self.assertTrue(self.push.carry_party_answer("LI-1", self.push.PURCHASE, "D-1"))
        kept = C.party_document_subject(fields, "purchase")
        self.assertEqual(choices.labels_of(COMPANY["name"], "party", [kept]), {("party", kept): "ร้านลุงดำ"})

    def test_the_form_shows_the_party_that_was_picked_not_the_other_one_with_its_code(self):
        table = fake.STATE.db.table("ERP Supplier")
        for name, title in (("SUP-1", "ร้านอื่น"), ("SUP-2", "ร้านลุงดำ")):
            table[name] = {"name": name, "supplier_name": title, "express_code": "S01", "express_company": COMPANY["name"], "is_active": 1, "creation": name}
        fields = {"seller_name": "x", "seller_tax": "", "ticket_key": "LI-1"}
        from pearnly_erp_portal.express import operator

        subject = C.party_document_subject(fields, "purchase")
        with mock.patch.object(operator, "intake_payload", lambda doc: {}), mock.patch.object(self.push, "form_document", lambda *a: {}), \
                mock.patch.object(self.push, "enabled", lambda company: True), mock.patch.object(self.push.contracts, "checked", lambda face: {"direction": "purchase"}), \
                mock.patch.object(self.push.contracts, "pages", lambda face: [{"fields": fields}]):
            for label, shown in (("ร้านลุงดำ", "SUP-2"), ("ร้านอื่น", "SUP-1"), ("", "")):
                choices.remember(COMPANY["name"], "party", subject, "S01", label)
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
        choices.remember(COMPANY["name"], "location", question, "01", "")
        asked = self.stock.prepare(body, COMPANY, lambda *a: None)
        self.assertEqual([(need["subject"], [row["code"] for row in need["options"]], need["context"]["why"]) for need in asked["needed"]],
                         [(question, ["02"], "choice.why.warehouse_match")])
        choices.remember(COMPANY["name"], "location", question, "02", "")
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
        choices.remember(COMPANY["name"], "item", subject, "PN00090", FILE)     # 在甲本选过的
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["hold"], ASK)
        with choices.assuming(COMPANY["name"], {"item": {subject: "PN00090"}}):   # 开始前判定里刚答的，不核
            self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["items"][0]["code"], "PN00090")
        choices.remember(COMPANY["name"], "item", subject, "PN00090", WRENCH)   # 在这本选的
        self.assertEqual(self.stock.prepare(body, COMPANY, lambda *a: None)["payload"]["items"][0]["code"], "PN00090")


if __name__ == "__main__":
    unittest.main()
