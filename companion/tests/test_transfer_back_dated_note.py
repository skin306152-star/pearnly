# -*- coding: utf-8 -*-
"""补录的调拨什么时候在回执里说「后面的旧单没有重算」：只在真的该重算却没重算时（分仓计价、后面已有这件货的明细、链却重走
不了）。重算成了的列出改了哪几张；不分仓计价的调拨不动成本、排在最后的调拨后面没有行，都不说。"""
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


@pytest.mark.usefixtures("as_recorded")
def test_a_back_dated_transfer_whose_chain_cannot_be_replayed_says_so(book, monkeypatch):   # noqa: F811
    def cannot(*_args, **_how):
        raise stock_recost.Left(stock_recost.WHY_UNEXPLAINED, "test")
    monkeypatch.setattr(stock_recost, "replay", cannot)
    res = _moved(book, True, "691204")
    assert res.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-04", "why": stock_recost.WHY_UNEXPLAINED}]
    assert stock_recost.NOTE_DONE not in res.notes


def test_a_back_dated_transfer_that_was_replayed_lists_the_old_document(book):   # noqa: F811
    """01 仓进 10 × 100、10 × 400，12-06 出 6（600）；补录 12-04 调出 5：那张出库成 5 × 100 + 1 × 400 = 900。"""
    res = _moved(book, True, "691204")
    assert stock_recost.NOTE_LEFT not in res.notes
    assert [doc[1:] for doc in res.notes[stock_recost.NOTE_DONE]["docs"]] == [[600.0, 900.0]]


@pytest.mark.parametrize("by_place,day", [(True, "691210"), (False, "691204")], ids=["排在最后", "不分仓计价"])
def test_a_transfer_that_changes_no_old_cost_says_nothing(book, by_place, day):   # noqa: F811
    res = _moved(book, by_place, day)
    assert stock_recost.NOTE_LEFT not in (res.notes or {})
