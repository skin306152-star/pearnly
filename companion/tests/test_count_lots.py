# -*- coding: utf-8 -*-
"""直写盘点（TK）的成本、当前批与仓货值照 Express 原生（12-23；依据 69EXP\\NLTTEST 原生 TK2400001、70EXP\\test 原生 TK0000001）。

盘亏走出货那套（POSOPR ;，从当前批起出、跨批），盘盈走进货那套（POSOPR :，成为新的一批），与销货、进货同一个 ``stock_costing``。
作废：新写法、以前的写法写的盘点都回到写之前。"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import dbf
import pytest

from account_rules_fixture import cost_method, isinfo, seed
from companion import dbf_schema as S, dbf_transfer, dbf_void
from test_dbf_stock import INVENTORY_ACC, OFFSET_ACC, _chain, _entry, _journal, _line, _receipt, _set_master, _write, book  # noqa: F401
from test_stock_location import _rows, _stloc, acct  # noqa: F401
from test_void_rechain import _void

FIRST = "202601010RR0000009     1"
SECOND = "202601050RR0000010     1"
CHAIN = ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL", "MLOTNUM")
MASTER = ("TOTBAL", "TOTVAL", "MREMBAL", "MREMVAL", "MLOTNUM")


def _setup(acct, method, by_place):
    """两批货：8 个（10 个进、每个 100）与 10 个（每个 150）。先进先出的当前批是第一批剩的 8 个；平均的整条链 18 个 / 2,300。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", **({"LOC_COST": "Y"} if by_place else {}))
    cost_method(acct, method)
    _receipt(acct, "RR0000009", dt.date(2026, 1, 1), 10, 1000)
    _receipt(acct, "RR0000010", dt.date(2026, 1, 5), 10, 1500)
    chain = {"MLOTNUM": FIRST, "MREMBAL": 8.0, "MREMVAL": 800.0} if method == "F" else \
        {"MLOTNUM": SECOND, "MREMBAL": 18.0, "MREMVAL": 2300.0}
    _set_master(acct, TOTBAL=18.0, TOTVAL=2300.0, UNITPR=127.7778, **chain)
    place = {"LOCBAL": 18.0, "BEGBAL": 18.0, "BEGVAL": 2300.0, "UNITPR": 127.7778}
    _chain(acct, "ICE01", "01", **place, **({"LOCVAL": 2300.0, **chain} if by_place else {}))
    return acct


def _read(acct):
    def pick(row, names):
        return {name: row[name].rstrip() if isinstance(row[name], str) else round(row[name] or 0, 2) for name in names}

    return {"master": pick(_rows(acct, "STMAS", STKCOD="ICE01")[0], (*MASTER, "UNITPR")),
            "place": {name: value for name, value in pick(_stloc(acct, "ICE01", "01"), (*CHAIN, "VAL3", "QTY3")).items()}}


def _count(acct, qty, **kw):
    res = _write(acct, _entry("TK", [_line("ICE01", qty)], **kw))
    assert res.ok, res.error
    return res, _rows(acct, "STCRD", DOCNUM=res.docnum)[0]


def _void_ok(acct, res, qty):
    done = _void(acct, res.docnum, "TK", [{"code": "ICE01", "qty": str(qty)}])
    assert done.ok, done.error
    assert [head["DOCSTAT"] for head in _rows(acct, "GLJNL", VOUCHER=res.docnum)] == ["C"]
    assert not any(row["AMOUNT"] for row in _rows(acct, "GLJNLIT", VOUCHER=res.docnum))
    assert not [row for row in _rows(acct, "STCRD", DOCNUM=res.docnum)]


@pytest.mark.parametrize("qty, value, after", [
    (-3, 300.0, (FIRST, 5.0, 500.0)),                    # 当前批以内
    (-8, 800.0, (SECOND, 0.0, 0.0)),                     # 当前批刚好出完
    (-10, 1100.0, (SECOND, 8.0, 1200.0)),                # 跨批：8 × 100 + 2 × 150（原生 TK2400001 同一组数）
    (-20, 2300.0, ("-" + SECOND[1:], 0.0, 0.0)),         # 出超：货值全带走，多出的按标准成本（没有就是 0）
])
@pytest.mark.parametrize("by_place", (True, False))
def test_a_count_loss_takes_the_lots_like_a_sale(book, by_place, qty, value, after):
    acct = book
    _setup(acct, "F", by_place)
    before = _read(acct)
    res, line = _count(acct, qty)
    assert (line["POSOPR"], line["FLAG"].strip(), line["XTRNQTY"], line["XTRNVAL"], line["NETVAL"]) == (";", "5", qty, -value, 0.0)
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip(), line["PHYBAL"]) == (8.0, 800.0, FIRST, 18.0 + qty)
    assert _rows(acct, "STTRN", DOCNUM=res.docnum)[0]["POSOPR"] == ":"  # 单头不分盈亏
    now = _read(acct)
    head, bal, val = after
    if qty == -8:
        head = now["master"]["MLOTNUM"]  # 出完停在 0 / 0，指针留在哪一批与销货同一套，不在这里定
    assert (now["master"]["MLOTNUM"], now["master"]["MREMBAL"], now["master"]["MREMVAL"]) == (head, bal, val)
    assert (now["master"]["TOTBAL"], now["master"]["TOTVAL"]) == (18.0 + qty, 2300.0 - value)
    if by_place:
        assert (now["place"]["MLOTNUM"], now["place"]["MREMBAL"], now["place"]["MREMVAL"]) == (head, bal, val)
        assert now["place"]["LOCVAL"] == 2300.0 - value
    assert _journal(acct, res.docnum)[1] == [("0", OFFSET_ACC, Decimal(f"{value:.2f}"), "1"),
                                             ("1", INVENTORY_ACC, Decimal(f"{value:.2f}"), "1")]
    _void_ok(acct, res, qty)
    assert _read(acct) == before


@pytest.mark.parametrize("by_place", (True, False))
def test_a_count_loss_of_an_average_cost_item_is_priced_from_its_chain(book, by_place):
    acct = book
    _setup(acct, "A", by_place)
    before = _read(acct)
    res, line = _count(acct, -3)
    assert (line["POSOPR"], line["XTRNVAL"], line["MLOTNUM"].rstrip()) == (";", -383.33, SECOND)  # 2,300 / 18 = 127.778
    now = _read(acct)
    assert (now["master"]["MREMBAL"], now["master"]["MREMVAL"], now["master"]["MLOTNUM"]) == (15.0, 1916.67, SECOND)
    if by_place:
        assert (now["place"]["MREMBAL"], now["place"]["LOCVAL"]) == (15.0, 1916.67)
    _void_ok(acct, res, -3)
    assert _read(acct) == before


@pytest.mark.parametrize("by_place", (True, False))
@pytest.mark.parametrize("method", ("F", "A"))
def test_a_count_gain_becomes_a_lot_at_the_latest_receipt_price(book, method, by_place):
    acct = book
    _setup(acct, method, by_place)
    before = _read(acct)
    res, line = _count(acct, 3)
    assert (line["POSOPR"], line["UNITPR"], line["XTRNVAL"], line["NETVAL"]) == (":", 150.0, 450.0, 450.0)
    assert (line["LOTBAL"], line["LOTVAL"], line["LUNITPR"], line["RDOCNUM"]) == (3.0, 450.0, 150.0, "RR0000010     1")
    own = f"20260320:{res.docnum:<12}  1"
    chain = (FIRST, 8.0, 800.0) if method == "F" else (own, 21.0, 2750.0)  # 先进先出不动当前批；平均的并进整条链
    now = _read(acct)
    assert (now["master"]["MLOTNUM"], now["master"]["MREMBAL"], now["master"]["MREMVAL"]) == chain
    assert (now["master"]["TOTBAL"], now["master"]["TOTVAL"]) == (21.0, 2750.0)
    if by_place:
        assert (now["place"]["MLOTNUM"], now["place"]["MREMBAL"], now["place"]["MREMVAL"], now["place"]["LOCVAL"]) == (*chain, 2750.0)
    _void_ok(acct, res, 3)
    assert _read(acct) == before


@pytest.mark.parametrize("method", ("F", "A"))
def test_a_later_issue_goes_on_from_the_lots_a_count_left(book, method):
    acct = book
    _setup(acct, method, True)
    _count(acct, -10)
    res = _write(acct, _entry("OU", [_line("ICE01", 2)], docdate_be="690321"))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert line["XTRNVAL"] == (300.0 if method == "F" else 255.56)
    place = _stloc(acct, "ICE01", "01")
    assert round(place["LOCVAL"], 2) == round(sum(place[f"VAL{m}"] or 0 for m in range(1, 13)) + place["BEGVAL"], 2)


def _as_the_old_way(acct, res, before, signed, value):
    """改成 12-23 以前的 CC 写出来的样子：盘亏也记 ``:``、不记批号；仓链三栏与 LOCVAL 不动；主档链按差额加减，盘盈把主档批号换成
    本单的批。（测试数据里旧写法的货值与新写法相同，只差这几栏。）"""
    def patch(name, match, fields):
        table = dbf.Table(str(acct / f"{name}.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            for rec in S.live_rows(table):
                if all(str(rec[k]).strip() == v for k, v in match.items()):
                    with rec as row:
                        for key, val in fields.items():
                            row[key] = val
        finally:
            table.close()

    master = before["master"]
    patch("STCRD", {"DOCNUM": res.docnum}, {"POSOPR": ":", **({"MLOTNUM": ""} if signed < 0 else {})})
    patch("STLOC", {"STKCOD": "ICE01", "LOCCOD": "01"}, {name: before["place"][name] for name in ("LOCVAL", "MREMBAL", "MREMVAL", "MLOTNUM")})
    patch("STMAS", {"STKCOD": "ICE01"}, {"MREMBAL": master["MREMBAL"] + signed, "MREMVAL": master["MREMVAL"] + value,
                                         "MLOTNUM": f"20260320:{res.docnum:<12}  1" if signed > 0 else master["MLOTNUM"]})


@pytest.mark.parametrize("by_place", (True, False))
@pytest.mark.parametrize("method, qty, value", [("F", -3, -300.0), ("F", 3, 450.0), ("A", -3, -383.33), ("A", 3, 450.0)])
def test_voiding_a_count_written_the_old_way_still_puts_everything_back(book, method, qty, value, by_place):
    acct = book
    _setup(acct, method, by_place)
    before = _read(acct)
    res, _line_ = _count(acct, qty)
    _as_the_old_way(acct, res, before, qty, value)
    _void_ok(acct, res, qty)
    assert _read(acct) == before


@pytest.mark.parametrize("old", (True, False))
@pytest.mark.parametrize("method, qty, value", [("F", -3, -300.0), ("F", 3, 450.0), ("A", -3, -383.33), ("A", 3, 450.0)])
def test_voiding_a_count_that_is_not_the_last_takes_only_its_own_part_out(book, method, qty, value, old):
    """盘点之后又进过货：旧写法的不回仓链与 LOCVAL，新写法的按差额回；两种都只退自己那一笔，仓货值等于期初加各期。"""
    acct = book
    _setup(acct, method, True)
    before = _read(acct)
    res, _line_ = _count(acct, qty)
    if old:
        _as_the_old_way(acct, res, before, qty, value)
    later = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="200")], docdate_be="690321"))
    assert later.ok, later.error
    _void_ok(acct, res, qty)
    now = _read(acct)
    assert (now["master"]["TOTBAL"], now["master"]["TOTVAL"]) == (20.0, 2700.0)
    chain = (8.0, 800.0) if method == "F" else (20.0, 2700.0)
    assert (now["place"]["LOCBAL"], now["place"]["LOCVAL"], now["place"]["MREMBAL"], now["place"]["MREMVAL"]) == (20.0, 2700.0, *chain)
    assert (now["master"]["MREMBAL"], now["master"]["MREMVAL"]) == chain


def test_voiding_a_transfer_puts_the_warehouse_chain_back_to_the_lot_of_the_count_before_it(book):
    """平均成本、分仓：盘盈成了 01 仓的链头，再从 02 仓调进来（调入行记自己的批，说不出写前的链头）；作废调拨要回到盘盈那一批。"""
    acct = book
    _setup(acct, "A", True)
    seed(acct, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    other = _write(acct, _entry("JU", [_line("ICE01", 5, unit_cost="120")], loccod="02"))
    assert other.ok, other.error
    count, _row = _count(acct, 3)
    before = _read(acct)["place"]
    assert before["MLOTNUM"] == f"20260320:{count.docnum:<12}  1"
    line = {"code": "ICE01", "name": "ICE01", "qty": "2", "unit": "ถัง", "loccod": "02"}
    moved = dbf_transfer.write_transfer({"payload_version": 14, "direction": "stock", "doctype": "RL", "docdate_be": "690321", "ref_no": "T1",
                                         "loccod": "02", "to_loccod": "01", "items": [line]}, acct, selected_dir=str(acct))
    assert moved.ok, moved.error
    assert _read(acct)["place"]["MLOTNUM"] != before["MLOTNUM"]
    done = dbf_void.void_stock_entry({"payload_version": 14, "direction": "stock", "action": "void", "doctype": "RL", "docnum": moved.docnum,
                                      "items": [{"seq": 1, "code": "ICE01", "loccod": "02", "qty": "2"}]}, acct, selected_dir=str(acct))
    assert done.ok, done.error
    assert _read(acct)["place"] == before
