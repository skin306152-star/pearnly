# -*- coding: utf-8 -*-
"""主档与附属写的记录式写入（照写，12-03 W5）：带记录器 ``rec`` 时只记操作不落盘，交执行后与旧写法逐字节相同；
同一张单里先建后查看得见本单待追加的行（同名品只建一次、新码不重发）；对本单刚建的对方档加余额并进那条待追加的值。

用 A 层记录器 + 开发回落（Python 执行器，同一套语义）执行；runner 执行、索引由 A 层的测试与测试机回归覆盖。"""

from __future__ import annotations

import datetime as dt
import shutil
from decimal import Decimal

import dbf
import pytest

from companion import dbf_detail, dbf_remarks, master_create, product_master as PM
from companion import cdx_reindex, dbf_schema as S, shared_write as W
from companion.purchase_adapter import build_purchase_entry
from companion.sales_adapter import build_sales_entry

from tests import _synth_account

DAY = dt.date(2026, 6, 25)


@pytest.fixture(autouse=True)
def fallback(monkeypatch):
    """开发回落：同一套语义由 Python 执行（同 test_recorder），不碰索引。"""
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    monkeypatch.setattr(cdx_reindex, "dbf_fallback_allowed", lambda: True)


def Recorder(folder):
    return W.Recorder(folder)


def _kinds(rec):
    return [type(op).__name__ for op in rec.ops]


def _apply(rec):
    return W.commit(rec)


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
    assert {op.table for op in rec.ops} == {"STMAS", "ISACC"} and set(_kinds(rec)) == {"Append"}
    assert len(rec.pending("STMAS")) == 4 and len(rec.pending("ISACC")) == 2
    nonstock, stock = PM.created_codes(rec)
    accounts = PM.created_accounts(rec)
    _apply(rec)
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
    assert _kinds(rec) == ["Append", "Append"]                            # 余额并进待追加的新档，不另出操作
    parties = master_create.created_parties(rec)
    _apply(rec)
    _same(old, new, "APMAS", "ARMAS")
    assert master_create.verify_created(new, parties) is None

    # 第二张单：档已在盘上 → 余额按增量加、最后进货日取较晚（只往后记）
    later = DAY + dt.timedelta(days=3)
    master_create.move_party_balance(old, "APMAS", want[0], Decimal("-70"), received=later)
    rec = Recorder(new)
    master_create.move_party_balance(new, "APMAS", want[0], Decimal("-70"), received=later, rec=rec)
    assert _kinds(rec) == ["Add", "Latest"] and rec.ops[1].dates == {"LASRCV": later}
    _apply(rec)
    _same(old, new, "APMAS")
    rec = Recorder(new)
    master_create.move_party_balance(new, "APMAS", want[0], Decimal("1"), received=DAY, rec=rec)
    assert _kinds(rec) == ["Add"]                                          # 早于现有最后进货日：不改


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
    assert [op.table for op in rec.ops if op.table == "STCRD"] == ["STCRD"] * 3
    _apply(rec)
    _same(old, new, "STCRD", "STMAS", "ISACC")
    assert dbf_detail.verify_detail(new, "RR0000001", Decimal("230"), 3) is None


def test_line_remarks_are_recorded_with_native_line_number_bytes_and_voided_by_delete_marks(books):
    old, new = books
    items = [{"remarks": ["เลขตัวถัง MP1TFR41JTG032993", "เลขเครื่อง FUK575"]}, {"name": "x"}, {"remarks": ["S/N 1"]}]
    want = dbf_remarks.write(old, "IV0000041", enumerate(items, start=1))
    rec = Recorder(new)
    got = dbf_remarks.write(new, "IV0000041", enumerate(items, start=1), rec=rec)
    assert got == want
    _apply(rec)
    _same(old, new, "ARTRNRM")
    dbf_remarks.check(new, "IV0000041", got)

    assert dbf_remarks.void(old, "IV0000041") == 3
    rec = Recorder(new)
    assert dbf_remarks.void(new, "IV0000041", rec=rec) == 3 and set(_kinds(rec)) == {"Delete"}
    _apply(rec)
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
    assert _kinds(rec) == ["Swap"]
    _apply(rec)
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
        second = PM.ensure_stock_item(folder, "จาระบี", unit="ลิตร", acccod="", rec=rec)      # 不给科目组：跟本单先建的那件
        return first, second

    want = run(old, None)
    rec = Recorder(new)
    assert run(new, rec) == want
    _apply(rec)
    _same(old, new, "STMAS")


def test_a_new_stock_item_whose_balance_moves_in_the_same_document_still_reads_back(books):
    # 同一张单的入库 / 出库把结存记在本单新建的库存品上（W1 / W2 改那条待追加行）：读回只核码在、类型对，不要求余额 0
    _old, new = books
    _seed_stock(new)
    rec = Recorder(new)
    made = PM.ensure_stock_item(new, "น้ำมันเครื่อง", unit="ลต", acccod="ST01", rec=rec)
    handle, _row = next((h, r) for h, r in rec.pending_items("STMAS") if r["STKCOD"] == made.stkcod)
    rec.update(handle, {"MREMBAL": -2.0, "TOTBAL": -2.0})
    nonstock, stock = PM.created_codes(rec)
    _apply(rec)
    assert stock == [made.stkcod] and PM.verify_created(new, nonstock, stock) is None


def test_without_a_recorder_argument_the_recording_one_is_used_and_pending_rows_are_not_counted_twice(books):
    # 写路不层层传 rec：``with W.recording(rec):`` 期间各函数用这个记录器；live_rows 已吐本单待追加行，查重不再自己补一遍
    _old, new = books
    rec = Recorder(new)
    entry = _cus_entry()
    entry.customer_branch = "00002"
    with W.recording(rec):
        code = master_create.ensure_customer(new, entry, created_date=DAY)
        assert master_create.ensure_customer(new, entry, created_date=DAY) == code   # 同税号同分店：一条，不判多档
        assert master_create.party_orgnum(new, "ARMAS", "CUSCOD", code) == 2
        assert dbf_remarks.write(new, "IV1", [(1, {"remarks": ["x"]})])[0]
        first = PM.ensure_item(new, "ค่าบริการ", "41-01-00-00", created_date=DAY)
        assert PM.ensure_item(new, "ค่าบริการ", "41-01-00-00", created_date=DAY) == first
        assert PM.account_item_type(new, first) == "3"
    assert len(rec.pending("ARMAS")) == 1 and len(rec.pending("STMAS")) == 1
    assert [op.table for op in rec.ops].count("ARTRNRM") == 1
    assert master_create.party_orgnum(new, "ARMAS", "CUSCOD", code) == 0        # 记录结束：盘上还没有


def test_a_later_last_received_date_saved_by_express_meanwhile_is_kept_not_a_conflict(books):
    """code review 1204 第 11 条：CC 写这个供应商的赊购单时 Express 同时存了一张更晚的（改了 LASRCV）：取较晚，留对方的日期，
    不再整单 ``conflict=APMAS:n:LASRCV`` 撤回。"""
    _old, new = books
    code = master_create.ensure_supplier(new, _sup_entry(), created_date=DAY)
    rec = Recorder(new)
    later, latest = DAY + dt.timedelta(days=3), DAY + dt.timedelta(days=9)
    master_create.move_party_balance(new, "APMAS", code, Decimal("10"), received=later, rec=rec)
    t = dbf.Table(str(new / "APMAS.DBF"), codepage=S.CODEPAGE)   # 记录之后、写之前 Express 存了更晚的一张
    t.open(dbf.READ_WRITE)
    try:
        for row in t:
            if row["SUPCOD"].strip() == code:
                with row:
                    row["LASRCV"] = latest
    finally:
        t.close()
    _apply(rec)
    t = dbf.Table(str(new / "APMAS.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        assert [row["LASRCV"] for row in t if row["SUPCOD"].strip() == code] == [latest]
    finally:
        t.close()


# ── 人已确认新建（confirmed_new）与照写（12-05 变基到 main）：同一个记录器里先建的那条，后一张同一对方照样认到 ──────────


def test_a_confirmed_new_party_recorded_earlier_in_the_same_recorder_is_reused_not_created_twice(books):
    _old, new = books
    rec = Recorder(new)
    supplier = _sup_entry()
    supplier.supplier_confirmed_new = True
    customer = _cus_entry()
    customer.customer_confirmed_new = True
    customer.customer_tax_id = ""          # 没税号：只认同名、税号也为空的那一条（本单待追加的也算）
    customer.customer_name = "ร้าน ใหม่\xa0ไม่มีเลข"
    first = master_create.ensure_supplier(new, supplier, created_date=DAY, rec=rec)
    assert master_create.ensure_supplier(new, supplier, created_date=DAY, rec=rec) == first
    with W.recording(rec):   # 不传 rec：取正在记录的那一个（同 _find_code）
        assert master_create.find_confirmed_new_supplier_code(new, supplier.supplier_tax_id, supplier.supplier_name) == first
        made = master_create.ensure_customer(new, customer, created_date=DAY)
        assert master_create.ensure_customer(new, customer, created_date=DAY) == made
    assert len(rec.pending("APMAS")) == 1 and len(rec.pending("ARMAS")) == 1
    # 人否掉的码（rejected_codes）在本单待追加的行里同样不认：照建一条新的
    supplier.supplier_rejected_codes = (first,)
    again = master_create.ensure_supplier(new, supplier, created_date=DAY, rec=rec)
    assert again != first and len(rec.pending("APMAS")) == 2
    # 别的分店照建（同税号不同分店不是同一条）
    other = _sup_entry()
    other.supplier_confirmed_new, other.supplier_branch = True, "00007"
    assert master_create.ensure_supplier(new, other, created_date=DAY, rec=rec) not in (first, again)
    _apply(rec)


def test_new_master_rows_are_noted_only_when_a_commit_goes_through(books):
    """``new_masters`` 在 ``shared_write.commit`` 交成之后按真正追加的主档行记：读回不符撤回的那一次一行不记（快速重试的前几轮同理），
    交成的那一次才记；别的表（凭证、备注）不记。"""
    from companion import new_masters

    _old, new = books
    entry = _sup_entry()
    with new_masters.recording() as made:
        rec = Recorder(new)
        master_create.ensure_supplier(new, entry, created_date=DAY, rec=rec)
        PM.ensure_item(new, "ค่าบริการ", "41-01-00-00", created_date=DAY, rec=rec)

        def refuse(_applied):
            raise ValueError("readback")

        with pytest.raises(ValueError):
            W.commit(rec, verify=refuse)
        assert made.payload() == {}
        rec = Recorder(new)
        code = master_create.ensure_supplier(new, entry, created_date=DAY, rec=rec)
        item = PM.ensure_item(new, "ค่าบริการ", "41-01-00-00", created_date=DAY, rec=rec)
        dbf_remarks.write(new, "RR1", [(1, {"remarks": ["x"]})], rec=rec)
        _apply(rec)
    assert [row["code"] for row in made.payload()["suppliers"]] == [code]
    assert made.payload()["suppliers"][0]["tax_id"] == entry.supplier_tax_id
    assert [row["code"] for row in made.payload()["products"]] == [item]
    assert set(made.payload()) == {"suppliers", "products"}
