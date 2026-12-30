"""ERP 结存跟着账本：整张状态表（`erp_stock_states.py`）与「状态变了那一刻」（12-30，D-270 / D-272 / D-273）。

走真的 `masters._stock` / `_pending`、`push.void` / `resolve_unknown` / `job_changed`、`stock_keep`；库是内存替身，收银那句 SQL 在 SQLite 里真跑。
"""
import contextlib
from decimal import Decimal as D
import importlib
import itertools
import json
import sqlite3
import sys
import unittest
from unittest import mock

import test_erp_express_direct as base
from test_erp_express_direct import fake, frappe
import erp_stock_states as T

CO, OPEN = "CO-1", D(100)
CODES, PLACES = {"P": "C", "Q": "D"}, {"W": "01", "X": "02"}
MOVEMENT, BALANCE = "ERP Stock Movement", "ERP Stock Balance"
Row = fake._Row


class Sim(base.PushModule):
    """一家公司、两件货、两个仓；每格重来只清表，不重新导入。"""

    def setUp(self):
        for name in ("masters", "stock_keep", "api", "own_book"):
            sys.modules.pop("pearnly_erp_portal.express." + name, None)
            self.addCleanup(sys.modules.pop, "pearnly_erp_portal.express." + name, None)
        for name in ("push", "masters"):
            sys.modules.pop("pearnly_erp_portal.mrerp." + name, None)
            self.addCleanup(sys.modules.pop, "pearnly_erp_portal.mrerp." + name, None)
        super().setUp()
        utils = sys.modules["frappe.utils"]
        for key in ("now", "flt", "cint", "getdate", "add_days"):
            setattr(utils, key, getattr(utils, key, lambda *a, **k: a[0] if a else None))
        utils.get_datetime = lambda value: value
        utils.now_datetime = lambda: T.T2
        self.patch(frappe, "utils", utils)
        from pearnly_erp_portal.express import masters, own_book, stock_keep
        self.masters, self.keep, self.own_book = masters, stock_keep, own_book
        self.reads = []
        self.patch(frappe, "get_all", self.get_all)
        self.patch(frappe.db, "sql", self.sql)
        self.patch(masters.stock, "apply_movement", self.apply)
        self.patch(self.push, "_set", lambda doctype, name, values: self.table(doctype)[name].update(values))
        self.patch(stock_keep, "read_again", self.reads.append)
        self.patch(frappe, "clear_messages", lambda: None)
        self.patch(frappe, "get_traceback", lambda: "")
        self.logged = []
        self.patch(frappe, "log_error", lambda **k: self.logged.append(k["title"]))
        self.patch(frappe, "cache", mock.Mock())
        self.patch(frappe, "generate_hash", lambda length=10, count=itertools.count(): f"h{next(count)}")
        self.patch(self.push, "ref", lambda name, creation: name)
        self.patch(self.push, "_follow_up", lambda *a: None)

    def patch(self, owner, name, value):
        patcher = mock.patch.object(owner, name, value, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def table(doctype):
        return fake.STATE.db.table(doctype)

    # ── 替库 ──
    def get_all(self, doctype, filters=None, fields=None, pluck=None, group_by=None, **more):
        if doctype == BALANCE:
            return [Row(product=product, warehouse=place, qty_on_hand=qty) for (product, place), qty in self.balance().items()]
        if isinstance(filters, list):
            conditions = [entry[-3:] for entry in filters]
            rows = [row for row in self.table(doctype).values() if all(fake._match(row, {key: [op, value] if op != "=" else value}) for key, op, value in conditions)]
        else:
            rows = [row for row in self.table(doctype).values() if fake._match(row, filters)]
        if pluck:
            return [row.get(pluck) for row in rows]
        if group_by:
            keys, out = [key.strip() for key in group_by.split(",")], {}
            for row in rows:
                key = tuple(row.get(one) for one in keys)
                out[key] = out.get(key, D(0)) + row["qty_base"]
            return [Row({**dict(zip(keys, key)), "qty": qty}) for key, qty in out.items()]
        return [Row(row) for row in rows]

    def sql(self, query, values=(), as_dict=False):
        if "tabERP POS Day Summary" not in query:
            return []
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        for table, columns in ((MOVEMENT, ("ref_id", "product", "warehouse", "qty_base", "ref_type", "creation")), (T.TILL, ("name", "sold_at", "express_summary")),
                               (T.DAY, ("name", "ledger_state", "ledger_reason", "ledger_book", "ledger_book_from", "day"))):
            db.execute(f"create table `tab{table}`({','.join(columns)})")
            db.executemany(f"insert into `tab{table}` values({','.join('?' * len(columns))})",
                           [[int(row[c]) if c == "qty_base" else row.get(c) for c in columns] for row in self.table(table).values()])
        flat = {}
        for key, value in values.items():
            if isinstance(value, (tuple, list)):
                flat.update({f"{key}{index}": one for index, one in enumerate(value)})
                query = query.replace(f"%({key})s", "(" + ",".join(f":{key}{index}" for index in range(len(value))) + ")")
            else:
                flat[key] = value
                query = query.replace(f"%({key})s", f":{key}")
        return [Row({**dict(row), "qty": D(row["qty"])}) for row in db.execute(query, flat)]

    def apply(self, *, product, warehouse, movement_type, qty, client_uuid, ref_type, company, internal, system, allow_inactive, **more):
        """`stock.apply_movement` 的替身：同一个幂等键只记一次；不许传拦负库存。"""
        assert internal and system and allow_inactive and company == CO and not more.get("allow_negative", True) is False
        if all(row.get("client_uuid") != client_uuid for row in self.table(MOVEMENT).values()):
            self.move(ref_type, None, product, warehouse, D(str(qty)), T.T2, client_uuid=client_uuid)

    def move(self, ref_type, ref_id, product, warehouse, qty, at, **more):
        table = self.table(MOVEMENT)
        name = f"MV-{len(table):04d}"
        table[name] = {"name": name, "ref_type": ref_type, "ref_id": ref_id, "product": product, "warehouse": warehouse, "qty_base": D(qty), "creation": at, **more}

    def adjustments(self):
        return [row for row in self.table(MOVEMENT).values() if row["ref_type"] == "express_sync" and row.get("client_uuid")]

    def balance(self):
        out = {}
        for row in self.table(MOVEMENT).values():
            key = (row["product"], row["warehouse"])
            out[key] = out.get(key, D(0)) + row["qty_base"]
        return out

    # ── 摆场景 ──
    def fresh(self, led="Express", linked=True):
        fake.STATE.db.tables.clear()
        self.reads.clear()
        self.led = led
        express = led == "Express"
        self.table("ERP Company")[CO] = {"name": CO, "express_enabled": int(express), "express_linked_at": T.SINCE if express and linked else None,
                                         "mrerp_enabled": int(not express), "mrerp_linked_at": T.SINCE if not express and linked else None,
                                         "express_synced_at": T.T1, "express_stock_diffs": None}
        for product, code in CODES.items():
            self.table("ERP Product")[product] = {"name": product, "express_code": code, "express_company": CO, "express_stock": 1, "is_active": 1}
        for place, code in PLACES.items():
            self.table("ERP Warehouse")[place] = {"name": place, "company": CO, "express_code": code, "is_active": 1}
        # 接 MR.ERP 的：以前落过 Express 的记成「说不清哪本」（`book_switch.note_other_ledger`）
        self.table("DefaultValue")["L"] = {"name": "L", "parent": "__global", "defkey": f"erp_express_landed:{CO}", "defvalue": T.BOOK if express else "-"}
        for product in CODES:
            for place in PLACES:
                self.move("express_sync", None, product, place, OPEN, T.T0)

        self.aligned()

    def aligned(self, at=T.T1, book=T.BOOK, led=None, skipped=(), left=()):
        """上次对齐记下的（`own_book.note`）。"""
        self.own_book.note(CO, self.own_book.OwnBook(book, (led or self.led) == "Express", "2026-01-01"), at, skipped, left)

    def put(self, name, state, time="接上后", void=False):
        """摆一张单；回它的流水。"""
        doctype, ref, lines, family = T.SHAPES[name]
        moved, queued, voided = T.TIMES[time]
        express = self.led == "Express"
        row = {"name": "A", "company": CO, "warehouse": "W", "creation": moved, "owner": "a@x", "status": "void" if void else "submitted", "ledger_state": state.state,
               "ledger_reason": state.reason if express or state.before_switch else T.MRERP_REASON.get(state.reason, state.reason), "ledger_docnum": state.docnum,
               "ledger_queued_at": queued if state.state and express else None, "ledger_void_state": state.void_state, "ledger_void_job": None,
               "ledger_job": None, "ledger_book": T.OTHER_BOOK if state.other else None if state.dated else T.BOOK, "ledger_target": "express" if express or state.before_switch else "mrerp"}
        day = "2025-12-30" if state.dated else moved[:10]
        row.update(doc_date=day, posting_date=day, posted_at=day + " 10:00:00", day=day)
        source = "A"
        if family in ("till", "pos"):
            source = "R1"
            self.table(T.TILL)[source] = {"name": source, "sold_at": moved, "warehouse": "W", "express_summary": "A" if family == "pos" else None}
        if family == "count":
            source = "AD"
            self.table(T.ENTRY)[source] = {"name": source, "warehouse": "W", "ref_type": "count", "ref_id": "A", "ledger_state": None, "status": "submitted"}
        if family != "till":
            self.table(doctype)["A"] = row
        if family == "amend":   # 旧的那张：写进过、账本里已作废、ERP 也作废了；看的是新单
            self.table(doctype)["OLD"] = {**row, "name": "OLD", "ledger_state": "written", "ledger_docnum": "N0", "status": "void", "ledger_reason": ""}
            for product, place, qty in lines:
                self.move(ref, "OLD", product, place, qty, moved)
                self.move("void", "OLD", product, place, -qty, voided)
        for product, place, qty in lines:
            self.move(ref, source, product, place, qty, moved)
        if void:
            self.reverse(source, lines, voided)
        return source, lines

    def reverse(self, source, lines, at=T.T2):
        for product, place, qty in lines:
            self.move("void", source, product, place, -qty, at)

    def align(self, lines, copies, still=lambda *a: True, own=None):
        """账本里有 ``copies`` 份这张单 → 真的对齐一次。回写了几笔调整。"""
        ledger = {(product, place): OPEN for product in CODES for place in PLACES}
        for product, place, qty in lines:
            ledger[product, place] += qty * copies
        before = len(self.adjustments())
        own = own or self.own_book.OwnBook(T.BOOK, self.led == "Express", "2026-01-01")
        self.own_book.note(CO, own, T.T2 + "x")   # 比 T2 晚一点
        landing = mock.Mock(book_key=T.BOOK if self.led == "Express" else "", own=own, still=still)
        with mock.patch.object(self.masters, "now_datetime", lambda: mock.Mock(strftime=lambda _f: f"run{len(self.table(MOVEMENT))}")):
            self.masters._stock(CO, {code: place for place, code in PLACES.items()},
                                [{"code": CODES[product], "loccod": PLACES[place], "qty": str(qty)} for (product, place), qty in ledger.items()], landing=landing)
        return len(self.adjustments()) - before

    def copies(self, lines):
        """ERP 结存里算着几份；各货各仓不一致就红。"""
        per = {}
        for product, place, qty in lines:
            per[product, place] = per.get((product, place), 0) + qty
        found = {(qty - OPEN) / per[key] if key in per else (qty - OPEN) * 1000 for key, qty in self.balance().items()}
        idle = {key for key in self.balance() if key not in per}
        if all(self.balance()[key] == OPEN for key in idle) and idle:
            found = {(self.balance()[key] - OPEN) / per[key] for key in per}
        self.assertEqual(len(found), 1, self.balance())
        return int(found.pop())

    def enqueue(self, *, source_doctype, source_name, request_key, **more):
        """`jobs.enqueue` 的替身：和真的一样，建好件就在里面同步回调 `job_changed`（只回件号的空壳会漏掉当场多扣一份）。"""
        self.push.job_changed({"source_doctype": source_doctype, "source_name": source_name, "request_key": request_key, "job": "V", "status": "queued"})
        return {"job": "V"}

    @contextlib.contextmanager
    def job(self, status="", unknown=False, void_payload=True):
        """这张单的写账件：``status`` 空 = 没有件。"""
        push = self.push
        payload = {"payload": {"payload_version": 8}, "book": {"key": T.BOOK}} if void_payload else {"hold": "express.account_set_missing"}
        with mock.patch.object(push, "_cancel_unwritten", lambda *a: (set(), {"J"} if unknown else set())), \
                mock.patch.object(push.jobs, "find_by_name", lambda name: {"job": name, "status": status} if status else None), \
                mock.patch.object(push.jobs, "enqueue", self.enqueue), mock.patch.object(push.stock_entry, "void_payload", lambda *a: payload):
            yield

    def void(self, name, source, lines, *, reverse_first=True, **job):
        """真的 ERP 作废：冲流水、单据标作废、`push.void`（采购旧入口先叫 void 后冲流水）。"""
        doctype = T.SHAPES[name][0]
        with self.job(**job):
            if doctype == T.TILL:
                with self.keep.kept(doctype, source, voided=True):
                    self.reverse(source, lines)
                return
            target = T.ENTRY if doctype == T.COUNT else doctype
            self.table(target)[source]["status"] = "void"
            if reverse_first:
                self.reverse(source, lines)
            self.push.void(target, source)
            if not reverse_first:
                self.reverse(source, lines)


class Table(Sim):
    def test_every_state_is_in_the_table(self):
        """状态没漏：代码里的常量与五张 DocType 的下拉项都在表里。"""
        C = self.push.contracts
        mine, voids = {state.state or "" for state in T.STATES}, {state.void_state or "" for state in T.STATES}
        self.assertLessEqual({*C.STATES, C.HANDLED}, mine)
        self.assertEqual((C.MOVED_DURING_WRITE, C.VOIDED_AFTER_WRITE, C.LOST), (T.MOVED, T.LATE, T.LOST))
        from pearnly_erp_portal.mrerp import contracts as M
        self.assertEqual((f"{M.UNKNOWN}: {M.MOVED_DURING_IMPORT}", {*M.VOIDED}), (C.LANDED_WITH_NUMBER, {T.M_LATE, T.LATE}))
        found = 0
        for path in (base.ROOT / "apps/pearnly_erp_portal").rglob("*.json"):
            if path.stem in ("erp_stock_entry", "erp_stock_count", "purchase_document", "erp_sales_document", "erp_pos_day_summary"):
                for field in json.loads(path.read_text(encoding="utf-8")).get("fields", []):
                    if field["fieldname"] in ("ledger_state", "ledger_void_state"):
                        found += 1
                        self.assertLessEqual(set(field["options"].split("\n")), mine if field["fieldname"] == "ledger_state" else voids, path)
        self.assertEqual(found, 6)
        for state in T.STATES:
            for reason in (state.reason, T.MRERP_REASON.get(state.reason, state.reason)):
                self.assertEqual(C.landed(state.state, reason, state.docnum), state.wrote == "yes" or state.wrote == "other" and state.state == "written", state.key)
        self.assertFalse(C.landed("held", C.LANDED_WITH_NUMBER, ""))   # 没有单号：导入期间改过、写没写进去仍不知道

    def test_the_stock_follows_the_ledger_in_every_cell(self):
        """每一格对齐后是几份。与准绳不同的只有登记在 `erp_stock_states.marked` 里的几类，断言现在的数；登记了却已经对了的也红。"""
        ran = {}
        for name, led, state, void, inside, time in T.cells():
            if T.unreachable(name, led, state, void, inside, time):
                continue
            with self.subTest(name=name, led=led, state=state.key, void=void, inside=inside, time=time):
                self.fresh(led, linked=not state.nolink)
                _source, lines = self.put(name, state, time, void)
                self.align(lines, int(inside))
                note, want = T.marked(name, led, state, void, inside, time) or ("", T.should(name, led, state, void, inside, time))
                self.assertEqual(self.copies(lines), want, note)
                if note and not note.startswith(T.UNCHANGED):
                    self.assertNotEqual(want, T.should(name, led, state, void, inside, time), "已经对了，标记该去掉")
                self.assertEqual(self.align(lines, int(inside)), 0)   # 再对齐一次什么都不写
                ran[note.split("：")[0]] = ran.get(note.split("：")[0], 0) + 1
        self.assertEqual(set(ran), {"", T.UNCHANGED, T.ACCEPTED_UNKNOWN.split("：")[0], T.UNTIL_RECEIPT.split("：")[0]})
        self.assertGreater(ran[""], 1500)


class TheMoment(Sim):
    """状态变了那一刻，不读账本，ERP 结存已经等于「最近一次读到的账本 + 还没写进去的」：紧接着拿同一份账本对齐，一笔都不用补。"""

    JOBS = {"正在写": {"status": "leased"}, "领走后租约过了": {"status": "leased"}, "结果不明": {"status": "manual", "unknown": True}, "结果不明·代录录进另一本": {"status": "manual", "unknown": True}}

    def test_voiding_keeps_it_right_in_every_state(self):
        ran = 0
        for name, led, state, void, inside, time in T.cells():
            if void or T.unreachable(name, led, state, False, inside, time) or T.SHAPES[name][3] == "pos" or name.startswith("旧盘点") and state.state:
                continue
            for reverse_first in (True, False) if name == "采购" else (True,):
                with self.subTest(name=name, led=led, state=state.key, inside=inside, time=time, reverse_first=reverse_first):
                    self.fresh(led, linked=not state.nolink)
                    source, lines = self.put(name, state, time)
                    self.align(lines, int(inside))
                    before = len(self.adjustments())
                    job = {**(self.JOBS.get(T.plain(state), {}) if led == "Express" else {}), "void_payload": led == "Express"}
                    self.void(name, source, lines, reverse_first=reverse_first, **job)
                    if state.nolink:   # 没接账本：完全不动
                        self.assertEqual((len(self.adjustments()), self.reads), (before, []))
                        continue
                    places = len({line[:2] for line in lines})
                    self.assertIn(len(self.adjustments()) - before, (0, places))   # 每个货 × 仓至多一笔
                    self.assertEqual(self.align(lines, int(inside)), 0)
                    ran += 1
        self.assertGreater(ran, 600)

    def test_the_till_wraps_its_own_void(self):
        """小票作废不走 `push.void`：`cashier.sales.void_sale` 自己包着冲流水那一句。"""
        body = (base.ROOT / "apps/pearnly_erp_portal/pearnly_erp_portal/cashier/sales.py").read_text(encoding="utf-8").split("def void_sale(")[1].split("\ndef ")[0]
        self.assertRegex(body, r"with stock_keep\.kept\(DT, doc\.name, voided=True\):[^\n]*\n        stock\.reverse_movements\(")

    def test_voided_in_the_ledger_first_then_in_the_erp(self):
        """正常的次序：账本先作废、已读回（ERP = 0），再在 ERP 作废，当场仍是 0（原来是 -1，等 24 小时）；修订的新单照样算上。"""
        for led in T.LEDGERS:
            for name in ("采购", "销售"):
                with self.subTest(led=led, name=name):
                    self.fresh(led)
                    source, lines = self.put(name, T.BY_KEY["已写入"])
                    self.align(lines, 1), self.align(lines, 0)
                    self.void(name, source, lines)
                    self.assertEqual((self.copies(lines), self.reads), (0, [CO]))   # 之后照常排一次读账本
                    doctype, ref, _lines, _family = T.SHAPES[name]
                    self.table(doctype)["B"] = {**self.table(doctype)["A"], "name": "B", "ledger_state": "queued", "ledger_docnum": "", "status": "submitted"}
                    for product, place, qty in lines:
                        self.move(ref, "B", product, place, qty, T.T2)
                    self.assertEqual((self.copies(lines), self.align(lines, 0)), (1, 0))

    def test_an_old_reading_that_lands_after_the_void_rights_itself(self):
        """作废后落了作废前读的旧资料：先跟着旧资料多一份，读回新的就对。"""
        self.fresh()
        source, lines = self.put("采购", T.BY_KEY["已写入"])
        self.align(lines, 1)
        self.void("采购", source, lines)
        self.align(lines, 1)
        self.assertEqual(self.copies(lines), 1)
        self.align(lines, 0)
        self.assertEqual(self.copies(lines), 0)

    def test_a_landing_that_is_half_way_through_agrees_with_the_void(self):
        """落库算好差、还没写的时候单据作废：两边都写完仍是对的，不会补两次。"""
        self.fresh()
        source, lines = self.put("采购", T.BY_KEY["已写入"])
        self.align(lines, 1)
        real, fired = self.masters.adjust, []

        def midway(*args):
            if not fired:
                fired.append(1)
                self.void("采购", source, lines)
            real(*args)
        with mock.patch.object(self.masters, "adjust", midway):
            self.align(lines, 0)
        self.assertEqual((bool(fired), self.copies(lines), self.align(lines, 0)), (True, 0, 0))

    def test_the_same_void_adds_it_once_and_a_failed_one_adds_nothing(self):
        self.fresh()
        source, lines = self.put("采购", T.BY_KEY["已写入"])
        self.align(lines, 1)
        self.void("采购", source, lines)
        count = len(self.adjustments())
        with self.job():
            self.push.void(T.PURCHASE, source)   # 整笔重来 / 重复请求
        self.assertEqual(len(self.adjustments()), count)
        with self.assertRaises(ValueError), mock.patch.object(self.push, "_void", side_effect=ValueError):
            self.table(T.PURCHASE)["A"]["name"] = "A"
            self.push.void(T.PURCHASE, source)
        self.assertEqual(len(self.adjustments()), count)

    def test_what_the_ledger_does_not_keep_is_left_alone(self):
        """不管库存的货、没有编码的仓、账本自己对不上的货、还没对齐过的公司：不补。"""
        def product(**values):
            self.table("ERP Product")["P"].update(values)

        def company(**values):
            self.table("ERP Company")[CO].update(values)
        for change, moved in ((lambda: product(express_stock=0), {"Q"}), (lambda: product(express_code=None), {"Q"}), (lambda: product(express_company="CO-2"), {"Q"}),
                              (lambda: self.table("ERP Warehouse")["W"].update(express_code=None), {"Q"}), (lambda: self.table("ERP Warehouse")["W"].update(is_active=0), {"Q"}),
                              (lambda: self.aligned(T.T2 + "x", skipped=["C"]), {"Q"}), (lambda: (self.table("DefaultValue").pop(next(key for key, row in self.table("DefaultValue").items() if "aligned" in row["defkey"])), company(express_stock_diffs=json.dumps([{"code": "C"}]))), {"Q"}), (lambda: company(express_synced_at=None), set())):
            self.fresh()
            source, lines = self.put("采购", T.BY_KEY["已写入"])
            self.align(lines, 1)
            count = len(self.adjustments())
            change()
            self.void("采购", source, lines)
            self.assertEqual({row["product"] for row in self.adjustments()[count:]}, moved)

    def test_a_result_a_person_found_in_the_ledger(self):
        """结果不明、账本其实有（已读回，算成两份）→ 人答已入账：当场变成一份。答没有入账：照旧算着。"""
        for name in ("采购", "入库单", "旧盘点单（整份一张 TK）"):
            for entered, ledger, before, after in ((True, 1, 2, 1), (False, 0, 1, 1)):
                with self.subTest(name=name, entered=entered):
                    self.fresh()
                    _source, lines = self.put(name, T.BY_KEY["结果不明"])
                    doctype = T.SHAPES[name][0]
                    self.table(doctype)["A"]["ledger_job"] = "J"
                    self.align(lines, ledger)
                    self.assertEqual(self.copies(lines), before)

                    def resolve(_job, entered, docnum=""):
                        self.push._set(doctype, "A", {"ledger_state": "written", "ledger_reason": ""} if entered else
                                       {"ledger_state": "held", "ledger_reason": "express.confirmed_not_entered", "ledger_job": None})
                        return {}
                    with mock.patch.object(self.push.jobs, "resolve", resolve), mock.patch.object(self.push, "answered", lambda *a: None):
                        self.assertTrue(self.push.resolve_unknown(doctype, "A", entered))
                    self.assertEqual((self.copies(lines), self.align(lines, ledger)), (after, 0))

    def test_asked_and_answered_twice(self):
        """迟到写成 → 答没有入账 → 重推又不明 → 答已入账：每次状态变化各补各的，同一次重来只补一次。"""
        self.fresh("MR.ERP")
        _source, lines = self.put("采购", T.BY_KEY["迟到写成·单据已改过"])
        self.align(lines, 0)   # 账本里其实没有（人已删掉）
        table = self.table(T.PURCHASE)["A"]
        for values, ledger, want in (({"ledger_state": "held", "ledger_reason": "mrerp.confirmed_not_entered"}, 0, 1),
                                     ({"ledger_state": "held", "ledger_reason": T.M_LOST}, 0, 1), ({"ledger_state": "written", "ledger_reason": ""}, 0, 0),
                                     ({"ledger_state": "held", "ledger_reason": "mrerp.confirmed_not_entered"}, 0, 1), ({"ledger_state": "written", "ledger_reason": ""}, 0, 0)):
            for again in (False, True):
                with self.keep.kept(T.PURCHASE, "A"):
                    table.update(values)
                self.assertEqual((self.copies(lines), self.align(lines, ledger)), (want, 0), (values, again))

    def test_a_void_that_stops_is_tried_again_and_stops_again(self):
        """作废没做成（跟着账本）→ 重试（又扣掉）→ 还是没做成：账本一直没变，每次都当场对。"""
        self.fresh()
        _source, lines = self.put("入库单", T.BY_KEY["已写入·作废排队"], void=True)
        self.align(lines, 1)
        for status, want in (("manual", 1), ("queued", 0), ("leased", 0), ("manual", 1), ("manual", 1), ("queued", 0)):
            reads = len(self.reads)
            self.push._void_changed({"source_doctype": T.ENTRY, "source_name": "A", "job": "V", "status": status})
            self.assertEqual((self.copies(lines), self.align(lines, 1)), (want, 0), status)
            if status == "leased":
                self.assertEqual(len(self.reads), reads)   # 状态没变，不为它读账本

    def test_a_voided_ticket_whose_result_a_person_found(self):
        """作废时结果不明、后来人答已入账、系统接着排作废：账本里有它，当场扣掉冲销。"""
        self.fresh()
        _source, lines = self.put("入库单", T.BY_KEY["结果不明"], void=True)
        self.align(lines, 1)
        with self.keep.kept(T.ENTRY, "A"):
            self.table(T.ENTRY)["A"].update(ledger_state="written", ledger_reason="", ledger_void_state="queued")
        self.assertEqual((self.copies(lines), self.align(lines, 1)), (0, 0))

    def test_a_ticket_nobody_lined_up_yet(self):
        """不算没写进账本、流水又在上次对齐之后才记的单（没排过写账、接上以前卖后来补记的小票、重新接上以前的）：冲销正好去掉它，不再补回来。"""
        for name, state, change in (("采购", T.NONE, {}), ("采购", T.NONE, {"doc_date": "2025-12-30", "ledger_book": None}), ("入库单", T.NONE, {}), ("采购", "排队", {"ledger_queued_at": T.T1}), ("收银小票", T.NONE, {})):
            with self.subTest(name=name, state=state):
                self.fresh()
                self.align(T.TWO, 0)
                self.aligned(T.JUST[:10])   # 对齐在它之前，接上又在它之后
                source, lines = self.put(name, T.BY_KEY[state], "接上那一刻" if state != T.NONE else "接上后")
                self.table(T.SHAPES[name][0])[source].update(change)
                if name == "收银小票":
                    self.table(T.TILL)[source]["sold_at"] = T.T1
                self.assertEqual(self.copies(lines), 1)
                self.void(name, source, lines)
                self.assertEqual((self.copies(lines), self.align(lines, 0)), (0, 0))

    def test_an_old_receipt_entered_after_the_link(self):
        """接上以前卖、之后补记的小票，对齐时已清掉：作废不多加回来。"""
        self.fresh()
        source, lines = self.put("收银小票", T.BY_KEY[T.NONE])
        self.table(T.TILL)[source]["sold_at"] = T.T1
        self.align(lines, 0)
        self.assertEqual(self.copies(lines), 0)
        self.void("收银小票", source, lines)
        self.assertEqual((self.copies(lines), self.align(lines, 0)), (0, 0))

    def test_a_round_that_left_the_stock_out(self):
        """库存没套用的那一轮也会记「已同步」：看的是上次真的对齐结存的时刻，停用那条身上的单作废不去减用着的那条。"""
        self.fresh()
        self.table("ERP Product")["P2"] = {"name": "P2", "express_code": "C", "express_company": CO, "express_stock": 1, "is_active": 0}
        self.aligned(T.T1)
        source, _lines = self.put("采购", T.BY_KEY["排队"])
        for row in self.table(MOVEMENT).values():
            row.update(product="P2" if row["ref_id"] == "A" and row["product"] == "P" else row["product"])
        self.table("ERP Company")[CO]["express_synced_at"] = T.T2 + "x"
        self.void("采购", source, [("P2" if product == "P" else product, place, qty) for product, place, qty in T.TWO])
        self.assertEqual((self.balance()["P2", "W"], self.balance()["P", "W"]), (0, OPEN))

    def test_back_from_mrerp_before_the_first_landing(self):
        """刚换回 Express、还没落过：接上以后写成的出入库单作废，当场扣掉。"""
        self.fresh()
        self.table("DefaultValue")["L"]["defvalue"] = "-"
        self.aligned(led="MR.ERP")
        source, lines = self.put("入库单", T.BY_KEY["已写入"])
        self.void("入库单", source, lines)
        self.assertEqual((self.table(T.ENTRY)["A"]["ledger_void_state"], self.copies(lines)), ("queued", 0))

    def test_the_first_landing_of_mrerp_still_has_the_express_book_on_record(self):
        """改接 MR.ERP 后第一次落库时，上次落的还记着 Express 那一本：Express 那边排着的作废照样不动 MR.ERP 的结存。"""
        self.fresh("MR.ERP")
        self.table("DefaultValue")["L"]["defvalue"] = T.BOOK
        source, lines = self.put("入库单", T.State("x", "written", docnum="N1", before_switch=True), "单在接上前、作废在后")
        self.align(lines, 0)
        self.void("入库单", source, lines)
        self.assertEqual((self.table(T.ENTRY)["A"]["ledger_void_state"], self.copies(lines), self.align(lines, 0), self.copies(lines)), ("queued", 0, 0, 0))

    def test_the_place_on_the_head_has_no_code(self):
        """单头的仓没有编码、行上的仓有编码的出入库单：没写进去的照样叠加，排队作废的照样扣。"""
        for state, ledger, want in ((T.BY_KEY["排队"], 0, 1), (T.BY_KEY["已写入·作废排队"], 1, 0)):
            self.fresh()
            self.table("ERP Warehouse")["H"] = {"name": "H", "company": CO, "express_code": None, "is_active": 1}
            source, lines = self.put("入库单", state, void=bool(state.void_state))
            self.table(T.ENTRY)["A"]["warehouse"] = "H"
            self.align(lines, ledger)
            self.assertEqual(self.copies(lines), want)
            if not state.void_state:
                self.void("入库单", source, lines)
                self.assertEqual((self.copies(lines), self.align(lines, 0)), (0, 0))

    def test_a_ticket_on_the_other_item_of_the_same_code(self):
        """同码停用的那条、让出编码的那条身上的单作废，当场就对，紧接着对齐一笔不补。让出编码的：编码在这本里此刻还是它的，变动记在用着的那条；
        是别的那本的、已经给了另一件的，哪条都不算。看的是存着的读回资料（D-277）。"""
        from pearnly_erp_portal.express import facts
        product = {"code": "C", "name": "soap", "unit": "01", "kind": "stock"}
        cases = {"同码停用": (None, None, True), "让出编码·还是它的": (f"away:{T.BOOK}|C", {"products": [product]}, True), "让出编码·给了另一件": (f"away:{T.BOOK}|C", {"products": [{**product, "name": "comb"}]}, False),
                 "让出编码·别的那本的": ("away:BK-OLD|C", {"products": [product]}, False)}
        for case, (away, data, counted) in cases.items():
            for since_landing in (False, True):
                for state in ("排队", "已写入", "排队" + T.OTHER):
                    with self.subTest(case=case, since_landing=since_landing, state=state), mock.patch.object(facts, "load", lambda key: data if key == T.BOOK else None):
                        self.fresh()
                        self.table("ERP Product")["P2"] = {"name": "P2", "product_name": "soap", "barcode": "", "base_unit": "", "express_code": None if away else "C", "express_company": CO,
                                                           "express_stock": 1, "is_active": 0, "express_claimed_from": away}
                        source, _lines = self.put("采购", T.BY_KEY[state])
                        for row in self.table(MOVEMENT).values():
                            if row["ref_id"] == "A" and row["product"] == "P":
                                row["product"] = "P2"
                        mine = [("P2" if product == "P" else product, place, qty) for product, place, qty in T.TWO]
                        still = lambda *a: counted   # noqa: E731
                        if not since_landing:   # 单在上次对齐之前：它身上的已清成 0
                            self.align(T.TWO, 0, still)
                            self.assertEqual((self.balance()["P2", "W"], self.balance()["P", "W"]), (0, OPEN + (22 if counted and state == "排队" else 0)))
                        elif state != "排队":   # 对齐以后才有的单：不算进现用账套的那几种，流水还挂着
                            self.move("express_sync", None, "P2", "W", -22, T.T2, client_uuid="x"), self.move("express_sync", None, "Q", "X", -24, T.T2, client_uuid="y")
                        self.void("采购", source, mine)
                        self.assertEqual((self.balance()["P2", "W"], self.balance()["P", "W"], self.balance()["Q", "X"]), (0, OPEN, OPEN))
                        self.assertEqual(self.align(T.TWO, 0, still), 0)

    def test_the_other_item_of_a_code_the_ledger_cannot_agree_on(self):
        """让出编码的那条身上的单，编码是账本自己对不上的：用着的那条对齐从来不动，这里也不动。"""
        from pearnly_erp_portal.express import facts
        self.fresh()
        self.table("ERP Product")["P2"] = {"name": "P2", "product_name": "soap", "barcode": "", "base_unit": "", "express_code": None, "express_company": CO, "express_stock": 1, "is_active": 0,
                                           "express_claimed_from": f"away:{T.BOOK}|C"}
        source, _lines = self.put("采购", T.BY_KEY["排队"])
        for row in self.table(MOVEMENT).values():
            row.update(product="P2" if row["ref_id"] == "A" and row["product"] == "P" else row["product"])
        self.move("express_sync", None, "P2", "W", -22, T.T2)
        self.aligned(T.T2 + "x", skipped=["C"])
        with mock.patch.object(facts, "load", lambda key: {"products": [{"code": "C", "name": "soap", "unit": "", "kind": "stock"}]}):
            self.void("采购", source, [("P2" if product == "P" else product, place, qty) for product, place, qty in T.TWO])
        self.assertEqual((self.balance()["P2", "W"], self.balance()["P", "W"], self.balance()["Q", "X"]), (0, OPEN, OPEN))

    def test_the_other_item_without_what_was_read(self):
        """存着的读回资料不在：它自己身上的当场平，另一条等读账本。"""
        from pearnly_erp_portal.express import facts
        self.fresh()
        self.table("ERP Product")["P2"] = {"name": "P2", "express_code": None, "express_company": CO, "express_stock": 1, "is_active": 0, "express_claimed_from": f"away:{T.BOOK}|C"}
        source, _lines = self.put("采购", T.BY_KEY["排队"])
        for row in self.table(MOVEMENT).values():
            row.update(product="P2" if row["ref_id"] == "A" and row["product"] == "P" else row["product"])
        self.align(T.TWO, 0)
        with mock.patch.object(facts, "load", lambda key: None):
            self.void("采购", source, [("P2" if product == "P" else product, place, qty) for product, place, qty in T.TWO])
        self.assertEqual((self.balance()["P2", "W"], self.balance()["P", "W"], self.reads), (0, OPEN + 22, [CO]))
        self.align(T.TWO, 0)
        self.assertEqual(self.balance()["P", "W"], OPEN)

    def test_the_same_answer_for_mrerp(self):
        from pearnly_erp_portal.mrerp import masters as mrerp_masters, push as mrerp_push
        self.fresh("MR.ERP")
        _source, lines = self.put("入库单", T.BY_KEY["结果不明"])
        self.align(lines, 1)
        recheck = mock.Mock()
        with mock.patch.object(mrerp_push, "_set", self.push._set), mock.patch.object(mrerp_push, "_audit", lambda *a: None), \
                mock.patch.object(mrerp_masters, "after_write", lambda company: None), mock.patch.object(mrerp_push, "frappe", frappe), \
                mock.patch.object(frappe, "local", mock.Mock(site="x"), create=True), mock.patch.dict(sys.modules, {"pearnly_core.mrerp.push.recheck": recheck}), \
                mock.patch.object(sys.modules["pearnly_core.mrerp.push"], "recheck", recheck, create=True):
            self.assertTrue(mrerp_push.resolve_unknown(T.ENTRY, "A", True, "N9"))
        self.assertEqual((self.copies(lines), self.align(lines, 1)), (1, 0))

    def test_a_day_of_the_till_marked_as_handled(self):
        """人先在账本里补录（算成两份），再标「已手工处理」：当场变成一份。"""
        from pearnly_erp_portal.express import api
        self.fresh()
        _source, lines = self.put("收银日汇总", T.BY_KEY["停下待处理"])
        self.align(lines, 1)
        self.assertEqual(self.copies(lines), 2)
        with mock.patch.object(api, "_document", lambda *a, **k: Row(self.table(T.DAY)["A"])), mock.patch.object(api, "_require_enabled", lambda row: None), \
                mock.patch.object(api, "_view", lambda *a: {}), mock.patch.object(frappe, "get_doc", lambda *a: mock.Mock()):
            api.mark_handled(T.DAY, "A", reason="typed in")
        self.assertEqual((self.table(T.DAY)["A"]["ledger_state"], self.copies(lines), self.align(lines, 1), self.reads), ("handled", 1, 0, [CO]))


class WhichBook(Sim):
    """写进哪本是提交、准备时才定下来的：算不算现用账套的变了，结存当场跟着变（D-277）。"""

    KINDS = ("采购", "销售", "入库单", "出库单", "调拨", "盘点生成的调整单")

    def test_a_new_ticket(self):
        """走真的 `push.queue`（Express、MR.ERP）：对话里定的是另一本、或日期在别的年度的，提交那一刻就不进现用账套的结存；现用这本的照旧算上，不多写一笔。"""
        from pearnly_erp_portal.express import conversation
        from pearnly_erp_portal.mrerp import push as mrerp_push
        for led in T.LEDGERS:
            for name in self.KINDS:
                for pinned, dated, want in ((T.BOOK, False, 1), (T.OTHER_BOOK, False, 0), ("", False, 1), ("", True, 0)):
                    if led == "MR.ERP" and pinned:
                        continue   # MR.ERP 的账套不进对话，导入前按日期选
                    with self.subTest(led=led, name=name, pinned=pinned, dated=dated):
                        self.fresh(led)
                        doctype = T.SHAPES[name][0]
                        _source, lines = self.put(name, T.State("x", None, dated=dated))
                        self.table(doctype)["A"].update(ledger_book=None, ledger_queued_at=None)
                        count = len(self.adjustments())
                        with mock.patch.object(self.push, "_eligible", lambda *a: True), mock.patch.object(self.push, "link_now", lambda company: None), \
                                mock.patch.object(self.push, "mrerp_push", mrerp_push), mock.patch.object(mrerp_push, "handles", lambda company: led == "MR.ERP"), \
                                mock.patch.object(mrerp_push, "_eligible", lambda *a: True), mock.patch.object(mrerp_push, "dispatch", lambda *a: None), \
                                mock.patch.object(mrerp_push, "_set", self.push._set), mock.patch.object(self.push.stock_entry, "company_of", lambda *a: CO), \
                                mock.patch.object(conversation, "pinned", lambda *a: {"status": "set", "key": pinned} if pinned else None), mock.patch.object(frappe, "enqueue", lambda *a, **k: None, create=True):
                            self.push.queue(doctype, "A")
                        self.assertEqual((self.table(doctype)["A"]["ledger_state"], self.copies(lines)), ("queued", want))
                        self.assertEqual(len(self.adjustments()) - count, 0 if want else len({line[:2] for line in lines}))
                        self.assertEqual((self.reads, self.align(lines, 0), self.copies(lines)), ([], 0, want))

    def test_the_book_is_picked_or_changed_while_preparing(self):
        """准备停下时记的那本变了（按日期挑到另一本 → 改选回现用这本）：每次当场跟着变，来回几次都对；还是原来那本的不动。"""
        for name in self.KINDS:
            self.fresh()
            doctype = T.SHAPES[name][0]
            _source, lines = self.put(name, T.BY_KEY["排队"])
            self.table(doctype)["A"].update(ledger_book=None, ledger_target="express")
            self.align(lines, 0)
            for key, want in ((T.OTHER_BOOK, 0), (T.OTHER_BOOK, 0), (T.BOOK, 1), (T.OTHER_BOOK, 0), ("", 1)):
                with self.subTest(name=name, key=key), mock.patch.object(self.push, "enabled", lambda company: True), mock.patch.object(self.push.printed, "hold", lambda *a: ""), \
                        mock.patch.object(self.push, "document", lambda *a: {"lines": [1], "date": T.T2[:10], "ref": "A"}), mock.patch.object(self.push, "_conversation_lost", lambda *a: ""), \
                        mock.patch.object(self.push.stock_entry, "company_of", lambda *a: CO), mock.patch.object(self.push, "ready", lambda doctype: "submitted"), \
                        mock.patch.object(self.push, "_prepare_body", lambda *a: ({"hold": "choice_needed:item", "book": {"key": key}}, None, None)), mock.patch.object(frappe, "publish_realtime", lambda *a, **k: None, create=True):
                    self.assertEqual(self.push.send(doctype, "A")["status"], "held")
                    self.assertEqual((self.table(doctype)["A"]["ledger_book"] or "", self.copies(lines), self.align(lines, 0), self.reads), (key, want, 0, []))

    def test_the_till_of_another_year(self):
        """别的年度的收银：没汇总的小票作废、日汇总标「已手工处理」，现用账套的结存本来就不含它，当场也不多补。"""
        self.fresh()
        source, lines = self.put("收银小票", T.BY_KEY[T.NONE])
        self.table(T.TILL)[source]["sold_at"] = "2025-12-30 10:00:00"
        self.align(lines, 0)
        self.assertEqual(self.copies(lines), 0)
        self.void("收银小票", source, lines)
        self.assertEqual((self.copies(lines), self.align(lines, 0)), (0, 0))
        for suffix in (T.OTHER, T.DATED):
            self.fresh()
            _source, lines = self.put("收银日汇总", T.BY_KEY["停下待处理" + suffix])
            self.align(lines, 0)
            count = len(self.adjustments())
            with self.keep.kept(T.DAY, "A"):
                self.table(T.DAY)["A"].update(ledger_state="handled", ledger_reason="")
            self.assertEqual((self.copies(lines), len(self.adjustments()) - count, self.align(lines, 0)), (0, 0, 0))

    def test_an_older_ticket_handed_in_later_is_not_taken_off_twice(self):
        """接上以前交、对齐时已清掉的单，代录后来才排上（`operator` 调 `push.queue`），写的是另一本：不再减一次。"""
        self.fresh()
        _source, lines = self.put("采购", T.BY_KEY[T.NONE])
        self.align(lines, 0)
        values = {"ledger_state": "queued", "ledger_book": T.OTHER_BOOK, "ledger_queued_at": T.T2 + "y"}
        with self.keep.booked(T.PURCHASE, "A", values, new=True):
            self.table(T.PURCHASE)["A"].update(values)
        self.assertEqual((self.copies(lines), self.align(lines, 0)), (0, 0))

    def test_an_older_ticket_handed_in_for_the_book_in_use(self):
        """同上，写进现用这本：对齐时已清掉的当场加回来；写成前作废，当场去掉。"""
        self.fresh()
        source, lines = self.put("采购", T.BY_KEY[T.NONE])
        self.align(lines, 0)
        self.assertEqual(self.copies(lines), 0)
        values = {"ledger_state": "queued", "ledger_book": None, "ledger_queued_at": T.T2 + "y"}
        with self.keep.booked(T.PURCHASE, "A", values, new=True):
            self.table(T.PURCHASE)["A"].update(values)
        self.assertEqual((self.copies(lines), self.align(lines, 0)), (1, 0))
        self.void("采购", source, lines)
        self.assertEqual((self.copies(lines), self.align(lines, 0)), (0, 0))

    def test_a_place_the_other_book_left_behind(self):
        """换本时停用、清成 0 的仓上没写进去的单作废：那个仓还是 0；对齐以后才记的，冲销正好去掉。"""
        for late in (False, True):
            self.fresh()
            source, lines = self.put("采购", T.BY_KEY["停下待处理"])
            self.table("ERP Warehouse")["X"].update(is_active=0, express_code=None)
            if late:
                self.aligned(left=["X"])
            else:
                self.aligned(T.T2 + "x", left=["X"])
                self.move("express_sync", None, "Q", "X", -24, T.T2)   # 那次对齐清成 0（开账那 100 不动，好比）
            self.void("采购", source, lines)
            self.assertEqual((self.balance()["Q", "X"], self.balance()["P", "W"]), (OPEN, OPEN))

    def test_a_date_after_the_book_in_use_still_counts(self):
        """新年度的账套还没建：过了现用这本的期末的单照旧算上（MR.ERP 没有次年段）。"""
        for led in T.LEDGERS:
            self.fresh(led)
            _source, lines = self.put("采购", T.BY_KEY["排队" + T.DATED])
            self.table(T.PURCHASE)["A"]["doc_date"] = "2028-01-02"
            self.align(lines, 0)
            self.assertEqual(self.copies(lines), 1)

    def books(self, listed):
        """此刻的账套名单 ``{键: 期初}``。"""
        from pearnly_erp_portal.express import target
        from pearnly_erp_portal.mrerp import catalog
        rows = [{"key": key, "period_start": start} for key, start in listed.items()]
        self.patch(target, "books_of", lambda row: rows)
        self.patch(catalog, "books_of", lambda company: rows)

    def tables(self):
        return {one: {"company": CO} for one in (T.PURCHASE, T.SALES)}

    def test_the_book_on_a_ticket_is_no_longer_listed(self):
        """单上记的那本已不在名单里（换了电脑键变了、撤掉了），对话里定的、排着写账件的也一样：写不进那本了，看日期。记下来的，当场与对齐同一个数；那本又列出来，下次对齐再当另一本。"""
        for led in T.LEDGERS:
            for day, want in (("2026-12-28", 1), ("2025-12-30", 0)):
                for listed, copies in (({T.BOOK: "2026-01-01"}, want), ({T.BOOK: "2026-01-01", "BK-BEFORE": "2026-01-01"}, 0)):
                    with self.subTest(led=led, day=day, listed=listed):
                        self.fresh(led)
                        source, lines = self.put("采购", T.BY_KEY["停下待处理"])
                        self.table(T.PURCHASE)["A"].update(ledger_book="BK-BEFORE", ledger_book_from="conversation", ledger_job="J", doc_date=day)
                        self.books(listed)
                        own = self.own_book.aligning(CO, T.BOOK, led == "Express", self.tables())
                        self.assertEqual(own.gone, set() if "BK-BEFORE" in listed else {"BK-BEFORE"})
                        self.align(lines, 0, own=own)
                        self.assertEqual(self.copies(lines), copies)
                        self.void("采购", source, lines)
                        self.assertEqual((self.copies(lines), self.align(lines, 0, own=own)), (0, 0))

    def test_the_list_of_books_changed(self):
        """每 10 分钟核一次（`masters._check_one`）：停着的单记的那本不列了、又列出来了，现用这本换了键、期初变了，都要重新对齐；没变的、没有记录的、接过 MR.ERP 的不排。"""
        from pearnly_erp_portal.express import target
        both, alone = {T.BOOK: "2026-01-01", T.OTHER_BOOK: "2026-01-01"}, {T.BOOK: "2026-01-01"}
        cases = ((both, (), T.BOOK, "2026-01-01", False), (alone, (), T.BOOK, "2026-01-01", True), (alone, (T.OTHER_BOOK,), T.BOOK, "2026-01-01", False), (both, (T.OTHER_BOOK,), T.BOOK, "2026-01-01", True),
                 (both, (), T.BOOK, None, False), (both, (), T.BOOK, "2026-02-01", True), (both, (), "BK-NEW", "2026-01-01", True))
        for led, note in (("Express", True), ("Express", False), ("MR.ERP", True)):
            for listed, gone, key, start, want in cases:
                with self.subTest(led=led, note=note, listed=listed, gone=gone, key=key, start=start):
                    self.fresh()
                    self.put("采购", T.BY_KEY["停下待处理" + T.OTHER])
                    self.books(listed)
                    self.own_book.note(CO, self.own_book.OwnBook(T.BOOK if note else "", led == "Express", "2026-01-01", gone), T.T1)
                    queued, book = [], {"key": key, "period_start": start, "label": "L"}
                    with mock.patch.object(self.masters, "queue", queued.append), mock.patch.object(target, "masters_choice", lambda *a: None), mock.patch.object(target, "current", lambda *a: book), \
                            mock.patch.object(self.masters.requests, "find", lambda *a: {"status": "queued"}):
                        self.masters._check_one(Row(name=CO))
                        self.table("ERP Company")[CO]["express_sync_state"] = "failed"   # 失败了的不每轮重读
                        self.masters._check_one(Row(name=CO))
                    self.assertEqual(queued, [CO] if want and note and led == "Express" else [])

    def test_a_broken_record_does_not_stop_the_company(self):
        """记下的读坏了：当没有，单据照样能作废，下次对齐整份重写。"""
        self.fresh()
        source, lines = self.put("采购", T.BY_KEY["已写入"])
        self.align(lines, 1)
        next(row for row in self.table("DefaultValue").values() if "aligned" in row["defkey"])["defvalue"] = '{"a": 1}{"a"'
        self.assertEqual(self.own_book.noted(CO), {})
        self.void("采购", source, lines)
        self.align(lines, 0)
        self.assertEqual((self.own_book.noted(CO)["book"], self.copies(lines)), (T.BOOK, 0))

    def test_the_book_cannot_be_found_for_a_moment(self):
        """名单一时是空的（电脑还没报上来）：期初、不在名单里的键都沿用上次记下的，去年的单、别的那本的单不会忽然算进来。"""
        for led in T.LEDGERS:
            self.fresh(led)
            self.put("采购", T.BY_KEY["停下待处理" + T.OTHER])
            self.own_book.note(CO, self.own_book.OwnBook(T.BOOK, led == "Express", "2026-01-01", ["BK-BEFORE"]), T.T1)
            self.books({})
            own = self.own_book.aligning(CO, T.BOOK, led == "Express", self.tables())
            self.assertEqual((own.start, own.gone, self.own_book.aligning(CO, "BK-NEW", led == "Express", {}).start), ("2026-01-01", {"BK-BEFORE"}, ""))

    def test_a_very_long_list_of_codes_the_ledger_cannot_agree_on(self):
        """对不上的编码再多也整份记下（一行放不下接着存下一行），下次对齐整份换掉；不看此刻的资料另算。"""
        self.fresh()
        source, lines = self.put("采购", T.BY_KEY["已写入"])
        many = [f"รหัส<b>{n:09d}" for n in range(9000)] + ["C"]
        self.aligned(T.T2 + "x", skipped=many)
        kept = [row for row in self.table("DefaultValue").values() if "aligned" in row["defkey"]]
        self.assertGreater(len(kept), 1)
        self.assertLess(max(len(row["defvalue"].encode()) for row in kept), 65535)
        self.assertEqual(self.own_book.noted(CO)["skipped"], sorted(many))
        self.assertFalse([row for row in kept if "<" in row["defvalue"]])   # 框架会清洗像标签的文字
        self.void("采购", source, lines)
        self.assertEqual({row["product"] for row in self.adjustments()}, {"Q"})   # C 对齐从来不动，这里也不动
        self.aligned(T.T2 + "y")
        self.assertEqual((self.own_book.noted(CO)["skipped"], len([1 for row in self.table("DefaultValue").values() if "aligned" in row["defkey"]])), ([], 1))

    def test_no_book_on_record_changes_nothing(self):
        """没落过哪本、上次落的是另一种账本：分不出，照旧都算。"""
        for led in ("", "MR.ERP"):
            self.fresh()
            self.aligned(led=led, book=T.BOOK if led else "")
            _source, lines = self.put("采购", T.BY_KEY["排队"])
            with self.keep.booked(T.PURCHASE, "A", {"ledger_book": T.OTHER_BOOK}):
                self.table(T.PURCHASE)["A"]["ledger_book"] = T.OTHER_BOOK
            self.assertEqual(self.copies(lines), 1)


class TheReceipt(Sim):
    """「回执到之前的几分钟」那一类：回执一到就排读账本，读回即对。"""

    def setUp(self):
        super().setUp()
        self.queued = []
        self.patch(self.masters, "queue", self.queued.append)
        self.patch(self.masters, "forget", lambda key: None)
        for name in ("link_party", "written_new_party", "written_line_accounts", "link_products"):
            self.patch(self.push, name, lambda *a, **k: None)

    def asked(self):
        return bool(self.queued or self.reads)

    def receipt(self, doctype, **view):
        with self.job():
            self.push.job_changed({"source_doctype": doctype, "source_name": "A", "job": "J", "docnum": "N1", "request_key": "erp:x", "status": "success", **view})

    def test_written_while_the_ledger_was_being_read(self):
        """正在写：账本已有它、回执没到时读过一次账本（算成两份）。"""
        for name, (doctype, _ref, _lines, family) in T.SHAPES.items():
            if family == "till":
                continue
            with self.subTest(name=name):
                self.fresh(), self.queued.clear()
                _source, lines = self.put(name, T.BY_KEY["正在写"])
                self.table(doctype)["A"]["ledger_job"] = "J"
                self.align(lines, 1)
                self.assertEqual(self.copies(lines), 2)
                self.receipt(doctype)
                self.assertTrue(self.asked())
                self.align(lines, 1)
                self.assertEqual((self.table(doctype)["A"]["ledger_state"], self.copies(lines)), ("written", 1))

    def test_voided_in_the_ledger_before_the_receipt(self):
        """系统作废的出入库单：Express 已作废、回执没到时读过一次账本（少一份）。没做成的跟着账本。"""
        for key in ("已写入", "对不上", "迟到写成"):
            for name in ("入库单", "出库单", "调拨", "盘点生成的调整单"):
                for status, ledger, before, moment, after in (("success", 0, -1, -1, 0), ("manual", 1, 0, 1, 1)):   # 没做成的账本没变：当场就对
                    with self.subTest(key=key, name=name, status=status):
                        self.fresh(), self.queued.clear()
                        _source, lines = self.put(name, T.BY_KEY[f"{key}·{T.VOIDING}"], void=True)
                        self.align(lines, ledger)
                        self.assertEqual(self.copies(lines), before)
                        self.receipt(T.ENTRY, status=status, request_key=self.push.stock_entry.VOID_REQUEST + "x")
                        self.assertEqual((self.copies(lines), self.asked()), (moment, True))
                        self.align(lines, ledger)
                        self.assertEqual(self.copies(lines), after)

    def test_a_ticket_voided_while_its_result_was_open(self):
        """作废时正在写（或结果不明），之后才知道写成了（回执到了 / 人答已入账）：系统接着排作废，当场只算一次冲销。"""
        for name in ("入库单", "出库单", "调拨", "盘点生成的调整单"):
            for answered, ledger in ((False, 0), (True, 1)):   # 回执到之前读的账本里没有它；人答之前读的有
                with self.subTest(name=name, answered=answered):
                    self.fresh(), self.queued.clear()
                    _source, lines = self.put(name, T.BY_KEY["结果不明" if answered else "正在写"], void=True)
                    row = self.table(T.ENTRY)["A"]
                    row["ledger_job"] = "J"
                    self.align(lines, ledger)
                    count = len(self.adjustments())
                    if answered:
                        with mock.patch.object(self.push.jobs, "resolve", lambda *a: self.receipt(T.ENTRY) or {}), mock.patch.object(self.push, "answered", lambda *a: None):
                            self.assertTrue(self.push.resolve_unknown(T.ENTRY, "A", True, "N1"))
                    else:
                        self.receipt(T.ENTRY)
                    self.assertEqual((row["ledger_state"], row["ledger_void_state"], self.copies(lines), self.asked()), ("written", "queued", 0, True))
                    self.assertEqual(len(self.adjustments()) - count, len({line[:2] for line in lines}) if answered else 0)
                    self.assertEqual((self.align(lines, 1), self.copies(lines)), (0, 0))

    def test_a_late_write_asks_for_a_reading_too(self):
        """迟到写成（单据已改过、或 ERP 已作废）：原来不排读账本。"""
        for change, void in (({"ledger_state": "failed"}, False), ({}, True)):
            with self.subTest(void=void):
                self.fresh(), self.queued.clear()
                _source, lines = self.put("采购", T.BY_KEY["正在写"], void=void)
                self.table(T.PURCHASE)["A"].update({"ledger_job": "J", **change})
                self.align(lines, 0)
                with mock.patch.object(self.push, "_written_note", lambda *a: ""), mock.patch.object(frappe, "log_error", lambda **k: None, create=True), \
                        mock.patch.object(frappe, "get_doc", lambda *a: mock.Mock()):
                    self.receipt(T.PURCHASE)
                self.assertTrue(self.asked())
                self.align(lines, 1)
                self.assertEqual(self.copies(lines), 1)

    def test_mrerp_is_read_after_its_import_says_written(self):
        """MR.ERP 正在导入时读过一次（算成两份）：导入的结论一到就排整读，读回即对；迟到写成的同样排（原来只认已写入）。"""
        from pearnly_erp_portal.mrerp import masters as mrerp_masters, push as mrerp_push
        for name in ("采购", "销售", "入库单"):
            for values, void in (({"ledger_state": "written", "ledger_reason": "", "ledger_docnum": "N1"}, False), ({"ledger_state": "mismatch", "ledger_reason": "", "ledger_docnum": "N1"}, False),
                                 ({"ledger_state": "held", "ledger_reason": T.M_MOVED, "ledger_docnum": "N1"}, False), ({"ledger_state": "held", "ledger_reason": T.M_LATE, "ledger_docnum": "N1"}, True)):
                with self.subTest(name=name, values=values):
                    self.fresh("MR.ERP")
                    doctype, asked = T.SHAPES[name][0], []
                    _source, lines = self.put(name, T.BY_KEY[T.NONE if void else "正在写"], void=void)
                    self.align(lines, 1)
                    self.assertEqual(self.copies(lines), 1 if void else 2)
                    self.table(doctype)["A"].update(values)
                    with mock.patch.object(mrerp_masters, "after_write", asked.append):
                        mrerp_push._landed(doctype, "A", values, {}, {}, {}, Row(name=CO), None)
                        mrerp_push._landed(doctype, "A", {"ledger_state": "held", "ledger_reason": T.M_MOVED, "ledger_docnum": ""}, {}, {}, {}, Row(name=CO), None)
                    self.assertEqual(asked, [CO])
                    self.align(lines, 1)
                    self.assertEqual(self.copies(lines), 1)

    def test_a_stock_entry_of_mrerp_voided_in_the_erp_then_in_mrerp(self):
        """MR.ERP 没有自动作废：ERP 作废后结存仍含这张；人在 MR.ERP 里也作废、重新读回以后就对（主会话 12-30）。"""
        for name in ("入库单", "出库单", "调拨", "盘点生成的调整单"):
            with self.subTest(name=name):
                self.fresh("MR.ERP")
                source, lines = self.put(name, T.BY_KEY["已写入"])
                self.align(lines, 1)
                self.void(name, source, lines, void_payload=False)
                self.assertEqual((self.table(T.ENTRY)["A"]["ledger_void_state"], self.copies(lines), self.align(lines, 1), self.copies(lines)), ("held", 1, 0, 1))
                self.align(lines, 0)
                self.assertEqual(self.copies(lines), 0)


class Stale(frappe.ValidationError):
    pass


class HalfWritten(Sim):
    """流水先记、结存后存：存结存时撞上别处刚改过，这一笔整条退回，不留只有流水的一半（D-275）。"""

    def test_a_movement_without_its_balance_is_taken_back(self):
        self.fresh()
        _source, lines = self.put("采购", T.BY_KEY["已写入"])
        self.align(lines, 1)
        real, fired = self.apply, []

        def torn(**kw):
            real(**kw)
            if kw["product"] == "P" and not fired:
                fired.append(1)
                raise Stale("modified")
        from pearnly_core.transaction import conflicts
        with mock.patch.object(self.masters.stock, "apply_movement", torn), mock.patch.object(conflicts, "is_conflict", lambda error: isinstance(error, Stale)):
            self.assertEqual(self.align(lines, 0), 2)   # 撞上的那一笔退回后当场再记一次
        self.assertEqual((self.copies(lines), self.logged, frappe.cache.set_value.called), (0, ["ERP Express stock sync failed"], False))

    def test_one_that_never_gets_through_is_read_again(self):
        self.fresh()
        _source, lines = self.put("采购", T.BY_KEY["已写入"])
        self.align(lines, 1)
        real = self.apply

        def torn(**kw):
            real(**kw)
            if kw["product"] == "P":
                raise Stale("modified")
        from pearnly_core.transaction import conflicts
        with mock.patch.object(self.masters.stock, "apply_movement", torn), mock.patch.object(conflicts, "is_conflict", lambda error: isinstance(error, Stale)):
            self.assertEqual(self.align(lines, 0), 1)   # Q 那一笔照记
        self.assertEqual((self.balance()["P", "W"], self.balance()["Q", "X"], len(self.logged)), (OPEN + 22, OPEN, self.masters.STOCK_ROUNDS))
        self.assertEqual(frappe.cache.set_value.call_args.args[:2], (self.masters.DIRTY_KEY + CO, 1))   # 落完再读一轮
        self.align(lines, 0)
        self.assertEqual(self.copies(lines), 0)

    def test_a_deadlock_is_not_swallowed(self):
        """死锁时库已经回滚了整笔，回滚点也没了：照旧抛给同步任务，不当成只退了这一笔。"""
        self.fresh()
        _source, lines = self.put("采购", T.BY_KEY["已写入"])
        rolled = []
        with mock.patch.object(self.masters.stock, "apply_movement", side_effect=frappe.QueryDeadlockError), mock.patch.object(frappe.db, "rollback", lambda **k: rolled.append(k)), \
                self.assertRaises(frappe.QueryDeadlockError):
            self.align(lines, 0)
        self.assertEqual((rolled, self.logged), ([], []))

    def test_a_master_row_is_not_left_half_made(self):
        """主档新建：主表写了、子表报错，整条退回。"""
        self.fresh()

        class Doc:
            flags = type("F", (), {})()

            def append(self, *a):
                pass

            def insert(self, **k):
                fake.STATE.db.table("ERP Product")["HALF"] = {"name": "HALF"}
                raise Stale("units")
        written = []
        with mock.patch.object(frappe, "get_doc", lambda *a: Doc()), mock.patch.object(self.masters, "_written", lambda: written.append(1) or 1):
            self.assertEqual(self.masters._upsert("ERP Product", None, {"units": [{"unit_name": "u", "factor": 1}]}), 0)
        self.assertEqual(("HALF" in self.table("ERP Product"), written, self.logged), (False, [], ["ERP Express master sync row failed"]))


class TriedAgain(Sim):
    """标「已手工处理」、MR.ERP「已入账」撞上冲突：整笔重来，只补一次。"""

    def once(self, real):
        """第一次写完再撞冲突；重来时库退回原样。"""
        tries = []

        def call(*args, **kw):
            tries.append(1)
            if len(tries) > 1:
                return real(*args, **kw)
            before = fake.STATE.db.snapshot()
            real(*args, **kw)
            fake.STATE.db.tables = before
            raise frappe.QueryDeadlockError
        return tries, call

    def test_both(self):
        from pearnly_erp_portal.express import api
        from pearnly_core.transaction import conflicts
        common = [mock.patch.object(api, "_view", lambda *a: {}), mock.patch.object(frappe, "get_doc", lambda *a: mock.Mock()), mock.patch.object(conflicts.time, "sleep", lambda s: None),
                  mock.patch.object(api, "_document", lambda doctype, name, **k: Row(self.table(doctype)["A"])), mock.patch.object(api, "_require_enabled", lambda row: None)]
        for patcher in common:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fresh()
        _source, lines = self.put("收银日汇总", T.BY_KEY["停下待处理"])
        self.align(lines, 1)
        tries, call = self.once(api._mark_handled)
        with mock.patch.object(api, "_mark_handled", call):
            api.mark_handled(T.DAY, "A", reason="typed in")
        self.assertEqual((len(tries), self.copies(lines), self.align(lines, 1)), (2, 1, 0))
        self.fresh("MR.ERP")
        _source, lines = self.put("采购", T.BY_KEY["结果不明"])
        self.align(lines, 1)

        def answer(doctype, name, entered, docnum=None):
            with self.keep.kept(doctype, name):
                self.table(doctype)[name].update(ledger_state="written", ledger_reason="")
            return True
        tries, call = self.once(answer)
        with mock.patch.object(api, "_mrerp_unknown", lambda row: True), mock.patch.object(api, "doc_ledger", lambda row: api.LEDGER_MRERP), mock.patch.object(api.mrerp_push, "resolve_unknown", call):
            api.resolve_unknown(T.PURCHASE, "A", "1")
        self.assertEqual((len(tries), self.copies(lines), self.align(lines, 1)), (2, 1, 0))


class Hidden(Sim):
    def test_a_conflict_while_asking_mrerp_is_not_hidden(self):
        """单据自己的事务里排读账本撞上死锁：整笔已被库回滚，要抛出去重来，不能报作废成功；写成以后顺手排的照旧只记日志。"""
        from pearnly_erp_portal.mrerp import masters
        with mock.patch.object(masters.frappe.db, "get_value", side_effect=frappe.QueryDeadlockError), mock.patch.object(masters.frappe, "log_error", lambda **k: None, create=True):
            self.assertFalse(masters.after_write(CO))
            with self.assertRaises(frappe.QueryDeadlockError):
                masters.after_write(CO, inside=True)


class ReadAgain(base.PushModule):
    def test_each_ledger_is_read_its_own_way(self):
        importlib.import_module("pearnly_erp_portal.mrerp")
        from pearnly_erp_portal.express import stock_keep
        express, mrerp = mock.Mock(), mock.Mock()
        with mock.patch.dict(sys.modules, {"pearnly_erp_portal.express.masters": express, "pearnly_erp_portal.mrerp.masters": mrerp}), \
                mock.patch.object(sys.modules["pearnly_erp_portal.express"], "masters", express, create=True), \
                mock.patch.object(sys.modules["pearnly_erp_portal.mrerp"], "masters", mrerp, create=True), \
                mock.patch.object(sys.modules["pearnly_erp_portal.express"], "push", self.push, create=True):
            for linked, read, other in ((T.SINCE, express.queue, mrerp.after_write), (None, mrerp.after_write, express.queue)):
                read.reset_mock(), other.reset_mock()
                with mock.patch.object(self.push, "linked_at", lambda company: linked):
                    stock_keep.read_again(CO)
                self.assertEqual((read.call_args_list, other.call_args_list), ([mock.call(CO) if read is express.queue else mock.call(CO, inside=True)], []))


for _case in (Table, TheMoment, WhichBook, TheReceipt, HalfWritten, TriedAgain, Hidden, ReadAgain, Sim):   # 只借 PushModule 的准备
    for _name in [name for name in dir(base.PushModule) if name.startswith("test")]:
        setattr(_case, _name, None)


if __name__ == "__main__":
    unittest.main()
