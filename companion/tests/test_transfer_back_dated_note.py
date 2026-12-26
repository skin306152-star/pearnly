# -*- coding: utf-8 -*-
"""调拨直写还没接重算（``dbf_transfer`` 自己走链，不经 ``stock_costing.Book``）：分仓计价的账套里补录一张以前日期的调拨，调出仓
后面已有的出库成本 Express 会跟着改（12-26 真机第 6 组 w2：01 仓 12-06 出 6 件 598.80 → 1,798.80），我们不改——回执要说出来，
让人去 Express 跑「重算结存」。不分仓计价的调拨不动成本，不提示；排在最后的调拨也不提示。"""
from __future__ import annotations

import pytest

from account_rules_fixture import seed
from companion import stock_recost
from test_cost_recalc_samples import CODE, IN, OUT, _do, _open_book, acct, book   # noqa: F401
from test_dbf_transfer import _line, _transfer, _write


def _moved(book, by_place, day):   # noqa: F811
    _open_book(book, "F", by_place)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    _do(book, IN, "691201", 10, 1000)
    _do(book, IN, "691203", 10, 4000)
    _do(book, OUT, "691206", 6, 0)
    res = _write(book, _transfer([_line(CODE, 5)], docdate_be=day))
    assert res.ok, res.error
    return res


def test_a_back_dated_transfer_in_a_book_costed_by_warehouse_says_the_old_rows_were_not_recalculated(book):   # noqa: F811
    res = _moved(book, True, "691204")
    assert res.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-04", "why": stock_recost.WHY_KIND}]


@pytest.mark.parametrize("by_place,day", [(True, "691210"), (False, "691204")], ids=["排在最后", "不分仓计价"])
def test_a_transfer_that_changes_no_old_cost_says_nothing(book, by_place, day):   # noqa: F811
    res = _moved(book, by_place, day)
    assert stock_recost.NOTE_LEFT not in (res.notes or {})
