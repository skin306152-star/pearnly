# -*- coding: utf-8 -*-
"""商品最近进价 / 售价、对方最近日期、税表标记、单头修改日照 Express 原生（12-23，``docs/work/2026-12-23-cc-direct-master-last.md``）。"""

from __future__ import annotations

import datetime as dt

import pytest

from account_rules_fixture import seed
from companion import last_price
from companion import shared_write as W
from test_dbf_stock import _entry, _line, _write, book  # noqa: F401
from test_stock_balance_native import _set
from test_stock_location import REVENUE_ACC, _buy, _item, _purchase, _rows, _sale, _sell, acct  # noqa: F401

IN = ("LPURPR", "LPURQU", "LPURFAC", "LPDISC", "LPURDAT")
OUT = ("LSELLPR", "LSELLQU", "LSELLFAC", "LSDISC", "LSELDAT")
BUY_DAY, SELL_DAY = dt.date(2026, 1, 15), dt.date(2026, 3, 20)


@pytest.fixture
def known(book):
    seed(book, "APMAS", [{"SUPCOD": "S001", "SUPNAM": "โรงน้ำแข็ง"}])
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    _set(book, "STMAS", "STKCOD", "ICE01", TOTBAL=50.0, TOTVAL=500.0, MREMBAL=50.0, MREMVAL=500.0,
         LPURPR=7.0, LPURQU="ลง", LPURFAC=12.0, LPDISC="      0.06", LPURDAT=dt.date(2026, 1, 1),
         LSELLPR=9.0, LSELLQU="ลง", LSELLFAC=12.0, LSDISC="      0.02", LSELDAT=dt.date(2026, 1, 1))
    return book


def _last(acct, names, code="ICE01"):
    row = _rows(acct, "STMAS", STKCOD=code)[0]
    return tuple(row[name].strip() if isinstance(row[name], str) else row[name] for name in names)


@pytest.mark.parametrize("doctype", ["RR", "HP"])
def test_a_purchase_records_the_price_of_its_own_line_and_clears_an_old_discount(known, doctype):
    before = _last(known, OUT)
    res = _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")], doctype=doctype))
    assert res.ok, res.error
    line = _rows(known, "STCRD", DOCNUM=res.docnum)[0]
    assert _last(known, IN) == (line["UNITPR"], line["TQUCOD"].strip(), 1.0, "", BUY_DAY)
    assert _last(known, OUT) == before  # 进货不动售价
    assert _rows(known, "APMAS", SUPCOD="S001")[0]["LASRCV"] == BUY_DAY


@pytest.mark.parametrize("doctype", ["IV", "HS"])
def test_a_sale_records_the_price_and_the_customer_date(known, doctype):
    before = _last(known, IN)
    res = _sell(known, _sale([_item("ICE01", 2, 90.0, "stock_sale")], doctype=doctype))
    assert res.ok, res.error
    line = _rows(known, "STCRD", DOCNUM=res.docnum)[0]
    assert _last(known, OUT) == (line["UNITPR"], line["TQUCOD"].strip(), 1.0, "", SELL_DAY)
    assert _last(known, IN) == before
    customer = _rows(known, "ARMAS", CUSCOD="C001")[0]
    assert customer["LASIVC"] == SELL_DAY
    assert bool(customer["BALANCE"]) == (doctype == "IV")  # 现销不动余额


def test_a_document_dated_before_the_last_one_changes_neither_price_nor_dates(known):
    late = dt.date(2026, 12, 31)
    _set(known, "STMAS", "STKCOD", "ICE01", LPURDAT=late, LSELDAT=late)
    _set(known, "APMAS", "SUPCOD", "S001", LASRCV=late)
    _set(known, "ARMAS", "CUSCOD", "C001", LASIVC=late)
    before = _last(known, IN), _last(known, OUT)
    assert _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")])).ok
    assert _sell(known, _sale([_item("ICE01", 2, 90.0, "stock_sale")])).ok
    assert (_last(known, IN), _last(known, OUT)) == before
    assert _rows(known, "APMAS", SUPCOD="S001")[0]["LASRCV"] == late
    assert _rows(known, "ARMAS", CUSCOD="C001")[0]["LASIVC"] == late


def test_another_document_of_the_same_day_replaces_the_price(known):
    assert _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")])).ok
    assert _buy(known, _purchase([_item("ICE01", 5, 150.0, "stock_item")])).ok
    assert _last(known, IN)[0] == 30.0


def test_a_free_line_keeps_the_last_price_and_date(known):
    before = _last(known, OUT)
    assert _sell(known, _sale([_item("ICE01", 1, 0.0, "stock_sale"), _item("ICE02", 1, 50.0, "stock_sale")])).ok
    assert _last(known, OUT) == before
    assert _last(known, OUT, "ICE02")[0] == 50.0


@pytest.mark.parametrize("first, second", [(500.0, 300.0), (300.0, 500.0)])
def test_the_first_line_sets_the_last_price_of_an_item_with_two_prices(known, first, second):
    """12-24 真机新录 RR0000114 / 115、IV0000038 / 39：两种先后都记第一行。"""
    assert _buy(known, _purchase([_item("ICE01", 1, first, "stock_item"), _item("ICE01", 1, second, "stock_item")])).ok
    assert _last(known, IN)[0] == first
    assert _sell(known, _sale([_item("ICE01", 1, first, "stock_sale"), _item("ICE01", 1, second, "stock_sale")])).ok
    assert _last(known, OUT)[0] == first


def test_a_later_document_of_the_same_day_replaces_the_last_price(known):
    """12-24 真机 RR0000116：同一天第二张进货，最近价 500 → 100。"""
    for price in (500.0, 100.0):
        assert _buy(known, _purchase([_item("ICE01", 1, price, "stock_item")])).ok
        assert _last(known, IN)[0] == price


def test_a_service_item_is_never_priced(known):
    seed(known, "STMAS", [{"STKCOD": "SV01", "STKDES": "ค่าบริการ", "STKTYP": "3", "ACCCOD": "ST01", "QUCOD": "ถง"}])
    rec = W.Recorder(known)
    rec.append("STCRD", {"STKCOD": "SV01", "POSOPR": "9", "UNITPR": 80.0, "TFACTOR": 1.0})
    last_price.record(known, SELL_DAY, rec)
    assert not rec.pending("STMAS") and rec.current("STMAS", 3, "LSELLPR", 0.0) == 0.0


def test_an_item_created_with_the_document_gets_the_price_on_its_new_row(known):
    res = _buy(known, _purchase([{**_item("ถ่านอัดแท่ง", 2, 60.0, "stock_item"), "code": ""}]))
    assert res.ok, res.error
    row = _rows(known, "STMAS", STKDES="ถ่านอัดแท่ง")[0]
    assert (row["LPURPR"], row["LPURDAT"]) == (30.0, BUY_DAY)


def test_a_stock_entry_leaves_the_prices_alone(known):
    before = _last(known, IN), _last(known, OUT)
    assert _write(known, _entry("JU", [_line("ICE01", 3, unit_cost="12")])).ok
    assert (_last(known, IN), _last(known, OUT)) == before


def test_the_header_date_and_the_tax_row_marks_are_like_native(known):
    bought = _buy(known, _purchase([_item("ICE01", 5, 100.0, "stock_item")]))
    sold = _sell(known, _sale([_item("ICE01", 2, 90.0, "stock_sale")]))
    for table, res in (("APTRN", bought), ("ARTRN", sold)):
        assert _rows(known, table, DOCNUM=res.docnum)[0]["CHGDAT"] == dt.date.today()
        tax = _rows(known, "ISVAT", DOCNUM=res.docnum)[0]
        assert (tax["SELF_ADDED"], tax["HAD_MODIFY"]) == ("N", "N")


def test_undoing_after_express_saved_another_price_keeps_the_price_express_wrote(known):
    """写完要撤回时 Express 刚好又录了同一件：留对方的价，不许减差额减出一个谁都没录过的价；没被动过的栏照旧写回。"""
    rec = W.Recorder(known)
    rec.append("STCRD", {"STKCOD": "ICE01", "POSOPR": "0", "UNITPR": 90.0, "TQUCOD": "ถง", "TFACTOR": 1.0})
    last_price.record(known, BUY_DAY, rec)
    applied = W.apply_with_dbf(known, [op for op in rec.ops if op.table == "STMAS"])
    assert _last(known, IN)[0] == 90.0
    _set(known, "STMAS", "STKCOD", "ICE01", LPURPR=100.0)
    assert applied.rollback()
    assert _last(known, IN) == (100.0, "ลง", 12.0, "0.06", dt.date(2026, 1, 1))
