# -*- coding: utf-8 -*-
"""票面单位不是这件商品的单位（D-45，12-23）：单位表里有的照原生记票面数量、单位、倍数、每包价；没有的换成库存单位，单价跟着换。"""

from __future__ import annotations

import pytest

from account_rules_fixture import isinfo, seed
from companion import last_price
from companion.express_operator import masters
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
    return _item("ICE01", qty, amount, "stock_item" if kind[:2] in ("RR", "HP") else "stock_sale", **{"unit": "โหล", **extra})


@pytest.fixture(autouse=True)
def dozen(book):
    """单位表里有「打」、商品主档没有（同真机 69EXP\\TEST 的 PN00036）。"""
    seed(book, "ISTAB", [{"TABTYP": "20", "TYPCOD": "หล", "SHORTNAM": "โหล", "TYPDES": "โหล"}])


KINDS = ("RR", "RR0", "HP", "HP0", "IV", "IV0", "HS", "HS0", "POS", "POS0")
GROSS = ("HP", "HS", "POS")   # 有税的现单，单价与行金额记含税


@pytest.mark.parametrize("kind", KINDS)
def test_a_unit_the_item_does_not_have_is_recorded_as_printed_like_express(book, kind):
    """1 打 100.00、1 打 = 12 个（真机 IV0000641 同一张）：记 1 หล × 12、每打 100，数量 × 单价 = 行金额，没有尾差；结存按 12 个动。"""
    held = _rows(book, "STMAS", STKCOD="ICE01")[0]["TOTBAL"]
    row = _write(book, kind, _line(kind, 1, 100.0, factor="12"))
    price = 107.0 if kind in GROSS else 100.0
    assert (row["TRNQTY"], row["TQUCOD"].strip(), row["TFACTOR"], row["XTRNQTY"]) == (1.0, "หล", 12.0, 12.0)
    assert (row["UNITPR"], row["TRNVAL"], row["NETVAL"]) == (price, price, 100.0)
    if kind[:2] in ("RR", "HP"):
        assert (row["XUNITPR"], row["LUNITPR"], row["LOTBAL"], row["XTRNVAL"]) == (8.333, 8.333, 12.0, 100.0)
    item = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert item["TOTBAL"] == held + (12 if kind[:2] in ("RR", "HP") else -12)
    assert (item["QUCOD"].strip(), item["SQUCOD"].strip()) == ("ถง", item["SQUCOD"].strip())  # 主档的单位不变


@pytest.mark.parametrize("digits, price", [("2", 8.33), ("3", 8.333), ("4", 8.3333)])
@pytest.mark.parametrize("kind", KINDS)
def test_a_unit_the_account_set_does_not_know_is_converted_and_priced_per_stock_unit(book, kind, digits, price):
    """单位表里没有这个单位：换成 12 个，单价照账套设置的位数反推；现销现购有税的记含税 107 ÷ 12。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", NEGALLOW="Y", DSIMLPRI=digits)
    row = _write(book, kind, _line(kind, 1, 100.0, factor="12", unit="กรุ๊ปx"))
    assert (row["TRNQTY"], row["TQUCOD"].strip(), row["TFACTOR"], row["XTRNQTY"], row["NETVAL"]) == (12.0, "ถง", 1.0, 12.0, 100.0)
    expected = round(107 / 12 + 1e-9, int(digits)) if kind in GROSS else price
    assert row["UNITPR"] == expected
    assert abs(row["UNITPR"] * row["TRNQTY"] - row["TRNVAL"]) <= 12 * 0.5 * 10 ** -int(digits) + 1e-9


@pytest.mark.parametrize("bal", [100.0, 0.0])
def test_a_converted_sale_is_priced_the_same_with_and_without_stock(book, bal):
    """有货的一支与没货可扣的一支是两段写法，都要对。"""
    _set(book, "STMAS", "STKCOD", "ICE01", TOTBAL=bal, TOTVAL=bal * 5, MREMBAL=bal, MREMVAL=bal * 5)
    row = _write(book, "IV", _line("IV", 2, 240.0, factor="12", unit="กรุ๊ปx"))
    assert (row["TRNQTY"], row["UNITPR"], row["TRNVAL"]) == (24.0, 10.0, 240.0)
    other = _rows(book, "STCRD", DOCNUM=_sell(book, _sale([_line("IV", 2, 240.0, factor="12")])).docnum)[-1]  # 同一个票面号，取后一张
    assert (other["TRNQTY"], other["TFACTOR"], other["UNITPR"], other["XTRNQTY"]) == (2.0, 12.0, 120.0, 24.0)


def test_a_printed_quantity_the_book_cannot_hold_is_converted_instead(book):
    """0.25 打、账套数量只留 1 位：票面数量录不进，换成 3 个录得进。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", NEGALLOW="Y", DSIMLQTY="1")
    row = _write(book, "RR", _line("RR", 0.25, 30.0, factor="12"))
    assert (row["TRNQTY"], row["TFACTOR"], row["XTRNQTY"], row["UNITPR"]) == (3.0, 1.0, 3.0, 10.0)


@pytest.mark.parametrize("foreign, expected", [(False, (7.0, "ลง", 12.0)), (True, (120.0, "หล", 12.0))])
@pytest.mark.parametrize("kind, columns", [("RR", ("LPURPR", "LPURQU", "LPURFAC")), ("IV", ("LSELLPR", "LSELLQU", "LSELLFAC"))])
def test_the_last_price_of_a_unit_the_item_does_not_have(book, monkeypatch, kind, columns, foreign, expected):
    """主档没有的单位先不更新最近价（下次手工录会把每打的价带给「个」）；开关打开就和原生一样。同一张单里按库存单位的那行照记。"""
    monkeypatch.setattr(last_price, "FOREIGN_UNITS", foreign)
    _set(book, "STMAS", "STKCOD", "ICE01", **dict(zip(columns, (7.0, "ลง", 12.0))))
    _write(book, kind, _line(kind, 2, 240.0, factor="12"))
    item = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert tuple(item[name].strip() if isinstance(item[name], str) else item[name] for name in columns) == expected


def test_a_line_in_the_stock_unit_beside_it_still_records_its_price(book):
    seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    res = _buy(book, _purchase([_line("RR", 2, 240.0, factor="12"), {**_line("RR", 1, 9.0), "unit": "ถุง"}]))
    assert res.ok, res.error
    item = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert (item["LPURPR"], item["LPURFAC"]) == (9.0, 1.0)


@pytest.mark.parametrize("doctype, extra", [("JU", {"unit_cost": "120"}), ("OU", {})])
def test_a_receipt_and_an_issue_keep_the_printed_unit_like_native(book, doctype, extra):
    """12-24 真机 JU0000078、OU0000085：2 หล × 12；XTRNQTY 24，UNITPR 每打、XUNITPR 每个，货值 = 数量 × 每打价。"""
    held = _rows(book, "STMAS", STKCOD="ICE01")[0]["TOTBAL"]
    res = _write_stock(book, _stock_entry(doctype, [_stock_line("ICE01", 2, unit="โหล", factor="12", **extra)]))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["TRNQTY"], row["TQUCOD"].strip(), row["TFACTOR"], row["XTRNQTY"]) == (2.0, "หล", 12.0, 24.0)
    assert abs(row["UNITPR"] - row["XUNITPR"] * 12) < 0.01 and abs(row["UNITPR"] * 2 - row["TRNVAL"]) < 0.02 and row["TRNVAL"] > 0
    if doctype == "JU":
        assert (row["UNITPR"], row["XUNITPR"], row["TRNVAL"]) == (120.0, 10.0, 240.0)
    assert _rows(book, "STMAS", STKCOD="ICE01")[0]["TOTBAL"] == held + (24 if doctype == "JU" else -24)


def test_a_receipt_whose_pack_price_does_not_divide_keeps_the_printed_price(book):
    row = _rows(book, "STCRD", DOCNUM=_write_stock(book, _stock_entry("JU", [
        _stock_line("ICE01", 1, unit="โหล", factor="12", unit_cost="100")])).docnum)[0]
    assert (row["TRNQTY"], row["UNITPR"], row["XUNITPR"], row["TRNVAL"]) == (1.0, 100.0, 8.333, 100.0)


@pytest.mark.parametrize("doctype, extra, wanted", [
    ("TK", {"unit": "โหล", "factor": "12"}, (24.0, 1.0, 24.0)), ("JU", {"unit": "กรุ๊ปx", "factor": "12"}, (24.0, 1.0, 24.0))])
def test_a_count_and_a_unit_the_book_does_not_know_are_converted(book, doctype, extra, wanted):
    """盘点没有换单位的原生样本；单位表里没有的单位，Express 里也录不出来。"""
    res = _write_stock(book, _stock_entry(doctype, [_stock_line("ICE01", 2, unit_cost="120", **extra)]))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["TRNQTY"], row["TFACTOR"], row["XTRNQTY"]) == wanted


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


def test_the_operator_types_the_printed_unit_and_its_conversion(book):
    """代录与直写同一条：单位框填 หล、12，数量与单价照票面；单位表里没有的单位折成库存单位。"""
    def typed(unit):
        payload = {"items": [{"code": "ICE01", "name": "x", "item_mode": "stock_sale", "qty": "2", "unit_price": "120", "amount": "240.00",
                              "unit": unit, "factor": "12"}]}
        line = masters._with_units(book, payload)["items"][0]
        return line["qty"], line["unit_price"], line[masters.ENTRY_UNIT], "factor" in line
    assert typed("โหล") == ("2", "120", {"code": "หล", "factor": "12"}, False)
    assert typed("กรุ๊ปx") == ("24", "10.0000", {"code": "ถง", "factor": "1"}, False)


def test_a_pack_the_item_already_has_still_updates_the_last_price(book):
    """用户 12-23 定的「不更新」只管主档没有的单位；主档有的包装照原生记价、单位、倍数。"""
    _set(book, "STMAS", "STKCOD", "ICE01", PQUCOD="หล", PFACTOR=12.0)
    row = _write(book, "RR", _line("RR", 2, 240.0))
    assert (row["TRNQTY"], row["TFACTOR"], row["UNITPR"]) == (2.0, 12.0, 120.0)
    item = _rows(book, "STMAS", STKCOD="ICE01")[0]
    assert (item["LPURPR"], item["LPURQU"].strip(), item["LPURFAC"]) == (120.0, "หล", 12.0)


@pytest.mark.parametrize("held", [0.0, 1.0, 10.0])
def test_a_pack_kept_with_another_conversion_on_the_master_leaves_the_last_price_alone(book, held):
    """主档填了包装单位、倍数却是 0 或 1（或别的数）：行上照来源的倍数记，最近价不动，免得下次手工录带出一打的价配着一个的倍数。"""
    _set(book, "STMAS", "STKCOD", "ICE01", PQUCOD="หล", PFACTOR=held, LPURPR=7.0, LPURQU="ถง", LPURFAC=1.0)
    row = _write(book, "RR", _line("RR", 2, 240.0, factor="12"))
    item = _rows(book, "STMAS", STKCOD="ICE01")[0]
    if held == 10.0:  # 主档自己的倍数为准，是主档的包装，照记
        assert (row["TFACTOR"], item["LPURQU"].strip(), item["LPURFAC"]) == (10.0, "หล", 10.0)
    else:
        assert row["TFACTOR"] == 12.0
        assert (item["LPURPR"], item["LPURQU"].strip(), item["LPURFAC"]) == (7.0, "ถง", 1.0)
