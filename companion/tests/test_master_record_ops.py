# -*- coding: utf-8 -*-
"""主档与附属写的记录式写入（照写，12-03 W5）：带记录器 ``rec`` 时只记操作不落盘，交执行后与旧写法逐字节相同；
同一张单里先建后查看得见本单待追加的行（同名品只建一次、新码不重发）；对本单刚建的对方档加余额并进那条待追加的值。

这里用一个最小的记录器（同 A 层记录器的方法名）把操作照 dbf 库执行，只核「操作清单」本身；runner 执行、索引、撤回由 A 层的测试与
回归覆盖。"""

from __future__ import annotations

import datetime as dt
import shutil
from array import array
from decimal import Decimal

import dbf
import pytest

from companion import dbf_detail, dbf_remarks, master_create, product_master as PM
from companion import dbf_schema as S
from companion.purchase_adapter import build_purchase_entry
from companion.sales_adapter import build_sales_entry

from tests import _synth_account

DAY = dt.date(2026, 6, 25)


class Recorder:
    """测试用记录器：方法同 A 层记录器；``apply`` 用 dbf 库照同一套语义执行（追加 / 比对后改 / 按增量加 / 打删除标记）。"""

    def __init__(self, folder):
        self.folder = folder
        self.ops = []          # ("A", table, values, native, verbatim) / ("S", …) / ("D", …) / ("X", …)

    # 记录
    def append(self, table, values, native=True, verbatim=()):
        self.ops.append(["A", table.upper(), dict(values), native, tuple(verbatim)])
        return len(self.ops) - 1

    def pending(self, table):
        return [op[2] for op in self.ops if op[0] == "A" and op[1] == table.upper()]

    def pending_items(self, table):
        return [(i, op[2]) for i, op in enumerate(self.ops) if op[0] == "A" and op[1] == table.upper()]

    def update(self, handle, changes):
        self.ops[handle][2].update(changes)

    def swap(self, table, recno, changes):
        self.ops.append(["S", table.upper(), recno, dict(changes)])

    def add(self, table, recno, deltas):
        self.ops.append(["D", table.upper(), recno, dict(deltas)])

    def delete(self, table, recno):
        self.ops.append(["X", table.upper(), recno])

    # 执行
    def apply(self):
        from dbf.constants import LENGTH, START

        for op in self.ops:
            t = dbf.Table(str(self.folder / f"{op[1]}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
            t.open(dbf.READ_WRITE)
            try:
                if op[0] == "A":
                    values, native, verbatim = op[2], op[3], op[4]
                    if native:
                        S.append_native(t, values)
                    else:
                        t.append(values)
                    if verbatim:
                        record = t[-1]
                        for name in verbatim:
                            fielddef = record._meta[name]
                            start, length = fielddef[START], fielddef[LENGTH]
                            record._data[start:start + length] = array("B", str(values[name]).ljust(length)[:length].encode(S.CODEPAGE))
                        record._update_disk()
                elif op[0] == "S":
                    record = t[op[2] - 1]
                    for name, (old, _new) in op[3].items():
                        assert record[name] == old, (name, record[name], old)
                    with record as r:
                        for name, (_old, new) in op[3].items():
                            r[name] = new
                elif op[0] == "D":
                    record = t[op[2] - 1]
                    with record as r:
                        for name, delta in op[3].items():
                            r[name] = float(Decimal(str(r[name] or 0)) + Decimal(str(delta)))
                else:
                    dbf.delete(t[op[2] - 1])
            finally:
                t.close()


@pytest.fixture
def books(tmp_path):
    old = _synth_account.build(tmp_path / "old")
    new = tmp_path / "new"
    shutil.copytree(old, new)
    return old, new


def _same(old, new, *tables):
    for name in tables:
        assert (old / f"{name}.DBF").read_bytes() == (new / f"{name}.DBF").read_bytes(), name


def _sup_entry():
    return build_purchase_entry({
        "doctype": "RR", "account_set": "DATAT", "docdate_be": "690625", "vat_period_be": "690601", "ref_no": "R-1",
        "vat_rate": 7.0, "base_amount": "1000.00", "vat_amount": "70.00", "total_amount": "1070.00",
        "supplier": {"code": "", "name": "บริษัท ปตท จำกัด", "tax_id": "0107544000108", "prename": "บริษัท", "supplier_new": True},
        "lines": [{"acc": "53-01-00-00", "side": "D", "amount": "1000.00", "desc": "x"},
                  {"acc": "21-02-01-00", "side": "C", "amount": "1070.00", "desc": "ap"}],
    })


def _cus_entry():
    return build_sales_entry({
        "doctype": "IV", "account_set": "DATAT", "docdate_be": "690625", "vat_period_be": "690601", "ref_no": "IV-1",
        "vat_rate": 7.0, "base_amount": "1000.00", "vat_amount": "70.00", "total_amount": "1070.00",
        "customer": {"code": "", "name": "ABC Trading", "tax_id": "2222222222222", "prename": "", "customer_new": True},
        "lines": [{"acc": "11-02-01-00", "side": "D", "amount": "1070.00", "desc": "ar"},
                  {"acc": "41-01-00-00", "side": "C", "amount": "1000.00", "desc": "rev"}],
    })


def test_items_built_twice_in_one_document_are_one_row_each_and_match_the_old_write(books):
    old, new = books

    def build(folder, rec):
        codes = [PM.ensure_item(folder, "ค่าบริการล้างรถ", "41-01-00-00", created_date=DAY, unit="ครั้ง", rec=rec),
                 PM.ensure_item(folder, "ค่าบริการ ล้างรถ", "41-01-00-00", created_date=DAY, rec=rec),      # 同名（归一）
                 PM.ensure_item(folder, "ค่าขนส่ง", "41-01-00-00", created_date=DAY, rec=rec),               # 同科目：ISACC 复用
                 PM.ensure_account_item(folder, "52-06-00-00", created_date=DAY, rec=rec)[0],
                 PM.ensure_account_item(folder, "52-06-00-00", created_date=DAY, rec=rec)[0],
                 PM.ensure_stock_item(folder, "น้ำมันเครื่อง", unit="ลต", acccod="", rec=rec).stkcod,
                 PM.ensure_stock_item(folder, "น้ำมันเครื่อง", rec=rec).stkcod]
        return codes

    _seed_stock(old)
    _seed_stock(new)
    want = build(old, None)
    rec = Recorder(new)
    got = build(new, rec)
    assert got == want and want[0] == want[1] and want[5] == want[6]
    assert {op[1] for op in rec.ops} == {"STMAS", "ISACC"} and all(op[0] == "A" for op in rec.ops)
    assert len(rec.pending("STMAS")) == 4 and len(rec.pending("ISACC")) == 2
    nonstock, stock = PM.created_codes(rec)
    accounts = PM.created_accounts(rec)
    rec.apply()
    _same(old, new, "STMAS", "ISACC")
    assert PM.verify_created(new, nonstock, stock, accounts) is None


def _seed_stock(folder):
    t = dbf.Table(str(folder / "STMAS.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append({"STKCOD": "OIL01", "STKDES": "ดีเซล", "STKTYP": "0", "STKGRP": "FG", "QUCOD": "ลต", "ACCCOD": "ST01"})
    finally:
        t.close()
    t = dbf.Table(str(folder / "ISACC.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        # 能用的存货科目组：存货、销货成本科目都在（同 test_stock_item_defaults）
        t.append({"ACCTYP": "S", "ACCCOD": "ST01", "METHOD": "A", "ACCNUM01": "11-04-02-00", "ACCNUM02": "51-01-00-00"})
    finally:
        t.close()


def test_a_new_supplier_gets_its_balance_on_the_pending_row_and_an_existing_one_by_add_and_swap(books):
    old, new = books

    def run(folder, rec):
        entry = _sup_entry()
        code = master_create.ensure_supplier(folder, entry, created_date=DAY, rec=rec)
        assert master_create.move_party_balance(folder, "APMAS", code, Decimal("1070.00"), received=DAY, rec=rec)
        cus = master_create.ensure_customer(folder, _cus_entry(), created_date=DAY, rec=rec)
        assert master_create.move_party_balance(folder, "ARMAS", cus, Decimal("1070.00"), rec=rec)
        return code, cus

    want = run(old, None)
    rec = Recorder(new)
    assert run(new, rec) == want
    assert [op[0] for op in rec.ops] == ["A", "A"]                        # 余额并进待追加的新档，不另出操作
    parties = master_create.created_parties(rec)
    rec.apply()
    _same(old, new, "APMAS", "ARMAS")
    assert master_create.verify_created(new, parties) is None

    # 第二张单：档已在盘上 → 余额按增量加、最后进货日比对后改（只往后记）
    later = DAY + dt.timedelta(days=3)
    master_create.move_party_balance(old, "APMAS", want[0], Decimal("-70"), received=later)
    rec = Recorder(new)
    master_create.move_party_balance(new, "APMAS", want[0], Decimal("-70"), received=later, rec=rec)
    assert [op[0] for op in rec.ops] == ["D", "S"] and rec.ops[1][3]["LASRCV"] == (DAY, later)
    rec.apply()
    _same(old, new, "APMAS")
    rec = Recorder(new)
    master_create.move_party_balance(new, "APMAS", want[0], Decimal("1"), received=DAY, rec=rec)
    assert [op[0] for op in rec.ops] == ["D"]                              # 早于现有最后进货日：不改


def test_the_same_supplier_found_by_tax_id_on_the_pending_row_is_not_created_twice(books):
    _old, new = books
    rec = Recorder(new)
    first = master_create.ensure_supplier(new, _sup_entry(), created_date=DAY, rec=rec)
    assert master_create.ensure_supplier(new, _sup_entry(), created_date=DAY, rec=rec) == first
    assert len(rec.pending("APMAS")) == 1


def test_detail_lines_and_their_items_are_recorded_and_match_the_old_write(books):
    old, new = books
    items = [{"name": "ค่าบริการ", "qty": "1", "unit_price": "100", "amount": "100", "item_mode": "non_stock_item"},
             {"name": "ค่าบริการ", "qty": "2", "unit_price": "50", "amount": "100", "item_mode": "non_stock_item"},
             {"name": "ค่าธรรมเนียม", "amount": "30", "account": "52-06-00-00"}]

    def run(folder, rec):
        return dbf_detail.write_stcrd_detail(folder, "RR0000001", DAY, items, "ป001", "53-01-00-00",
                                             ref_no="R-1", posopr=S.STCRD_POSOPR_PURCHASE, rec=rec)

    want = run(old, None)
    rec = Recorder(new)
    assert run(new, rec) == want
    assert [m["created"] for m in want] == [True, False, True]
    assert [op[1] for op in rec.ops if op[1] == "STCRD"] == ["STCRD"] * 3
    rec.apply()
    _same(old, new, "STCRD", "STMAS", "ISACC")
    assert dbf_detail.verify_detail(new, "RR0000001", Decimal("230"), 3) is None


def test_line_remarks_are_recorded_with_native_line_number_bytes_and_voided_by_delete_marks(books):
    old, new = books
    items = [{"remarks": ["เลขตัวถัง MP1TFR41JTG032993", "เลขเครื่อง FUK575"]}, {"name": "x"}, {"remarks": ["S/N 1"]}]
    want = dbf_remarks.write(old, "IV0000041", enumerate(items, start=1))
    rec = Recorder(new)
    got = dbf_remarks.write(new, "IV0000041", enumerate(items, start=1), rec=rec)
    assert got == want
    rec.apply()
    _same(old, new, "ARTRNRM")
    dbf_remarks.check(new, "IV0000041", got)

    assert dbf_remarks.void(old, "IV0000041") == 3
    rec = Recorder(new)
    assert dbf_remarks.void(new, "IV0000041", rec=rec) == 3 and {op[0] for op in rec.ops} == {"X"}
    rec.apply()
    _same(old, new, "ARTRNRM")


def test_repairing_an_item_shape_is_a_compare_and_swap_from_the_empty_values(books):
    old, new = books
    for folder in (old, new):
        t = dbf.Table(str(folder / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "PN00009", "STKDES": "ค่าบริการ", "STKTYP": "3", "CREBY": S.PEARNLY_USERID})
        t.close()
    gaps = PM.shape_gaps(old, "PN00009")
    assert gaps
    PM.repair_shape(old, "PN00009", gaps)
    rec = Recorder(new)
    PM.repair_shape(new, "PN00009", gaps, rec=rec)
    assert [op[0] for op in rec.ops] == ["S"]
    rec.apply()
    _same(old, new, "STMAS")


def test_in_a_book_without_stock_items_the_second_new_stock_item_copies_the_first_like_the_old_write(books):
    old, new = books
    for folder in (old, new):
        t = dbf.Table(str(folder / "STMAS.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"STKCOD": "SV01", "STKDES": "ค่าบริการ", "STKTYP": "3", "QUCOD": "คง", "STKGRP": "คช", "ACCCOD": "ST01"})
        t.close()
        t = dbf.Table(str(folder / "ISACC.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        t.append({"ACCTYP": "S", "ACCCOD": "ST01", "METHOD": "A", "ACCNUM01": "11-04-02-00", "ACCNUM02": "51-01-00-00"})
        t.close()

    def run(folder, rec):
        first = PM.ensure_stock_item(folder, "น้ำมันเครื่อง", unit="ลิตร", acccod="ST01", exempt=True, rec=rec)
        second = PM.ensure_stock_item(folder, "จาระบี", acccod="", rec=rec)      # 不给单位、不给科目组：跟本单先建的那件
        return first, second

    want = run(old, None)
    rec = Recorder(new)
    assert run(new, rec) == want
    rec.apply()
    _same(old, new, "STMAS")
