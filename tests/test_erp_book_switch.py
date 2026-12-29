"""现用账套换了一本以后主档落库怎么认同一件（12-29 D-260，`express/book_switch.py`）。

元旦新年度那本自动换上来、同年改选另一本：编码相同、东西不同的，ERP 旧档不改写、只让出编码；同一件只是换了编码的，结存与历史接在原来那条上。
真的落库函数（`masters._products` 等）、真的账套资料文件与账套名单，库是替身（同 `test_erp_express_direct`）。
"""
import unittest
from unittest import mock

import test_erp_express_direct as base
from test_erp_express_direct import COMPANY, book, facts, fake, frappe

CO = COMPANY["name"]
FILE, WRENCH, SAW = "ตะไบทดสอบ TK01", "ประแจทดสอบ LV27A", "เลื่อยทดสอบ"
OTHER = r"S:\70EXP\TEST"


def item(code, name, unit="01", **more):
    return {"code": code, "name": name, "kind": "stock", "unit": unit, **more}


class Switch(base.MasterSync):
    locals().update({name: None for name in dir(base.MasterSync) if name.startswith("test_")})   # 只借它的备料

    def setUp(self):
        super().setUp()
        self.old, self.new = self.computer([book(), book(path=OTHER, uid="vsn:9/9")])
        fake.STATE.db.table("ERP Company")[CO] = {**COMPANY, "express_enabled": 1, "express_book": "T9"}
        self.table = self.goods()
        for doctype in ("ERP Customer", "ERP Warehouse", "ERP Department"):
            fake.STATE.controllers[doctype] = fake.STATE.controllers["ERP Supplier"]

    def read(self, key, products=(), **more):
        """这本账套重读回来一次（记下改过的名称，同 `masters._store`）。"""
        from pearnly_erp_portal.express import book_switch

        self.read_no = getattr(self, "read_no", 0) + 1
        data = {"products": list(products), "units": [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "กล่อง"}], "customers": [], "suppliers": [],
                "warehouses": [], "departments": [], "read_at": str(self.read_no), **more}
        book_switch.note_renames(facts.load(key), data)
        facts.save(key, data)
        return data

    def land(self, key, label="T9", company=CO):
        """这本是现用账套，落库一次。"""
        from pearnly_erp_portal.express import book_switch

        data = facts.load(key)
        row = fake.STATE.db.table("ERP Company")[company]
        landing = book_switch.Landing(row, label, key, data)
        for doctype, table, fields in (("ERP Customer", "customers", self.sync._customer_fields), ("ERP Supplier", "suppliers", self.sync._supplier_fields)):
            self.sync._parties(doctype, company, label, data[table], fields, "express", key, landing)
        self.sync._products(company, label, data, "express", key, landing)
        self.places, _count = self.sync._warehouses(company, label, data, "express", landing)
        self.sync._departments(company, label, data, "express", landing)
        row["express_book"] = label

    def by_name(self, doctype="ERP Product", title="product_name"):
        found = {}
        for row in fake.STATE.db.table(doctype).values():
            found.setdefault(row[title], []).append(row)
        self.assertEqual([name for name, rows in found.items() if len(rows) > 1], [], "同名的只有一条")
        return {name: rows[0] for name, rows in found.items()}

    def first(self):
        self.read(self.old, [item("PN00090", FILE, prices=["10"], barcode="885001"), item("PN00091", SAW)])
        self.land(self.old)
        return self.by_name()

    def test_the_new_year_book_takes_over_by_itself(self):
        """元旦：新年度那本自动成了现用账套，两本各自新增过物料，PN00090 是另一件。旧物料名称、单位、售价、条码都不动，让出编码、停用；新的另建。"""
        before = self.first()
        file = before[FILE]["name"]
        self.read(self.new, [item("PN00090", WRENCH, unit="02", prices=["99"], barcode="885002"), item("PN00091", SAW)])
        self.land(self.new, "T9-70")
        now = self.by_name()
        old, fresh = now[FILE], now[WRENCH]
        self.assertEqual((old["name"], old["base_unit"], old["unit_price"], old["barcode"], old["is_active"], old["express_code"]), (file, "ชิ้น", 10.0, "885001", 0, None))
        self.assertEqual((fresh["express_code"], fresh["base_unit"], fresh["unit_price"], fresh["is_active"]), ("PN00090", "กล่อง", 99.0, 1))
        self.assertEqual((now[SAW]["name"], now[SAW]["express_code"], now[SAW]["is_active"]), (before[SAW]["name"], "PN00091", 1))
        self.land(self.new, "T9-70")   # 再落一次什么都不变
        self.assertEqual(self.by_name(), now)

    def test_the_same_item_under_another_code_keeps_its_record(self):
        """同一件只是换了编码（TK01 在新本是 PN00091，正是旧本锯子的编码）：接在原来那条上，结存与历史还在；编码互换也一样。"""
        before = {name: row["name"] for name, row in self.first().items()}
        self.read(self.new, [item("PN00090", SAW), item("PN00091", FILE)])
        self.land(self.new)
        now = self.by_name()
        self.assertEqual({name: row["name"] for name, row in now.items()}, before)
        self.assertEqual([(now[name]["express_code"], now[name]["code"], now[name]["is_active"]) for name in (FILE, SAW)],
                         [("PN00091", "PN00091", 1), ("PN00090", "PN00090", 1)])
        self.read(self.new, [item("PN00095", FILE), item("PN00090", WRENCH)])   # 旧编码在新本里没有了、换成全新的编码，也接上
        fake.STATE.db.table("ERP Company")[CO]["express_book"] = "T9"
        self.land(self.old)
        self.land(self.new)
        now = self.by_name()
        self.assertEqual((now[FILE]["name"], now[FILE]["express_code"]), (before[FILE], "PN00095"))

    def test_another_stock_unit_or_two_of_the_name_is_not_joined(self):
        """名称相同但库存单位不同（结存的数含义不同）、新本里有两件同名：不接，另建。条码对得上的名称改了也接。"""
        before = self.first()
        for case, rows in (("unit", [item("PN00095", FILE, unit="02")]), ("two", [item("PN00095", FILE), item("PN00096", FILE)])):
            with self.subTest(case=case):
                self.table.clear()
                self.first()
                self.read(self.new, [item("PN00090", WRENCH), *rows])
                self.land(self.new)
                kept = [row for row in self.table.values() if row["product_name"] == FILE and row.get("express_claimed_from")]
                self.assertEqual([(row["express_code"], row["express_claimed_from"], row["is_active"]) for row in kept], [(None, "away:" + self.old, 0)])
        self.table.clear()
        before = self.first()
        self.read(self.new, [item("PN00090", WRENCH), item("PN00095", "ตะไบ (ใหม่)", barcode="885001")])
        self.land(self.new)
        self.assertEqual(self.by_name()["ตะไบ (ใหม่)"]["name"], before[FILE]["name"])

    def test_choosing_the_other_book_and_back_again(self):
        """同年改选另一本，再改回来：每一件都回到自己那条，不越建越多。"""
        before = {name: row["name"] for name, row in self.first().items()}
        self.read(self.new, [item("PN00090", WRENCH)])
        for _round in range(2):
            self.land(self.new)
            self.land(self.old)
        now = self.by_name()
        self.assertEqual({name: now[name]["name"] for name in before}, before)
        self.assertEqual([(now[name]["express_code"], now[name]["is_active"]) for name in (FILE, SAW, WRENCH)], [("PN00090", 1), ("PN00091", 1), (None, 0)])

    def test_a_whole_copy_with_items_added_on_both_sides(self):
        """新年度整本复制、之后两边各自新增：复制来的照旧是同一条，只有各自新增、撞了编码的那件分开。"""
        before = self.first()
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW), item("PN00092", "ของเก่าเพิ่ม")])
        self.land(self.old)
        self.read(self.new, [item("PN00090", FILE), item("PN00091", SAW), item("PN00092", "ของใหม่เพิ่ม")])
        self.land(self.new)
        now = self.by_name()
        self.assertEqual([now[name]["name"] for name in (FILE, SAW)], [before[name]["name"] for name in (FILE, SAW)])
        self.assertEqual([(now[name]["express_code"], now[name]["is_active"]) for name in ("ของเก่าเพิ่ม", "ของใหม่เพิ่ม")], [(None, 0), ("PN00092", 1)])

    def test_a_rename_inside_the_current_book_is_still_a_rename(self):
        """两本都有这件，在现用那本里改了名：照旧更新原来那条，哪怕别的那本还叫旧名称；读了两次才落库的也认得。"""
        before = self.first()
        self.read(self.new, [item("PN00090", FILE), item("PN00091", SAW)])
        self.read(self.old, [item("PN00090", "ชื่อใหม่ 1"), item("PN00091", SAW)])
        data = self.read(self.old, [item("PN00090", "ชื่อใหม่ 2"), item("PN00091", SAW)])
        self.assertEqual(data["names_before"], {"products": {"PN00090": [FILE, "ชื่อใหม่ 1"]}})
        self.land(self.old)
        now = self.by_name()
        self.assertEqual((now["ชื่อใหม่ 2"]["name"], len(now)), (before[FILE]["name"], 2))
        for number in range(3, 9):   # 改了很多次才落一次：最早那个名称（ERP 上还是它）一直留着
            self.read(self.old, [item("PN00090", f"ชื่อใหม่ {number}"), item("PN00091", SAW)])
        kept = facts.load(self.old)["names_before"]["products"]["PN00090"]
        self.assertEqual((kept[0], kept[-1], len(kept)), (FILE, "ชื่อใหม่ 7", 5))
        self.land(self.old)
        self.assertEqual(self.by_name()["ชื่อใหม่ 8"]["name"], before[FILE]["name"])
        self.land(self.new)          # 换到另一本：那本里还叫原来的名称，是同一件，不拆
        self.land(self.old)
        self.assertEqual((self.by_name()["ชื่อใหม่ 8"]["name"], len(self.table)), (before[FILE]["name"], 2))

    def test_a_code_hung_on_a_record_with_another_name_is_not_split(self):
        """审查：编码挂上 ERP 档的那一刻两边名称本来就可以不同（回执挂码、人选的对方、主仓）。没换账套，下一次同步照编码更新原来那条。"""
        self.first()
        self.read(self.new, [item("PN00090", WRENCH)])
        for mark in ("", self.old):
            with self.subTest(mark=mark):
                for doctype in ("ERP Customer", "ERP Warehouse", "ERP Department"):
                    fake.STATE.db.table(doctype).clear()
                self.table["MINE"] = {"name": "MINE", "product_name": "ลวดเชื่อม ERP", "express_code": "PN00200", "express_company": CO, "is_active": 1, "ledger": "express",
                                      "express_claimed_from": mark}
                fake.STATE.db.table("ERP Customer")["CUS-1"] = {"name": "CUS-1", "customer_name": "สมชาย (ERP)", "express_code": "C9", "express_company": CO, "is_active": 1,
                                                                "ledger": "express", "express_claimed_from": mark}
                fake.STATE.db.table("ERP Warehouse")["WH-1"] = {"name": "WH-1", "warehouse_name": "คลังเริ่มต้น", "express_code": "01", "company": CO, "is_active": 1}
                self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW), item("PN00200", "ลวดเชื่อม 2.6")],
                          customers=[{"code": "C9", "name": "ร้านสมชาย", "tax_id": "", "branch": "00000"}], warehouses=[{"code": "01", "name": "คลังหลัก"}])
                self.land(self.old)
                self.assertEqual((self.table["MINE"]["product_name"], self.table["MINE"]["express_code"], self.table["MINE"]["is_active"]), ("ลวดเชื่อม 2.6", "PN00200", 1))
                for doctype, name, title, wanted in (("ERP Customer", "CUS-1", "customer_name", "ร้านสมชาย"), ("ERP Warehouse", "WH-1", "warehouse_name", "คลังหลัก")):
                    rows = fake.STATE.db.table(doctype)
                    self.assertEqual((list(rows), rows[name][title], rows[name]["is_active"]), ([name], wanted, 1))
                del self.table["MINE"]
        # 换了现用账套、编码又正是新的这本刚挂上的：也不拆
        self.table["MINE"] = {"name": "MINE", "product_name": "ลวดเชื่อม ERP", "express_code": "PN00200", "express_company": CO, "is_active": 1, "ledger": "express",
                              "express_claimed_from": self.new}
        self.read(self.new, [item("PN00090", WRENCH), item("PN00200", "ลวดเชื่อม 2.6")])
        self.land(self.new, "T9-70")
        self.assertEqual((self.table["MINE"]["product_name"], self.table["MINE"]["is_active"]), ("ลวดเชื่อม 2.6", 1))

    def test_two_rows_of_one_code_in_the_book_do_not_swing_back_and_forth(self):
        """审查：账套里两行同码（真有这种数据），落库认第一行；判是不是同一件也认第一行，再同步什么都不变。"""
        from pearnly_erp_portal.express import book_switch

        places = [{"code": "01", "name": "หนึ่ง"}, {"code": "01", "name": "สอง"}]
        self.read(self.new, [item("PN00090", FILE)], warehouses=places[:1], departments=places[:1])   # 另一本说得出第一行的名称：认成第二行就会判成别的那本的
        self.assertEqual(book_switch._names({"warehouses": places}, "warehouses"), {"01": "หนึ่ง"})
        self.read(self.old, [item("PN00090", FILE), item("PN00090", SAW)], warehouses=places, departments=places)
        self.land(self.old)
        tables = ("ERP Product", "ERP Warehouse", "ERP Department")
        before = [{name: dict(row) for name, row in fake.STATE.db.table(doctype).items()} for doctype in tables]
        for _round in range(3):
            self.read(self.old, [item("PN00090", FILE), item("PN00090", SAW)], warehouses=places, departments=places)
            self.land(self.old)
        self.assertEqual([{name: dict(row) for name, row in fake.STATE.db.table(doctype).items()} for doctype in tables], before)

    def test_what_gave_its_code_away_is_used_again_for_its_own_book(self):
        """现用的是新本，票写进旧本、认到 TK01：接着用让出编码的那件，不另建；记号换回认领来的。"""
        before = self.first()
        self.read(self.new, [item("PN00090", WRENCH)])
        self.land(self.new)
        values = {"product_name": FILE, "express_code": "PN00090", "express_company": CO, "ledger": "express", "is_active": 1}
        self.assertEqual(self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, values, "PN00090"), before[FILE]["name"])
        kept = self.table[before[FILE]["name"]]
        self.assertEqual((kept["is_active"], kept["express_claimed_from"], len(self.table)), (1, self.old, 3))

    def test_departments_and_warehouses_do_not_pile_up_going_back_and_forth(self):
        rows = lambda *names: [{"code": f"0{n}", "name": name} for n, name in enumerate(names, start=1)]  # noqa: E731
        self.read(self.old, warehouses=rows("ก", "ข"), departments=rows("ก", "ข"))
        self.read(self.new, warehouses=rows("ค", "ก"), departments=rows("ค", "ก"))
        for _round in range(3):
            self.land(self.old)
            self.land(self.new)
        for doctype, title in (("ERP Warehouse", "warehouse_name"), ("ERP Department", "department_name")):
            self.assertEqual(sorted(self.by_name(doctype, title)), ["ก", "ข", "ค"])

    def test_the_same_code_and_name_in_another_stock_unit_is_another_item(self):
        """编码、名称都一样，甲本按个、乙本按箱：结存与均价的单位变了，不接着用；来回换不越建越多。同一本里自己改了库存单位的照旧更新原来那条。"""
        before = self.first()
        self.read(self.new, [item("PN00090", FILE, unit="02"), item("PN00091", SAW)])
        for _round in range(2):
            self.land(self.new)
            kept = self.table[before[FILE]["name"]]
            self.assertEqual((kept["base_unit"], kept["express_code"], kept["is_active"]), ("ชิ้น", None, 0))
            self.assertEqual([row["base_unit"] for row in self.table.values() if row.get("express_code") == "PN00090"], ["กล่อง"])
            self.land(self.old)
            kept = self.table[before[FILE]["name"]]
            self.assertEqual((kept["base_unit"], kept["express_code"], kept["is_active"], len(self.table)), ("ชิ้น", "PN00090", 1, 3))
        self.table.clear()
        self.read(self.new, [item("PN00090", FILE), item("PN00091", SAW)])
        before = self.first()
        self.read(self.old, [item("PN00090", FILE, unit="02"), item("PN00091", SAW)])
        self.land(self.old)
        self.assertEqual((self.table[before[FILE]["name"]]["base_unit"], len(self.table)), ("กล่อง", 2))

    def test_a_barcode_on_two_items_of_the_book_joins_neither(self):
        before = self.first()
        self.read(self.new, [item("PN00090", WRENCH), item("PN00094", "ของอื่น", barcode="885001"), item("PN00095", FILE, barcode="885001")])
        self.land(self.new)
        now = self.by_name()
        self.assertEqual((now[FILE]["name"], now[FILE]["express_code"]), (before[FILE]["name"], "PN00095"))

    def test_a_company_with_one_book_goes_by_the_code_as_before(self):
        self.old, = self.computer([book()])
        before = self.first()
        facts.save(self.old, {**facts.load(self.old), "products": [item("PN00090", WRENCH), item("PN00091", SAW)]})   # 没记下改名（升级前读的）
        self.land(self.old)
        self.assertEqual(self.by_name()[WRENCH]["name"], before[FILE]["name"])

    def test_the_old_book_already_gone_from_the_list_still_counts(self):
        """旧年度那本已经从名单里撤了，只剩新的一本：按上次落的账套名认出换过。"""
        before = self.first()
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read(self.new, [item("PN00090", WRENCH)])
        self.land(self.new, "T9-70")
        now = self.by_name()
        self.assertEqual((now[FILE]["name"], now[FILE]["express_code"], now[FILE]["express_claimed_from"]), (before[FILE]["name"], None, "away:-"))

    def test_parties_without_a_tax_id_warehouses_and_departments_follow_the_same_rule(self):
        tax = base.SUPPLIER
        party = lambda code, name, tax="": {"code": code, "name": name, "tax_id": tax, "branch": "00000"}  # noqa: E731
        places = lambda *rows: [{"code": code, "name": name} for code, name in rows]  # noqa: E731
        self.read(self.old, customers=[party("C1", "ป้าแดง"), party("C2", "ลุงดำ"), party("C3", "ภาษี", tax)], settings={"mainloc": "01"},
                  warehouses=places(("01", "คลังหลัก"), ("02", "สาขา"), ("03", "ของเสีย")), departments=places(("01", "ขาย"), ("02", "ผลิต"), ("05", "คลัง")))
        self.land(self.old)
        names = {"ERP Customer": "customer_name", "ERP Warehouse": "warehouse_name", "ERP Department": "department_name"}
        before = {doctype: {name: row["name"] for name, row in self.by_name(doctype, title).items()} for doctype, title in names.items()}
        self.read(self.new, customers=[party("C1", "คนอื่น"), party("C2", "ป้าแดง"), party("C3", "ภาษี (ใหม่)", tax)], settings={"mainloc": "01"},
                  warehouses=places(("01", "สำนักงาน"), ("02", "ของเสีย"), ("04", "ใหม่")), departments=places(("01", "ผลิต"), ("02", "บัญชี"), ("06", "คลัง")))
        self.land(self.new)
        now = {doctype: self.by_name(doctype, title) for doctype, title in names.items()}
        customers = now["ERP Customer"]
        self.assertEqual([(customers[name]["name"], customers[name]["express_code"], customers[name]["is_active"]) for name in ("ป้าแดง", "ลุงดำ", "ภาษี (ใหม่)")],
                         [(before["ERP Customer"]["ป้าแดง"], "C2", 1), (before["ERP Customer"]["ลุงดำ"], "C2", 0), (before["ERP Customer"]["ภาษี"], "C3", 1)])
        self.assertEqual((customers["คนอื่น"]["express_code"], customers["คนอื่น"]["is_active"]), ("C1", 1))
        warehouses = now["ERP Warehouse"]
        self.assertEqual((warehouses["สำนักงาน"]["name"], warehouses["ของเสีย"]["name"], warehouses["สาขา"]["name"]),
                         (before["ERP Warehouse"]["คลังหลัก"], before["ERP Warehouse"]["ของเสีย"], before["ERP Warehouse"]["สาขา"]))
        self.assertEqual([(warehouses[name]["express_code"], warehouses[name]["is_active"]) for name in ("สำนักงาน", "ของเสีย", "สาขา", "ใหม่")],
                         [("01", 1), ("02", 1), (None, 0), ("04", 1)])
        self.assertEqual(self.places, {"01": warehouses["สำนักงาน"]["name"], "02": warehouses["ของเสีย"]["name"], "04": warehouses["ใหม่"]["name"]})
        departments = now["ERP Department"]
        self.assertEqual([(departments[name]["name"] == before["ERP Department"].get(name), departments[name]["express_code"], departments[name]["is_active"])
                          for name in ("ผลิต", "บัญชี", "ขาย", "คลัง")], [(True, "01", 1), (False, "02", 1), (True, None, 0), (True, "06", 1)])
        self.assertEqual(len({row["department_code"] for row in departments.values()}), 4)

    def test_what_gave_its_code_away_is_counted_down_to_nothing(self):
        """结存：让出编码的那件同「Express 里没有了」一样对齐成 0，新的那件从自己的数量开始，不接旧物料的数量与均价。"""
        self.first()
        self.read(self.new, [item("PN00090", WRENCH)])
        self.land(self.new)
        now, moves = self.by_name(), []
        self.sync.stock.BALANCE = "ERP Stock Balance"
        self.sync.stock.apply_movement = lambda **given: moves.append((given["product"], given["qty"]))
        self.sync.stock_contracts.ADJUST = "adjust"
        fake.STATE.db.table("ERP Stock Balance").update({"B1": {"name": "B1", "product": now[FILE]["name"], "warehouse": "WH-1", "qty_on_hand": 7},
                                                         "B2": {"name": "B2", "product": "LOCAL", "warehouse": "WH-1", "qty_on_hand": 5}})
        self.table["LOCAL"] = {"name": "LOCAL", "product_name": "ของในร้าน", "express_company": CO, "is_active": 1}
        # 人手工停用的、从别的那本认领来的物料不是让出编码的，不动；让出编码而停用的仓里，账本来的结存清掉，本地物料的不动
        self.table["CLAIMED"] = {"name": "CLAIMED", "product_name": "ของอีกเล่ม", "express_company": CO, "is_active": 0, "express_claimed_from": self.old}
        balances = fake.STATE.db.table("ERP Stock Balance")
        balances["B3"] = {"name": "B3", "product": "CLAIMED", "warehouse": "WH-1", "qty_on_hand": 4}
        balances["B4"] = {"name": "B4", "product": now[WRENCH]["name"], "warehouse": "WH-OLD", "qty_on_hand": 6}
        balances["B5"] = {"name": "B5", "product": "LOCAL", "warehouse": "WH-OLD", "qty_on_hand": 9}
        fake.STATE.db.table("ERP Warehouse").update({"WH-OLD": {"name": "WH-OLD", "company": CO, "is_active": 0, "express_book": "T9", "warehouse_name": "เก่า"},
                                                     "WH-1": {"name": "WH-1", "company": CO, "is_active": 1, "express_book": "T9", "express_code": "01", "warehouse_name": "1"}})
        from pearnly_erp_portal.express import book_switch

        landing = book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.new, facts.load(self.new))
        with mock.patch.object(self.sync, "_pending", lambda *a: {}):
            self.assertEqual(self.sync._left_places(CO, {"01": "WH-1"}, book_switch.Landing()), [])
            self.sync._stock(CO, {"01": "WH-1"}, [{"code": "PN00090", "loccod": "01", "qty": "3"}], None, self.sync._left_places(CO, {"01": "WH-1"}, landing))
        self.assertEqual(sorted(moves), sorted([(now[FILE]["name"], -7.0), (now[WRENCH]["name"], 3.0), (now[WRENCH]["name"], -6.0)]))


if __name__ == "__main__":
    unittest.main()
