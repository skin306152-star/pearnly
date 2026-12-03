# -*- coding: utf-8 -*-
"""发号水位（12-04 主会话方案 F，``dbf_writer._next_docnum(..., account_dir=, name=)``）：每个情形都与整表扫（不给 ``account_dir``，
标准答案，连软删行）比号。"""

from __future__ import annotations

import json
from pathlib import Path

import dbf
import pytest

from companion import cdx_lookup, dbf_schema as S, dbf_writer as W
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
    return json.loads((folder / W.DOCNO_FILE).read_text(encoding="utf-8"))


def _same(folder: Path, expected: str, **kw):
    ours, scan = _both(folder, **kw)
    assert ours == scan == expected


def test_no_file_seeds_from_the_whole_table_deleted_rows_included(acct):
    _add(acct, "RR690531-001", "RR690531-004", "HP690531-009", "RR690601-002")
    _delete(acct, "RR690531-004")
    _same(acct, "RR690531-005")
    entry = _file(acct)["tables"]["APTRN"]
    assert entry["rows"] == 4 and entry["max"]["RR690531-"] == 4 and entry["max"]["HP690531-"] == 9


def test_a_trusted_watermark_reads_only_the_rows_after_it(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    data = _file(acct)
    data["tables"]["APTRN"]["max"]["RR690531-"] = 50   # 证明水位之前的行不再读：信文件里的数
    (acct / W.DOCNO_FILE).write_text(json.dumps(data), encoding="utf-8")
    assert _both(acct)[0] == "RR690531-051"


def test_rows_an_old_cc_wrote_without_the_file_are_read_after_the_watermark(acct):
    _add(acct, "RR690531-001")
    _same(acct, "RR690531-002")
    _add(acct, "RR690531-002", "RR690531-003")   # 旧版 CC / Express 写了、文件没更新
    _same(acct, "RR690531-004")
    assert _file(acct)["tables"]["APTRN"]["rows"] == 3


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


@pytest.mark.parametrize("content", ["", "not json", '{"v": 2, "tables": {}}', '{"v": 1, "tables": {"APTRN": {"rows": "x"}}}',
                                     '{"v": 1, "tables": {"APTRN": {"rows": 1, "tail": "", "max": {"RR690531-": "9"}}}}'])
def test_a_broken_file_reseeds(acct, content):
    _add(acct, "RR690531-003")
    (acct / W.DOCNO_FILE).write_text(content, encoding="utf-8")
    _same(acct, "RR690531-004")
    assert _file(acct)["v"] == 1


def test_prefixes_dates_and_tables_do_not_mix(acct):
    _add(acct, "RR690531-003", "HP690531-008", "RR690601-011", "RR690531-X", "XR690531-020")
    _same(acct, "RR690531-004")
    _same(acct, "HP690531-009", prefix="HP")
    _same(acct, "RR690601-012", day="690601")
    _same(acct, "RR690602-001", day="690602")
    data = _file(acct)
    data["tables"]["ARTRN"] = {"rows": 1, "tail": "", "max": {"RR690531-": 90}}
    (acct / W.DOCNO_FILE).write_text(json.dumps(data), encoding="utf-8")
    _same(acct, "RR690531-004")   # 别的表的水位不串
    assert _file(acct)["tables"]["ARTRN"]["max"]["RR690531-"] == 90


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

    monkeypatch.setattr(W.tempfile, "mkstemp", refuse)
    _same(acct, "RR690531-003")
    assert not (acct / W.DOCNO_FILE).exists()
