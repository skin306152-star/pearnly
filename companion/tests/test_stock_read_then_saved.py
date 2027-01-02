# -*- coding: utf-8 -*-
"""我们算完、还没落盘，Express 正好给同一件货存单（D-278）：它先追加库存卡、后改结存，停在中间时结存还是原样，原来照写、成本少算它那一张。

底线：落盘持锁时看得到它那一行就一个字节不写、重新算；写完以后别人再存的是正常的，不撤我们的单。"""
from __future__ import annotations

import datetime as dt

import pytest
from account_rules_fixture import seed
from companion import shared_write as W
from companion import stock_settle, write_retry
from companion.dbf_writer import ERR_WAITING_LOCK
from test_stock_settle import *  # noqa: F401,F403 — start 等夹具
from test_stock_settle import BOTH, DAY, ITEM, METHODS, OLD, _be, _entry, _line, _put, _rows, _settled, _stocked, _write

WHOLE, CARD_ONLY, BLANK, OTHER_ITEM = "整张存完", "只追加了库存卡", "刚追加空白行", "别的货"


def _card_only(where, day, code=ITEM):
    row = {name: value for name, value in _rows(where, "STCRD", STKCOD=ITEM)[-1].items() if value not in (None, "")}
    if code is None:
        row = {"TRNQTY": 0.0}
    else:
        row.update(DOCNUM="OU9999999", DOCDAT=day, STKCOD=code, XTRNQTY=3.0, TRNQTY=3.0, XTRNVAL=30.0, TRNVAL=30.0)
    seed(where, "STCRD", [row])


def _book(where):
    return [_rows(where, table) for table in ("STCRD", "STMAS", "STLOC", "GLJNL", "GLJNLIT")]


def _meanwhile(monkeypatch, where, what, day):
    """算完、落盘之前别人存一张（只一次）；回那一刻的账。"""
    real, then = stock_settle.settle, []

    def settle(rec):
        out = real(rec)
        if not then:
            then.append(None)
            if what == WHOLE:
                _put(where, "OU", 3, OLD, "", day)
            else:
                _card_only(where, day, {CARD_ONLY: ITEM, BLANK: None, OTHER_ITEM: "ZZ-OTHER"}[what])
            then[0] = _book(where)
        return out

    monkeypatch.setattr(stock_settle, "settle", settle)
    return then


def _ours():
    return _entry("OU", [_line(ITEM, 1, loccod=OLD)], docdate_be=_be(DAY + dt.timedelta(days=1)), loccod=OLD)


@pytest.mark.parametrize("days", [-1, 0, 2])
@pytest.mark.parametrize("what", [WHOLE, CARD_ONLY, BLANK])
@BOTH
@METHODS
def test_a_document_saved_between_our_reading_and_writing_is_seen(start, method, by_place, what, days, monkeypatch):  # noqa: F811
    _stocked(start, method, by_place)
    _put(start, "OU", 2, OLD, "")
    then = _meanwhile(monkeypatch, start, what, DAY + dt.timedelta(days=days))
    res = _write(start, _ours())
    assert not res.ok and res.error_code == ERR_WAITING_LOCK and _book(start) == then[0]   # 一个字节没写
    assert write_retry.number_conflict(res), res.error   # 本机歇一两秒就重新算，不回服务端等半分钟


@METHODS
def test_after_the_other_one_is_done_ours_is_calculated_with_it(start, method, monkeypatch):  # noqa: F811
    _stocked(start, method, True)
    _put(start, "OU", 2, OLD, "")
    _meanwhile(monkeypatch, start, WHOLE, DAY)
    res, _unmarked = write_retry.quick_retry(lambda: _write(start, _ours()), "T1", sleep=lambda _s: None)
    assert res.ok
    _settled(start)


@METHODS
def test_another_item_saved_meanwhile_does_not_hold_ours(start, method, monkeypatch):  # noqa: F811
    _stocked(start, method, True)
    _meanwhile(monkeypatch, start, OTHER_ITEM, DAY)
    assert _write(start, _ours()).ok


@METHODS
def test_the_same_item_saved_right_after_ours_does_not_take_ours_back(start, method, monkeypatch):  # noqa: F811
    _stocked(start, method, True)
    real = W.apply

    def apply(where, ops):
        done = real(where, ops)
        _card_only(start, DAY)
        return done

    monkeypatch.setattr(W, "apply", apply)
    res = _write(start, _ours())
    assert res.ok and [str(row["DOCNUM"]).strip() for row in _rows(start, "STCRD", STKCOD=ITEM)].count(res.docnum) == 1


def test_the_plan_line_is_the_one_the_runner_already_knows(start):  # noqa: F811
    _stocked(start, "A", True)
    rec = W.Recorder(start)
    rec.unique("STCRD", "STKCOD", ITEM, 7, after=False)
    rec.unique("STCRD", "STKCOD", ITEM, 5, after=False)
    assert [(op.since, op.after) for op in rec.ops] == [(5, False)]
    assert W.plan_text(start, rec.ops).startswith("U|STCRD|5|STKCOD=")
