# -*- coding: utf-8 -*-
"""销货单头的地区、退货单头与税记录从原单带过来的栏，照 Express 原生（12-23，``docs/work/2026-12-23-cc-direct-master-last.md``）。

界面录的退货单地区、销售员、部门 98% 以上与原单相同；现销（含现金客户）、赊销、退货单头在客户档有地区时几乎没有空着的。"""

from __future__ import annotations

import dbf
import pytest

from companion import account_rules, dbf_refund
from companion import dbf_schema as S
from test_dbf_refund import _refund, _write, book, reading  # noqa: F401
from test_stock_balance_native import _set
from test_stock_location import _item, _rows, _sale, _sell, acct  # noqa: F401


def _add(folder, name, spec):
    table = dbf.Table(str(folder / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        if spec.split()[0] not in {field.upper() for field in table.field_names}:
            table.add_fields(spec)
    finally:
        table.close()


@pytest.fixture
def areas(book):
    for name in ("ARMAS", "ARTRN"):
        _add(book, name, "AREACOD C(4)")
    for name in ("ARMAS", "STCRD"):
        _add(book, name, "SLMCOD C(10)")
    for row in _rows(book, "ARMAS"):
        _set(book, "ARMAS", "CUSCOD", row["CUSCOD"].strip(), AREACOD="1302", SLMCOD="S07")
    return book


def _head(acct, docnum):
    row = _rows(acct, "ARTRN", DOCNUM=docnum)[0]
    return row["AREACOD"].strip(), row["SLMCOD"].strip()


def test_a_cash_customer_sale_carries_the_area_too(areas):
    code = _rows(areas, "ARMAS")[0]["CUSCOD"].strip()
    _set(areas, "ARMAS", "CUSCOD", code, CUSNAM="เงินสด")
    sale = _sale([_item("ICE01", 1, 30.0, "stock_sale")], doctype="HS")
    sale["customer"] = {**sale["customer"], "code": code}
    res = _sell(areas, sale)
    assert res.ok, res.error
    assert _head(areas, res.docnum) == ("1302", "S07")
    assert account_rules.party_area(areas, "NOPE") == ""


def test_a_refund_takes_area_and_salesman_from_the_original_sale(areas):
    _set(areas, "ARTRN", "DOCNUM", "HS691025-001", AREACOD="1306", SLMCOD="S09")
    res = _write(areas, _refund(), depcod="D01")
    assert res.ok, res.error
    assert _head(areas, res.docnum) == ("1306", "S09")
    assert {row["SLMCOD"].strip() for row in _rows(areas, "STCRD", DOCNUM=res.docnum)} == {"S09"}
    tax = _rows(areas, "ISVAT", DOCNUM=res.docnum)[0]
    assert tax["DEPCOD"].strip() == _rows(areas, "ARTRN", DOCNUM=res.docnum)[0]["DEPCOD"].strip() == "D01"
    assert (tax["SELF_ADDED"], tax["HAD_MODIFY"]) == ("N", "N")


def test_a_refund_of_a_sale_without_them_or_of_another_year_takes_the_customers(areas):
    res = _write(areas, _refund())
    assert res.ok, res.error
    assert _head(areas, res.docnum) == ("1302", "S07")
    code = _rows(areas, "ARTRN", DOCNUM=res.docnum)[0]["CUSCOD"].strip()
    assert dbf_refund.carried(areas, {}, code) == {"AREACOD": "1302", "SLMCOD": "S07"}
