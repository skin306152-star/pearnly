"""现用账套换了一本以后主档落库怎么认同一件（12-29 D-260，`express/book_switch.py`）。

元旦新年度那本自动换上来、同年改选另一本：编码相同、东西不同的，ERP 旧档不改写、只让出编码；同一件只是换了编码的，结存与历史接在原来那条上。
真的落库函数（`masters._products` 等）、真的账套资料文件与账套名单，库是替身（同 `test_erp_express_direct`）。
"""
import random
import shutil
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import test_erp_express_direct as base
from test_erp_express_direct import COMPANY, book, facts, fake, frappe

CO = COMPANY["name"]
FILE, WRENCH, SAW = "ตะไบทดสอบ TK01", "ประแจทดสอบ LV27A", "เลื่อยทดสอบ"
OTHER, THIRD = r"S:\70EXP\TEST", r"S:\71EXP\THIRD"


def item(code, name, unit="01", **more):
    return {"code": code, "name": name, "kind": "stock", "unit": unit, **more}


class Switch(base.MasterSync):
    locals().update({name: None for name in dir(base.MasterSync) if name.startswith("test_")})   # 只借它的备料

    def setUp(self):
        super().setUp()
        self.old, self.new = self.computer([book(), book(path=OTHER, uid="vsn:9/9")])
        fake.STATE.db.table("ERP Company")[CO] = {**COMPANY, "express_enabled": 1, "express_book": "T9"}
        self.table = self.goods()
        self.records = self.sync.book_records
        plain = frappe.get_all

        def as_frappe(doctype, *given, **more):
            """真框架没写排序时按最近修改的在前；替身是最早建的在前，先后写漏了看不出来（12-29 审查）。"""
            rows = plain(doctype, *given, **more)
            return rows if more.get("order_by") else rows[::-1]

        self.enterContext(mock.patch.object(frappe, "get_all", as_frappe))
        for doctype in ("ERP Customer", "ERP Warehouse", "ERP Department", "DefaultValue"):
            fake.STATE.controllers[doctype] = fake.STATE.controllers["ERP Supplier"]

    def read(self, key, products=(), **more):
        """电脑把这本账套重读回来一次：走真的 `masters._store`。"""
        self.read_no = getattr(self, "read_no", 0) + 1
        data = {"products": list(products), "units": [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "กล่อง"}], "customers": [], "suppliers": [],
                "warehouses": [], "departments": [], **more}
        return self.read_back(key, data, request=f"R{self.read_no}")

    def land(self, key, label="T9", company=CO, stale=False, **more):
        """这本是现用账套，落库一次：走真的 `masters.apply`；库存那一步记下收到的仓库与旧仓（``self.moving`` 开着时照真的跑）。"""
        real = self.sync._stock

        def stock(company, warehouses, rows, differences=None, left=(), landing=None):
            self.places, self.left, self.stock_book = warehouses, left, landing.book_key
            return real(company, warehouses, rows, differences, left, landing) if getattr(self, "moving", False) else 0

        till = types.SimpleNamespace(terminals=types.SimpleNamespace(attach_main=lambda company: []))
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.cashier": till}), mock.patch.object(self.sync, "_stock", stock), mock.patch.object(self.sync, "_profile", lambda *a: {}), \
                mock.patch.object(self.sync, "_pending", lambda *a: {}), \
                mock.patch.object(self.sync.push, "requeue_unmapped", lambda company: 0, create=True):
            return self.sync.apply(company, label, facts.load(key), stale=stale, book_key=key, **more)

    def apply_with_stock(self, key, label, stale=False):
        """同 :meth:`land`，只是没写进账本的单由用例自己给（`_pending` 不在这里替）。"""
        real = self.sync._stock

        def stock(company, warehouses, rows, differences=None, left=(), landing=None):
            self.places = warehouses
            return real(company, warehouses, rows, differences, left, landing)

        till = types.SimpleNamespace(terminals=types.SimpleNamespace(attach_main=lambda company: []))
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.cashier": till}), mock.patch.object(self.sync, "_stock", stock), \
                mock.patch.object(self.sync, "_profile", lambda *a: {}), \
                mock.patch.object(self.sync.push, "requeue_unmapped", lambda company: 0, create=True):
            self.sync.apply(CO, label, facts.load(key), stale=stale, book_key=key)

    def land_cut(self, key, label="T10"):
        """落到库存记完、公司那几栏还没写时断掉。"""
        with mock.patch.object(self.sync, "_differences_json", side_effect=RuntimeError):
            self.land(key, label)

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
                self.assertEqual([(row["express_code"], row["express_claimed_from"], row["is_active"]) for row in kept], [(None, f"away:{self.old}|PN00090", 0)])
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

    def test_the_first_of_two_warehouse_rows_decides_who_keeps_the_code(self):
        """ERP 的仓库、部门叫另一本里 01 的现名，那本以前也叫过这本第一行的名称：同一个，不让出编码。认成第二行就会让出去、再建一个。"""
        both = [{"code": "01", "name": "หนึ่ง"}, {"code": "01", "name": "สอง"}]
        self.read(self.new, warehouses=both[:1], departments=both[:1])
        renamed = [{"code": "01", "name": "ชื่อใหม่"}]
        self.read(self.new, warehouses=renamed, departments=renamed)
        self.land(self.new)
        self.read(self.old, warehouses=both, departments=both)
        self.land(self.old)
        for doctype, title in (("ERP Warehouse", "warehouse_name"), ("ERP Department", "department_name")):
            self.assertEqual([(row[title], row["express_code"], row["is_active"]) for row in fake.STATE.db.table(doctype).values()], [("หนึ่ง", "01", 1)])

    def test_what_gave_its_code_away_is_used_again_for_its_own_book(self):
        """现用的是新本，票写进旧本、认到 TK01：接着用让出编码的那件，不另建；记号换回认领来的。"""
        before = self.first()
        self.read(self.new, [item("PN00090", WRENCH)])
        self.land(self.new)
        values = {"product_name": FILE, "express_code": "PN00090", "express_company": CO, "ledger": "express", "is_active": 1}
        self.assertEqual(self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, values, "PN00090"), before[FILE]["name"])
        kept = self.table[before[FILE]["name"]]
        self.assertEqual((kept["is_active"], kept["express_claimed_from"], len(self.table)), (1, f"{self.old}|PN00090", 3))

    def test_a_code_met_only_after_the_old_book_left_the_list_is_still_told_apart(self):
        """审查：换本时锯子（PN00091）在新本里没有，停用、编码还留着；旧本随后从名单撤掉，新本才新增 PN00091，是另一件。不改写锯子。"""
        party = lambda code, name: {"code": code, "name": name, "tax_id": "", "branch": "00000"}  # noqa: E731
        place = lambda code, name: {"code": code, "name": name}  # noqa: E731
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW)], customers=[party("C1", "ป้าแดง"), party("C2", "ลุงดำ")],
                  warehouses=[place("01", "หลัก"), place("02", "สาขา")], departments=[place("01", "ขาย"), place("02", "ผลิต")])
        self.land(self.old)
        more = {"customers": [party("C1", "ป้าแดง")], "warehouses": [place("01", "หลัก")], "departments": [place("01", "ขาย")]}
        self.read(self.new, [item("PN00090", FILE)], **more)
        self.land(self.new, "T9-70")
        saw = self.by_name()[SAW]
        self.assertEqual((saw["express_code"], saw["is_active"], saw["express_claimed_from"]), ("PN00091", 0, "away:" + self.old))
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        more = {"customers": [*more["customers"], party("C2", "คนอื่น")], "warehouses": [*more["warehouses"], place("02", "ใหม่")],
                "departments": [*more["departments"], place("02", "บัญชี")]}
        self.read(self.new, [item("PN00090", FILE), item("PN00091", WRENCH)], **more)
        for _round in range(2):
            self.land(self.new, "T9-70")
            for doctype, title, kept, fresh, code in (("ERP Product", "product_name", SAW, WRENCH, "PN00091"), ("ERP Customer", "customer_name", "ลุงดำ", "คนอื่น", "C2"),
                                                      ("ERP Warehouse", "warehouse_name", "สาขา", "ใหม่", "02"), ("ERP Department", "department_name", "ผลิต", "บัญชี", "02")):
                with self.subTest(doctype=doctype):
                    now = self.by_name(doctype, title)
                    self.assertEqual((len(now), now[kept]["is_active"], now[fresh]["express_code"], now[fresh]["is_active"]), (3, 0, code, 1))

    def test_a_ticket_into_the_only_book_left_does_not_take_what_the_old_book_left_behind(self):
        """同上，还没同步就先写单：写进新本的 PN00091 是另一件，不拿停用着的锯子当它。写进它原来那本的照旧用它，并记回认领来的。"""
        self.first()
        self.read(self.new, [item("PN00090", FILE)])
        self.land(self.new, "T9-70")
        saw = self.by_name()[SAW]["name"]
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        claim = lambda key, name: self.sync._claim_locked("ERP Product", CO, {"key": key, "label": "T9"}, {  # noqa: E731
            "product_name": name, "express_code": "PN00091", "express_company": CO, "ledger": "express", "is_active": 1}, "PN00091")
        self.assertNotEqual(claim(self.new, WRENCH), saw)
        self.assertEqual((self.table[saw]["product_name"], self.table[saw]["is_active"]), (SAW, 0))
        self.assertEqual(claim(self.old, SAW), saw)
        self.assertEqual((self.table[saw]["is_active"], self.table[saw]["express_claimed_from"]), (1, self.old))
        customers = fake.STATE.db.table("ERP Customer")
        customers["CUS-1"] = {"name": "CUS-1", "customer_name": "ลุงดำ", "express_code": "C2", "express_company": CO, "is_active": 0, "ledger": "express",
                              "express_claimed_from": "away:" + self.old}
        party = lambda name: self.sync._claim_locked("ERP Customer", CO, {"key": self.new, "label": "T9"}, {  # noqa: E731
            "customer_name": name, "express_code": "C2", "express_company": CO, "ledger": "express", "is_active": 1}, "C2")
        self.assertNotEqual(party("คนอื่น"), "CUS-1")
        self.assertEqual((customers["CUS-1"]["customer_name"], customers["CUS-1"]["is_active"]), ("ลุงดำ", 0))

    def test_going_back_to_the_book_a_record_was_left_with_goes_by_the_code(self):
        """编码是在旧本挂上的、名称两边本来就不同，还没同步就换了本；换回旧本照编码认回原来那条。人又启用了的、这本里没有的照旧停用。"""
        self.first()
        self.table["MINE"] = {"name": "MINE", "product_name": "ลวดเชื่อม ERP", "express_code": "PN00200", "express_company": CO, "is_active": 1, "ledger": "express"}
        self.read(self.new, [item("PN00090", FILE)])
        self.land(self.new)
        self.assertEqual((self.table["MINE"]["is_active"], self.table["MINE"]["express_claimed_from"]), (0, "away:" + self.old))
        self.table["MINE"]["is_active"] = 1
        self.land(self.new)
        self.assertEqual(self.table["MINE"]["is_active"], 0)
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW), item("PN00200", "ลวดเชื่อม 2.6")])
        self.land(self.old)
        self.assertEqual((self.table["MINE"]["product_name"], self.table["MINE"]["is_active"], self.table["MINE"]["express_claimed_from"]), ("ลวดเชื่อม 2.6", 1, None))

    def test_what_the_old_book_ever_called_the_code_is_evidence_even_after_it_left_the_list(self):
        """旧本里改过名的、删掉的编码也说得出是谁的；旧本以前叫过新本这个名称的，是同一件。旧本撤掉后，上次落的那本的资料照样看。"""
        from pearnly_erp_portal.express import book_switch

        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW)])
        self.read(self.old, [item("PN00090", "ตะไบ ใหม่"), item("PN00091", SAW)])
        self.read(self.old, [item("PN00091", "เลื่อย ใหม่")])
        self.read(self.new, [item("PN00090", WRENCH), item("PN00091", WRENCH)])
        self.assertEqual(facts.load(self.old)["names_gone"]["products"], {"PN00090": [FILE, "ตะไบ ใหม่"]})
        raw = {"code": "X", "name": WRENCH}
        landing = book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.new, facts.load(self.new), self.new)   # 没换本，只是有两本
        self.assertEqual([landing.changed, *(landing.foreign("products", code, name, raw) for code, name in (("PN00090", FILE), ("PN00091", SAW), ("PN00091", "ของร้าน")))],
                         [False, True, True, False])
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        gone = book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.new, facts.load(self.new), self.old)
        self.assertEqual((gone.changed, gone.foreign("products", "PN00091", "เลื่อย ใหม่", {"code": "PN00091", "name": SAW}), gone.foreign("products", "PN00091", "เลื่อย ใหม่", raw)),
                         (True, False, True))

    def test_two_books_of_the_same_name_are_told_apart_by_what_was_landed_last(self):
        """审查：新旧两本账套名相同、旧本已从名单撤掉：按上次落的是哪一本认出换过。同一本改了账套名的不算换。"""
        before = self.first()
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read(self.new, [item("PN00090", WRENCH)])
        self.land(self.new)
        now = self.by_name()
        self.assertEqual((now[FILE]["name"], now[FILE]["express_claimed_from"], now[WRENCH]["express_code"]), (before[FILE]["name"], f"away:{self.old}|PN00090", "PN00090"))
        self.table["MINE"] = {"name": "MINE", "product_name": "ลวดเชื่อม ERP", "express_code": "PN00200", "express_company": CO, "is_active": 1, "ledger": "express"}
        self.read(self.new, [item("PN00090", WRENCH), item("PN00200", "ลวดเชื่อม 2.6")])
        self.land(self.new, "ชื่อเล่มใหม่")
        self.assertEqual((self.table["MINE"]["product_name"], self.table["MINE"]["is_active"]), ("ลวดเชื่อม 2.6", 1))

    def test_a_switch_whose_stock_was_not_taken_is_still_a_switch_next_time(self):
        """换本那一轮库存没套用（读完又有单写进去）、旧本又从名单撤掉：下一轮照样把旧仓交去清结存。套用过了就不再当换本；旧仓还是另一本留下的，
        照样交去看，已经是 0 就不再记流水。"""
        self.read(self.old, [item("PN00090", FILE)], warehouses=[{"code": "01", "name": "หลัก"}, {"code": "02", "name": "สาขา"}])
        self.land(self.old)
        self.assertEqual(list(self.left), [])
        branch = self.by_name("ERP Warehouse", "warehouse_name")["สาขา"]["name"]
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read(self.new, [item("PN00090", FILE)], warehouses=[{"code": "01", "name": "หลัก"}])
        self.land(self.new, "T9-70", stale=True)
        self.land(self.new, "T9-70")
        self.assertEqual(list(self.left), [branch])
        self.assertEqual(self.sync.book_switch.last_landed(CO), self.new)
        self.land(self.new, "T9-70")
        self.assertEqual(list(self.left), [branch])

    def test_only_what_another_book_left_is_handed_over_and_the_stock_step_knows_the_book(self):
        """没换过本：这本自己删掉的仓不交去清结存（同以前）；库存那一步收到的是正在落的这本。"""
        self.read(self.old, [item("P1", FILE)], warehouses=[{"code": "01", "name": "หลัก"}, {"code": "02", "name": "สาขา"}])
        self.old, = self.computer([book()])
        self.land(self.old)
        self.read(self.old, [item("P1", FILE)], warehouses=[{"code": "01", "name": "หลัก"}])
        self.land(self.old)
        self.assertEqual((list(self.left), self.stock_book), ([], self.old))

    def test_a_code_deleted_and_given_to_another_item_was_not_renamed(self):
        """审查：旧本的 PN00090 原是 LV27A，删掉后给了 TK01；新本里 PN00090 仍是 LV27A。换过去不把 TK01 改写成 LV27A。删掉又照原样加回来的不算换。"""
        self.read(self.old, [item("PN00090", WRENCH), item("PN00091", SAW)])
        self.land(self.old)
        self.read(self.old, [item("PN00091", SAW)])
        self.read(self.old, [item("PN00090", WRENCH), item("PN00091", SAW)])
        self.assertNotIn("names_gone", facts.load(self.old))
        self.read(self.old, [item("PN00091", SAW)])
        self.land(self.old)
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW)])
        self.assertEqual((facts.load(self.old).get("names_before"), facts.load(self.old)["names_gone"]["products"]), (None, {"PN00090": [WRENCH]}))
        self.table.clear()
        self.land(self.old)
        file = self.by_name()[FILE]["name"]
        self.read(self.new, [item("PN00090", WRENCH), item("PN00091", SAW)])
        self.land(self.new)
        now = self.by_name()
        self.assertEqual((now[FILE]["name"], now[FILE]["express_code"], now[WRENCH]["express_code"]), (file, None, "PN00090"))

    def test_a_mark_stays_and_the_unit_of_another_item_is_not_taken_over(self):
        from pearnly_erp_portal.express import book_switch

        landing = book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.new, {}, self.old)
        self.assertEqual([landing.mark("products", {"express_code": "X", "express_claimed_from": kept}, "ก") for kept in ("away:third", self.new, None)],
                         [{}, {}, {"express_claimed_from": "away:" + self.old}])
        self.read(self.old, [item("PN00090", WRENCH, unit="02"), item("PN00091", SAW)])
        self.read(self.old, [item("PN00090", WRENCH), item("PN00091", SAW)])
        self.read(self.old, [item("PN00091", SAW)])
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW)])   # 另一件，库存单位碰巧一样：以前按箱的是 LV27A，不是它
        self.assertNotIn("names_before", facts.load(self.old))

    def test_going_through_mrerp_and_back_to_the_same_book_is_a_switch(self):
        """审查：Express 换到 MR.ERP、再换回同一本：MR.ERP 的 PN00500 与 Express 的是两件，不改写它。"""
        def landed():
            return [row["defvalue"] for row in fake.STATE.db.table("DefaultValue").values() if row["defkey"].startswith("erp_express_landed:")]
        self.old, = self.computer([book()])
        before = self.first()
        mrerp = {**facts.load(self.old), "products": [item("PN00500", WRENCH)]}
        with mock.patch.object(facts, "load", lambda key: mrerp):
            self.land("", "MR.ERP", ledger="mrerp")
        self.assertEqual(landed(), ["-"])
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW), item("PN00500", "ของ Express")])
        self.land(self.old)
        now = self.by_name()
        self.assertEqual([(now[name]["express_code"], now[name]["is_active"]) for name in (WRENCH, "ของ Express", FILE)], [(None, 0), ("PN00500", 1), ("PN00090", 1)])
        self.assertEqual(now[FILE]["name"], before[FILE]["name"])
        self.assertEqual(landed(), [self.old])
        fake.STATE.db.table("DefaultValue").clear()
        with mock.patch.object(facts, "load", lambda key: mrerp):
            self.land("", "MR.ERP", ledger="mrerp")
        self.assertEqual(landed(), [])   # 从没落过 Express 的不记

    def test_a_book_that_only_changed_its_own_name_left_nothing_behind(self):
        """审查：同一本改了账套名，停用过的仓库、部门又启用并换了名称，启用中的也换了名称：都还是原来那条。"""
        self.old, = self.computer([book()])
        place = lambda *rows: [{"code": code, "name": name} for code, name in rows]  # noqa: E731
        names = (("ERP Warehouse", "warehouse_name"), ("ERP Department", "department_name"))
        for rows in (place(("01", "ก"), ("02", "ข")), place(("01", "ก"))):
            self.read(self.old, [item("PN00090", FILE)], warehouses=rows, departments=rows)
            self.land(self.old)
        before = {doctype: {row["express_code"]: name for name, row in fake.STATE.db.table(doctype).items()} for doctype, _title in names}
        self.land(self.old, "ชื่อเล่มใหม่")
        self.land(self.old, "ชื่อเล่มใหม่")
        rows = place(("01", "ก ใหม่"), ("02", "ข ใหม่"))
        self.read(self.old, [item("PN00090", FILE)], warehouses=rows, departments=rows)
        self.land(self.old, "ชื่อเล่มที่สาม")
        for doctype, title in names:
            now = fake.STATE.db.table(doctype)
            self.assertEqual({row["express_code"]: (name, row[title], row["is_active"]) for name, row in now.items()},
                             {"01": (before[doctype]["01"], "ก ใหม่", 1), "02": (before[doctype]["02"], "ข ใหม่", 1)})

    def test_a_warehouse_in_use_is_never_taken_for_one_left_behind(self):
        from pearnly_erp_portal.express import book_switch

        landing = book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.old)
        self.assertEqual([landing.left_behind({"is_active": active, "express_book": label}) for active, label in ((1, "อื่น"), (0, "อื่น"), (0, "T9"), (0, None))],
                         ["", "away:-", "", ""])

    def test_items_of_the_same_name_do_not_pile_up_going_back_and_forth(self):
        """integ 退版演练带出：一本里两件同名、编码又都和另一本撞上的，换回来照原来的编码各认各的，不一次次另建。几家公司的站点、只有一家的都一样；
        人改过的 ERP 物料编号不动。退版再上来留下两条一样的，认最早那条。"""
        for others in ((), ("CO-2",)):
            with self.subTest(others=others):
                self.setUp()
                for name in (CO, *others):
                    fake.STATE.db.table("ERP Company").setdefault(name, {"name": name})["is_active"] = 1
                self.read(self.old, [item("P1", FILE), item("P2", FILE)])
                self.read(self.new, [item("P1", WRENCH), item("P2", SAW)])
                self.land(self.old)
                before = {row["express_code"]: name for name, row in self.table.items()}
                self.table[before["P2"]]["code"] = "คนตั้งเอง"
                for _round in range(3):
                    self.land(self.new)
                    self.assertEqual({self.table[name]["express_claimed_from"] for name in before.values()}, {f"away:{self.old}|P1", f"away:{self.old}|P2"})
                    self.land(self.old)
                    self.assertEqual({row["express_code"]: name for name, row in self.table.items() if row["is_active"]}, before)
                    self.assertEqual((len(self.table), self.table[before["P1"]]["code"], self.table[before["P2"]]["code"]), (4, "P1", "คนตั้งเอง"))
                self.land(self.new)
                self.table["ZZ"] = {**self.table[before["P1"]], "name": "ZZ", "creation": self.table[before["P2"]]["creation"].replace(year=2030)}
                values = {"product_name": FILE, "express_code": "P2", "express_company": CO, "ledger": "express", "is_active": 1}
                self.assertEqual(self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, values, "P2"), before["P2"])   # 同名的认编码对的那件
                self.land(self.old)
                self.assertEqual((self.table[before["P1"]]["express_code"], self.table["ZZ"]["is_active"], len(self.table)), ("P1", 0, 5))

    OTHERS = ("CO-2",)   # 站点上另外的公司；只有一家的站点走另一条认领路（:class:`OneCompany`）

    def sites(self):
        for name in (CO, *self.OTHERS):
            fake.STATE.db.table("ERP Company").setdefault(name, {"name": name})["is_active"] = 1

    def three(self):
        self.old, self.new, self.third = self.computer([book(), book(path=OTHER, uid="vsn:9/9"), book(path=THIRD, uid="vsn:8/8")])
        return self.old, self.new, self.third

    def in_use(self, doctype="ERP Product"):
        return {row["express_code"]: name for name, row in fake.STATE.db.table(doctype).items() if row["is_active"] and row.get("express_code")}

    def test_three_books_taking_turns_do_not_pile_up(self):
        """审查：甲、丙都有同名的两件，乙的同码是别的货，丙→甲→乙轮着换：每本的每个编码都回到自己那条，条数到第一轮为止。物料、仓库、部门、对方都一样。"""
        same = [{"code": f"0{n}", "name": FILE} for n in (1, 2)]
        for doctype, table in (("ERP Product", "products"), ("ERP Warehouse", "warehouses"), ("ERP Department", "departments"), ("ERP Customer", "customers")):
            for order in ((2, 0, 1), (0, 2, 1)):
                with self.subTest(table=table, order=order):
                    self.setUp()
                    self.sites()
                    books, home, rows = self.three(), {}, same if table != "products" else [item(row["code"], FILE) for row in same]
                    for key, found in zip(books, (rows, [{**row, "name": f"อื่น {row['code']}"} for row in rows], rows)):
                        self.read(key, **{table: found})
                    for number in (0, 1, *order * 4):
                        self.land(books[number])
                        for code, name in self.in_use(doctype).items():
                            self.assertEqual(home.setdefault((number, code), name), name)
                        total = len(fake.STATE.db.table(doctype))
                        self.assertLessEqual(total, 6)

    def test_books_changed_at_random_keep_every_record(self):
        """两三本随机来回换，中间掺着写进别的那本（写入前认领）与账本里改名：在用的编码、名称、单位都是现用那本的，每个编码认定的那条不变，条数有上限。"""
        for seed in range(40):
            with self.subTest(seed=seed):
                self.setUp()
                self.sites()
                rnd, home, data = random.Random(seed), {}, {}
                books = self.three()[:2 + seed % 2]
                for key in books:
                    data[key] = [item(code, rnd.choice((FILE, FILE, WRENCH, SAW)), unit=rnd.choice(("01", "01", "02"))) for code in ("P1", "P2", "P3")]
                    self.read(key, data[key])
                for step in range(20):
                    key = rnd.choice(books)
                    if step > 6 and rnd.random() < .4:
                        if rnd.random() < .3 and len(data[key]) < 5:   # 这本刚新增、读回了还没落库，就写了一张用到它的票
                            data[key].append(item(f"P{len(data[key]) + 1}", rnd.choice((FILE, WRENCH, SAW)), unit=rnd.choice(("01", "02"))))
                            self.read(key, data[key])
                        row = rnd.choice(data[key])
                        values = {"product_name": row["name"], "express_code": row["code"], "express_company": CO, "ledger": "express", "is_active": 1,
                                  "base_unit": {"01": "ชิ้น", "02": "กล่อง"}[row["unit"]]}
                        made = self.table[self.sync._claim_locked("ERP Product", CO, {"key": key, "label": "T9"}, values, row["code"])]
                        self.assertEqual((made["product_name"], made["base_unit"]), (row["name"], values["base_unit"]))
                        continue
                    if rnd.random() < .1:
                        row = rnd.choice(data[key])
                        row["name"] = f"{row['name']} {step}"
                        self.read(key, data[key])
                    self.land(key)
                    now = {row["express_code"]: (row["product_name"], row["base_unit"]) for row in self.table.values()
                           if row["is_active"] and row.get("express_code") and not row.get("express_claimed_from")}
                    self.assertEqual(now, {row["code"]: (row["name"], {"01": "ชิ้น", "02": "กล่อง"}[row["unit"]]) for row in data[key]})
                    held = [row["express_code"] for row in self.table.values() if row.get("express_code") and row["express_code"] in {row["code"] for row in data[key]}]
                    self.assertEqual(len(held), len(set(held)), "一个编码只挂在一条上")
                    for code, name in self.in_use().items():
                        if not self.table[name].get("express_claimed_from"):
                            self.assertEqual(home.setdefault((key, code), name), name)
                self.assertLessEqual(len(self.table), 5 * len(books) * 2)

    def test_the_same_name_added_later_does_not_take_the_old_record(self):
        """审查：换到乙本以后，乙本才新增同名的（单位一样、不一样）；换回来两件仍是各自那条，单位不变。乙本另有同名、单位不同的一件时，接过去的也接得回来。"""
        plain, later = [item("P1", WRENCH), item("P2", SAW)], lambda unit: [item("P1", WRENCH), item("P2", SAW), item("P9", FILE, unit=unit)]  # noqa: E731
        for case, old, new, after in (("同单位", ("01", "01"), plain, later("01")), ("不同单位", ("01", "01"), plain, later("02")), ("两种单位", ("01", "02"), later("01"), later("01"))):
            with self.subTest(case=case):
                self.setUp()
                self.sites()
                self.read(self.old, [item(f"P{n}", FILE, unit=unit) for n, unit in enumerate(old, 1)])
                self.read(self.new, new)
                self.land(self.old)
                before = {code: (name, self.table[name]["base_unit"]) for code, name in self.in_use().items()}
                self.land(self.new)
                self.read(self.new, after)
                for _round in range(3):
                    self.land(self.new)
                    self.land(self.old)
                    self.assertEqual({code: (name, self.table[name]["base_unit"]) for code, name in self.in_use().items()}, before)
                self.assertLessEqual(len(self.table), 5)

    def test_the_same_item_renamed_in_both_books_still_keeps_its_unit(self):
        """两本里同一件、各自改过名：名称算同一件，库存单位不同的照样分开，旧档的单位不改写。"""
        self.read(self.old, [item("P3", FILE)])
        self.land(self.old)
        name = self.in_use()["P3"]
        self.read(self.old, [item("P3", FILE + " 3")])
        self.land(self.old)
        self.read(self.new, [item("P3", FILE, unit="02")])
        self.land(self.new)
        self.assertEqual((self.table[name]["base_unit"], self.table[name]["is_active"], len(self.table)), ("ชิ้น", 0, 2))

    def test_without_the_records_kept_per_book_the_marks_still_tell(self):
        """对照丢了、档换了一条同编号的：不照它认，照档上的记号认。库从备份还原以后就是这样。"""
        for lost in ("file", "made"):
            with self.subTest(lost=lost):
                self.setUp()
                self.read(self.old, [item("P1", FILE), item("P2", FILE)])
                self.read(self.new, [item("P1", WRENCH), item("P2", SAW)])
                before = self.round_trips(times=1)
                self.land(self.new)
                if lost == "file":
                    shutil.rmtree(Path(frappe.get_site_path("private", self.records.FOLDER)))
                else:
                    for row in self.table.values():
                        row["creation"] = row["creation"].replace(year=2001)
                    self.assertEqual(self.recorded(self.old), {})
                self.land(self.old)
                self.assertEqual((self.in_use(), len(self.table)), (before, 4))

    def recorded(self, key, table="products"):
        """换到这一本时照对照认得出的 ``{编码: 档名}``。"""
        title = {"products": "ERP Product", "warehouses": "ERP Warehouse"}[table]
        landing = self.sync.book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "另一本", key, facts.load(key), "f" * 40, CO)
        return landing.recorded(table, fake.STATE.db.table(title))

    def codes(self, key):
        return {code: row[0] for code, row in self.records.load(CO, key).get("products", {}).items()}

    def test_the_first_switch_of_a_company_with_one_book_starts_by_noting_it(self):
        """元旦：一直只有一本、没存过对照，换之前先存下；换到一半断了重来，存下的不被改过的盖掉。经 MR.ERP 的也一样。"""
        for case in ("直接", "断", "mrerp"):
            with self.subTest(case=case):
                self.setUp()
                self.old, = self.computer([book()])
                self.read(self.old, [item("P1", FILE), item("P2", FILE)])
                self.land(self.old)
                self.assertFalse(self.records.exists(CO, self.old))
                before = self.in_use()
                if case == "mrerp":
                    data = facts.load(self.old)
                    with mock.patch.object(facts, "load", lambda key: data):
                        self.land("", "MR.ERP", ledger="mrerp")
                    self.assertEqual(self.codes(self.old), before)
                    continue
                self.old, self.new = self.computer([book(), book(path=OTHER, uid="vsn:9/9")])
                self.read(self.new, [item("P1", WRENCH), item("P2", SAW), item("P9", FILE, unit="02")])
                if case == "断":
                    real, done = self.sync._upsert, []

                    def cut_off(*given, **more):
                        if done:
                            raise RuntimeError
                        done.append(1)
                        return real(*given, **more)

                    with mock.patch.object(self.sync, "_upsert", cut_off), self.assertRaises(RuntimeError):
                        self.land(self.new)
                self.land(self.new)
                self.assertEqual(self.codes(self.old), before)
                self.land(self.old)
                self.assertEqual(self.in_use(), before)

    def test_what_the_records_hold_and_when_they_do_not_count(self):
        """对照只记这一本自己的：从别的那本认领来的不记，同码两条记先建的；只剩这一本了也照样更新。编码给了另一件、档换成了另一条、单位变了的不照它。"""
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.land(self.old)
        name = self.in_use()["P1"]
        self.table["OTHER"] = {**self.table[name], "name": "OTHER", "express_code": "P7", "express_claimed_from": self.new}
        self.table["LATE"] = {**self.table[name], "name": "LATE", "creation": datetime(2099, 1, 1)}
        self.records.note(CO, self.old)
        self.assertEqual(self.codes(self.old), {"P1": name, "P2": self.in_use()["P2"]})
        del self.table["OTHER"], self.table["LATE"]
        row, saw = self.table[name], self.in_use()["P2"]
        self.assertEqual(self.recorded(self.old), {"P1": name, "P2": saw})
        for change in ({"creation": datetime(2001, 1, 1)}, {"base_unit": "กล่อง"}):
            with mock.patch.dict(row, change):
                self.assertEqual(self.recorded(self.old), {"P2": saw})
        with mock.patch.dict(row, {"product_name": "ชื่ออื่น"}):   # 别的那本给它改过名：不影响
            self.assertEqual(self.recorded(self.old)["P1"], name)
        self.read(self.old, [item("P1", FILE + " B"), item("P2", SAW)])   # 这本自己改名：还是它
        self.assertEqual(self.recorded(self.old), {"P1": name, "P2": saw})
        self.read(self.old, [item("P2", SAW)])
        self.read(self.old, [item("P1", WRENCH), item("P2", SAW)])   # 删了又给了另一件
        self.assertEqual(self.recorded(self.old), {"P2": saw})
        self.old, = self.computer([book()])
        self.read(self.old, [item("P2", SAW), item("P3", WRENCH)])
        self.land(self.old)
        self.assertEqual(set(self.codes(self.old)), {"P2", "P3"})
        data = facts.load(self.old)
        self.assertEqual(self.recorded(self.old)["P2"], saw)
        with mock.patch.object(facts, "load", lambda key: {**data, "products": [item("P2", SAW, unit="02")], "names_before": {}}):   # 这本里的单位对不上了，又不是它自己改的
            self.assertEqual(self.recorded(self.old), {})

    def test_writing_into_a_book_uses_the_record_it_had(self):
        """审查：乙的 P1 用过的那条，现在被甲当 P5 用着；写进乙时还是它，不另建。档换成了另一条、单位变了、名称对不上的不照它。"""
        self.sites()
        self.read(self.old, [item("P1", WRENCH), item("P5", FILE)])
        self.read(self.new, [item("P1", FILE)])
        self.land(self.new)
        name = self.in_use()["P1"]
        self.land(self.old)
        self.assertEqual(self.in_use()["P5"], name)
        values = {"product_name": FILE, "express_code": "P1", "express_company": CO, "ledger": "express", "is_active": 1, "base_unit": "ชิ้น"}
        write = lambda **more: self.sync._recorded_for("ERP Product", CO, {"key": self.new}, {**values, **more}, "P1")  # noqa: E731
        self.assertEqual(self.sync._claim_locked("ERP Product", CO, {"key": self.new, "label": "T9"}, dict(values), "P1"), name)
        self.assertEqual((write(), write(base_unit="กล่อง"), write(product_name=SAW)), (name, None, None))
        with mock.patch.dict(self.table[name], {"creation": datetime(2001, 1, 1)}):
            self.assertIsNone(write())

    def test_a_party_code_given_to_another_tax_id_is_another_party(self):
        """二轮审查：C1 从甲公司改给乙公司（税号不同），名称按「改名」记下了，对照也不能把甲那条写成乙；没换本、换走期间改的都一样。"""
        party = lambda name, tax: [{"code": "C1", "name": name, "tax_id": tax, "branch": "00000"}]  # noqa: E731
        for side, doctype, title in (("customers", "ERP Customer", "customer_name"), ("suppliers", "ERP Supplier", "supplier_name")):
            for away in (False, True):
                with self.subTest(side=side, away=away):
                    self.setUp()
                    self.read(self.old, **{side: party("บริษัท ก", base.SUPPLIER)})
                    self.read(self.new, **{side: [{"code": "C9", "name": "อื่น", "tax_id": ""}]})
                    self.land(self.old)
                    first, = fake.STATE.db.table(doctype)
                    if away:
                        self.land(self.new)
                    self.read(self.old, **{side: party("บริษัท ข", "0105556000015")})
                    self.land(self.old)
                    self.assertEqual((fake.STATE.db.table(doctype)[first][title], self.in_use(doctype)["C1"] == first), ("บริษัท ก", False))

    def test_writing_never_hands_back_a_record_whose_code_means_another_item_there(self):
        """二轮审查：甲的 P1 那条现在挂着乙的 P2，甲后来新增 P2 同名：写 P1 不能拿它，会写成甲的 P2。另建的那条不越建越多，结存清成 0。"""
        self.sites()
        self.read(self.old, [item("P1", FILE)])
        self.read(self.new, [item("P2", FILE)])
        self.land(self.old)
        name = self.in_use()["P1"]
        values = {"product_name": FILE, "express_code": "P1", "express_company": CO, "ledger": "express", "is_active": 1, "base_unit": "ชิ้น"}
        write = lambda: self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, dict(values), "P1")  # noqa: E731
        self.land(self.new)
        self.assertEqual((self.in_use(), write()), ({"P2": name}, name))   # 甲里没有 P2：还是那条
        self.read(self.old, [item("P1", FILE), item("P2", FILE)])
        made = write()
        self.assertNotEqual(made, name)
        for _round in range(3):
            self.land(self.old)
            self.assertEqual((self.in_use()["P1"], self.table[made]["is_active"]), (name, 0))
            self.land(self.new)
            self.assertEqual((write(), self.table[made]["is_active"]), (made, 1))
        self.assertLessEqual(len(self.table), 3)

    def test_an_item_with_another_name_in_the_other_book_does_not_pile_up(self):
        """二轮审查：同一件甲叫「锉刀」、乙叫「锉刀 v2」（条码相同），换本加写票每轮多一条。单位不同的不接。"""
        self.sites()
        self.read(self.old, [item("P1", FILE, barcode="885001")])
        self.read(self.new, [item("P2", FILE + " v2", barcode="885001")])
        self.land(self.old)
        values = {"product_name": FILE, "express_code": "P1", "express_company": CO, "ledger": "express", "is_active": 1, "base_unit": "ชิ้น"}
        made = set()
        for _round in range(4):
            self.land(self.new)
            made.add(self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, dict(values), "P1"))
            self.land(self.old)
        self.assertEqual((len(made), len(self.table)), (1, 2))
        self.assertIsNone(self.sync._apart_already(CO, {"key": self.old}, {**values, "base_unit": "กล่อง"}))

    def test_writing_a_same_named_item_in_another_unit_does_not_take_the_record(self):
        """三轮审查：乙的 P1 按个，换到甲后甲才新增同码同名、按箱的，还没落库就写了一张票：不拿乙那条，乙那条的单位不变，换回去还是它。"""
        self.sites()
        self.read(self.new, [item("P1", FILE)])
        self.read(self.old, [item("P2", SAW)])
        self.land(self.new)
        name = self.in_use()["P1"]
        self.land(self.old)
        self.read(self.old, [item("P1", FILE, unit="02"), item("P2", SAW)])
        values = {"product_name": FILE, "express_code": "P1", "express_company": CO, "ledger": "express", "is_active": 1, "base_unit": "กล่อง"}
        made = self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, dict(values), "P1")
        self.assertNotEqual(made, name)
        for _round in range(3):
            self.land(self.old)
            self.assertEqual((self.table[name]["base_unit"], self.table[self.in_use()["P1"]]["base_unit"]), ("ชิ้น", "กล่อง"))
            self.land(self.new)
            self.assertEqual((self.in_use()["P1"], self.table[name]["base_unit"]), (name, "ชิ้น"))
        self.assertLessEqual(len(self.table), 3)

    def values(self, code, name, unit="ชิ้น"):
        return {"product_name": name, "express_code": code, "express_company": CO, "ledger": "express", "is_active": 1, "base_unit": unit}

    def face(self, name):
        return self.table[name]["product_name"], self.table[name]["base_unit"]

    def test_the_last_names_are_dropped_with_the_code(self):
        """消失的编码超出上限时，两份名称一起删，不留一份越积越多。"""
        with mock.patch.object(self.sync.book_switch, "GONE_CODES", 2):
            for code in ("P1", "P2", "P3", "P4"):
                self.read(self.old, [item(code, FILE)])
        kept = facts.load(self.old)
        self.assertEqual((set(kept["names_gone"]["products"]), set(kept["names_last"]["products"])), ({"P2", "P3"},) * 2)

    def test_the_names_of_an_earlier_item_do_not_come_back_with_the_code(self):
        """四轮审查：P1 是锉刀，删了给扳手，扳手又消失一次再回来：锉刀的名称不能跟着成了「扳手以前叫过」，旧档不改写。扳手自己改过的名照旧认。"""
        for switched in (False, True):
            with self.subTest(switched=switched):
                self.setUp()
                self.read(self.new, [item("P9", SAW)])
                self.read(self.old, [item("P1", FILE), item("P2", SAW)])
                self.land(self.old)
                name = self.in_use()["P1"]
                if switched:
                    self.land(self.new, "T9-1")
                for rows in ([], [item("P1", WRENCH, unit="02")], [item("P1", WRENCH + " 2", unit="02")], [], [item("P1", WRENCH + " 2", unit="02")]):
                    self.read(self.old, [*rows, item("P2", SAW)])
                kept = facts.load(self.old)
                self.assertEqual((kept["names_before"]["products"]["P1"], kept["names_gone"]["products"]["P1"]), ([WRENCH], [FILE]))
                self.land(self.old)
                self.assertEqual((self.face(name), self.in_use()["P1"] == name), ((FILE, "ชิ้น"), False))

    def test_a_name_the_other_book_once_gave_up_is_not_the_one_it_renamed_later(self):
        """四轮审查：乙的 P1 是锯子，删了，又给了锉刀、改名「锉刀 v2」；甲新增 P1 锉刀：锯子那条不改写成锉刀。"""
        self.read(self.old, [item("P9", "อื่น")])
        self.read(self.new, [item("P1", SAW), item("P9", "อื่น")])
        self.land(self.new, "T9-1")
        name = self.in_use()["P1"]
        self.read(self.new, [item("P9", "อื่น")])
        self.land(self.old)
        self.read(self.new, [item("P1", FILE), item("P9", "อื่น")])
        self.read(self.new, [item("P1", FILE + " v2"), item("P9", "อื่น")])
        self.read(self.old, [item("P1", FILE), item("P9", "อื่น")])
        self.land(self.old)
        self.assertEqual((self.face(name)[0], self.in_use()["P1"] == name), (SAW, False))

    def test_a_record_claimed_under_another_code_does_not_keep_the_code_of_the_other_book(self):
        """四轮审查：同一件甲叫 P1、乙叫 P3，乙删了 P3；往甲写 P1 认回这条，不能把乙的 P3 记成甲的——甲之后的 P3 是另一件。"""
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.read(self.new, [item("P3", FILE), item("P2", SAW)])
        self.land(self.old)
        name = self.in_use()["P1"]
        self.land(self.new, "T9-1")
        self.read(self.new, [item("P2", SAW)])
        self.land(self.new, "T9-1")
        self.assertEqual(self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, self.values("P1", FILE), "P1"), name)
        self.assertEqual((self.table[name]["express_code"], self.table[name]["express_claimed_from"]), (None, f"{self.old}|P1"))
        self.read(self.old, [item("P2", SAW), item("P3", WRENCH, unit="02")])
        self.land(self.old)
        self.assertEqual((self.face(name), self.in_use()["P3"] == name), ((FILE, "ชิ้น"), False))

    def test_what_a_cut_switch_made_is_marked_with_its_own_book(self):
        """四轮审查：甲换乙断在半路，乙的 P1 已建；落回甲、乙删了 P1、换到乙：停用时记的是乙，不是上次落的甲——甲之后的 P1 是另一件。"""
        self.read(self.old, [item("P9", SAW)])
        self.read(self.new, [item("P9", SAW), item("P1", FILE)])
        self.land(self.old)
        with mock.patch.object(self.sync, "_departments", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.land(self.new, "T9-1")
        name = self.in_use()["P1"]
        self.land(self.old)
        self.read(self.new, [item("P9", SAW)])
        self.land(self.new, "T9-1")
        self.read(self.old, [item("P9", SAW), item("P1", WRENCH, unit="02")])
        self.land(self.old)
        self.assertEqual((self.face(name), self.in_use()["P1"] == name), ((FILE, "ชิ้น"), False))

    def test_the_mark_goes_by_the_unit_too(self):
        """停用时记是哪一本的：名称在正落的这本里以前叫过、库存单位却不是，就不是这本的那件。"""
        self.read(self.old, [item("P1", FILE)])
        self.read(self.new, [item("P1", FILE, unit="02")])
        self.read(self.new, [item("P2", SAW)])
        landing = self.sync.book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9-1", self.new, facts.load(self.new), self.old, CO)
        self.assertEqual([landing.mark("products", {"express_code": "P1", "base_unit": unit}, FILE) for unit in ("ชิ้น", "กล่อง")],
                         [{"express_claimed_from": f"away:{key}"} for key in (self.old, self.new)])

    def test_unwritten_movements_count_only_while_the_code_is_still_that_item(self):
        """四轮审查：为这本另建、换回来停用的那件身上没写进账本的单，只在这个编码此刻还是它（这本自己改过名也算）时算进来；
        编码给了别的、这本里没有了的都不算——不然别的物料的结存被它减掉。认领来的那件停用后也清成 0。"""
        seen = []
        mark = f"away:{self.old}|P1"
        for rows, wanted in (([item("P1", FILE)], True), ([item("P1", WRENCH)], False), ([item("P1", FILE, unit="02")], False), ([item("P2", SAW)], False)):
            with self.subTest(rows=rows):
                self.table.clear()
                facts.save(self.old, {"products": rows, "units": [{"code": "01", "name": "ชิ้น"}, {"code": "02", "name": "กล่อง"}]})
                self.table["USED"] = {"name": "USED", "product_name": "x", "base_unit": "ชิ้น", "express_code": "P1", "express_company": CO, "express_stock": 1, "is_active": 1}
                self.table["MADE"] = {"name": "MADE", "product_name": FILE, "base_unit": "ชิ้น", "express_company": CO, "express_stock": 1, "is_active": 0,
                                      "express_claimed_from": mark}
                self.table["THEIRS"] = {**self.table["MADE"], "name": "THEIRS", "express_claimed_from": f"away:{self.new}|P1"}   # 记着另一本的：不算
                landing = self.sync.book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.old, facts.load(self.old), "", CO)
                with mock.patch.object(self.sync, "_pending", lambda company, products, places, others=None, *_book: seen.append(others) or {}):
                    self.sync._stock(CO, {"01": "W"}, [], landing=landing)
                self.assertEqual(("MADE" in seen[-1], "THEIRS" in seen[-1]), (wanted, False))
        self.read(self.old, [item("P1", FILE)])
        self.read(self.old, [item("P1", FILE + " 2")])
        landing = self.sync.book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.old, facts.load(self.old), "", CO)
        self.assertTrue(landing.still("P1", FILE, "", "ชิ้น"))

    def test_an_item_written_into_the_old_book_after_the_switch_is_still_aligned(self):
        """五轮审查（元旦补录去年的票）：P1 在新本给了另一件，旧物料没有编码；往旧本写票把它又用上，以后它的结存没人对齐，写进账本以后还留着那 10 个。
        没写进去的单照算，写进去就清成 0；换本那一轮库存没套用的同样。"""
        balances, waiting = fake.STATE.db.table("ERP Stock Balance"), []
        self.sync.stock.BALANCE, self.sync.stock_contracts.ADJUST = "ERP Stock Balance", "adjust"

        def move(**given):
            key = f"{given['product']}|{given['warehouse']}"
            balances.setdefault(key, {"name": key, "product": given["product"], "warehouse": given["warehouse"], "qty_on_hand": 0})["qty_on_hand"] += float(given["qty"])

        def pending(company, products, places, others=None, *_book):
            code_of = {**(others or {}), **{name: code for code, name in products.items()}}
            return {(code_of[name], "01"): base.E.d(qty) for name, qty in waiting if name in code_of}

        def land(key, label, stale=False):
            self.moving = True
            with mock.patch.object(self.sync, "_pending", pending):
                self.apply_with_stock(key, label, stale)

        self.sync.stock.apply_movement = move
        for stale in (False, True):
            with self.subTest(stale=stale):
                self.table.clear(), balances.clear(), waiting.clear()
                more = {"warehouses": [{"code": "01", "name": "หลัก"}]}
                self.read(self.old, [item("P1", FILE), item("P2", SAW)], stock=[{"code": code, "loccod": "01", "qty": "5"} for code in ("P1", "P2")], **more)
                self.read(self.new, [item("P1", WRENCH), item("P2", SAW)], stock=[{"code": code, "loccod": "01", "qty": "5"} for code in ("P1", "P2")], **more)
                land(self.old, "T9")
                name = self.in_use()["P1"]
                land(self.new, "T9-1", stale)
                values = {**self.values("P1", FILE), "express_stock": 1}
                self.assertEqual(self.sync._claim_locked("ERP Product", CO, {"key": self.old, "label": "T9"}, values, "P1"), name)
                place = self.places["01"]
                move(product=name, warehouse=place, qty=10)
                waiting.append((name, 10))
                land(self.new, "T9-1")
                self.assertEqual(balances[f"{name}|{place}"]["qty_on_hand"], 10)
                waiting.clear()   # 写进旧本了
                land(self.new, "T9-1")
                self.assertEqual({self.table[row["product"]]["product_name"]: row["qty_on_hand"] for row in balances.values()}, {FILE: 0, WRENCH: 5, SAW: 5})

    def test_records_from_before_the_other_ledger_are_checked_by_name(self):
        """五轮审查：甲 → MR.ERP → 乙 → 甲：MR.ERP 按编码把甲那条写成了另一件，中间隔了乙也不能照甲那份旧对照改回来。"""
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.read(self.new, [item("P1", WRENCH), item("P2", SAW)])
        self.land(self.old)
        self.land(self.new, "T9-1")
        self.land(self.old)
        name = self.in_use()["P1"]
        with mock.patch.object(facts, "load", lambda key: {"products": [item("P1", WRENCH), item("P2", SAW)], "units": [{"code": "01", "name": "ชิ้น"}], "warehouses": [], "departments": []}):
            self.land("", "MR.ERP", ledger="mrerp")
        now = self.face(name)
        self.land(self.new, "T9-1")
        for _round in range(2):
            self.land(self.old)
            self.assertEqual((self.face(name), self.face(self.in_use()["P1"])[0]), (now, FILE))
            self.land(self.new, "T9-1")
            self.assertEqual(self.face(self.in_use()["P1"])[0], WRENCH)

    def test_a_unit_name_longer_than_the_erp_keeps_is_the_same_unit(self):
        """五轮审查：单位名超过 20 个字，ERP 上截短了，比不上就每件都当成另一件多建一套。"""
        units = {"units": [{"code": "01", "name": "กล่องละสิบสองชิ้นขนาดใหญ่พิเศษ"}]}
        for key in (self.old, self.new):
            self.read(key, [item("P1", FILE), item("P2", FILE)], **units)
        self.land(self.old)
        before = self.in_use()
        self.land(self.new, "T9-1")
        self.land(self.old)
        self.assertEqual((self.in_use(), len(self.table)), (before, 2))

    def test_a_retired_claim_that_gives_its_code_away_is_counted_down(self):
        """四轮审查建议：写入前从乙认领、在乙里又停用了的那件，换到甲撞码让出编码：已经停用的记成换本留下的，结存才会清成 0。"""
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.read(self.new, [item("P1", WRENCH)])
        self.land(self.old)
        made = self.sync._claim_locked("ERP Product", CO, {"key": self.new, "label": "T9-1"}, self.values("P1", WRENCH), "P1")
        self.table[made].update(express_code="P1", express_claimed_from=self.new, is_active=0)
        self.land(self.old)
        self.assertEqual((self.table[made]["is_active"], self.table[made]["express_claimed_from"]), (0, f"away:{self.new}|P1"))

    def test_a_list_kept_in_an_older_shape_is_as_good_as_none(self):
        """栏数不对的对照（开发中的旧格式、写坏的）当没有，落库照常，落完换成现在的格式。"""
        self.read(self.old, [item("P1", FILE)])
        self.land(self.old)
        name = self.in_use()["P1"]
        path, load = self.records._path(CO, self.old), lambda: self.records.load(CO, self.old)  # noqa: E731
        for broken in ({"products": {"P1": [name, "x", FILE, "ชิ้น"]}}, {"products": [1]}, {"products": {"P1": None}}):
            Path(path).write_bytes(self.records.gzip.compress(self.records.json.dumps(broken).encode()))
            self.assertEqual(load().get("products") or {}, {})
            self.land(self.old)
            self.assertEqual((self.in_use(), len(load()["products"]["P1"])), ({"P1": name}, 5))

    def test_a_code_given_to_another_item_in_the_book_in_use(self):
        """三轮审查建议：没换过本、旧档没有记号，这本把编码删了又给了另一件（两次都读回）：旧档不改写。"""
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.land(self.old)
        name = self.in_use()["P1"]
        self.read(self.old, [item("P2", SAW)])
        self.land(self.old)
        self.read(self.old, [item("P1", WRENCH, unit="02"), item("P2", SAW)])
        self.land(self.old)
        self.assertEqual((self.table[name]["product_name"], self.table[name]["base_unit"], self.in_use()["P1"] == name), (FILE, "ชิ้น", False))

    def test_the_list_that_cannot_be_kept_does_not_fail_the_sync(self):
        self.read(self.old, [item("P1", FILE)])
        with mock.patch.object(self.records.os, "replace", side_effect=OSError), mock.patch.object(frappe, "log_error", create=True) as logged:
            self.land(self.old)
        self.assertEqual((set(self.in_use()), logged.call_count), ({"P1"}, 1))

    def test_a_code_deleted_and_given_away_while_the_book_was_not_in_use(self):
        """二轮审查：换走期间这本把编码删了、又给了另一件（两次都读回）：留着编码停用的旧档不改写。"""
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.read(self.new, [item("P8", "อื่น")])
        self.land(self.old)
        name = self.in_use()["P1"]
        self.land(self.new)
        self.read(self.old, [item("P2", SAW)])
        self.read(self.old, [item("P1", WRENCH), item("P2", SAW)])
        self.land(self.old)
        self.assertEqual((self.table[name]["product_name"], self.in_use()["P1"] == name), (FILE, False))

    def test_a_switch_cut_off_and_undone_with_one_book_listed(self):
        """二轮审查：名单从只有甲变成只有乙，换到一半断了，名单又回到只有甲：乙的新档不改写成甲的。"""
        self.old, = self.computer([book()])
        self.read(self.old, [item("P1", FILE)], warehouses=[{"code": "02", "name": "สาขา"}])
        self.land(self.old)
        before, place = self.in_use(), self.in_use("ERP Warehouse")
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read(self.new, [item("P1", WRENCH)], warehouses=[{"code": "02", "name": "อื่น"}])
        with mock.patch.object(self.sync, "_departments", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.land(self.new)
        self.old, = self.computer([book()])
        self.land(self.old)
        self.assertEqual((self.in_use("ERP Warehouse"), len(fake.STATE.db.table("ERP Warehouse"))), (place, 2))
        self.assertEqual((self.in_use(), {row["product_name"] for row in self.table.values()}), (before, {FILE, WRENCH}))

    def test_a_switch_cut_off_in_the_stock_step_and_undone_leaves_nothing_counted_twice(self):
        """三轮审查建议：名单只有甲、变成只有乙，库存那步断了，名单又回到只有甲：乙的仓里已经记上的结存要清掉。"""
        balances, places = fake.STATE.db.table("ERP Stock Balance"), fake.STATE.db.table("ERP Warehouse")
        self.sync.stock.BALANCE, self.sync.stock_contracts.ADJUST, self.moving = "ERP Stock Balance", "adjust", True

        def move(**given):
            key = f"{given['product']}|{given['warehouse']}"
            balances.setdefault(key, {"name": key, "product": given["product"], "warehouse": given["warehouse"], "qty_on_hand": 0})["qty_on_hand"] += given["qty"]

        self.sync.stock.apply_movement = move
        stock = lambda qty, *places: [{"code": "P1", "loccod": place, "qty": qty} for place in places]  # noqa: E731
        self.old, = self.computer([book()])
        self.read(self.old, [item("P1", FILE)], warehouses=[{"code": "01", "name": "หลัก"}], stock=stock("5", "01"))
        self.land(self.old)
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read(self.new, [item("P1", FILE)], warehouses=[{"code": "01", "name": "หลัก"}, {"code": "02", "name": "สาขา"}], stock=stock("3", "01", "02"))
        with self.assertRaises(RuntimeError):
            self.land_cut(self.new)
        self.old, = self.computer([book()])
        self.land(self.old, "T9")
        self.assertEqual({places[row["warehouse"]]["warehouse_name"]: row["qty_on_hand"] for row in balances.values()}, {"หลัก": 5, "สาขา": 0})
        self.sync.stock.apply_movement = mock.Mock(side_effect=AssertionError)
        self.land(self.old)   # 清过了：再落一次不记流水

    def test_what_mrerp_made_another_item_is_not_turned_back(self):
        self.old, = self.computer([book()])
        self.read(self.old, [item("P1", FILE), item("P2", SAW)])
        self.land(self.old)
        first = self.in_use()
        with mock.patch.object(facts, "load", lambda key: {"products": [item("P1", WRENCH), item("P2", SAW)], "units": [{"code": "01", "name": "ชิ้น"}], "warehouses": [], "departments": []}):
            self.land("", "MR.ERP", ledger="mrerp")
        self.land(self.old)
        self.assertEqual((self.table[first["P1"]]["product_name"], self.in_use()["P1"] == first["P1"], self.in_use()["P2"]), (WRENCH, False, first["P2"]))

    def test_what_is_kept_is_not_put_aside_on_the_way(self):
        """照对照留用的那条，中途不先停用、不丢编码（断在中间也没事）；同码的另一条让出编码。"""
        self.read(self.old, [item("P1", FILE)])
        self.read(self.new, [item("P1", WRENCH)])
        self.land(self.old)
        name, seen, real = self.in_use()["P1"], [], self.sync._upsert
        self.table[name]["product_name"] = "ชื่อจากเล่มอื่น"
        self.table["DUP"] = {**self.table[name], "name": "DUP", "creation": datetime(2000, 1, 1)}
        with mock.patch.object(self.sync, "_upsert", lambda doctype, one, values, current=None: seen.append((one, values.get("express_code"))) or real(doctype, one, values, current)):
            self.land(self.old)
        self.assertEqual([code for one, code in seen if one == name], ["P1"])
        self.assertEqual((self.in_use(), self.table["DUP"]["express_code"]), ({"P1": name}, None))

        places = fake.STATE.db.table("ERP Warehouse")
        self.read(self.old, [item("P1", FILE)], warehouses=[{"code": "02", "name": "ก"}])
        self.land(self.old)
        place, = places
        places[place]["warehouse_name"], seen[:] = "ชื่อจากเล่มอื่น", []
        self.read(self.new, [item("P1", WRENCH)], warehouses=[{"code": "02", "name": "ชื่อจากเล่มอื่น"}])
        with mock.patch.object(self.sync, "_upsert", lambda doctype, one, values, current=None: seen.append((one, values.get("express_code"))) or real(doctype, one, values, current)):
            self.land(self.old)
        self.assertEqual([code for one, code in seen if one == place], ["02"])

    def test_the_mark_of_the_book_it_came_from_is_kept(self):
        """停用时记着是甲的，甲已从名单撤掉、隔了一本才撞上编码：让出编码后仍记着甲。撞上的是别的那本留着编码的，也不拿它的记号盖掉另建那件的。"""
        self.three()
        self.read(self.old, [item("P1", FILE)])
        self.read(self.third, [item("P2", SAW)])
        self.read(self.new, [item("P1", WRENCH)])
        self.land(self.old)
        name = self.in_use()["P1"]
        self.land(self.third)
        self.assertEqual(self.table[name]["express_claimed_from"], f"away:{self.old}")
        values = {"product_name": WRENCH, "express_code": "P1", "express_company": CO, "ledger": "express", "is_active": 1}
        for _twice in range(2):
            made = self.sync._claim_locked("ERP Product", CO, {"key": self.new, "label": "T9"}, dict(values), "P1")
            self.assertEqual((self.table[made]["express_claimed_from"], len(self.table)), (f"{self.new}|P1", 3))
        self.computer([book(path=OTHER, uid="vsn:9/9"), book(path=THIRD, uid="vsn:8/8")])
        self.land(self.new)
        self.assertEqual((self.table[name]["express_claimed_from"], self.table[name]["express_code"]), (f"away:{self.old}|P1", None))

    def test_the_only_warehouse_already_taken_is_not_taken_again_as_the_main_one(self):
        places = fake.STATE.db.table("ERP Warehouse")
        places["W1"] = {"name": "W1", "company": CO, "warehouse_name": "สาขา", "is_active": 1}
        self.read(self.old, warehouses=[{"code": "02", "name": "สาขา"}, {"code": "01", "name": "หลัก"}], settings={"mainloc": "01"})
        self.land(self.old)
        self.assertEqual((places["W1"]["express_code"], len(places)), ("02", 2))

    def test_mrerp_still_takes_over_what_express_left_without_a_code(self):
        """换到 MR.ERP：Express 让出编码、没编码的旧档，站点只有一家公司时照旧按名称接上（行为没变）。"""
        for name in list(fake.STATE.db.table("ERP Company")):
            fake.STATE.db.table("ERP Company")[name]["is_active"] = int(name == CO)
        self.table["LEFT"] = {"name": "LEFT", "product_name": FILE, "express_company": CO, "is_active": 0, "express_claimed_from": f"away:{self.old}|P1", "ledger": "express"}
        with mock.patch.object(facts, "load", lambda key: {"products": [item("M7", FILE)], "units": [], "warehouses": [], "departments": []}):
            self.land("", "MR.ERP", ledger="mrerp")
        self.assertEqual(self.in_use(), {"M7": "LEFT"})

    def test_by_name_alone_two_units_are_two_items(self):
        """没有对照时按名称接：同名、单位不同的两件各接各的，不因为名称重复就都不接。"""
        self.enterContext(mock.patch.object(self.records, "load", lambda company, key: {}))
        self.read(self.old, [item("P1", FILE), item("P2", FILE, unit="02")])
        self.read(self.new, [item("P1", WRENCH), item("P2", SAW), item("P8", FILE)])
        self.round_trips(times=0)
        self.land(self.new)
        self.read(self.old, [item("P7", FILE), item("P2", FILE, unit="02")])
        used = self.in_use()["P8"]
        self.land(self.old)
        self.assertEqual(self.in_use()["P7"], used)

    def test_warehouses_and_departments_changed_at_random_keep_every_record(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                self.setUp()
                self.sites()
                rnd, home = random.Random(seed), {}
                books, data = self.three(), {}
                for key in books:
                    data[key] = [{"code": f"0{n}", "name": rnd.choice("กขค")} for n in range(1, 4)]
                    self.read(key, warehouses=data[key], departments=data[key])
                for step in range(16):
                    key = rnd.choice(books)
                    if rnd.random() < .15 and len(data[key]) < 6:   # 账本里新增一个，名称可以和别的一样；排在最前
                        data[key] = [{"code": f"0{len(data[key]) + 1}", "name": rnd.choice("กขค")}, *data[key]]
                        self.read(key, warehouses=data[key], departments=data[key])
                    self.land(key)
                    for doctype, title in (("ERP Warehouse", "warehouse_name"), ("ERP Department", "department_name")):
                        used = self.in_use(doctype)
                        self.assertEqual({code: fake.STATE.db.table(doctype)[name][title] for code, name in used.items()}, {row["code"]: row["name"] for row in data[key]})
                        for code, name in used.items():
                            self.assertEqual(home.setdefault((doctype, key, code), name), name)
                        self.assertLessEqual(len(fake.STATE.db.table(doctype)), 18)

    def test_records_of_a_book_are_overwritten_and_only_so_many_are_kept(self):
        self.read(self.old, [item("P1", FILE)])
        self.land(self.old)
        self.assertTrue(self.records.exists(CO, self.old))
        for number in range(20):
            self.records.note(CO, f"{number:040x}")
        self.assertEqual(len(list(Path(frappe.get_site_path("private", self.records.FOLDER)).iterdir())), self.records.BOOKS)
        self.records.note(CO, "../x")   # 键不合法：不存
        self.assertEqual(self.records.load(CO, "../x"), {})

    def test_unwritten_movements_on_the_retired_copy_count_for_the_code(self):
        """审查：同码两条，停用那条上还有没写进账本的单：算在这个编码上，不因为清成 0 就少了。"""
        seen = {}
        for name, active in (("USED", 1), ("DUP", 0)):
            self.table[name] = {"name": name, "product_name": FILE, "express_code": "P1", "express_company": CO, "express_stock": 1, "is_active": active}
        with mock.patch.object(self.sync, "_pending", lambda company, products, places, others=None, *_book: seen.update(products=products, others=others) or {}):
            self.sync._stock(CO, {"01": "W"}, [])
            self.assertEqual(seen, {"products": {"P1": "USED"}, "others": {"USED": "P1", "DUP": "P1"}})

    def test_a_warehouse_is_taken_by_one_code_only(self):
        names = {}
        for _twice in range(2):
            self.sync._add_named(names, " สาขา ", "W1")
        self.assertEqual([self.sync._next_named(names, "สาขา") for _twice in range(2)], ["W1", None])

    def test_what_is_written_into_a_book_keeps_note_of_its_code(self):
        """写进不是现用的那本、撞码另建的：记着那本里的编码；同名的两件各一条，再写一次各认各的，记号还在；换过去接上，换回来不多建。"""
        self.sites()
        self.read(self.old, [item("P1", WRENCH), item("P2", SAW)])
        self.read(self.new, [item("P1", FILE), item("P2", FILE)])
        self.land(self.old)
        write = lambda code: self.sync._claim_locked("ERP Product", CO, {"key": self.new, "label": "T9"}, {"product_name": FILE, "express_code": code, "express_company": CO,  # noqa: E731
                                                                                                            "ledger": "express", "is_active": 1, "base_unit": "ชิ้น"}, code)
        made = {code: write(code) for code in ("P1", "P2")}
        self.assertEqual(len(set(made.values())), 2)
        self.assertEqual({code: write(code) for code in ("P2", "P1")}, made)
        self.assertEqual({code: self.table[name]["express_claimed_from"] for code, name in made.items()}, {code: f"{self.new}|{code}" for code in made})
        self.table["OLD"] = {**self.table[made["P1"]], "name": "OLD", "express_claimed_from": self.new, "creation": datetime(2000, 1, 1)}   # 以前不带编码的旧记号，建得更早
        self.assertEqual(write("P2"), made["P2"])
        del self.table["OLD"]
        self.land(self.new)
        self.assertEqual(self.in_use(), made)
        self.land(self.old)
        self.assertEqual({code: write(code) for code in ("P1", "P2")}, made)   # 停用的又写进去：还是那两条，启用
        self.assertEqual([self.table[name]["is_active"] for name in made.values()], [1, 1])
        self.assertEqual(len(self.table), 4)

    def test_the_code_shown_in_the_erp_comes_back_when_only_one_book_is_left(self):
        """换回来时那本已从名单撤掉、只剩一本：编码与 ERP 物料编号一起回来。"""
        self.read(self.old, [item("P1", FILE)])
        self.read(self.new, [item("P1", WRENCH)])
        self.land(self.old)
        self.land(self.new)
        self.land(self.old)
        self.assertEqual({(row["product_name"], row.get("code"), row.get("express_code")) for row in self.table.values()}, {(FILE, "P1", "P1"), (WRENCH, None, None)})

    def round_trips(self, doctype="ERP Product", times=4):
        """几家公司的站点，来回换几次：条数不变，每个编码都回到原来那条。"""
        self.sites()
        self.land(self.old)
        table = fake.STATE.db.table(doctype)
        before, total = {row["express_code"]: name for name, row in table.items()}, None
        for _round in range(times):
            self.land(self.new)
            total = total or len(table)
            self.land(self.old)
            self.assertEqual(({row["express_code"]: name for name, row in table.items() if row["is_active"]}, len(table)), (before, total))
        return before

    def test_same_named_warehouses_and_departments_are_taken_oldest_first(self):
        """审查：第一次接账本，本地两个同名仓、账本一个，接先建的那个；换过去再换回来，两个同名的编码不对调。"""
        places = fake.STATE.db.table("ERP Warehouse")
        for number in (1, 2):
            places[f"W{number}"] = {"name": f"W{number}", "company": CO, "warehouse_name": "สาขา", "is_active": 1, "creation": f"2026-10-0{number}"}
        self.read(self.old, warehouses=[{"code": "05", "name": "สาขา"}])
        self.sync._warehouses(CO, "T9", facts.load(self.old), "express", None)
        self.assertEqual([places[name].get("express_code") for name in ("W1", "W2")], ["05", None])
        rows = [{"code": code, "name": name} for code, name in (("01", "หลัก"), ("02", "สาขา"), ("03", "สาขา"))]
        others = [{**row, "name": "อื่น" + row["code"]} for row in rows]
        for doctype in ("ERP Warehouse", "ERP Department"):
            with self.subTest(doctype=doctype):
                self.setUp()
                self.read(self.old, warehouses=rows, departments=rows)
                self.read(self.new, warehouses=others, departments=others)
                self.round_trips(doctype)

    def test_two_records_of_one_code_keep_using_the_older_one(self):
        """审查：ERP 里已有两个同码的仓库、部门（以前账本两行同码时建的）：照旧用先建的，结存不跑到后建的上面。只有一本账套的公司也一样。"""
        self.old, = self.computer([book()])
        for doctype, title in (("ERP Warehouse", "warehouse_name"), ("ERP Department", "department_name")):
            for number in (1, 2):
                fake.STATE.db.table(doctype)[f"W{number}"] = {"name": f"W{number}", "company": CO, title: "เดิม", "department_code": f"0{number}", "express_code": "01",
                                                              "express_book": "T9", "ledger": "express", "is_active": 1, "creation": f"2026-10-0{number}"}
        rows = [{"code": "01", "name": "ใหม่"}]
        self.read(self.old, warehouses=rows, departments=rows)
        self.land(self.old)
        self.assertEqual(self.places, {"01": "W1"})
        for doctype, title in (("ERP Warehouse", "warehouse_name"), ("ERP Department", "department_name")):
            self.assertEqual([fake.STATE.db.table(doctype)[name][title] for name in ("W1", "W2")], ["ใหม่", "เดิม"])

    def test_the_noted_code_only_counts_for_its_own_book_name_and_unit(self):
        from pearnly_erp_portal.express import book_switch

        landing = book_switch.Landing(fake.STATE.db.table("ERP Company")[CO], "T9", self.old, {}, self.new)
        self.assertEqual([landing.left_here(mark) for mark in (f"away:{self.old}|P1", f"{self.old}|P1", "away:-|P1", f"away:{self.new}|P1", f"away:{self.old}", None)],
                         ["P1", "P1", "P1", "", "", ""])
        rows = {"P1": [("A", FILE, None, "กล่อง"), ("B", SAW, None, "ชิ้น"), ("C", FILE, None, "ชิ้น")]}
        self.assertEqual([landing.returning(rows, code, FILE, "", "ชิ้น") for code in ("P1", "P2")], ["C", None])
        self.table["X"] = {"name": "X", "product_name": FILE, "express_company": CO, "is_active": 0, "express_claimed_from": f"away:{self.old}|P9"}
        values = {"product_name": FILE, "express_code": "P1"}
        self.assertIsNone(self.sync._apart_already(CO, {"key": self.old}, values))   # 同名、记着别的编码的不是它
        self.table["X"]["express_claimed_from"] = f"away:{self.old}|P1"
        self.assertEqual(self.sync._apart_already(CO, {"key": self.old}, values), "X")

    def test_same_named_items_claimed_from_another_book_are_not_made_again(self):
        """审查：写入前从旧本认领来的两件同名货，编码在现用那本里都是别的：让出编码时记着原编码，换到旧本认回来，不另建。"""
        for name in (CO, "CO-2"):
            fake.STATE.db.table("ERP Company").setdefault(name, {"name": name})["is_active"] = 1
        self.read(self.old, [item("P1", FILE), item("P2", FILE)])
        self.read(self.new, [item("P1", WRENCH), item("P2", SAW)])
        for number in (1, 2):
            self.table[f"C{number}"] = {"name": f"C{number}", "product_name": FILE, "express_code": f"P{number}", "code": f"P{number}", "express_company": CO,
                                        "is_active": 1, "ledger": "express", "base_unit": "ชิ้น", "express_claimed_from": self.old}
        self.land(self.new)
        self.assertEqual([self.table[f"C{number}"]["express_claimed_from"] for number in (1, 2)], [f"{self.old}|P1", f"{self.old}|P2"])
        self.land(self.old)
        self.assertEqual(([self.table[f"C{number}"]["express_code"] for number in (1, 2)], len(self.table)), (["P1", "P2"], 4))

    def test_every_kind_of_same_name_goes_back_to_its_own_record(self):
        """h5-merge 点名的几种：三件同名；同名但单位、条码不同；新本里另有同名的。"""
        others = [item("P1", WRENCH), item("P2", SAW)]
        cases = {"三件": ([item(f"P{n}", FILE) for n in range(3)], [item(f"P{n}", f"อื่น {n}") for n in range(3)]),
                 "单位不同": ([item("P1", FILE), item("P2", FILE, unit="02")], others),
                 "条码不同": ([item("P1", FILE, barcode="885001"), item("P2", FILE, barcode="885002")], others),
                 "新本也有一件": ([item("P1", FILE), item("P2", FILE)], [item("P1", FILE, unit="02"), item("P2", SAW)]),
                 "新本另有两件": ([item("P1", FILE), item("P2", FILE)], [*others, item("P8", FILE), item("P9", FILE)])}
        for case, (old, new) in cases.items():
            with self.subTest(case=case):
                self.setUp()
                self.read(self.old, old)
                self.read(self.new, new)
                self.round_trips()

    def test_parties_of_the_same_name_or_tax_id_go_back_to_their_own_record(self):
        party = lambda code, name, tax="": {"code": code, "name": name, "tax_id": tax, "branch": "00000"}  # noqa: E731
        for side, doctype in (("customers", "ERP Customer"), ("suppliers", "ERP Supplier")):
            for tax in ("", base.SUPPLIER):
                with self.subTest(side=side, tax=bool(tax)):
                    self.setUp()
                    self.read(self.old, **{side: [party("C1", "ป้าแดง", tax), party("C2", "ป้าแดง", tax)]})
                    self.read(self.new, **{side: [party("C1", "คนอื่น"), party("C2", "อีกคน")]})
                    self.round_trips(doctype)

    def test_going_back_before_the_switch_finished(self):
        """换过去只落了几条就断了、又换回来：两件同名的都回到原来那条，不多建。"""
        for stop in range(5):
            with self.subTest(stop=stop):
                self.setUp()
                self.read(self.old, [item("P1", FILE), item("P2", FILE)])
                self.read(self.new, [item("P1", WRENCH), item("P2", SAW)])
                before, real, done = self.round_trips(times=0), self.sync._upsert, []

                def cut_off(*given, **more):
                    if len(done) >= stop:
                        raise RuntimeError
                    done.append(1)
                    return real(*given, **more)

                with mock.patch.object(self.sync, "_upsert", cut_off):
                    try:
                        self.land(self.new)
                    except RuntimeError:
                        pass
                self.land(self.old)
                self.assertEqual({row["express_code"]: name for name, row in self.table.items() if row["is_active"]}, before)
                self.assertLessEqual(len(self.table), 4)

    def test_the_stock_of_same_named_items_goes_on_in_their_own_records(self):
        """结存接得上：换走时各自清成 0，换回来各自补回自己的数，不串。"""
        balances, moves = fake.STATE.db.table("ERP Stock Balance"), []
        self.sync.stock.BALANCE, self.sync.stock_contracts.ADJUST, self.moving = "ERP Stock Balance", "adjust", True

        def move(**given):
            key = (given["product"], given["warehouse"])
            row = balances.setdefault("|".join(key), {"name": "|".join(key), "product": key[0], "warehouse": key[1], "qty_on_hand": 0})
            row["qty_on_hand"] += given["qty"]
            moves.append(key[0])

        self.sync.stock.apply_movement = move
        place, stock = [{"code": "01", "name": "หลัก"}], lambda *rows: [{"code": code, "loccod": "01", "qty": qty} for code, qty in rows]
        self.read(self.old, [item("P1", FILE), item("P2", FILE)], warehouses=place, stock=stock(("P1", "7"), ("P2", "4")))
        self.read(self.new, [item("P1", WRENCH), item("P2", SAW)], warehouses=place, stock=stock(("P1", "3"), ("P2", "9")))
        before = self.round_trips(times=0)
        held = lambda: {name: sum(row["qty_on_hand"] for row in balances.values() if row["product"] == name) for name in before.values()}  # noqa: E731
        self.assertEqual(held(), {before["P1"]: 7, before["P2"]: 4})
        for _round in range(3):
            self.land(self.new)
            self.assertEqual(held(), {before["P1"]: 0, before["P2"]: 0})
            self.land(self.old)
            self.assertEqual(held(), {before["P1"]: 7, before["P2"]: 4})

    def test_the_stock_of_one_code_goes_to_the_record_in_use(self):
        """退过旧版留下的同码两条：结存记在用着的那条上，停用的清成 0，不管哪条先建；账本自己对不上的物料两条都不动。"""
        self.sync.stock.BALANCE, self.sync.stock_contracts.ADJUST, self.moving = "ERP Stock Balance", "adjust", True
        balances = fake.STATE.db.table("ERP Stock Balance")

        def move(**given):
            balances[f"{given['product']}|{given['warehouse']}"]["qty_on_hand"] += given["qty"]

        self.sync.stock.apply_movement = move
        self.read(self.old, [item("P1", FILE)], warehouses=[{"code": "01", "name": "หลัก"}], stock=[{"code": "P1", "loccod": "01", "qty": "5"}])
        self.land(self.old, stale=True)
        used, = self.table.values()
        place, = fake.STATE.db.table("ERP Warehouse")
        for made in (datetime(2000, 1, 1), datetime(2099, 1, 1)):
            for differences, wanted in ((None, [5, 0]), ({"P1": (5, 6)}, [7, 3])):
                with self.subTest(made=made, differences=differences):
                    self.table["DUP"] = {**used, "name": "DUP", "is_active": 0, "units": [], "creation": made}
                    balances.clear()
                    for name, qty in ((used["name"], 7), ("DUP", 3)):
                        balances[f"{name}|{place}"] = {"name": f"{name}|{place}", "product": name, "warehouse": place, "qty_on_hand": qty}
                    with mock.patch.object(self.sync, "_pending", lambda *a: {}):
                        self.sync._stock(CO, {"01": place}, [{"code": "P1", "loccod": "01", "qty": "5"}], differences)
                    self.assertEqual([balances[f"{name}|{place}"]["qty_on_hand"] for name in (used["name"], "DUP")], wanted)

    def test_warehouses_and_departments_of_the_same_name_do_not_pile_up(self):
        rows = lambda *names: [{"code": f"0{n}", "name": name} for n, name in enumerate(names, start=1)]  # noqa: E731
        self.read(self.old, warehouses=rows("ก", "ก"), departments=rows("ก", "ก"))
        self.read(self.new, warehouses=rows("ข", "ค"), departments=rows("ข", "ค"))
        for _round in range(3):
            self.land(self.old)
            for doctype in ("ERP Warehouse", "ERP Department"):
                self.assertEqual(sorted(row["express_code"] for row in fake.STATE.db.table(doctype).values() if row["is_active"]), ["01", "02"])
            self.land(self.new)
        self.assertEqual([len(fake.STATE.db.table(doctype)) for doctype in ("ERP Warehouse", "ERP Department")], [4, 4])

    def test_an_item_renamed_in_its_own_book_while_away_is_still_recognised(self):
        """TK01 让出编码以后，旧本里改了名：换回去照编码与以前的名称认回，名称跟着改；编码在旧本里给了另一件的不认。"""
        fake.STATE.db.table("ERP Company")["CO-2"] = {"name": "CO-2", "is_active": 1}
        fake.STATE.db.table("ERP Company")[CO]["is_active"] = 1
        self.read(self.old, [item("PN00090", FILE), item("PN00091", SAW)])
        self.land(self.old)
        file, saw = (self.by_name()[name]["name"] for name in (FILE, SAW))
        self.read(self.new, [item("PN00090", WRENCH), item("PN00091", "อื่น")])
        self.land(self.new)
        self.read(self.old, [item("PN00090", "ตะไบ ใหม่")])
        self.read(self.old, [item("PN00090", "ตะไบ ใหม่"), item("PN00091", "ของคนละชิ้น")])
        self.land(self.old)
        now = self.by_name()
        self.assertEqual((now["ตะไบ ใหม่"]["name"], now[SAW]["name"], now[SAW]["is_active"], now["ของคนละชิ้น"]["name"] == saw), (file, saw, 0, False))

    def test_the_names_of_deleted_codes_do_not_grow_without_end(self):
        from pearnly_erp_portal.express import book_switch

        with mock.patch.object(book_switch, "GONE_CODES", 3):
            for number in range(6):
                self.read(self.old, [item(f"X{number}", f"ของ {number}"), item("KEEP", SAW)])
        self.assertEqual(list(facts.load(self.old)["names_gone"]["products"]), ["X2", "X3", "X4"])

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
        """旧年度那本已经从名单里撤了，只剩新的一本，升级前又没记过上次落的是哪一本：按账套名认出换过。"""
        before = self.first()
        fake.STATE.db.table("DefaultValue").clear()
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        self.read(self.new, [item("PN00090", WRENCH)])
        self.land(self.new, "T9-70")
        now = self.by_name()
        self.assertEqual((now[FILE]["name"], now[FILE]["express_code"], now[FILE]["express_claimed_from"]), (before[FILE]["name"], None, "away:-|PN00090"))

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
        balances["B6"] = {"name": "B6", "product": now[WRENCH]["name"], "warehouse": "WH-BACK", "qty_on_hand": 2}   # 人又启用了的仓不清
        balances["B5"] = {"name": "B5", "product": "LOCAL", "warehouse": "WH-OLD", "qty_on_hand": 9}
        fake.STATE.db.table("ERP Warehouse").update({"WH-OLD": {"name": "WH-OLD", "company": CO, "is_active": 0, "express_book": "T9", "warehouse_name": "เก่า"},
                                                     "WH-BACK": {"name": "WH-BACK", "company": CO, "is_active": 1, "express_book": "T9", "warehouse_name": "เปิดเอง"},
                                                     "WH-1": {"name": "WH-1", "company": CO, "is_active": 1, "express_book": "T9", "express_code": "01", "warehouse_name": "1"}})
        self.read(self.new, [item("PN00090", WRENCH)], warehouses=[{"code": "01", "name": "1"}], stock=[{"code": "PN00090", "loccod": "01", "qty": "3"}])
        self.moving = True
        self.land(self.new)
        self.assertEqual(sorted(moves), sorted([(now[FILE]["name"], -7.0), (now[WRENCH]["name"], 3.0), (now[WRENCH]["name"], -6.0)]))


class WithoutRecords(Switch):
    """没有对照（丢了、升级前就换过的）时照档上的记号与名称认：对照那几条以外的同一套用例。"""
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(self.records, "load", lambda company, key: {}))


for _name in [name for name in dir(Switch) if name.startswith("test_") and any(part in name for part in (
        "three_books", "at_random", "added_later", "records", "the_first_switch", "writing_into_a_book_uses", "is_not_put_aside", "whose_code_means", "with_another_name", "cut_off_and_undone", "cannot_be_kept", "mrerp_made_another", "older_shape", "claimed_under_another"))]:
    setattr(WithoutRecords, _name, None)


class OneCompany(Switch):
    """同一套用例，站点上只有这一家公司：没编码的本地档可以认领，走的是另一条路。"""
    OTHERS = ()


if __name__ == "__main__":
    unittest.main()
