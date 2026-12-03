# -*- coding: utf-8 -*-
"""销货（IV / HS、POS 日汇总）写前读按 CDX 索引只取要的行（第二轮读表提速，W2，12-04）：与整表读写出的字节完全相同。

真 runner 的 ``ROWS`` 在测试机上用真账副本验（``scripts/express-shared-write-regression.py``）；这里用整表扫描实现的假查找把各读点
切到「按索引」分支（与 runner 同一语义：字段等于值 / 以前缀开头的行、升序；Express 的标签不含软删行，要连软删行一起看时回 ``None``），
再与「用不了索引、整表读」的同一份副本逐字节比。另有一组假查找模拟「含软删行」的标签（方案 D），核取号跳过软删行占过的号。"""

from __future__ import annotations

import datetime as dt
import hashlib
import shutil
from pathlib import Path

import dbf
import pytest

from account_rules_fixture import isinfo, seed
from companion import cdx_lookup, dbf_schema as S
import test_pos_sales_writer as POS
from test_dbf_stock import _receipt
from test_pos_sales_writer import datat  # noqa: F401  (fixture)
from test_sales_shared_write import _sale, _service, _stock, _without_stloc, _write, fallback  # noqa: F401
from test_stock_location import acct  # noqa: F401  (fixture)


def _state(folder: Path):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.suffix.upper() == ".DBF"}


def _scan(table, field, keep):
    t = dbf.Table(str(table), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        return [dbf.recno(r) + 1 for r in t if keep(r, str(r[field] or "").strip())]
    finally:
        t.close()


def _fakes(calls, *, keeps_deleted=False):
    """假的 ``find_many`` / ``find_prefix``：``keeps_deleted`` = 标签不带筛选条件（软删行也在）；否则同 Express（不含软删行）。"""

    def find_many(account_dir, table, field, values, deleted=False):
        calls.append(("many", table, field, deleted))
        if deleted and not keeps_deleted:
            return None
        path = Path(account_dir) / f"{table}.DBF"
        return {str(v): _scan(path, field, lambda r, got, v=str(v): got == v and (keeps_deleted or not dbf.is_deleted(r)))
                for v in values}

    def find_prefix(account_dir, table, field, prefix, deleted=False):
        calls.append(("prefix", table, field, deleted))
        if deleted and not keeps_deleted:
            return None
        return _scan(Path(account_dir) / f"{table}.DBF", field,
                     lambda r, got: got.startswith(prefix) and (keeps_deleted or not dbf.is_deleted(r)))

    return find_many, find_prefix


def _new_customer(payload):
    payload["customer"] = {"code": "", "name": "ร้านลูกค้าใหม่", "tax_id": "0999888777666", "prename": "ร้าน",
                           "customer_new": True, "branch": "00002"}
    return payload


def _fifo(book):
    isinfo(book, MAINLOC="01", COSMTD="F")
    _receipt(book, "RR0000009", dt.date(2026, 1, 3), 10, 400)
    _receipt(book, "RR0000010", dt.date(2026, 1, 5), 10, 450)


def _pos(book):
    POS._set_counter(book, "GL", "00", "0000007")


CASES = {
    "credit_services": ("acct", _without_stloc, lambda: _sale([_service("ค่าขนส่ง", 100.0), _service("ค่าแรง", 50.0)])),
    "cash_sale": ("acct", _without_stloc, lambda: _sale([_service("ค่าขนส่ง", 80.0)], doctype="HS")),
    "new_customer": ("acct", _without_stloc, lambda: _new_customer(_sale([_service("ค่าขนส่ง", 120.0)]))),
    "same_item_twice": ("acct", _without_stloc,
                        lambda: _sale([_stock("น้ำแข็งหลอด", 2, 30.0), _stock("น้ำแข็งหลอด", 4, 60.0),
                                       _stock("น้ำแข็งก้อน", 1, 10.0)])),
    "by_code": ("acct", _without_stloc, lambda: _sale([_stock("น้ำแข็งหลอด", 2, 30.0, code="ICE01")])),
    "new_item_twice": ("acct", _without_stloc,
                       lambda: _sale([_stock("น้ำแข็งบด", 3, 45.0), _stock("น้ำแข็งบด", 2, 30.0), _service("ค่าขนส่ง", 10.0)])),
    "warehouses": ("acct", None, lambda: _sale([_stock("น้ำแข็งหลอด", 2, 30.0, loccod="01"), _stock("น้ำแข็งบด", 1, 15.0)])),
    "fifo": ("acct", _fifo, lambda: _sale([_stock("น้ำแข็งหลอด", 12, 360.0, code="ICE01")])),
    "pos_day": ("datat", _pos, POS._pos_sale),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_indexed_reads_write_the_same_bytes_as_whole_table_reads(request, tmp_path, monkeypatch, name):
    fixture, prepare, payload = CASES[name]
    book = request.getfixturevalue(fixture)
    if prepare:
        prepare(book)
    twin = tmp_path / "twin" / book.name
    shutil.copytree(book, twin)
    calls = []
    many, prefix = _fakes(calls)
    monkeypatch.setattr(cdx_lookup, "find_many", many)
    monkeypatch.setattr(cdx_lookup, "find_prefix", prefix)
    res = _write(book, payload())
    assert res.ok, res.error
    assert any(not deleted for _kind, _table, _field, deleted in calls), "no read went through the index"
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)
    monkeypatch.setattr(cdx_lookup, "find_prefix", lambda *a, **k: None)
    plain = _write(twin, payload())
    assert plain.ok and plain.docnum == res.docnum
    assert _state(book) == _state(twin)


def _deleted_head(book, docnum):
    t = dbf.Table(str(book / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append({"RECTYP": "3", "DOCNUM": docnum})
        dbf.delete(t[-1])
    finally:
        t.close()


def test_a_running_number_used_by_a_deleted_sale_is_skipped_with_an_index_that_keeps_deleted_rows(acct, monkeypatch):
    """原生簿往下编：候选号按索引查（含软删行）；被软删的单占过的号也往后跳（号用过就是用过了）。"""
    seed(acct, "ISRUN", [{"DOCTYP": "IV", "PREFIX": "IV", "DOCNUM": "0000277", "JNLTYP": "S"}])
    _deleted_head(acct, "IV0000277")
    calls = []
    many, prefix = _fakes(calls, keeps_deleted=True)
    monkeypatch.setattr(cdx_lookup, "find_many", many)
    monkeypatch.setattr(cdx_lookup, "find_prefix", prefix)
    res = _write(_without_stloc(acct), _sale([_service("ค่าขนส่ง", 100.0)], ref_no="SSIVA02001"))
    assert res.ok, res.error
    assert res.docnum == "IV0000278"
    assert ("many", "ARTRN", "DOCNUM", True) in calls


def test_a_pos_voucher_number_used_by_a_deleted_voucher_is_skipped(datat, monkeypatch):
    """POS 转账凭证号走发号水位（``docno``）：软删的当日凭证号也算用过，第二次只读水位之后的新增行。"""
    _pos(datat)
    first = _write(datat, POS._pos_sale())
    assert first.ok, first.error
    vouchers = first.notes["pos_vouchers"]
    t = dbf.Table(str(datat / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for record in t:
            if str(record["VOUCHER"] or "").strip() in vouchers:
                dbf.delete(record)
    finally:
        t.close()
    calls = []
    many, prefix = _fakes(calls, keeps_deleted=True)
    monkeypatch.setattr(cdx_lookup, "find_many", many)
    monkeypatch.setattr(cdx_lookup, "find_prefix", prefix)
    second = POS._pos_sale()
    second["ref_no"] = str(second.get("ref_no") or "") + "-2"
    res = _write(datat, second)
    assert res.ok, res.error
    assert not set(res.notes["pos_vouchers"]) & set(vouchers)
    assert ("prefix", "GLJNL", "VOUCHER", False) in calls   # 水位 + 索引里未删行的最大号
