# -*- coding: utf-8 -*-
"""盘盈把负结存补回来之后作废：主档（分仓计价时连同这个仓）的批号回到写前的样子，连「负」标记一起。

盘盈行记的写前批号带负标记（卖超后链头是「-」+ 最近进货那一批）；去掉标记后它恰好等于这一行挂靠的进货批（RDOCNUM），以前被当成
11-28 前旧版 CC 的盘盈行（行上记的是挂靠批、不是写前指针），作废时批号按写入顺序另找、标记丢了。带标记的就是写前指针，原样回写。"""
from __future__ import annotations

import pytest

from test_cost_recalc_samples import CODE, IN, OUT, _do, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
from test_dbf_void import _void


def _chain(book, by_place):   # noqa: F811
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    out = [str(master["MLOTNUM"]).rstrip(), master["MREMBAL"], round(master["MREMVAL"], 2), master["TOTBAL"], round(master["TOTVAL"], 2)]
    if by_place:
        place = _rows(book, "STLOC", STKCOD=CODE)[0]
        out += [str(place["MLOTNUM"]).rstrip(), place["MREMBAL"], round(place["MREMVAL"], 2)]
    return out


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
@pytest.mark.parametrize("doctype", ["TK", "JU"], ids=["盘盈", "调增"])
def test_voiding_an_increase_that_covered_an_oversell_brings_the_mark_back(book, doctype, by_place):   # noqa: F811
    _open_book(book, "A", by_place)
    _do(book, IN, "691201", 5, 500)
    _do(book, OUT, "691205", 8, 0)
    before = _chain(book, by_place)
    assert before[0][:1] == "-", before
    res = _write(book, _entry(doctype, [_line(CODE, 10, unit_cost="200")], docdate_be="691210"))
    assert res.ok, res.error
    gone = _void(book, res.docnum, doctype, [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert _chain(book, by_place) == before
