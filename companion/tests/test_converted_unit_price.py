# -*- coding: utf-8 -*-
"""票面单位换成库存单位的行：数量换了，单价也要换（D-45，12-23）。各类单同一条规则：数量 × 单价 = 行金额，只差舍入。"""

from __future__ import annotations

import pytest

from account_rules_fixture import isinfo, seed
from test_dbf_stock import _entry as _stock_entry, _line as _stock_line, _write as _write_stock, book  # noqa: F401
from test_stock_balance_native import _set
from test_stock_location import _buy, _item, _purchase, _rows, _sale, _sell, acct  # noqa: F401


def _untaxed(payload):
    lines = [{**line, "amount": payload["base_amount"]} for line in payload["lines"]
             if line["amount"] != payload["vat_amount"]]
    return {**payload, "vat_rate": 0, "vat_amount": "0.00", "total_amount": payload["base_amount"], "lines": lines}


def _entry(kind, item):
    doctype, taxed = "HS" if kind.startswith("POS") else kind[:2], not kind.endswith("0")
    made = _purchase([item], doctype=doctype) if doctype in ("RR", "HP") else {**_sale([item]), "doctype": doctype}
    made = made if taxed else _untaxed(made)
    if kind.startswith("POS"):  # 收银日汇总：全部收现金
        made["pos"] = {"first": "B1", "last": "B9", "count": 9, "docnum": "auto", "cash": made["total_amount"], "transfers": []}
    return made


def _write(book, kind, item):
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    res = (_buy if kind[:2] in ("RR", "HP") else _sell)(book, _entry(kind, item))
    assert res.ok, res.error
    return _rows(book, "STCRD", DOCNUM=res.docnum)[0]


def _line(kind, qty, amount, **extra):
    return _item("ICE01", qty, amount, "stock_item" if kind[:2] in ("RR", "HP") else "stock_sale", unit="โหล", **extra)


KINDS = ("RR", "RR0", "HP", "HP0", "IV", "IV0", "HS", "HS0", "POS", "POS0")


@pytest.mark.parametrize("digits, price", [("2", 8.33), ("3", 8.333), ("4", 8.3333)])
@pytest.mark.parametrize("kind", KINDS)
def test_a_converted_line_is_priced_per_stock_unit(book, kind, digits, price):
    """1 打 100.00、1 打 = 12 个：记 12 个，单价照账套设置的位数；现销现购有税的记含税 107 ÷ 12。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", NEGALLOW="Y", DSIMLPRI=digits)
    row = _write(book, kind, _line(kind, 1, 100.0, factor="12"))
    assert (row["TRNQTY"], row["TFACTOR"], row["XTRNQTY"], row["NETVAL"]) == (12.0, 1.0, 12.0, 100.0)
    expected = round(107 / 12 + 1e-9, int(digits)) if kind in ("HP", "HS", "POS") else price
    assert row["UNITPR"] == expected
    assert abs(row["UNITPR"] * row["TRNQTY"] - row["TRNVAL"]) <= 12 * 0.5 * 10 ** -int(digits) + 1e-9


@pytest.mark.parametrize("bal", [100.0, 0.0])
def test_a_converted_sale_is_priced_the_same_with_and_without_stock(book, bal):
    """有货的一支与没货可扣的一支是两段写法，都要换；主档的最近售价跟着是每个的价。"""
    _set(book, "STMAS", "STKCOD", "ICE01", TOTBAL=bal, TOTVAL=bal * 5, MREMBAL=bal, MREMVAL=bal * 5)
    row = _write(book, "IV", _line("IV", 2, 240.0, factor="12"))
    assert (row["TRNQTY"], row["UNITPR"], row["TRNVAL"]) == (24.0, 10.0, 240.0)
    item = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert (item["LSELLPR"], item["LSELLFAC"]) == (10.0, 1.0)


def test_a_line_that_is_not_converted_keeps_the_printed_price(book):
    """数量没换过的销货行照票面单价，不反推（有折扣的行，票面价 × 数量本来就不等于行金额）。"""
    row = _write(book, "IV", {**_line("IV", 2, 230.0), "unit_price": "120.00"})
    assert (row["TRNQTY"], row["UNITPR"], row["TRNVAL"]) == (2.0, 120.0, 230.0)


@pytest.mark.parametrize("doctype", ["JU", "TK"])
@pytest.mark.parametrize("extra", [{"unit": "โหล", "factor": "12"}, {"unit": ""}])
def test_the_cost_given_on_a_converted_receipt_is_the_cost_of_the_printed_unit(book, doctype, extra):
    """入库单的成本是票面单位的：2 打、每打 120、1 打 = 12 → 24 个、每个 10、货值 240（以前记 2,880）。没换算的照旧。"""
    res = _write_stock(book, _stock_entry(doctype, [_stock_line("ICE01", 2, unit_cost="120", **extra)]))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["XTRNQTY"], row["XUNITPR"], row["XTRNVAL"]) == ((24.0, 10.0, 240.0) if extra["unit"] else (2.0, 120.0, 240.0))
