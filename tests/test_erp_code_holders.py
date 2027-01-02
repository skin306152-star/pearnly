"""回执挂码时，编码被别的档占着（12-30 D-274，`express/code_holders.py`）：回执先到、同步先到两种次序，都只留一条在用的，结存不算两遍。

回执走真的 `push.link_products` / `push.link_party`，重读走真的 `masters._store`，落库走真的 `masters.apply`；库与流水是替身（同 `test_erp_book_switch`）。
"""
import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import test_erp_book_switch as switch
from test_erp_book_switch import CO, OTHER, WRENCH, book, facts, fake, frappe, item

PLACES = {"warehouses": [{"code": "01", "name": "หลัก"}]}
NEW, OLDER = "สินค้าเทียบชื่อ 17C", "ของเก่า PK24D"
PUR, SALE = "Purchase Document", "ERP Sales Document"


class Holders(switch.Switch):
    locals().update({name: None for name in dir(switch.Switch) if name.startswith("test_")})

    def setUp(self):
        super().setUp()
        self.push = self.real_push()
        table = fake.STATE.db.table
        table("ERP Company").update({CO: {**table("ERP Company")[CO], "is_active": 1, "express_linked_at": "2026-01-01 00:00:00"},
                                     "CO-9": {"name": "CO-9", "is_active": 1}})   # 站点上不止一家：同步不认领本地档
        self.balances, self.waiting = table("ERP Stock Balance"), []
        self.sync.stock.MOVEMENT, self.sync.stock.BALANCE, self.sync.stock_contracts.ADJUST = "ERP Stock Movement", "ERP Stock Balance", "adjust"
        self.sync.stock.apply_movement = self.move
        self.queued = []   # 并走以后把图带过去的后台任务（01-02）
        patched = mock.patch.object(frappe, "enqueue", lambda method, **given: self.queued.append((method.rsplit(".", 1)[1], given.get("gone"), given.get("stays"))), create=True)
        patched.start()
        self.addCleanup(patched.stop)
        self.sync.stock.resolve_factor = self.factor

    def real_push(self):
        """真的 `push`（`MasterSync` 给主档那边的是替身）：同 `PushModule` 的取法。"""
        package = sys.modules["pearnly_erp_portal.express"]
        kept = {name: getattr(package, name) for name in ("push", "target") if hasattr(package, name)}
        with mock.patch.dict(sys.modules):
            for name in [name for name in sys.modules if name.startswith("pearnly_erp_portal.inventory") or name in (
                    "pearnly_erp_portal.express.push", "pearnly_erp_portal.express.target")]:
                del sys.modules[name]
            push = importlib.import_module("pearnly_erp_portal.express.push")
        for name, module in kept.items():
            setattr(package, name, module)
        return push

    def factor(self, item, unit=None, company=None, source=None, day=None):
        base = item.base_unit or item.unit
        if unit and unit != base and unit not in self.packs:
            raise frappe.ValidationError(unit)
        return base, switch.base.E.d(1 if not unit or unit == base else self.packs[unit])

    packs = {}

    def move(self, **given):
        moves = fake.STATE.db.table("ERP Stock Movement")
        moves[f"M{len(moves)}"] = {"name": f"M{len(moves)}", "product": given["product"], "warehouse": given["warehouse"], "ref_id": given.get("ref_id"),
                                    "ref_type": given.get("ref_type"), "qty_base": given["qty"], "qty": given["qty"], "unit": given.get("unit")}
        key = f"{given['product']}|{given['warehouse']}"
        self.balances.setdefault(key, {"name": key, "product": given["product"], "warehouse": given["warehouse"], "qty_on_hand": 0})["qty_on_hand"] += float(given["qty"])

    def pending(self, company, products, places, others=None, *_book):
        code_of = {**(others or {}), **{name: code for code, name in products.items()}}
        found = {}
        for name, qty, _document in self.waiting:
            if name in code_of:
                found[(code_of[name], "01")] = found.get((code_of[name], "01"), 0) + switch.base.E.d(qty)
        return found

    def sync_once(self, key, rows, label="T9"):
        """这本此刻是 ``rows``（``[(编码, 名称, 结存)]``，第四栏是单位码）：重读一次、落库一次。"""
        self.read(key, [item(code, name, *unit) for code, name, _qty, *unit in rows], stock=[{"code": code, "loccod": "01", "qty": str(qty)} for code, _name, qty, *_unit in rows], **PLACES)
        with mock.patch.object(self.sync, "_pending", self.pending):
            self.apply_with_stock(key, label)
        self.place = self.places["01"]

    def ticket(self, title=NEW, qty=6, name="PUR-1", product="PRD-NEW", doctype=PUR, unit="ชิ้น"):
        """一张随单新建了 ``title`` 的单，还没写进账本；库存流水已经记了。"""
        table = fake.STATE.db.table
        if product not in self.table:
            self.table[product] = {"name": product, "product_name": title, "code": "P-000053", "base_unit": unit, "unit": unit, "is_active": 1, "origin": "purchase",
                                   "creation": switch.datetime(2026, 10, 22)}
        table(doctype)[name] = {"name": name, "company": CO}
        table(self.push.LINES[doctype])[name + "-1"] = {"name": name + "-1", "parent": name, "parenttype": doctype, "idx": 1, "product": product, "description": title,
                                                        "item_type": "goods", "qty": qty}
        self.move(product=product, warehouse=self.place, qty=qty if doctype == PUR else -qty, ref_id=name, ref_type="purchase")
        self.waiting.append((product, qty if doctype == PUR else -qty, name))
        return product

    def receipt(self, code, key, title=NEW, name="PUR-1", doctype=PUR, created=True, ledger="express", seq=True):
        """电脑回执：写进 ``key`` 那本，编码是 ``code``。``seq``：直写带行序号，代录没有。"""
        self.waiting = [row for row in self.waiting if row[2] != name]
        self.push.link_products(doctype, name, CO, [{**({"seq": 1} if seq else {}), "name": title, "code": code}], {code} if created else set(), ledger, key)

    def used(self, title=NEW):
        return [row for row in self.table.values() if row["product_name"] == title and row["is_active"]]

    def on_hand(self, title=NEW):
        """这个名称的几条（停用的也算）各仓结存。"""
        return [balance["qty_on_hand"] for balance in self.balances.values() if self.table[balance["product"]]["product_name"] == title and balance["qty_on_hand"]]

    def switched(self, held=True):
        """旧本里 PN00092 是别的货；换到新本，新本还没有这个编码：旧物料停用、编码留着。"""
        self.sync_once(self.old, [("PN00090", WRENCH, 3), *([("PN00092", OLDER, 4)] if held else [])])
        self.sync_once(self.new, [("PN00090", WRENCH, 3)], "T9-70")

    def test_the_receipt_comes_first(self):
        """真机那张（12-30）：随单新建的物料写成 PN00092，这个编码还挂在旧账套停用的另一件上。"""
        for seq in (True, False):
            for doctype in (PUR, SALE):
                with self.subTest(seq=seq, doctype=doctype):
                    self.setUp()
                    self.switched()
                    older = next(row for row in self.table.values() if row["product_name"] == OLDER)
                    self.assertEqual((older["express_code"], older["is_active"]), ("PN00092", 0))
                    made = self.ticket(doctype=doctype)
                    self.receipt("PN00092", self.new, doctype=doctype, seq=seq)
                    qty = 6 if doctype == PUR else -6
                    for _round in range(2):
                        self.sync_once(self.new, [("PN00090", WRENCH, 3), ("PN00092", NEW, qty)], "T9-70")
                        self.assertEqual([(row["name"], row["express_code"]) for row in self.used()], [(made, "PN00092")])
                        self.assertEqual(self.on_hand(), [qty])
                    self.assertEqual((older["product_name"], older["is_active"], older["express_code"], older["code"], older["express_claimed_from"]),
                                     (OLDER, 0, None, None, f"away:{self.old}|PN00092"))
                    total = len(self.table)
                    for _round in range(2):   # 换回来认回原来那条，再换过去还是这一条，不越建越多
                        self.sync_once(self.old, [("PN00090", WRENCH, 3), ("PN00092", OLDER, 4)])
                        self.assertEqual((self.in_use()["PN00092"], self.used(), self.on_hand(), self.on_hand(OLDER)), (older["name"], [], [], [4]))
                        self.sync_once(self.new, [("PN00090", WRENCH, 3), ("PN00092", NEW, qty)], "T9-70")
                        self.assertEqual((self.in_use()["PN00092"], self.on_hand(), self.on_hand(OLDER)), (made, [qty], []))
                    self.assertEqual(len(self.table), total)

    def test_the_sync_comes_first(self):
        """单还没回执，同步已读到新编码、另建了一条：回执到了以后编码与结存都归单上那条，同步建的停用、清成 0。"""
        for held in (True, False):
            with self.subTest(held=held):
                self.setUp()
                self.switched(held)
                made = self.ticket()
                rows = [("PN00090", WRENCH, 3), ("PN00092", NEW, 6)]
                self.sync_once(self.new, rows, "T9-70")
                self.assertEqual(len(self.used()), 2)
                copy = next(row for row in self.used() if row["name"] != made)
                self.receipt("PN00092", self.new)
                self.assertEqual(self.on_hand(), [6])   # 停用的那条当场清成 0，不等下一次同步
                for _round in range(2):
                    self.sync_once(self.new, rows, "T9-70")
                    self.assertEqual([row["name"] for row in self.used()], [made])
                    self.assertEqual((self.on_hand(), copy["is_active"], copy["express_code"]), ([6], 0, None))
                self.assertEqual(fake.STATE.db.table("Purchase Line")["PUR-1-1"]["product"], made)
                total = len(self.table)
                for _round in range(2):
                    self.sync_once(self.old, [("PN00090", WRENCH, 3), ("PN00092", OLDER, 4)])
                    self.sync_once(self.new, rows, "T9-70")
                    self.assertEqual(([row["name"] for row in self.used()], self.on_hand()), ([made], [6]))
                self.assertEqual(len(self.table), total + (not held))

    def test_stock_documents_counts_and_pos_days(self):
        """出入库、盘点、收银日汇总：同一处，两种次序都只留单上那件。同一张回执再来一次（修订重写）什么都不变。"""
        for doctype in (self.push.STOCK, self.push.COUNT, self.push.POS_DAY):
            for first in ("receipt", "sync"):
                with self.subTest(doctype=doctype, first=first):
                    self.setUp()
                    self.switched()
                    made, rows = self.ticket(), [("PN00092", NEW, 6)]
                    fake.STATE.db.table("Purchase Line").clear()
                    self.waiting = []
                    lines = {NEW: (made, NEW)} if doctype == self.push.POS_DAY else [(made, NEW)]
                    link = lambda: self.push.link_products(doctype, "DOC-1", CO, [{"seq": 1, "name": NEW, "code": "PN00092"}], {"PN00092"}, "express", self.new)  # noqa: E731
                    with mock.patch.object(self.push, "_product_lines", lambda *a: lines):
                        if first == "sync":
                            self.sync_once(self.new, rows, "T9-70")
                        link()
                        before = {name: dict(row) for name, row in self.table.items()}
                        link()
                        self.assertEqual(self.table, before)
                    self.sync_once(self.new, rows, "T9-70")
                    self.assertEqual(([row["name"] for row in self.used()], self.on_hand()), ([made], [6]))

    def test_the_stock_card_follows_the_item_that_stays(self):
        """库存单行上附的库存卡先更新到了随单新建的那条（01-01）：并走以后对留下的那条再更新一次；采购单没有这一格，不排。"""
        rows, again = {"ERP Stock Entry Line": [SimpleNamespace(stock_card="FILE-1")]}, []
        cards = mock.Mock(queue_entry=again.append)
        real = frappe.get_all
        for doctype, queued in ((self.push.STOCK, ["STE-1"]), (PUR, [])):
            with self.subTest(doctype=doctype):
                again.clear()
                receipt = mock.Mock(product={"express_code": None}, holders=[])
                receipt.decide.return_value = (self.push.code_holders.MERGE, {"name": "KEEP"})
                with mock.patch.dict(sys.modules, {"pearnly_erp_portal.products.stock_card": cards}), \
                        mock.patch.object(frappe, "_dict", SimpleNamespace, create=True), \
                        mock.patch.object(sys.modules["pearnly_erp_portal.products"], "stock_card", cards, create=True), \
                        mock.patch.object(self.push, "_product_lines", return_value=[("LOCAL", NEW)]), \
                        mock.patch.object(self.push, "_used_by_others", return_value=False), mock.patch.object(self.push, "_moved_elsewhere", return_value=False), \
                        mock.patch.object(self.push.rewritten, "in_old", return_value=False), \
                        mock.patch.object(frappe, "get_all", lambda table, *a, **k: rows[table] if table in rows else real(table, *a, **k)), \
                        mock.patch.object(self.push.code_holders, "Receipt", return_value=receipt):
                    self.table["LOCAL"] = {"name": "LOCAL", "product_name": NEW, "express_code": None, "express_company": CO, "is_active": 1}
                    self.receipt("PN1", self.old, name="STE-1", doctype=doctype)
                receipt.merge.assert_called_once()
                self.assertEqual([(row.name, [line.stock_card for line in row.lines]) for row in again], [(name, ["FILE-1"]) for name in queued])

    def test_the_pictures_follow_to_the_item_that_stays(self):
        """两条并成一条以后，排一次把库存卡与物料图片带过去（用户 01-02）：停用的那条 → 留下的那条；没有并的不排。"""
        self.switched()
        rows = [("PN00090", WRENCH, 3), ("PN1", NEW, 6)]
        made = self.ticket()
        self.sync_once(self.new, rows)   # 同步先到，照新编码另建了一条
        before = {row["name"] for row in self.used()}
        self.assertEqual((len(before), self.queued), (2, []))
        self.receipt("PN1", self.new)
        stays = [row["name"] for row in self.used()]
        self.assertEqual(len(stays), 1)
        self.assertEqual(self.queued, [("merged", (before - set(stays)).pop(), stays[0])])
        self.assertIn(made, before)

    def test_the_copy_the_sync_made_is_already_on_another_document(self):
        """回执晚到，同步建的那条已被别的单用上：单据改指它，随单建的停用；随单建的那条也在别的单上时留随单建的。"""
        for both in (False, True):
            with self.subTest(both=both):
                self.setUp()
                self.switched()
                made = self.ticket()
                rows = [("PN00092", NEW, 6)]
                self.sync_once(self.new, rows, "T9-70")
                copy = next(row["name"] for row in self.used() if row["name"] != made)
                self.ticket(name="PUR-2", product=copy, qty=1)
                if both:
                    self.ticket(name="PUR-3", qty=2)
                self.receipt("PN00092", self.new)
                stays, goes = (made, copy) if both else (copy, made)
                self.assertEqual(self.on_hand(), [6 + 1 + 2 * both])   # 当场就只有一份：单据记在哪条上的都算
                self.sync_once(self.new, rows, "T9-70")
                self.assertEqual(([row["name"] for row in self.used()], sum(self.on_hand())), ([stays], 6 + 1 + 2 * both))
                self.assertEqual(self.table[goes]["is_active"], 0)
                self.assertEqual(fake.STATE.db.table("Purchase Line")["PUR-1-1"]["product"], stays)

    def test_both_at_once(self):
        """同步已读出现有的档、还没建，回执这时挂码：两条都挂着编码，下一轮同步只留单上那条。"""
        self.switched()
        made = self.ticket()
        plain = self.sync._insert_new

        def late(doctype, records):
            if doctype == "ERP Product":
                self.receipt("PN00092", self.new)
            return plain(doctype, records)

        with mock.patch.object(self.sync, "_insert_new", late):
            self.sync_once(self.new, [("PN00092", NEW, 6)], "T9-70")
        self.assertEqual(len(self.used()), 2)
        self.sync_once(self.new, [("PN00092", NEW, 6)], "T9-70")
        self.assertEqual(([row["name"] for row in self.used()], self.on_hand()), ([made], [6]))

    def test_the_same_item_already_in_that_book(self):
        """对到账套原有的存货（不是电脑新建的）：ERP 里代表它的那条留着用，在用、停用都一样；随单建的并过去、停用。名称不同的也并——人答的、写账照名认的
        就是它（用户 12-30）。"""
        for active, title, unit in ((1, NEW, "ชิ้น"), (0, NEW, "ชิ้น"), (1, "อื่น", "ชิ้น"), (1, NEW, "กล่อง")):
            with self.subTest(active=active, title=title, unit=unit):
                self.setUp()
                rows = [("PN00092", title, 4, "01" if unit == "ชิ้น" else "02")]
                self.read(self.old, [item("PN00001", WRENCH)])   # 名下两本都读回过
                self.sync_once(self.new, rows, "T9-70")
                there = self.table[self.in_use()["PN00092"]]
                there["is_active"] = active
                made = self.ticket()
                fake.STATE.db.table("ERP Line Item Memory")["MEM"] = {"name": "MEM", "company": CO, "product": made}
                self.receipt("PN00092", self.new, created=False)
                # 这张单记的 6 个搬到留着的那条上（来源还是这张单，作废时一起冲回）
                self.assertEqual({name: self.balances[f"{name}|{self.place}"]["qty_on_hand"] for name in (made, there["name"])}, {made: 0, there["name"]: 10})
                self.assertEqual([row["ref_id"] for row in fake.STATE.db.table("ERP Stock Movement").values() if row["product"] == there["name"] and row["ref_type"] == "purchase"], ["PUR-1"])
                self.assertEqual((there["is_active"], there["express_code"], self.table[made]["is_active"], bool(self.table[made].get("express_code"))), (1, "PN00092", 0, False))
                self.assertEqual(fake.STATE.db.table("Purchase Line")["PUR-1-1"]["product"], there["name"])
                self.assertEqual(fake.STATE.db.table("ERP Line Item Memory")["MEM"]["product"], there["name"])   # 下一张同叫法的直接认到它
                self.sync_once(self.new, [("PN00092", title, 10)], "T9-70")
                self.assertEqual(sum(self.on_hand(title)), 10)

    def test_a_ticket_still_waiting_keeps_its_item_usable(self):
        """同一批另一张还没提交的票已认到随单建的那件：先不停用，不然那张票交不上；它自己写成时再并。"""
        self.read(self.old, [item("PN00001", WRENCH)])
        self.sync_once(self.new, [("PN00092", OLDER, 4)], "T9-70")
        kept, made = self.in_use()["PN00092"], self.ticket()
        waiting = fake.STATE.db.table("ERP LINE Intake")
        waiting["LI-2"] = {"name": "LI-2", "company": CO, "status": "ready", "line_choices": '{"lines": [{"product": "%s", "decided": true}]}' % made}
        self.receipt("PN00092", self.new, created=False)
        self.assertEqual((fake.STATE.db.table("Purchase Line")["PUR-1-1"]["product"], self.table[made]["is_active"]), (kept, 1))
        waiting["LI-2"]["status"] = "confirmed"
        self.ticket(name="PUR-2", product=made)
        self.receipt("PN00092", self.new, name="PUR-2", created=False)
        self.assertEqual((fake.STATE.db.table("Purchase Line")["PUR-2-1"]["product"], self.table[made]["is_active"]), (kept, 0))

    def test_an_item_with_units_or_receipts_is_never_swapped(self):
        """按台登记的、收银卖过的：不停用、单据不改指。对到账套原有的照旧不动；电脑刚新建的编码归它，同步建的那条停用。"""
        for table in ("ERP Serial No", "ERP Sale Line"):
            for created in (False, True):
                with self.subTest(table=table, created=created):
                    self.setUp()
                    self.switched()
                    made = self.ticket()
                    self.sync_once(self.new, [("PN00092", NEW, 6)], "T9-70")
                    copy = next(row["name"] for row in self.used() if row["name"] != made)
                    self.ticket(name="PUR-2", product=copy, qty=1)
                    fake.STATE.db.table(table)["U1"] = {"name": "U1", "product": made}
                    self.receipt("PN00092", self.new, created=created)
                    self.assertEqual((self.table[made]["is_active"], self.table[made].get("express_code"), self.table[copy]["is_active"]),
                                     (1, "PN00092", 0) if created else (1, None, 1))
                    self.assertEqual(fake.STATE.db.table("Purchase Line")["PUR-1-1"]["product"], made)

    def test_deleted_from_this_book_and_made_again(self):
        """这本自己删掉的编码，电脑又拿来新建：占着的那条（同名的、别的货都算）让出来，编码归单上那条。"""
        for title in (NEW, OLDER):
            with self.subTest(title=title):
                self.setUp()
                self.read(self.old, [item("PN00001", WRENCH)])
                self.sync_once(self.new, [("PN00092", title, 4)], "T9-70")
                self.sync_once(self.new, [("PN00090", WRENCH, 3)], "T9-70")
                made = self.ticket()
                self.receipt("PN00092", self.new)
                for _round in range(2):
                    self.sync_once(self.new, [("PN00090", WRENCH, 3), ("PN00092", NEW, 6)], "T9-70")
                    self.assertEqual(([row["name"] for row in self.used()], self.on_hand(), len(self.table)), ([made], [6], 3))

    def test_only_the_copy_the_sync_made_has_its_stock_settled_at_once(self):
        """占着的是早就有的同名物料（已停用的、删了还没读回来的）：身上的老单不搬到单上这件，各自的结存等同步对齐。"""
        for active, creation in ((0, switch.datetime(2026, 10, 23)), (1, switch.datetime(2026, 10, 20))):
            with self.subTest(active=active):
                self.setUp()
                self.sync_once(self.new, [("PN00092", NEW, 0)], "T9-70")
                there = self.table[self.in_use()["PN00092"]]
                there["creation"] = creation
                self.move(product=there["name"], warehouse=self.place, qty=4, ref_id="PUR-OLD", ref_type="purchase")
                if not active:
                    self.sync_once(self.new, [("PN00090", WRENCH, 3)], "T9-70")
                made = self.ticket()
                self.receipt("PN00092", self.new)
                self.assertEqual({name: self.balances[f"{name}|{self.place}"]["qty_on_hand"] for name in (made, there["name"])}, {made: 6, there["name"]: 4 * active})
                self.sync_once(self.new, [("PN00092", NEW, 6)], "T9-70")
                self.assertEqual(([row["name"] for row in self.used()], self.on_hand()), ([made], [6]))

    def test_written_into_the_book_that_is_not_in_use(self):
        """现用旧本，单写进另一本：旧本在用的那件不动；随单建的记着是那本的，换过去认得它，来回换不多建。"""
        self.read(self.new, [item("PN00090", WRENCH)], **PLACES)
        rows = [("PN00092", OLDER, 4)]
        self.sync_once(self.old, rows)
        kept, made = self.in_use()["PN00092"], self.ticket()
        self.receipt("PN00092", self.new)
        self.assertEqual((self.table[kept]["express_code"], self.table[kept]["is_active"]), ("PN00092", 1))
        self.sync_once(self.old, rows)
        self.assertEqual((self.table[made]["is_active"], self.table[made].get("express_code"), self.on_hand(), self.on_hand(OLDER)), (1, None, [], [4]))
        for _round in range(3):
            self.sync_once(self.new, [("PN00092", NEW, 6)], "T9-70")
            self.assertEqual((self.in_use(), self.on_hand(), self.on_hand(OLDER)), ({"PN00092": made}, [6], []))
            self.sync_once(self.old, rows)
            self.assertEqual((self.in_use(), len(self.table)), ({"PN00092": kept}, 2))
        # 两本里正好是同一件：不留两条
        self.setUp()
        self.read(self.new, [item("PN00090", WRENCH)], **PLACES)
        self.sync_once(self.old, [("PN00092", NEW, 4)])
        kept = self.in_use()["PN00092"]
        self.ticket()
        self.receipt("PN00092", self.new)
        self.assertEqual([row["name"] for row in self.used()], [kept])

    def test_one_book_that_never_changed(self):
        """名下只有一本、没换过，站点上有几家公司、只有这一家：同步先到、这本删掉的编码又新建，都只留一条；不看账套资料。"""
        for sites in (2, 1):
            for case in ("receipt", "sync", "again", "theirs"):
                with self.subTest(sites=sites, case=case):
                    self.setUp()
                    if sites == 1:
                        del fake.STATE.db.table("ERP Company")["CO-9"]
                    self.old, = self.computer([book()])
                    self.sync_once(self.old, [("PN00090", WRENCH, 3), *([("PN00092", OLDER, 4)] if case in ("again", "theirs") else [])])
                    if case == "again":
                        self.sync_once(self.old, [("PN00090", WRENCH, 3)])
                    made, rows = self.ticket(), [("PN00090", WRENCH, 3), ("PN00092", NEW, 6)]
                    if case == "sync":
                        self.sync_once(self.old, rows)
                    before = {name: dict(row) for name, row in self.table.items()}
                    with mock.patch.object(facts, "load", side_effect=AssertionError("must not read the books")):
                        self.receipt("PN00092", self.old, created=case != "theirs")
                    if case == "theirs":   # 写进的就是账本里那件别的名称的：并过去，那条自己不改
                        kept = next(row for row in self.table.values() if row["product_name"] == OLDER)
                        self.assertEqual((kept["is_active"], kept["express_code"], self.table[made]["is_active"]), (1, "PN00092", 0))
                        self.assertEqual({name: row for name, row in self.table.items() if name != made}, {name: row for name, row in before.items() if name != made})
                        continue
                    if (sites, case) != (1, "sync"):   # 只有一家的，同步按名称认领了它；账本已有、回执没到的单两头都算，所有物料都一样，下一次同步对齐
                        self.assertEqual(self.on_hand(), [6])
                    for _round in range(2):
                        self.sync_once(self.old, rows)
                        self.assertEqual(([row["name"] for row in self.used()], self.on_hand(), self.on_hand(OLDER)), ([made], [6], []))

    def test_only_one_book_is_left_after_a_change(self):
        """旧本从名单撤掉、只剩一本的，停用着的有记号，照样让出来。"""
        self.switched()
        self.new, = self.computer([book(path=OTHER, uid="vsn:9/9")])
        made = self.ticket()
        self.receipt("PN00092", self.new)
        self.assertEqual(self.table[made]["express_claimed_from"], self.new)
        self.assertEqual([row["express_claimed_from"] for row in self.table.values() if row["product_name"] == OLDER], [f"away:{self.old}|PN00092"])
        self.sync_once(self.new, [("PN00092", NEW, 6)], "T9-70")
        self.assertEqual(([row["name"] for row in self.used()], self.on_hand()), ([made], [6]))

    def test_used_by_another_company_is_left_alone(self):
        self.switched()
        made = self.ticket()
        table = fake.STATE.db.table
        table(PUR)["PUR-9"] = {"name": "PUR-9", "company": "CO-9"}
        table("Purchase Line")["L9"] = {"name": "L9", "parent": "PUR-9", "parenttype": PUR, "idx": 1, "product": made}
        before = {name: dict(row) for name, row in self.table.items()}
        self.receipt("PN00092", self.new)
        self.assertEqual(self.table, before)
        held = next(row for row in self.table.values() if row["product_name"] == OLDER)
        for title in (OLDER, NEW):   # 占着的在用、是别的那本的：不是同一件、同一件都不动别家也用着的
            held.update(is_active=1, express_claimed_from=self.old, product_name=title)
            before = {name: dict(row) for name, row in self.table.items()}
            self.receipt("PN00092", self.new)
            self.assertEqual(self.table, before)

    def test_the_mark_says_whose_code_it_was(self):
        """让出编码的记下是哪一本的：档上记着的照它；没记的看哪本里它叫过这个名称，都说不出的算最近落的那本；换账本以前那种账本的说不清是哪本。"""
        for case, held, wanted in (("marked", {"express_claimed_from": "away:gone"}, "gone"), ("named there", {}, "old"), ("named here", {"product_name": WRENCH}, "new"),
                                   ("named nowhere", {"product_name": "ไม่รู้จัก"}, "new"), ("another ledger", {"ledger": "mrerp"}, "-")):
            with self.subTest(case=case):
                self.setUp()
                self.read(self.old, [item("PN00092", OLDER)])
                self.sync_once(self.new, [("PN00092", WRENCH, 1)], "T9-70")
                self.table.clear()
                self.table["HELD"] = {"name": "HELD", "product_name": OLDER, "code": "X-1", "express_code": "PN00092", "express_company": CO, "is_active": 0, "ledger": "express", **held}
                self.ticket()
                self.receipt("PN00092", self.new)
                book_key = {"old": self.old, "new": self.new}.get(wanted, wanted)
                self.assertEqual((self.table["HELD"]["express_claimed_from"], self.table["HELD"]["code"]), (f"away:{book_key}|PN00092", "X-1"))

    def test_mrerp_takes_a_code_express_left_behind(self):
        """换成 MR.ERP：编码还挂在 Express 留下的停用档上，照让；MR.ERP 自己的档占着的照旧不动。"""
        for ledger, linked in (("express", True), ("mrerp", False)):
            with self.subTest(ledger=ledger):
                self.setUp()
                self.place = "WH"
                fake.STATE.db.table("ERP Company")[CO].update(express_enabled=0, mrerp_enabled=1, mrerp_connection="C1")
                self.table["HELD"] = {"name": "HELD", "product_name": OLDER, "code": "PN00092", "express_code": "PN00092", "express_company": CO, "is_active": 0, "ledger": ledger}
                made = self.ticket()
                with mock.patch.object(self.push, "_moved_on", lambda *a: False):
                    self.receipt("PN00092", "", ledger="mrerp")
                self.assertEqual((self.table[made].get("express_code"), self.table["HELD"]["express_code"]), ("PN00092", None) if linked else (None, "PN00092"))
                if linked:
                    self.assertEqual(self.table["HELD"]["express_claimed_from"], "away:-|PN00092")
        # 两种账本的都占着：有 MR.ERP 自己的，不动
        self.table[made]["express_code"] = None
        self.table["LEFT"] = {**self.table["HELD"], "name": "LEFT", "ledger": "express", "express_claimed_from": None}
        before = {name: dict(row) for name, row in self.table.items()}
        self.receipt("PN00092", "", ledger="mrerp")
        self.assertEqual(self.table, before)

    def test_an_old_voided_ticket_does_not_keep_the_local_copy(self):
        """本地档被一张作废单引用过（审查，12-31）：照样并走，结存只在已有那件上。几张都开着的：各写各搬，最后一张写成才停用。MR.ERP 的本地档没有
        哪一本的记号，对齐管不到，更不能留着数。"""
        for ledger, voided, names in (("mrerp", False, ["PUR-1"]), ("mrerp", True, ["PUR-1", "PUR-2"]), ("express", True, ["PUR-1", "PUR-2"])):
            with self.subTest(ledger=ledger, voided=voided):
                self.setUp()
                table, key = fake.STATE.db.table, self.new
                if ledger == "mrerp":
                    self.place, key = "WH", ""
                    table("ERP Company")[CO].update(express_enabled=0, mrerp_enabled=1, mrerp_connection="C1")
                    self.table["KEPT"] = {"name": "KEPT", "product_name": OLDER, "code": "PN00092", "express_code": "PN00092", "express_company": CO, "is_active": 1, "ledger": "mrerp",
                                          "express_stock": 1, "base_unit": "ชิ้น", "unit": "ชิ้น"}
                    kept = "KEPT"
                else:
                    self.sync_once(self.new, [("PN00092", OLDER, 0)], "T9-70")
                    kept = self.in_use()["PN00092"]
                if voided:
                    made = self.ticket(name="PUR-0")
                    table(PUR)["PUR-0"]["status"] = "void"
                    self.move(product=made, warehouse=self.place, qty=-6, ref_id="PUR-0", ref_type="void")
                for name in names:
                    made = self.ticket(name=name)
                for at, name in enumerate(names, start=1):
                    with mock.patch.object(self.push, "_moved_on", lambda *a: False):
                        self.receipt("PN00092", key, name=name, created=False, ledger=ledger)
                    self.assertEqual(table("Purchase Line")[name + "-1"]["product"], kept)
                    self.assertEqual((self.table[made]["is_active"], self.balances[f"{made}|{self.place}"]["qty_on_hand"], self.balances[f"{kept}|{self.place}"]["qty_on_hand"]),
                                     (0 if at == len(names) else 1, 6 * (len(names) - at), 6 * at))

    def test_parties_both_ways_round(self):
        """对方档：占着编码的停用那条不挡；同步先到的单据改指过去，手建的停用。两种次序都只有一条在用。"""
        party = lambda name: {"code": "S001", "name": name, "tax_id": "", "branch": "00000"}  # noqa: E731
        for first in ("receipt", "sync"):
            with self.subTest(first=first):
                self.setUp()
                fake.STATE.db.table("ERP Supplier").clear()
                for key, rows in ((self.old, [party("ร้านเก่า")]), (self.new, [])):
                    self.read(key, [], suppliers=rows, **PLACES)
                    self.land(key, "T9" if key == self.old else "T9-70")
                table = fake.STATE.db.table("ERP Supplier")
                older = next(iter(table.values()))
                table["MADE"] = {"name": "MADE", "supplier_name": "ร้านใหม่", "is_active": 1, "creation": switch.datetime(2026, 10, 24)}
                fake.STATE.db.table(PUR)["PUR-1"] = {"name": "PUR-1", "company": CO, "supplier": "MADE"}
                self.read(self.new, [], suppliers=[party("ร้านใหม่")], **PLACES)
                steps = [lambda: self.push.link_party(PUR, "PUR-1", CO, "S001", "express", self.new), lambda: self.land(self.new, "T9-70")]
                for step in steps if first == "receipt" else steps[::-1]:
                    step()
                for _round in range(2):
                    self.land(self.new, "T9-70")
                    [now] = [row["name"] for row in table.values() if row["is_active"]]
                    self.assertEqual((fake.STATE.db.table(PUR)["PUR-1"]["supplier"], older["supplier_name"], older["is_active"]), (now, "ร้านเก่า", 0))
                total = len(table)
                for _round in range(2):
                    self.land(self.old)
                    self.assertEqual([row["name"] for row in table.values() if row["is_active"]], [older["name"]])
                    self.land(self.new, "T9-70")
                self.assertEqual(([row["name"] for row in table.values() if row["is_active"]], len(table)), ([now], total))


if __name__ == "__main__":
    unittest.main()
