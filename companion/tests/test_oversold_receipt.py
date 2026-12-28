# -*- coding: utf-8 -*-
"""平均成本卖超后来了进货：剩下的货按这批单价重定，差额记在进货这一张（第三批「重定货值」原来只改批次链，总货值与凭证没跟着改，
卖光后数量 0、账上还剩货值）。数字是真机手工录的样本（12-26，服务器 69EXP\\TEST2，``1226/device-line-2c/a1/3`` 的 n0）：
12-01 进 5 × 100 → 12-05 出 8 → 12-10 进 10 × 200（RR0000123 / RR0000124）→ 12-12 出 2。出库在样本里是 OU，这里用销货，取价同一处。"""
from __future__ import annotations

import dbf
import pytest

from account_rules_fixture import isinfo
from companion import dbf_schema as S
from companion.purchase_lines import COST_CHANGE_TEXT
from test_stock_location import AP_ACC, COGS_ACC, INVENTORY_ACC, VAT_IN_ACC, _append, _buy, _item, _purchase, _rows, _sale, _sell, acct  # noqa: F401


def _book(acct, method):  # noqa: F811
    cards = dbf.Table(str(acct / "STCRD.DBF"), codepage=S.CODEPAGE)
    cards.open(dbf.READ_WRITE)
    cards.add_fields("VALCHG N(14,2)")   # 真表都有这一栏，合成表没有
    cards.close()
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y")
    _append(acct / "ISACC.DBF", [{"ACCTYP": "S", "ACCCOD": "SX", "METHOD": method, "ACCNUM01": INVENTORY_ACC, "ACCNUM02": COGS_ACC}])
    _append(acct / "STMAS.DBF", [{"STKCOD": "OV1", "STKDES": "OV1", "STKTYP": "0", "ACCCOD": "SX", "QUCOD": "ถง", "STKCLASS": "A"}])
    return acct


@pytest.fixture
def book(acct):  # noqa: F811
    return _book(acct, "A")


def _in(book, day, qty, price, ref):
    res = _buy(book, _purchase([_item("OV1", qty, float(qty * price), "stock_item")], docdate=day, ref_no=ref))
    assert res.ok, res.error
    return res.docnum


def _out(book, day, qty, ref):
    res = _sell(book, _sale([_item("OV1", qty, 100.0 * qty, "stock_sale")], docdate=day, ref_no=ref))
    assert res.ok, res.error
    return _rows(book, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"]


def _journal(book, voucher):
    return [(str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
            for r in _rows(book, "GLJNLIT", VOUCHER=voucher)]


def _worth(book):
    """总货值、批次链、分仓当月、总账存货科目累计：四处该是一个数。"""
    master, place = _rows(book, "STMAS", STKCOD="OV1")[0], _rows(book, "STLOC", STKCOD="OV1")[0]
    ledger = sum((1 if str(r["TRNTYP"]).strip() == "0" else -1) * float(r["AMOUNT"]) for r in _rows(book, "GLJNLIT")
                 if str(r["ACCNUM"]).strip() == INVENTORY_ACC)
    months = sum(float(place[f"VAL{n}"] or 0) for n in range(1, 13) if f"VAL{n}" in place) + \
        sum(float(place[f"VAL{n}NY"] or 0) for n in range(1, 13) if f"VAL{n}NY" in place)
    return [round(float(v), 2) for v in (master["TOTVAL"], months, ledger)], (master["TOTBAL"], round(float(master["MREMVAL"]), 2))


def test_the_receipt_that_covers_an_oversell_carries_the_cost_of_what_was_oversold(book):
    _in(book, "691201", 5, 100, "A")
    oversold = _out(book, "691205", 8, "IV-1")
    voucher = _in(book, "691210", 10, 200, "B")
    row = _rows(book, "STCRD", DOCNUM=voucher)[0]
    assert oversold == 500.0
    assert (row["VALCHG"], row["XTRNVAL"], row["LOTVAL"], row["MREMVAL"]) == (-600.0, 2000.0, 2000.0, 0.0)
    assert _journal(book, voucher) == [("0", INVENTORY_ACC, "0", 1400.0), ("1", COGS_ACC, "0", 600.0), ("3", VAT_IN_ACC, "0", 140.0),
                                       ("6", AP_ACC, "1", 2140.0)]
    texts = {str(r["SEQIT"]).strip(): str(r["DESCRP"]).strip() for r in _rows(book, "GLJNLIT", VOUCHER=voucher)}
    assert texts["1"] == COST_CHANGE_TEXT and texts["0"] != COST_CHANGE_TEXT
    assert _worth(book) == ([1400.0, 1400.0, 1400.0], (7.0, 1400.0))
    assert _rows(book, "STMAS", STKCOD="OV1")[0]["UNITPR"] == 200.0
    assert _out(book, "691212", 2, "IV-2") == 400.0
    assert _worth(book) == ([1000.0, 1000.0, 1000.0], (5.0, 1000.0))
    assert _out(book, "691213", 5, "IV-3") == 1000.0      # 卖光：不剩货值（第三批原来剩 600）
    assert _worth(book) == ([0.0, 0.0, 0.0], (0.0, 0.0))


def test_a_first_in_first_out_book_has_no_change_line(acct):  # noqa: F811
    """先进先出：Express 回头补足卖超那张、不产生调整行（样本 n0：500 → 1,100），补旧单另做；这里只守住不误加。"""
    book = _book(acct, "F")
    _in(book, "691201", 5, 100, "A")
    _out(book, "691205", 8, "IV-1")
    voucher = _in(book, "691210", 10, 200, "B")
    assert not float(_rows(book, "STCRD", DOCNUM=voucher)[0]["VALCHG"] or 0)
    assert [seq for seq, *_rest in _journal(book, voucher)] == ["0", "3", "6"]


def test_a_receipt_with_nothing_oversold_or_not_enough_to_cover_it_carries_no_change(book):
    first = _in(book, "691201", 5, 100, "A")
    _out(book, "691205", 8, "IV-1")
    short = _in(book, "691210", 2, 200, "B")      # 还是负的：照旧相加，不调（第三批语料 197 行）
    for voucher in (first, short):
        assert not float(_rows(book, "STCRD", DOCNUM=voucher)[0]["VALCHG"] or 0)
        assert [seq for seq, *_rest in _journal(book, voucher)] == ["0", "3", "6"]


def test_covering_an_oversell_exactly_moves_the_whole_receipt_to_cost_and_two_items_stay_apart(book):
    _in(book, "691201", 5, 100, "A")
    _out(book, "691205", 8, "IV-1")
    res = _buy(book, _purchase([_item("OV1", 3, 600.0, "stock_item"), _item("ICE01", 4, 200.0, "stock_item")], docdate="691210", ref_no="B"))
    assert res.ok, res.error
    assert _journal(book, res.docnum) == [("0", INVENTORY_ACC, "0", 200.0), ("1", COGS_ACC, "0", 600.0), ("3", VAT_IN_ACC, "0", 56.0),
                                          ("6", AP_ACC, "1", 856.0)]
    assert [float(r["VALCHG"] or 0) for r in _rows(book, "STCRD", DOCNUM=res.docnum)] == [-600.0, 0.0]
    master = _rows(book, "STMAS", STKCOD="OV1")[0]
    assert (master["TOTBAL"], master["TOTVAL"], master["MREMVAL"]) == (0.0, 0.0, 0.0)


OTHER_INVENTORY = "11-05-01-05"


@pytest.mark.parametrize("group, inventory, stock_lines", [
    ("SX", INVENTORY_ACC, [(INVENTORY_ACC, "0", 450.0, False)]),                                  # 12-28 真机 W2/g1：同一存货科目并成一条
    ("SY", OTHER_INVENTORY, [(INVENTORY_ACC, "0", 150.0, True), (OTHER_INVENTORY, "0", 300.0, False)]),   # W2/h1：各记各的科目
])
def test_a_free_line_that_covers_an_oversell_beside_a_priced_line_books_its_difference(acct, group, inventory, stock_lines):  # noqa: F811
    """赠品行（金额 0）补上按标准成本卖超的 3 个，同一张上另有正价货。拿掉就红：以前赠品的存货科目凭证上没有时整单不写。"""
    book = _book(acct, "A")
    table = dbf.Table(str(book / "STMAS.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    for rec in S.live_rows(table):
        if (rec.STKCOD or "").strip() == "OV1":
            with rec as row:
                row.STNPR = 50.0
    table.close()
    if group == "SY":
        _append(book / "ISACC.DBF", [{"ACCTYP": "S", "ACCCOD": "SY", "METHOD": "A", "ACCNUM01": inventory, "ACCNUM02": COGS_ACC}])
        _append(book / "GLACC.DBF", [{**{k: v for k, v in _rows(book, "GLACC", ACCNUM=INVENTORY_ACC)[0].items() if not k.startswith("_")},
                                      "ACCNUM": inventory}])
    _append(book / "STMAS.DBF", [{"STKCOD": "OV2", "STKDES": "OV2", "STKTYP": "0", "ACCCOD": group, "QUCOD": "ถง", "STKCLASS": "A"}])
    _out(book, "691205", 3, "IV-1")
    assert (_rows(book, "STMAS", STKCOD="OV1")[0]["TOTBAL"], _rows(book, "STMAS", STKCOD="OV1")[0]["TOTVAL"]) == (-3.0, -150.0)
    res = _buy(book, _purchase([_item("OV2", 3, 300.0, "stock_item"), _item("OV1", 5, 0.0, "stock_item")], docdate="691210", ref_no="FREE"))
    assert res.ok, res.error
    rows = _rows(book, "GLJNLIT", VOUCHER=res.docnum)
    got = sorted((str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]), str(r["DESCRP"]).strip() == COST_CHANGE_TEXT)
                 for r in rows if str(r["SEQIT"]).strip() == "0")
    assert got == sorted(stock_lines)
    assert [(str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"])) for r in rows if str(r["SEQIT"]).strip() == "1"] \
        == [(COGS_ACC, "1", 150.0)]
    assert sum(float(r["AMOUNT"]) * (1 if str(r["TRNTYP"]).strip() == "0" else -1) for r in rows) == 0
    assert (_rows(book, "STMAS", STKCOD="OV1")[0]["TOTBAL"], _rows(book, "STMAS", STKCOD="OV1")[0]["TOTVAL"]) == (2.0, 0.0)
