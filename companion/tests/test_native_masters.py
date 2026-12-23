# -*- coding: utf-8 -*-
"""随单新建的物料、现购的付款天数照 Express 原生（12-23，``docs/work/2026-12-23-cc-direct-master-last.md``）。"""

from __future__ import annotations

import dbf
import pytest

from account_rules_fixture import seed
from companion import dbf_schema as S
from test_converted_unit_price import _untaxed
from test_dbf_stock import _entry, _new, _write, book  # noqa: F401
from test_stock_location import _buy, _item, _purchase, _rows, acct  # noqa: F401


def _add_columns(book, table, *columns):
    path = str(book / f"{table}.DBF")
    handle = dbf.Table(path, codepage=S.CODEPAGE)
    handle.open(dbf.READ_WRITE)
    have = {name.upper() for name in handle.field_names}
    for column in columns:
        if column.split()[0] not in have:
            handle.add_fields(column)
    handle.close()


def _made(book, before):
    return [row for row in _rows(book, "STMAS") if row["STKCOD"] not in before]


@pytest.mark.parametrize("kind", ["stock", "nonstock", "account"])
def test_an_item_made_with_a_document_keeps_its_second_name_empty(book, kind):
    """外文名留空：Express 自己不会填（点新建时留的是上一件的），以前抄泰文品名。三条建档路都一样。"""
    before = {row["STKCOD"] for row in _rows(book, "STMAS")}
    if kind == "stock":
        res = _write(book, _entry("JU", [_new("ถ่านใหม่", 2, unit_cost="5")], payload_version=15))
    else:
        mode = {"nonstock": "nonstock", "account": "direct_account"}[kind]
        res = _buy(book, _purchase([{**_item("ค่าขนส่งใหม่", 1, 100.0, mode), "code": ""}]))
    assert res.ok, res.error
    made = _made(book, before)
    assert made and all(row["STKDES"].strip() and not row["STKDES2"].strip() for row in made)


@pytest.mark.parametrize("taxed", [True, False])
def test_a_cash_purchase_carries_the_suppliers_terms_and_is_due_the_same_day(book, taxed):
    _add_columns(book, "APMAS", "PAYTRM N(3,0)")
    _add_columns(book, "APTRN", "PAYTRM N(3,0)")
    payload = _purchase([_item("ICE01", 1, 100.0, "stock_item")], doctype="HP")
    seed(book, "APMAS", [{"SUPCOD": payload["supplier"]["code"], "SUPNAM": "โรงน้ำแข็ง", "PAYTRM": 30}])
    res = _buy(book, payload if taxed else _untaxed(payload))
    assert res.ok, res.error
    head = _rows(book, "APTRN", DOCNUM=res.docnum)[0]
    assert (head["PAYTRM"], head["DUEDAT"], head["REMAMT"]) == (30, head["DOCDAT"], 0.0)
