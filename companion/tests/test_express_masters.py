# -*- coding: utf-8 -*-
"""按需请求 express_masters（小助手侧，ERP 前台）：只读读出一本账套的整套主档与各仓结存——只认本机能推送的同一组账套、
复制到本机再读、不动账套里任何文件；软删的行跳过；数字是字符串化的 Decimal；结构固定、缺的字段不省键；参数只收两个键。"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import dbf
import pytest

import _synth_account
from companion import express_masters, request_worker
from companion import dbf_schema as S
from companion.request_contract import KINDS, LEASE_SECONDS, MAX_BYTES, RequestFailed

_SCCOMP = "COMPNAM C(60); COMPCOD C(10); PATH C(150); GENDAT D; CANDEL C(1)"
_ISINFO = "THINAM C(60); MAINLOC C(4); NEGALLOW C(1); COSMTD C(1); USEDEP C(1)"
_ISINFO_NEG = "; NEGAUTH C(10); CHKNEGLEV C(1)"  # 1.12.23 起读（A3 四题）
# 真表的商品主档另有这些列（合成规格只建写入器要碰的）
_STMAS_EXTRA = "BARCOD C(20); SELLPR1 B; SELLPR2 B; SELLPR3 B; SELLPR4 B; SELLPR5 B"
_PARTY_EXTRA = "TELNUM C(50); PAYTRM N(3,0)"


def _table(path: Path, spec: str, rows):
    table = dbf.Table(str(path), spec, codepage=S.CODEPAGE, dbf_type=S.DBF_TYPE)
    table.open(dbf.READ_WRITE)
    try:
        for row in rows:
            table.append(row)
    finally:
        table.close()


def _append(path: Path, rows, deleted=()):
    table = dbf.Table(str(path), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        start = len(table)
        for row in rows:
            table.append(row)
        for index in deleted:
            dbf.delete(table[start + index])
    finally:
        table.close()


def _delete(path: Path, index: int):
    table = dbf.Table(str(path), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        dbf.delete(table[index])
    finally:
        table.close()


@pytest.fixture
def books(tmp_path):
    root = tmp_path / "EXP69"
    acct = _synth_account.build(root / "DAOWNUEA")
    (root / "secure").mkdir()
    _table(root / "secure" / "SCCOMP.DBF", _SCCOMP, [{"COMPNAM": "ดาวเหนือ", "COMPCOD": "DN", "PATH": "DAOWNUEA"}])
    _table(acct / "ISINFO.DBF", _ISINFO + _ISINFO_NEG, [{"THINAM": "ดาวเหนือ", "MAINLOC": "01", "NEGALLOW": "Y", "COSMTD": "F",
                                                        "USEDEP": "Y", "NEGAUTH": "BOSS", "CHKNEGLEV": "1"}])
    _table(acct / "STMAS.DBF", S.TABLE_SPECS["STMAS"] + "; " + _STMAS_EXTRA, [
        {"STKCOD": "P01", "STKDES": "น้ำแข็งหลอด", "STKTYP": "0", "STKGRP": "ICE", "QUCOD": "ถง", "SQUCOD": "ถง",
         "SFACTOR": 1.0, "PQUCOD": "กล", "PFACTOR": 12.0, "SELLPR1": 0.1 + 0.2, "SELLPR2": 35.5, "SELLPR5": 1.23456789,
         "BARCOD": "8850001", "VATCOD": "1", "NEGALLOW": "N", "TOTBAL": 0.1 + 0.2, "MREMBAL": 7.0,
         "STNPR": 12.5, "CQUCOD": "ถง", "CFACTOR": 1.0},
        {"STKCOD": "S01", "STKDES": "ค่าขนส่ง", "STKTYP": "4"},
        {"STKCOD": "OLD", "STKDES": "ลบแล้ว", "STKTYP": "0"},
    ])
    _delete(acct / "STMAS.DBF", 2)
    _table(acct / "ARMAS.DBF", S.TABLE_SPECS["ARMAS"] + "; " + _PARTY_EXTRA, [
        {"CUSCOD": "C01", "CUSNAM": "ร้านป้าแดง", "TAXID": "0105560000001", "ORGNUM": 2, "ADDR01": "1 ถนนหนึ่ง",
         "ADDR03": "เมือง", "ZIPCOD": "31000", "TELNUM": "044-111111", "PAYTRM": 30},
        {"CUSCOD": "C02", "CUSNAM": "ลบแล้ว"},
    ])
    _delete(acct / "ARMAS.DBF", 1)
    # 编码里的不换行空格照原样给（写账按原样比对编码），名称里的当普通空格（10-23 验收）
    _append(acct / "APMAS.DBF", [{"SUPCOD": "ชาญ\xa0ฟู้ด", "SUPNAM": "ชาญ\xa0ฟู้ด", "TAXID": "0105556012345"}])
    _append(acct / "ISTAB.DBF", [
        {"TABTYP": "21", "TYPCOD": "01", "SHORTNAM": "สนญ.", "TYPDES": "คลังสำนักงานใหญ่"},
        {"TABTYP": "21", "TYPCOD": "02", "SHORTNAM": "สาขา"},
        {"TABTYP": "21", "TYPCOD": "03", "TYPDES": "ลบแล้ว"},
        {"TABTYP": "50", "TYPCOD": "SUTI", "TYPDES": "ฝ่ายขาย"},
    ], deleted=(2,))
    # 准备写账载荷要用的科目表（1.11.0 facts）：可记账、启用的才给
    _append(acct / "GLACC.DBF", [{"ACCNUM": "11-01-01-00", "ACCNAM": "เงินสด", "GROUP": "1", "ACCTYP": "0", "STATUS": "A"},
                                 {"ACCNUM": "11-00-00-00", "ACCNAM": "รวม", "GROUP": "1", "ACCTYP": "1", "STATUS": "A"}])
    _append(acct / "STLOC.DBF", [
        {"STKCOD": "P01", "LOCCOD": "01", "LOCBAL": 405747.7999999998, "LOCVAL": 1234.565},
        {"STKCOD": "P01", "LOCCOD": "02", "LOCBAL": -3.0},
        {"STKCOD": "P01", "LOCCOD": "03", "LOCBAL": 0.0, "LOCVAL": 0.0},  # 零结存：不给
        {"STKCOD": "OLD", "LOCCOD": "01", "LOCBAL": 9.0},  # 软删
    ], deleted=(3,))
    return SimpleNamespace(root=root, acct=acct)


def _cfg(books):
    return SimpleNamespace(express_root=str(books.root), authorized_roots=[], account_set="", account_dir="")


def _params(books):
    return {"account_set": str(books.acct), "account_root": str(books.root)}


def _read(books, params=None):
    result = express_masters.read_masters(_cfg(books), params or _params(books), sleep=lambda _s: None)
    return result, json.loads(gzip.decompress(result.content).decode("utf-8"))


def _state(folder: Path):
    return {path.name: (path.stat().st_size, path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest())
            for path in sorted(folder.iterdir()) if path.is_file()}


def test_reads_the_whole_master_and_stock_by_warehouse_without_touching_the_books(books):
    before = _state(books.acct)
    result, data = _read(books)
    assert _state(books.acct) == before  # 只读：账套里每个文件都不变
    assert list(data) == ["version", "account_set", "mark", "read_at", "settings", "customers", "suppliers", "products",
                          "units", "warehouses", "departments", "stock", "facts", "receipt_types", "receipt_run",
                          "salesmen", "cash_account", "payment_types"]
    # 收款单 RE 要的主档（载荷 20）：这份合成账套 ISRUN / OESLM 是空的、ISINFO 没有现金科目一栏，都给空（不省键）
    assert (data["receipt_types"], data["receipt_run"], data["salesmen"], data["cash_account"]) == ([], None, [], "")
    assert data["version"] == 2 and data["account_set"] == express_masters.express_read._norm(books.acct)
    # facts（ERP 直连后准备写账载荷用，ADR-025）：与心跳按账套上报同形状；ISINFO 没有默认科目列、没有存货科目组就给空
    # 库存单三个单别的默认科目（出入库第一期 B 段）：这份合成账套没有 ISRUN，都给空
    # 逐行 VAT（ISINFO.VAT_INITEM）：这份合成账套的 ISINFO 没有这一栏 = 没开（空）
    assert data["facts"] == {"accounts": [{"code": "11-01-01-00", "name": "เงินสด", "type": "1"}], "mapping": {},
                             "vat_initem": "", "stock_books": {}, "stock_books_checked": ["JU", "OU", "RL", "TK"], "stock_book_list": [],
                             "catalog": {"isacc_candidates": []},
                             # 平时怎么记部门（12-22）：没有单据簿、近一年没有单
                             "department_books": {}, "department_usage": {"RR": {}, "HP": {}, "IV": {}, "HS": {}}}
    assert data["read_at"].endswith("Z")
    assert data["settings"] == {"mainloc": "01", "negallow": "Y", "cosmtd": "F", "usedep": "Y", "negauth": "BOSS",
                                "chkneglev": "1", "address": "", "phone": ""}
    # prename：PRENAM（1.12.22 起报；这份合成账套没有这一栏 → 空）
    assert data["customers"] == [{"code": "C01", "name": "ร้านป้าแดง", "prename": "", "tax_id": "0105560000001", "branch": "00002",
                                  "address": "1 ถนนหนึ่ง เมือง 31000", "phone": "044-111111", "payterm": "30",
                                  "srv": "0", "cash": "0"}]  # 没有赊销、现销历史（service_vat，11-12 晚；D-199）
    assert data["suppliers"] == [{"code": "ชาญ\xa0ฟู้ด", "name": "ชาญ ฟู้ด", "prename": "", "tax_id": "0105556012345", "branch": "00000",
                                  "address": "", "phone": "", "payterm": "0", "srv": "0",
                                  "ivt": "0"}]  # 没有赊购历史（service_vat）、没有带税额的进货单（input_vat）
    ice, freight = data["products"]
    assert ice == {"code": "P01", "name": "น้ำแข็งหลอด", "kind": "stock", "group": "ICE", "unit": "ถง",
                   "sale_unit": "ถง", "sale_factor": "1", "purchase_unit": "กล", "purchase_factor": "12",
                   "prices": ["0.3", "35.5", "0", "0", "1.234568"], "barcode": "8850001", "vatcod": "1",
                   "negallow": "N", "std_cost": "12.5", "count_unit": "ถง", "count_factor": "1", "balance": "0.3"}  # 全仓结存（出入库第一期：服务端核 STMAS = Σ STLOC）
    # 合成表没有的列（BARCOD 等在 S01 那行是空）照样给键
    assert freight["kind"] == "non_stock" and freight["barcode"] == "" and freight["prices"] == ["0"] * 5
    assert {row["code"] for row in data["units"]} == {code for code, _s, _d in _synth_account.ISTAB_UNITS}
    assert data["warehouses"] == [{"code": "01", "name": "คลังสำนักงานใหญ่", "short": "สนญ."},
                                  {"code": "02", "name": "สาขา", "short": "สาขา"}]
    assert data["departments"] == [{"code": "SUTI", "name": "ฝ่ายขาย", "name2": "", "short": ""}]
    assert data["stock"] == [{"code": "P01", "loccod": "01", "qty": "405747.8", "value": "1234.57"},
                             {"code": "P01", "loccod": "02", "qty": "-3", "value": "0.00"}]
    assert result.meta["counts"] == {"customers": 1, "suppliers": 1, "products": 2, "units": 7, "warehouses": 2,
                                     "departments": 1, "stock": 2}
    assert result.meta["format"] == "json.gz" and "bad_rows" not in result.meta


def test_only_the_two_location_keys_are_accepted(books, tmp_path):
    with pytest.raises(RequestFailed) as error:
        _read(books, {**_params(books), "since": "2026-01-01"})
    assert error.value.code == "params_invalid"
    with pytest.raises(RequestFailed) as error:
        _read(books, {"account_set": 5, "account_root": str(books.root)})
    assert error.value.code == "params_invalid"
    other = _synth_account.build(tmp_path / "ELSEWHERE" / "X")
    with pytest.raises(RequestFailed) as error:
        _read(books, {"account_set": str(other), "account_root": str(books.root)})
    assert error.value.code == "account_not_allowed"  # 不在这个根的登记表里


def test_optional_tables_missing_give_empty_lists(books):
    for name in ("STLOC", "ISINFO"):
        (books.acct / f"{name}.DBF").unlink()
    result, data = _read(books)
    assert data["stock"] == []
    assert data["settings"] == {"mainloc": "", "negallow": "", "cosmtd": "", "usedep": "", "negauth": "", "chkneglev": "",
                                "address": "", "phone": ""}
    assert result.meta["folder"] == books.acct.name and "STLOC" not in result.meta["rows"]


@pytest.mark.parametrize("name", ["STMAS", "ARMAS", "APMAS"])
def test_a_missing_master_table_is_a_failure_not_an_empty_book(books, name):
    # 11-30 云端真机：读到的文件夹没有商品 / 客户 / 供应商表，照样回了 done + 0 条，ERP 以为账套里没有商品
    (books.acct / f"{name}.DBF").unlink()
    with pytest.raises(RequestFailed) as error:
        _read(books)
    assert error.value.code == "account_tables_missing"


def test_the_meta_names_the_folder_and_the_rows_read(books):
    result, data = _read(books)
    assert result.meta["folder"] == books.acct.name
    assert result.meta["rows"]["STMAS"] == len(data["products"]) and result.meta["rows"]["ARMAS"] >= len(data["customers"])


def test_a_result_too_large_is_refused_not_cut(books, monkeypatch):
    monkeypatch.setitem(express_masters.MAX_BYTES, "express_masters", 10)
    with pytest.raises(RequestFailed) as error:
        _read(books)
    assert error.value.code == "too_large"


def test_a_torn_copy_is_read_again_then_given_up(books, monkeypatch):
    calls = []

    def torn(_folder):
        calls.append(1)
        raise express_masters.express_read._Unreadable("STLOC: torn")

    monkeypatch.setattr(express_masters, "collect", torn)
    with pytest.raises(RequestFailed) as error:
        _read(books)
    assert error.value.code == "account_unreadable" and len(calls) == express_masters.express_read.READS


def test_bad_rows_are_counted_in_the_meta(books, monkeypatch):
    real = express_masters._stock

    def flaky(rec, columns, gone):
        if str(rec["LOCCOD"]).strip() == "02":
            raise ValueError("bad")
        return real(rec, columns, gone)

    monkeypatch.setattr(express_masters, "_stock", flaky)
    result, data = _read(books)
    assert [row["loccod"] for row in data["stock"]] == ["01"]
    assert result.meta["bad_rows"] == {"STLOC": 1}


def test_numbers_are_decimal_strings():
    assert express_masters.money(0.1 + 0.2) == "0.30"
    assert express_masters.money(None) == "0.00"
    assert express_masters.number(405747.7999999998) == "405747.8"
    assert express_masters.number(-0.0) == "0"
    assert express_masters.number(1e-9) == "0"
    assert express_masters.number(12.0) == "12"


def test_the_request_thread_knows_how_to_read_the_masters():
    assert "express_masters" in KINDS
    assert request_worker.HANDLERS["express_masters"] is express_masters.read_masters
    assert MAX_BYTES["express_masters"] == 16 * 1024 * 1024 and LEASE_SECONDS["express_masters"] == 900


def test_the_mark_changes_only_when_a_master_table_changes(books):
    # 1.12.0 express_marks：ERP 每 10 分钟看一眼，标记变了才整套读（只看文件属性，不读内容、不碰账套）
    before = _state(books.acct)
    params = _params(books)
    first = json.loads(gzip.decompress(express_masters.read_marks(_cfg(books), params).content))["mark"]
    _result, data = _read(books)
    assert data["mark"] == first and _state(books.acct) == before
    (books.acct / "GLACC.DBF").write_bytes((books.acct / "GLACC.DBF").read_bytes())  # 不是主档表：标记不变
    assert express_masters.mark(books.acct) == first
    _append(books.acct / "ARMAS.DBF", [{"CUSCOD": "C09", "CUSNAM": "ลูกค้าใหม่"}])
    assert express_masters.mark(books.acct) != first
    assert "express_marks" in KINDS and MAX_BYTES["express_marks"] < MAX_BYTES["express_masters"]
    assert request_worker.HANDLERS["express_marks"] is express_masters.read_marks


def test_the_facts_say_whether_the_book_records_vat_by_line(books):
    """实录第 10 条：账套开了逐行 VAT（ISINFO.VAT_INITEM = Y）的免税商品按行记；ERP 据此决定要不要按公司问一次怎么写。"""
    _table(books.acct / "ISINFO.DBF", _ISINFO + "; VAT_INITEM C(1)", [{"THINAM": "ดาวเหนือ", "MAINLOC": "01", "NEGALLOW": "Y",
                                                                       "COSMTD": "F", "USEDEP": "Y", "VAT_INITEM": "Y"}])
    _result, data = _read(books)
    assert data["facts"]["vat_initem"] == "Y"


def test_the_book_settings_carry_the_company_address_and_phone(books):
    _result, data = _read(books)
    assert set(data["settings"]) >= {"address", "phone"}


def test_the_department_facts_of_a_book(books, monkeypatch):
    """12-22：各本单据簿的默认部门、近一年各部门几张；仓库绑的部门只在账套开了「按仓库定部门」（ISINFO.LOC_DEP）时才算数。"""
    from account_rules_fixture import seed
    from companion import catalog_probe

    seed(books.acct, "ISRUN", [{"DOCTYP": "RR", "PREFIX": "RR", "DEPCOD": "SUTI"}, {"DOCTYP": "RL", "PREFIX": "RL", "DEPCOD": ""},
                               {"DOCTYP": "PO", "PREFIX": "PO", "DEPCOD": "SUTI"}])
    monkeypatch.setattr(catalog_probe, "probe_department_usage", lambda folder: {"RR": {"SUTI": 3}})
    assert express_masters._department_facts(books.acct) == {"department_books": {"RR": "SUTI", "RL": ""},
                                                            "department_usage": {"RR": {"SUTI": 3}}}
    row = {"code": "01", "name": "คลัง", "name2": "Main", "short": "", "department": "SUTI"}
    base = {"code": "01", "name": "คลัง", "short": ""}
    assert express_masters._kept(express_masters.WAREHOUSE_TABTYP, row, True) == {**base, "department": "SUTI"}
    assert express_masters._kept(express_masters.WAREHOUSE_TABTYP, row, False) == base
    assert express_masters._kept(express_masters.DEPARTMENT_TABTYP, row, True) == {**base, "name2": "Main"}
    assert express_masters._kept(express_masters.UNIT_TABTYP, row, True) == base
