# -*- coding: utf-8 -*-
"""票面数量的小数位多于账套设置 ISINFO.DSIMLQTY：各种单都整张不写，与代录同一个判定（12-23，``docs/work/2026-12-23-cc-direct-price-digits.md``）。"""

from __future__ import annotations

from decimal import Decimal as D

import pytest

from account_rules_fixture import isinfo, seed
from companion import price_digits
from companion.express_operator import precheck
from test_converted_unit_price import _entry
from test_dbf_stock import _entry as _stock_entry, _line as _stock_line, _new, _write as _write_stock, book  # noqa: F401
from test_dbf_transfer import _transfer, _write as _write_transfer
from test_stock_balance_native import _set
from test_stock_location import _buy, _item, _rows, _sell, _state, acct  # noqa: F401


def _settings(book, digits, **more):
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", NEGALLOW="Y", DSIMLQTY=digits, **more)
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])


def _write_kind(book, kind, qty, **extra):
    if kind in ("OU", "JU", "TK"):
        return _write_stock(book, _stock_entry(kind, [_stock_line("ICE01", qty, **extra)]))
    if kind == "RL":
        return _write_transfer(book, _transfer([{**_stock_line("ICE01", qty), "loccod": "01", **extra}]))
    mode = {"RR": "stock_item", "HP": "stock_item"}.get(kind[:2], "stock_sale")
    item = _item("ICE01", float(qty), 100.0, "direct_account" if kind == "IV服务" else mode, **extra)
    return (_buy if mode == "stock_item" else _sell)(book, _entry(kind[:2] if kind != "POS" else kind, {**item, "qty": str(qty)}))


KINDS = ("RR", "HP", "IV", "HS", "POS", "OU", "JU", "TK", "RL")


@pytest.mark.parametrize("kind", KINDS)
def test_a_quantity_finer_than_the_account_set_writes_nothing(book, kind):
    _settings(book, "2")
    before = _state(book)
    res = _write_kind(book, kind, "1.234")
    assert (res.ok, res.error_code) == (False, "QTY_DECIMALS"), res.error
    assert "1.234" in res.error
    assert _state(book) == before


@pytest.mark.parametrize("kind", KINDS)
def test_a_quantity_the_account_set_can_hold_is_written_as_it_is(book, kind):
    _settings(book, "3")
    res = _write_kind(book, kind, "1.234")
    assert res.ok, res.error


@pytest.mark.parametrize("mode", ["direct_account", "nonstock"])
def test_a_line_that_moves_no_stock_keeps_the_printed_quantity(book, mode):
    """加油票 35.123 升，账套设 1 位：不动结存，照票面写。"""
    _settings(book, "1")
    res = _sell(book, _entry("IV", {**_item("น้ำมันดีเซล", 35.123, 1000.0, mode), "qty": "35.123"}))
    assert res.ok, res.error
    assert _rows(book, "STCRD", DOCNUM=res.docnum)[0]["TRNQTY"] == 35.123


def test_a_pack_of_the_item_with_a_finer_factor_is_written(book):
    """主档包装 1 = 1.408（真账套有）、账套设 2 位：数量格是 1，录得进。"""
    _settings(book, "2")
    _set(book, "STMAS", "STKCOD", "ICE01", SQUCOD="กล", SFACTOR=1.408, PQUCOD="กล", PFACTOR=1.408)
    res = _write_kind(book, "RR", "1", unit="กล่อง")
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["TRNQTY"], row["XTRNQTY"]) == (1.0, 1.408)


def test_the_converted_quantity_is_the_one_that_is_checked(book):
    """0.5 打 × 12 = 6 个，设 0 位也录得进；1 打 × 0.125 = 0.125 个，设 2 位录不进。"""
    _settings(book, "0")
    assert _write_kind(book, "RR", "0.5", unit="โหล", factor="12").ok
    _settings(book, "2")
    assert _write_kind(book, "RR", "1", unit="โหล", factor="0.125").error_code == "QTY_DECIMALS"


def test_the_operator_and_direct_writes_read_the_setting_in_one_place(book):
    _settings(book, "2", DSIMLPRI="4")
    assert precheck.places(book) == (4, 2)
    assert price_digits.places(book, price_digits.QTY_FIELD) == 2
    isinfo(book, DSIMLQTY="")
    assert precheck.places(book) is None  # 代录读不到设置照旧不判，Express 自己会拦
    assert [price_digits.quantity_fits(D(text), 2) for text in ("1.23", "1.230", "2", "1.234")] == [True, True, True, False]


def test_an_item_made_with_the_document_is_checked_too(book):
    """随单新建的库存品还没落盘，也要核得到。"""
    _settings(book, "2")
    before = _state(book)
    res = _write_stock(book, _stock_entry("JU", [_new("ถ่านใหม่", "1.234", unit_cost="5")], payload_version=15))
    assert (res.ok, res.error_code) == (False, "QTY_DECIMALS"), res.error
    assert _state(book) == before


def test_lines_without_a_fraction_of_stock_do_not_need_the_quantity_setting(book):
    """数量设置读不到：服务行、整数的库存行照写；带小数的库存行定不了，不写。"""
    _settings(book, "x")
    assert _write_kind(book, "IV服务", "1.234").ok
    assert _write_kind(book, "IV", "1").ok
    before = _state(book)
    assert not _write_kind(book, "IV", "1.5").ok
    assert _state(book) == before
