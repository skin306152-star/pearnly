# -*- coding: utf-8 -*-
"""单价小数位照账套设置 ISINFO.DSIMLPRI，成本先舍再乘（12-23，``docs/work/2026-12-23-cc-direct-price-digits.md``）。"""

from __future__ import annotations

import re
from decimal import Decimal as D
from pathlib import Path

import dbf
import pytest

from account_rules_fixture import cost_method, isinfo, seed
from companion import dbf_schema as S
from companion import price_digits, stock_chain
from test_dbf_stock import _entry, _line, _write, book  # noqa: F401
from test_stock_balance_native import _set
from test_stock_location import _buy, _item, _purchase, _rows, _sale, _sell, _state, _stloc, acct  # noqa: F401

SRC = Path(price_digits.__file__).parent


def _settings(acct, digits, **fields):
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", NEGALLOW="Y", **({} if digits is None else {"DSIMLPRI": digits}), **fields)


def _places(value) -> int:
    text = f"{abs(value):.8f}".rstrip("0")
    return len(text.split(".")[1])


@pytest.mark.parametrize("raw, digits", [("2", 2), ("3", 3), ("4", 4), ("2.0", 2), ("0", 0)])
def test_the_setting_is_read_as_a_number(book, raw, digits):
    _settings(book, raw)
    assert price_digits.places(book) == digits


@pytest.mark.parametrize("raw", ["", "x", "9", "2.5", "-1"])
def test_an_unreadable_setting_writes_nothing(book, raw):
    _settings(book, raw)
    with pytest.raises(price_digits.Unknown):
        price_digits.places(book)
    before = _state(book)
    res = _sell(book, _sale([_item("ICE01", 1, 30.0, "stock_sale")]))
    assert not res.ok and "DSIMLPRI" in res.error
    assert _state(book) == before


@pytest.mark.parametrize("digits, cost", [
    (2, "35330.00"),   # 原生：测试账套（设 2 位）HS0000014 出 40 个，链上 10,435 个 9,216,704.13
    (3, "35329.96"), (4, "35329.96")])
def test_an_average_cost_is_rounded_before_it_is_multiplied(digits, cost):
    chain = stock_chain.Chain("202601010RR0000001     1", D("10435"), D("9216704.13"))
    value, _after, _lots = stock_chain.take(chain, D(40), method=stock_chain.AVERAGE, digits=digits)
    assert value == D(cost)


@pytest.mark.parametrize("digits, first, second", [(2, "666.00", "166.50"), (3, "666.60", "166.65"), (4, "666.66", "166.67")])
def test_a_first_in_first_out_lot_keeps_its_own_rounded_price(digits, first, second):
    """1,000.00 的 300 个：先出 200 个、再出 50 个，两次都按这一批舍过的单价。设 2、4 位的没有原生样本（12-24 真机录）。"""
    empty = stock_chain.Chain("", D(0), D(0))
    chain, lots = stock_chain.put(empty, D(300), D("1000.00"), "202601010RR0000001     1", method=stock_chain.FIFO, digits=digits)
    value, chain, lots = stock_chain.take(chain, D(200), method=stock_chain.FIFO, digits=digits, lots=lots)
    again, _chain, _lots = stock_chain.take(chain, D(50), method=stock_chain.FIFO, digits=digits, lots=lots)
    assert (value, again) == (D(first), D(second))


@pytest.mark.parametrize("method", ["A", "F"])
@pytest.mark.parametrize("digits", ["2", "3", "4"])
@pytest.mark.parametrize("by_place", [True, False])
def test_every_price_column_keeps_the_decimals_of_the_setting(book, digits, method, by_place):
    _settings(book, digits, **({"LOC_COST": "Y"} if by_place else {}))
    cost_method(book, method)
    _set(book, "STMAS", "STKCOD", "ICE01", TOTBAL=0.0, TOTVAL=0.0, MREMBAL=0.0, MREMVAL=0.0)
    _set(book, "STLOC", "STKCOD", "ICE01", LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    bought = _buy(book, _purchase([_item("ICE01", 300, 1000.0, "stock_item")]))
    assert bought.ok, bought.error
    cash = _buy(book, _purchase([_item("ICE01", 7, 100.0, "stock_item")], doctype="HP"))
    assert cash.ok, cash.error
    sold = _sell(book, _sale([_item("ICE01", 200, 1000.0 / 3 * 2, "stock_sale")]))
    assert sold.ok, sold.error
    lost = _write(book, _entry("TK", [_line("ICE01", -3)]))
    assert lost.ok, lost.error
    found = _write(book, _entry("TK", [_line("ICE01", 2)]))
    assert found.ok, found.error
    most = int(digits)
    for row in _rows(book, "STCRD"):
        for name in ("UNITPR", "XUNITPR", "LUNITPR"):
            assert _places(row[name] or 0) <= most, (row["DOCNUM"], name, row[name])
    item, place = _rows(book, "STMAS", STKCOD="ICE01")[0], _stloc(book, "ICE01", "01")
    assert 0 < _places(item["UNITPR"]) <= most and _places(item["LPURPR"]) <= most and _places(item["LSELLPR"]) <= most
    if by_place:
        assert 0 < _places(place["UNITPR"]) <= most
    line = _rows(book, "STCRD", DOCNUM=sold.docnum)[0]
    lot = _rows(book, "STCRD", DOCNUM=bought.docnum)[0]
    assert lot["LUNITPR"] == lot["XUNITPR"] == float(price_digits.rounded(D(1000) / D(300), most))
    if method == "F":
        # 同一天两张进货，现购 HP 的单号排在赊购 RR 前面：Express 存单即把当天重排，现购那一批（7 个、100）先出，其余 193 个按赊购那批
        # 的单价（12-26 起后写的进货排到当天已有进货之前时，后面的行跟着重走；以前照写入先后，200 个全按赊购那批）
        assert line["XTRNVAL"] == float(D(100) + (D(str(lot["LUNITPR"])) * 193).quantize(D("0.01")))


def test_no_other_module_rounds_a_price_to_a_fixed_number_of_decimals():
    """单价位数只有 ``price_digits`` 一处；别处再写死 3 / 4 位小数的舍入就红。"""
    fixed = re.compile(r"quantize\(\s*Decimal\(\s*[\"']0?\.0{2,3}1[\"']")
    assert [path.name for path in sorted(SRC.glob("*.py")) if fixed.search(path.read_text(encoding="utf-8"))] == []


@pytest.mark.parametrize("method, doctype, own", [("F", "RR", True), ("F", "HP", True), ("A", "RR", False), ("F", "JU", False)])
@pytest.mark.parametrize("by_place", [True, False])
def test_the_first_lot_of_a_first_in_first_out_item_records_itself(book, method, doctype, own, by_place):
    """原生 RR0000113：空链的第一批进货，明细记自己这一批的 300 / 1,000.00；平均成本记 0、B/F。调增：链在主档上（不分仓）时
    同样记自己这一批（D-146，12-27 真机手录 JU0000001）；链按仓走时手工存记 0、B/F（11-24 NLTTEST 原生），重算结存后也是自己这一批（12-30 云端），照重算后的。"""
    own = own or doctype == "JU" and method == "F"
    _settings(book, "2", **({"LOC_COST": "Y"} if by_place else {}))
    cost_method(book, method)
    _set(book, "STMAS", "STKCOD", "ICE01", TOTBAL=0.0, TOTVAL=0.0, MREMBAL=0.0, MREMVAL=0.0)
    _set(book, "STLOC", "STKCOD", "ICE01", LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    res = _write(book, _entry("JU", [_line("ICE01", 300, unit_cost="3.33")])) if doctype == "JU" else \
        _buy(book, _purchase([_item("ICE01", 300, 1000.0, "stock_item")], doctype=doctype))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    if own:
        assert (row["MREMBAL"], row["MREMVAL"]) == (300.0, 999.0 if doctype == "JU" else 1000.0) \
            and row["MLOTNUM"][9:21].strip() == res.docnum[:12]
        # 当天再写一张：第一批那一行不当成「当天开头就有 300 个」
        first = stock_chain.day_rows(book, {("ICE01", "01")}, row["DOCDAT"])["ICE01", "01"][0]
        assert (first.head, first.bal, first.val) == ("", D(0), D(0))
    else:
        assert (row["MREMBAL"], row["MREMVAL"], row["MLOTNUM"].strip()) == (0.0, 0.0, "B/F")
    sold = _sell(book, _sale([_item("ICE01", 200, 1000.0, "stock_sale")]))
    assert sold.ok, sold.error
    line = _rows(book, "STCRD", DOCNUM=sold.docnum)[0]
    assert line["XTRNVAL"] == 666.0


@pytest.mark.parametrize("item, digits, price", [
    ({"unit_price": "8.12", "price_exact": "8.125", "qty": "8", "amount": "65.00"}, 2, "8.13"),
    ({"unit_price": "8.12", "price_exact": "8.125", "qty": "8", "amount": "65.00"}, 3, "8.125"),
    ({"unit_price": "0.12", "price_exact": "0.12345679", "qty": "81", "amount": "10.00"}, 3, "0.123"),   # 反推的价
    ({"unit_price": "0.12", "price_exact": "0.1235", "qty": "81", "amount": "10.00"}, 3, "0.124"),       # 票面印的就是 0.1235
    ({"unit_price": "8.12", "price_exact": "8.125", "qty": "1", "amount": "8.12"}, 2, "8.12"),           # 行金额 8.12：不写成 8.13
    ({"unit_price": "100.12", "price_exact": "100.125", "qty": "10", "amount": "900.00"}, 3, "100.125"),  # 行上有折扣：照票面
    ({"unit_price": "8.12", "price_exact": "8.1255", "qty": "8", "amount": "60.00"}, 4, "8.1255"),   # 票面价乘不出行金额（有折扣）：照票面
    ({"unit_price": "8.12", "qty": "8", "amount": "65.00"}, 3, "8.12"),                               # 旧服务端只有两位
    ({}, 2, "0.00")])
def test_the_printed_price_is_rounded_once_to_the_setting(item, digits, price):
    """D-53（12-24）：票面单价 8.125 以前到桌面端只剩 8.12。"""
    assert price_digits.item_price(item, digits) == D(price)


@pytest.mark.parametrize("digits, price", [("2", 8.13), ("3", 8.125), ("4", 8.125)])
@pytest.mark.parametrize("mode, code", [("stock_sale", "ICE01"), ("non_stock_item", "")])
def test_a_credit_sale_records_the_printed_price(book, digits, price, mode, code):
    _settings(book, digits)
    item = {**_item(code or "SVC", 8, 65.0, mode), "qty": "8", "unit_price": "8.12", "price_exact": "8.125"}
    res = _sell(book, _sale([item]))
    assert res.ok, res.error
    row = [r for r in _rows(book, "STCRD") if r["DOCNUM"].strip() == res.docnum][0]
    assert (round(row["UNITPR"], 6), row["TRNVAL"]) == (price, 65.0)
