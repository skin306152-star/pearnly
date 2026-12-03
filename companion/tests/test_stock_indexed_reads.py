# -*- coding: utf-8 -*-
"""库存单 / 调拨 / 作废的写前读按 CDX 索引只取要的行（第二轮读表提速，12-04）：与整表读写出的字节完全相同。

真 runner 的 ``ROWS`` 在测试机上用真账副本验（``scripts/express-shared-write-regression.py``）；这里用整表扫描实现的假查找
（与 runner 同一语义：字段等于值的行、升序；Express 的标签不含软删行，要连软删行一起看时回 ``None``）把各写路切到「按索引」分支，
再与「用不了索引、整表读」的同一份副本逐字节比。"""

from __future__ import annotations

import datetime as dt
import hashlib
import shutil
from pathlib import Path

import dbf
import pytest

from account_rules_fixture import isinfo, seed
from companion import cdx_lookup, dbf_schema as S, dbf_stock, dbf_transfer, dbf_void
from test_dbf_stock import _entry, _line, _receipt, _set_master, book  # noqa: F401
from test_stock_location import acct  # noqa: F401

TODAY = dt.date(2026, 10, 25)


class _Fixed(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 25, 9, 30)


def _state(folder: Path):
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir()) if p.suffix.upper() == ".DBF"}


def _live_only(calls):
    def find_many(account_dir, table, field, values, deleted=False):
        calls.append((table, field, deleted))
        if deleted:
            return None   # Express 的标签带 FOR .NOT.DELETED()：要看软删行的照旧整表读
        t = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        t.open(dbf.READ_ONLY)
        try:
            wanted = [str(v) for v in values]
            return {v: [dbf.recno(r) + 1 for r in t if not dbf.is_deleted(r) and str(r[field] or "").strip() == v]
                    for v in wanted}
        finally:
            t.close()
    return find_many


def _stock(folder, payload):
    return dbf_stock.write_stock_entry(payload, folder, selected_dir=str(folder), today=TODAY)


def _transfer(folder, payload):
    return dbf_transfer.write_transfer(payload, folder, selected_dir=str(folder), today=TODAY)


def _void(folder, payload):
    return dbf_void.void_stock_entry(payload, folder, selected_dir=str(folder))


def _rl(book):
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])


def _transfer_payload(qty=2):
    return {"payload_version": 14, "direction": "stock", "doctype": "RL", "docdate_be": "691030", "ref_no": "TF2569-000001",
            "loccod": "01", "to_loccod": "02",
            "items": [{"code": "ICE01", "name": "ICE01", "qty": str(qty), "unit": "ถัง", "loccod": "01"}]}


def _fifo(book):
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F")
    _receipt(book, "RR0000009", dt.date(2026, 3, 1), 10, 400)
    _receipt(book, "RR0000010", dt.date(2026, 3, 5), 10, 450)
    _receipt(book, "RR0000011", dt.date(2026, 3, 9), 10, 600, loc="02")
    _set_master(book, MLOTNUM="202603010RR0000009     1")


def _void_issue(folder):
    first = _stock(folder, _entry("OU", [_line("ICE01", 2)]))
    assert first.ok, first.error
    return _void(folder, {"payload_version": 8, "direction": "stock", "action": "void", "doctype": "OU", "docnum": first.docnum,
                          "items": [{"seq": 1, "code": "ICE01", "loccod": "01", "qty": "2"}]})


def _void_transfer(folder):
    first = _transfer(folder, _transfer_payload())
    assert first.ok, first.error
    return _void(folder, {"payload_version": 14, "direction": "stock", "action": "void", "doctype": "RL", "docnum": first.docnum,
                          "items": [{"seq": 1, "code": "ICE01", "loccod": "01", "qty": "2"}]})


CASES = {
    "issue": (None, lambda f: _stock(f, _entry("OU", [_line("ICE01", 2), _line("ICE02", 1)]))),
    "increase": (None, lambda f: _stock(f, _entry("JU", [_line("ICE01", 3, unit_cost="12.50")]))),
    "count": (None, lambda f: _stock(f, _entry("TK", [_line("ICE01", -1), _line("ICE02", 2)]))),
    "fifo_count_gain": (_fifo, lambda f: _stock(f, _entry("TK", [_line("ICE01", 15)]))),
    "fifo_issue": (_fifo, lambda f: _stock(f, _entry("OU", [_line("ICE01", 3)]))),
    "transfer": (_rl, lambda f: _transfer(f, _transfer_payload())),
    "void_issue": (None, _void_issue),
    "void_transfer": (_rl, _void_transfer),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_indexed_reads_write_the_same_bytes_as_whole_table_reads(book, tmp_path, monkeypatch, name):
    prepare, run = CASES[name]
    if prepare:
        prepare(book)
    twin = tmp_path / "twin" / book.name
    shutil.copytree(book, twin)
    monkeypatch.setattr(dbf_stock._dt, "datetime", _Fixed)
    calls = []
    monkeypatch.setattr(cdx_lookup, "find_many", _live_only(calls))
    res = run(book)
    assert res.ok, res.error
    used = {(table, field) for table, field, deleted in calls if not deleted}
    assert {("STTRN", "DOCNUM"), ("STLOC", "STKCOD")} <= used
    monkeypatch.setattr(cdx_lookup, "find_many", lambda *a, **k: None)
    plain = run(twin)
    assert plain.ok and plain.docnum == res.docnum
    assert _state(book) == _state(twin)


def test_a_number_used_by_a_deleted_header_is_skipped_with_an_index_that_keeps_deleted_rows(book, monkeypatch):
    """取号：候选号按索引查（含软删行）；号被软删的单头占过也往后跳（号用过就是用过了）。"""
    t = dbf.Table(str(book / "STTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        t.append({"DOCNUM": "OU0000001"})
        dbf.delete(t[-1])
    finally:
        t.close()
    calls = []

    def with_deleted(account_dir, table, field, values, deleted=False):
        calls.append((table, field, deleted))
        tab = dbf.Table(str(Path(account_dir) / f"{table}.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        tab.open(dbf.READ_ONLY)
        try:
            return {str(v): [dbf.recno(r) + 1 for r in tab if (deleted or not dbf.is_deleted(r))
                             and str(r[field] or "").strip() == str(v)] for v in values}
        finally:
            tab.close()

    monkeypatch.setattr(cdx_lookup, "find_many", with_deleted)
    res = _stock(book, _entry("OU", [_line("ICE01", 1)]))
    assert res.ok and res.docnum == "OU0000002"
    assert ("STTRN", "DOCNUM", True) in calls


def test_with_express_tags_a_number_used_by_a_deleted_header_is_skipped_through_the_watermark(book, monkeypatch):
    """Express 的标签不含软删行：原生流水号的占用 = 索引里的未删行 + 发号水位收集的用过的号（连软删行）；水位之后新增的软删行也算。"""
    def delete_header(docnum):
        t = dbf.Table(str(book / "STTRN.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_WRITE)
        try:
            t.append({"DOCNUM": docnum})
            dbf.delete(t[-1])
        finally:
            t.close()

    delete_header("OU0000001")
    calls = []
    monkeypatch.setattr(cdx_lookup, "find_many", _live_only(calls))
    first = _stock(book, _entry("OU", [_line("ICE01", 1)]))
    assert first.ok and first.docnum == "OU0000002"
    assert ("STTRN", "DOCNUM", True) in calls and (book / "PEARNLY.DOCNO").is_file()
    delete_header("OU0000003")   # 水位之后新增的软删行
    second = _stock(book, _entry("OU", [_line("ICE01", 1)]))
    assert second.ok and second.docnum == "OU0000004"
