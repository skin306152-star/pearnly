"""单据在 ERP 作废以后，ERP 结存对齐成多少（12-30 D-270）。

走真的 `express.masters._stock` 与 `_pending`，只替库：给出 Express（MR.ERP）此刻的结存、ERP 的单据与流水，断言对齐后的 ERP 结存。
"""
from decimal import Decimal
import types
import unittest
from unittest import mock

import test_erp_express_direct as base

PURCHASE, SALES, ENTRY, COUNT = "Purchase Document", "ERP Sales Document", "ERP Stock Entry", "ERP Stock Count"
SINCE, BEFORE, AFTER = "2026-12-20 00:00:00", "2026-12-10 09:00:00", "2026-12-29 09:00:00"
# (单据, 流水的来源类型, 这张单的数量)：采购进 10，销售出 10
TICKETS = ((PURCHASE, "purchase", 10), (SALES, "ERP Sales Document", -10))
LATE, UNSURE = "express.voided_after_write", "express.result_unknown"


class Row(dict):
    __getattr__ = dict.get


def matches(value, condition):
    op, wanted = condition if isinstance(condition, (list, tuple)) else ("=", condition)
    return {"=": lambda: value == wanted, "!=": lambda: value != wanted, "in": lambda: value in wanted, ">=": lambda: value >= wanted,
            "is": lambda: (value not in (None, "")) == (wanted == "set"), "like": lambda: False}[op]()


class Base(base.MasterSync):
    def setUp(self):
        super().setUp()
        self.sync.stock.MOVEMENT, self.sync.stock.BALANCE, self.sync.push.VOIDED = "ERP Stock Movement", "ERP Stock Balance", "voided"
        self.sync.push.QUEUED_AT = "ledger_queued_at"
        self.sync.push.linked_at = lambda company: SINCE
        self.docs, self.moves, self.receipts = [], [], {}

    def doc(self, doctype, name, state, qty=0, ref_type="", when=AFTER, queued=AFTER, voided=False, **more):
        """一张单与它的流水；``voided``：在 ERP 作废过（冲销总在接上之后）。"""
        self.docs.append((doctype, Row(name=name, ledger_state=state, ledger_queued_at=queued, **more)))
        if qty:
            self.move(ref_type, name, qty, when)
            if voided:
                self.move("void", name, -qty, AFTER)

    def move(self, ref_type, name, qty, when=AFTER):
        self.moves.append(Row(ref_type=ref_type, ref_id=name, product="P", warehouse="W", qty=Decimal(qty), creation=when))

    def get_all(self, doctype, filters=None, fields=None, pluck=None, group_by=None, **_kw):
        if doctype == self.sync.PRODUCT:
            return [Row(name="P", express_code="C", is_active=1)] if isinstance(filters.get("express_code"), list) and filters["express_code"][1] == "set" else []
        if doctype == "ERP Stock Balance":
            return [Row(product="P", warehouse="W", qty_on_hand=sum(row.qty for row in self.moves))]
        if doctype == "ERP Stock Movement":
            rows = [row for row in self.moves if all(matches(row[field], (op, value)) for field, op, value in filters)]
            keys, out = [key.strip() for key in group_by.split(",")], {}
            for row in rows:
                key = tuple(row[name] for name in keys)
                out[key] = out.get(key, Decimal(0)) + row.qty
            return [Row(zip(keys, key), qty=qty) for key, qty in out.items()]
        rows = [row for kind, row in self.docs if kind == doctype
                and all(matches(row.get(field), value) for field, value in filters.items() if field not in ("company", "warehouse"))]
        return [row[pluck] for row in rows] if pluck else rows

    def sql(self, _query, values=None, as_dict=False):
        """收银小票：``receipts`` 是 ``{小票: 日汇总的账本状态}``。"""
        return [Row(ref_id=row.ref_id, product="P", warehouse="W", qty=row.qty) for row in self.moves
                if row.ref_type in values["sales"] and self.receipts.get(row.ref_id, "") not in values["written"]]

    def erp(self, ledger):
        """账本此刻结存 ``ledger`` → 对齐后的 ERP 结存。"""
        made = []
        with mock.patch.object(self.sync.frappe, "get_all", side_effect=self.get_all), \
                mock.patch.object(self.sync.frappe.utils, "get_datetime", lambda value: value, create=True), \
                mock.patch.object(self.sync.frappe.db, "sql", side_effect=self.sql), \
                mock.patch.object(self.sync.stock_contracts, "ADJUST", "adjust", create=True), \
                mock.patch.object(self.sync.stock, "apply_movement", side_effect=lambda **kw: made.append(Decimal(str(kw["qty"]))), create=True):
            self.sync._stock("CO-1", {"01": "W"}, [{"code": "C", "loccod": "01", "qty": str(ledger)}])
        return sum(row.qty for row in self.moves) + sum(made)

    def fresh(self, **what):
        """换一种情形重来：单据与流水清空，各报各的。"""
        self.docs, self.moves, self.receipts = [], [], {}
        return self.subTest(**what)


# 只借它的准备，不把它的用例再跑一遍
for _name in [name for name in dir(base.MasterSync) if name.startswith("test")]:
    setattr(Base, _name, None)


class Written(Base):
    """已写进账本、又在 ERP 作废：ERP 结存就是账本的结存。"""

    def test_voided_on_both_sides(self):
        for state in ("written", "mismatch"):
            for doctype, ref_type, qty in TICKETS:
                with self.fresh(doctype=doctype):
                    self.doc(doctype, "A", state, qty, ref_type, voided=True)
                    self.assertEqual(self.erp(0), 0, state)

    def test_voided_and_entered_again(self):
        """修订（作废重开）同一条路：旧的在 Express 已作废，新的写进去了、或还排着。"""
        for doctype, ref_type, qty in TICKETS:
            with self.fresh(doctype=doctype):
                self.doc(doctype, "A", "written", qty, ref_type, voided=True)
                self.doc(doctype, "B", "written", qty, ref_type)
                self.assertEqual(self.erp(qty), qty)
                self.docs[-1][1]["ledger_state"] = "queued"
                self.assertEqual(self.erp(0), qty)

    def test_a_person_said_it_was_voided_but_it_is_still_in_the_ledger(self):
        """有意的口径（主会话 12-30）：接上后结存以账本为准。作废前人确认账本里那张已作废，电脑当时核不了就按人说的放行；其实没作废的，
        账本仍算这张，ERP 跟着账本。等人在账本里作废，两边一起回到 0。"""
        for doctype, ref_type, qty in TICKETS:
            with self.fresh(doctype=doctype):
                self.doc(doctype, "A", "written", qty, ref_type, voided=True)
                self.assertEqual(self.erp(qty), qty)
                self.assertEqual(self.erp(0), 0)

    def test_written_after_the_erp_had_voided_it(self):
        """迟到写成：电脑写的时候 ERP 已作废，单据停下、单号留着。"""
        for doctype, ref_type, qty in TICKETS:
            with self.fresh(doctype=doctype):
                self.doc(doctype, "A", "held", qty, ref_type, voided=True, ledger_reason=LATE)
                self.assertEqual((self.erp(qty), self.erp(0)), (qty, 0))

    def test_a_company_on_mrerp_goes_by_mrerp(self):
        """MR.ERP 的按仓结存走同一个落库；接上时刻记在 ``mrerp_linked_at``。"""
        self.sync.push.linked_at = lambda company: None
        company = Row(mrerp_enabled=1, mrerp_linked_at=SINCE)
        with mock.patch.object(self.sync.frappe.db, "get_value", return_value=company):
            for doctype, ref_type, qty in TICKETS:
                with self.fresh(doctype=doctype):
                    self.doc(doctype, "A", "written", qty, ref_type, voided=True, ledger_target="mrerp")
                    self.assertEqual((self.erp(0), self.erp(qty)), (0, qty))
                    self.doc(doctype, "B", "queued", qty, ref_type, ledger_target="mrerp")   # 还没导入的照样叠加
                    self.assertEqual(self.erp(0), qty)


class NotWritten(Base):
    """没写进账本就作废：原单与冲销正好抵消。"""

    def test_still_on_its_way_or_failed(self):
        for state in ("queued", "held", "failed", None):   # 排队中、停下的作废时清空账本栏（``None``）；清之前那一刻也要对
            for doctype, ref_type, qty in TICKETS:
                with self.fresh(doctype=doctype):
                    self.doc(doctype, "A", state, qty, ref_type, voided=True)
                    self.assertEqual(self.erp(0), 0, state)

    def test_not_voided_it_still_counts(self):
        for state in ("queued", "held", "failed"):
            for doctype, ref_type, qty in TICKETS:
                with self.fresh(doctype=doctype):
                    self.doc(doctype, "A", state, qty, ref_type)
                    self.assertEqual(self.erp(0), qty, state)

    def test_nobody_knows_whether_it_was_written(self):
        """结果不明的作废：停在结果不明，原单与冲销抵消，账本里有就跟着有。"""
        for doctype, ref_type, qty in TICKETS:
            with self.fresh(doctype=doctype):
                self.doc(doctype, "A", "held", qty, ref_type, voided=True, ledger_reason=UNSURE)
                self.assertEqual((self.erp(0), self.erp(qty)), (0, qty))

    def test_failed_before_the_company_was_connected_again(self):
        """断开前写失败、重新接上以后才作废：原单不叠加（流水早于接上时刻），冲销也不能单独叠加。"""
        for doctype, ref_type, qty in TICKETS:
            with self.fresh(doctype=doctype):
                self.doc(doctype, "A", "failed", qty, ref_type, when=BEFORE, queued=BEFORE, voided=True)
                self.assertEqual(self.erp(0), 0)


class Others(Base):
    def test_a_stock_entry_follows_its_own_void(self):
        """出入库单有自己的作废进度：系统正去账本作废，冲销算 ERP 独有的；作废完就不算；没做成的跟着账本（主会话 12-30，D-273）：账本里还有就
        有，人在账本里手工作废了就没有。"""
        for state, ledger, expected in (("queued", 10, 0), ("held", 10, 10), ("held", 0, 0), ("voided", 0, 0)):
            with self.fresh(state=state, ledger=ledger):
                self.doc(ENTRY, "A", "written", 10, "stock_entry", voided=True, ledger_void_state=state)
                self.assertEqual(self.erp(ledger), expected)

    def test_an_entry_a_count_made(self):
        """盘点整份写一张 TK，它生成的单身上没有账本状态。盘点还没进写账本的单独作废得了，进了的服务端拒。"""
        for state, voided, ledger, expected in ((None, True, 0, 0), ("queued", False, 0, 10), ("written", False, 10, 10)):
            with self.fresh(state=state):
                self.doc(COUNT, "STC", state)
                self._counted(voided)
                self.assertEqual(self.erp(ledger), expected)

    def _counted(self, voided):
        self.docs.append((ENTRY, Row(name="A", ledger_state=None, ref_type="count", ref_id="STC")))
        self.move("count", "A", 10)
        if voided:
            self.move("void", "A", -10)

    def test_receipts_of_the_till(self):
        """小票进了日汇总就不能作废（走退货）；没进的作废了，原单与冲销抵消。"""
        self.move("sale", "R1", -4)
        self.move("void", "R1", 4)
        self.move("sale", "R2", -3)
        self.move("refund", "R3", 1)
        self.receipts = {"R2": "written"}
        self.assertEqual(self.erp(-3), -2)   # 账本已有 R2；退货 R3 还没写进去


if __name__ == "__main__":
    unittest.main()
