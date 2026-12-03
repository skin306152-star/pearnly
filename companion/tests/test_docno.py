# -*- coding: utf-8 -*-
"""发号水位（12-04 主会话方案 F，``docno``；进货等经 ``dbf_writer._next_docnum(..., account_dir=, name=)``）：每个情形都与整表扫
（不给 ``account_dir``，标准答案，连软删行）比号；新增段收集（``docno.collect``）与整表认值比。"""

from __future__ import annotations

import json
from pathlib import Path

import dbf
import pytest

from companion import cdx_lookup, dbf_schema as S, dbf_writer as W, docno
from test_stock_location import _append, acct  # noqa: F401  (fixture)


@pytest.fixture(autouse=True)
def no_index(monkeypatch):
    monkeypatch.setattr(cdx_lookup, "find_prefix", lambda *a, **k: None)


def _add(folder: Path, *numbers):
    _append(folder / "APTRN.DBF", [{"RECTYP": "1", "DOCNUM": n} for n in numbers])


def _table(folder: Path, mode=dbf.READ_ONLY):
    t = dbf.Table(str(folder / "APTRN.DBF"), codepage=S.CODEPAGE)
    t.open(mode)
    return t


def _delete(folder: Path, number: str):
    t = _table(folder, dbf.READ_WRITE)
    try:
        for r in t:
            if r["DOCNUM"].strip() == number:
                dbf.delete(r)
    finally:
        t.close()


def _both(folder: Path, prefix="RR", day="690531"):
    """(水位取号, 整表扫取号)"""
    t = _table(folder)
    try:
        return (W._next_docnum(t, prefix, day, account_dir=folder, name="APTRN"),
                W._next_docnum(t, prefix, day))
    finally:
        t.close()


def _file(folder: Path) -> dict:
    return json.loads((folder / docno.FILE).read_text(encoding="utf-8"))


def _same(folder: Path, expected: str, **kw):
    ours, scan = _both(folder, **kw)
    assert ours == scan == expected


def test_no_file_seeds_from_the_whole_table_deleted_rows_included(acct):
    _add(acct, "RR690531-001", "RR690531-004", "HP690531-009", "RR690601-002")
    _delete(acct, "RR690531-004")
    _same(acct, "RR690531-005")
    entry = _file(acct)["tables"]["APTRN"]["max:DOCNUM"]
    assert entry["rows"] == 4 and entry["max"]["RR690531-"] == 4 and entry["max"]["HP690531-"] == 9


def test_a_trusted_watermark_reads_only_the_rows_after_it(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    data = _file(acct)
    data["tables"]["APTRN"]["max:DOCNUM"]["max"]["RR690531-"] = 50   # 证明水位之前的行不再读：信文件里的数
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    assert _both(acct)[0] == "RR690531-051"


def test_rows_an_old_cc_wrote_without_the_file_are_read_after_the_watermark(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    _add(acct, "RR690531-002", "RR690531-003")   # 旧版 CC / Express 写了、文件没更新
    _same(acct, "RR690531-004")
    assert _file(acct)["tables"]["APTRN"]["max:DOCNUM"]["rows"] == 3


def test_our_undone_row_stays_used(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    _add(acct, "RR690531-002")
    _delete(acct, "RR690531-002")   # 读回不符撤回：追加行留成删除行
    _same(acct, "RR690531-003")


def test_express_deleting_our_document_keeps_its_number_used(acct):
    _add(acct, "RR690531-001", "RR690531-002")
    _same(acct, "RR690531-003")
    _delete(acct, "RR690531-002")
    _same(acct, "RR690531-003")


def test_a_pack_reseeds(acct):
    _add(acct, "RR690531-001", "RR690531-002", "RR690531-003")
    _same(acct, "RR690531-004")
    _delete(acct, "RR690531-003")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.pack()
    finally:
        t.close()
    _add(acct, "RR690531-007")   # PACK 后又追加：行数没少，但水位那一行换了单
    _same(acct, "RR690531-008")
    _delete(acct, "RR690531-007")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.pack()
    finally:
        t.close()
    _same(acct, "RR690531-003")   # PACK 后行数变少：重新播种，与整表扫一致


def test_a_zap_reseeds(acct):
    _add(acct, "RR690531-005")
    _same(acct, "RR690531-006")
    t = _table(acct, dbf.READ_WRITE)
    try:
        t.zap()
    finally:
        t.close()
    _same(acct, "RR690531-001")


@pytest.mark.parametrize("content", ["", "not json", '{"v": 2, "tables": {}}', '{"v": 1, "tables": {"APTRN": {"max:DOCNUM": {"rows": "x"}}}}',
                                     '{"v": 1, "tables": {"APTRN": {"max:DOCNUM": {"rows": 1, "tail": "", "max": {"RR690531-": "9"}}}}}',
                                     '{"v": 1, "tables": {"APTRN": {"rows": 1, "tail": "", "max": {"RR690531-": 99}}}}',
                                     '{"v": 1, "tables": {"APTRN": []}}'])
def test_a_broken_file_reseeds(acct, content):
    _add(acct, "RR690531-003")
    (acct / docno.FILE).write_text(content, encoding="utf-8")
    _same(acct, "RR690531-004")
    assert _file(acct)["v"] == 1


def test_prefixes_dates_and_tables_do_not_mix(acct):
    _add(acct, "RR690531-003", "HP690531-008", "RR690601-011", "RR690531-X", "XR690531-020")
    _same(acct, "RR690531-004")
    _same(acct, "HP690531-009", prefix="HP")
    _same(acct, "RR690601-012", day="690601")
    _same(acct, "RR690602-001", day="690602")
    data = _file(acct)
    data["tables"]["ARTRN"] = {"max:DOCNUM": {"rows": 1, "tail": "", "max": {"RR690531-": 90}}}
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    _same(acct, "RR690531-004")   # 别的表的水位不串
    assert _file(acct)["tables"]["ARTRN"]["max:DOCNUM"]["max"]["RR690531-"] == 90


def test_a_live_row_renumbered_below_the_watermark_is_found_through_the_index(acct, monkeypatch):
    _add(acct, "RR690531-001", "RR690531-002")
    _same(acct, "RR690531-003")
    t = _table(acct, dbf.READ_WRITE)
    try:
        with t[0] as r:
            r.DOCNUM = "RR690531-009"   # Express 改了水位之前那张单的号
    finally:
        t.close()
    monkeypatch.setattr(cdx_lookup, "find_prefix",
                        lambda account_dir, table, field, prefix, *, deleted=False: [1] if not deleted else None)
    _same(acct, "RR690531-010")


def test_an_unwritable_folder_still_numbers(acct, monkeypatch):
    _add(acct, "RR690531-002")

    def refuse(*a, **k):
        raise OSError("read-only share")

    monkeypatch.setattr(docno.tempfile, "mkstemp", refuse)
    _same(acct, "RR690531-003")
    assert not (acct / docno.FILE).exists()


# ── 别的栏（GLJNL.VOUCHER）、待落盘的号、新增段收集 ─────────────────────────────────────────────────────────────


def _vouchers(folder: Path, rows):
    _append(folder / "GLJNL.DBF", rows)


def _gl_both(folder: Path, head, pending=()):
    t = dbf.Table(str(folder / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        scan = docno.scan_max([*t, *({"VOUCHER": v} for v in pending)], head, "VOUCHER")
        return docno.next_number(folder, "GLJNL", head, field="VOUCHER", opened=t, pending=pending), f"{head}{scan + 1:03d}"
    finally:
        t.close()


def test_a_voucher_number_reads_its_own_field_and_counts_pending_rows(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-004"}, {"VOUCHER": "JV690531-001"}])
    ours, scan = _gl_both(acct, "JV690531-", pending=["JV690531-005"])
    assert ours == scan == "JV690531-006"
    _vouchers(acct, [{"VOUCHER": "JV690531-006"}])
    assert _gl_both(acct, "JV690531-") == ("JV690531-007", "JV690531-007")
    assert "max:VOUCHER" in _file(acct)["tables"]["GLJNL"]


def test_numbers_and_a_collection_on_one_table_keep_their_own_marks(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001", "CREBY": "PEARNLY"}, {"VOUCHER": "JV690531-002", "CREBY": "somchai"}])
    _gl_both(acct, "JV690531-")
    _vouchers(acct, [{"VOUCHER": "JV690531-003", "CREBY": "PEARNLY"}])
    pick = _pick_cc
    assert docno.collect(acct, "GLJNL", "cc", pick, field="VOUCHER") == _whole_cc(acct) == {"JV690531-001", "JV690531-003"}
    assert _gl_both(acct, "JV690531-") == ("JV690531-004", "JV690531-004")   # 取号的水位没被收集推过去
    parts = _file(acct)["tables"]["GLJNL"]
    assert parts["set:cc"]["rows"] == parts["max:VOUCHER"]["rows"] == 3


def _pick_cc(record):
    return [] if dbf.is_deleted(record) or str(record["CREBY"] or "").strip() != "PEARNLY" else [str(record["VOUCHER"]).strip()]


def _whole_cc(folder: Path):
    t = dbf.Table(str(folder / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return {v for r in t for v in _pick_cc(r)}
    finally:
        t.close()


def test_a_collection_reads_only_the_new_rows_and_reseeds_after_a_pack(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001", "CREBY": "PEARNLY"}])
    assert docno.collect(acct, "GLJNL", "cc", _pick_cc, field="VOUCHER") == {"JV690531-001"}
    data = _file(acct)
    data["tables"]["GLJNL"]["set:cc"]["items"].append("FROM-THE-FILE")   # 证明水位之前不再读
    (acct / docno.FILE).write_text(json.dumps(data), encoding="utf-8")
    _vouchers(acct, [{"VOUCHER": "JV690531-002", "CREBY": "PEARNLY"}, {"VOUCHER": "JV690531-003", "CREBY": "x"}])
    assert docno.collect(acct, "GLJNL", "cc", _pick_cc, field="VOUCHER") == {"JV690531-001", "JV690531-002", "FROM-THE-FILE"}
    t = dbf.Table(str(acct / "GLJNL.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        dbf.delete(t[2])
        t.pack()
    finally:
        t.close()
    assert docno.collect(acct, "GLJNL", "cc", _pick_cc, field="VOUCHER") == _whole_cc(acct) == {"JV690531-001", "JV690531-002"}


def test_a_collection_reseeds_with_the_callers_own_whole_read(acct):
    _vouchers(acct, [{"VOUCHER": "JV690531-001", "CREBY": "PEARNLY"}])
    seeded = []

    def seed():
        seeded.append(1)
        return _whole_cc(acct)

    assert docno.collect(acct, "GLJNL", "cc", _pick_cc, field="VOUCHER", seed=seed) == {"JV690531-001"}
    _vouchers(acct, [{"VOUCHER": "JV690531-002", "CREBY": "PEARNLY"}])
    assert docno.collect(acct, "GLJNL", "cc", _pick_cc, field="VOUCHER", seed=seed) == {"JV690531-001", "JV690531-002"}
    assert seeded == [1]
