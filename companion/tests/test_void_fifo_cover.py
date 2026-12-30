# -*- coding: utf-8 -*-
"""先进先出的货先卖超、隔天补上，再作废补的那张：账要和从没写过那张一样（12-30）。

补货那张写进来时，前面卖超的领用按这一批重算成本与凭证（12-26 起，同 Express）；作废时要一起退回。以前从作废的那张往回找，
碰到一张「取的不比当前批剩的多」的领用就停，它的成本与凭证留在被作废的那一批上，总货值变成负的。1.12.49 不重算旧领用，没有这个错。
"""

from __future__ import annotations

import shutil

import pytest

from test_cost_recalc_samples import CODE, _chain, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
from account_rules_fixture import seed
from test_dbf_transfer import _line as _moved_line, _transfer, _write as _move
from test_dbf_void import _void
from test_stock_location import _stloc


def _told(folder, docs):
    """主档与 01 仓的结存、货值、当前批，各张单的成本与凭证金额（单号换成第几张）。"""
    at = {doc: index for index, doc in docs.items()}
    master, place = _rows(folder, "STMAS", STKCOD=CODE)[0], _stloc(folder, CODE, "01")
    out = {"master": [round(master[name] or 0, 2) for name in ("TOTBAL", "TOTVAL", "MREMBAL", "MREMVAL")],
           "place": [round(place[name] or 0, 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")]}
    for row in _rows(folder, "STCRD"):
        if row["DOCNUM"].strip() in at:
            out[at[row["DOCNUM"].strip()]] = (row["XTRNQTY"], round(row["XTRNVAL"], 2))
    for row in _rows(folder, "GLJNLIT"):
        doc = row["VOUCHER"].strip()
        if doc in at and row["AMOUNT"]:
            key = ("voucher", at[doc], row["TRNTYP"])
            out[key] = round(out.get(key, 0) + row["AMOUNT"], 2)
    return out


def _play(folder, steps, skip=None):
    docs = {}
    for index, (doctype, qty, cost, day) in enumerate(steps):
        if index == skip:
            continue
        line = _line(CODE, qty, **({"unit_cost": str(cost)} if doctype == "JU" else {}))
        res = _write(folder, _entry(doctype, [line], docdate_be=f"69120{day}", ref_no=f"S-{index}"))
        assert res.ok, res.error
        assert "cost_not_recalculated" not in (res.notes or {}), res.notes
        docs[index] = res.docnum
    return docs


@pytest.mark.parametrize("by_place", [False, True], ids=["one cost", "cost by warehouse"])
@pytest.mark.parametrize("steps, gone", [
    pytest.param([("OU", 2, 0, 1), ("JU", 4, 6, 2)], 1, id="more than was short"),
    pytest.param([("OU", 2, 0, 1), ("JU", 2, 6, 2)], 1, id="exactly what was short"),
    pytest.param([("OU", 2, 0, 1), ("TK", 4, 0, 2)], 1, id="a count gain"),
    pytest.param([("OU", 5, 0, 1), ("JU", 2, 6, 2), ("JU", 4, 7, 3)], 1, id="the first of two receipts"),
    pytest.param([("OU", 2, 0, 1), ("OU", 1, 0, 1), ("JU", 3, 6, 2), ("JU", 3, 8, 3), ("OU", 2, 0, 4)], 2, id="two issues, one lot"),
    # 后一张旧领用取的是晚的那一批、刚好够：不能停在它这里，更早那张才取过被作废的那一批
    pytest.param([("OU", 3, 0, 1), ("OU", 4, 0, 2), ("JU", 2, 2, 3), ("JU", 5, 3, 4)], 2, id="the later issue took the later lot"),
])
def test_voiding_what_covered_an_oversell_leaves_the_book_as_if_it_was_never_written(book, tmp_path, by_place, steps, gone):   # noqa: F811
    _open_book(book, "F", by_place)
    never = tmp_path / "never" / book.name
    shutil.copytree(book, never)
    docs = _play(book, steps)
    res = _void(book, docs.pop(gone), steps[gone][0], [{"code": CODE, "qty": str(steps[gone][1])}])
    assert res.ok, res.error
    assert "cost_not_recalculated" not in (res.notes or {}), res.notes
    assert _told(book, docs) == _told(never, _play(never, steps, skip=gone))


def test_voiding_the_transfer_that_covered_an_oversell_puts_costs_and_both_warehouses_back(book, tmp_path):   # noqa: F811
    """另一个仓调过来补上的：旧领用的成本、两个仓的结存与货值、总货值都回到没调过。主档上抄的当前批仍是另一个仓那一批，不回到空的
    （1.12.49 起就这样，钱不受影响），所以这里不比主档那三栏。"""
    _open_book(book, "F", True)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    if _stloc(book, CODE, "02") is None:
        seed(book, "STLOC", [{"STKCOD": CODE, "LOCCOD": "02"}])
    _chain(book, CODE, "02", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    held = _write(book, _entry("JU", [_line(CODE, 6, unit_cost="9", loccod="02")], docdate_be="691201", loccod="02"))
    short = _write(book, _entry("OU", [_line(CODE, 2)], docdate_be="691201", ref_no="S-1"))
    assert held.ok and short.ok, (held.error, short.error)
    docs = {0: held.docnum, 1: short.docnum}

    def state():
        told = _told(book, docs)
        told["master"], other = told["master"][:2], _stloc(book, CODE, "02")
        return told, [round(other[name] or 0, 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")]

    before = state()
    moved = _move(book, _transfer([_moved_line(CODE, 4, loccod="02")], docdate_be="691202", loccod="02", to_loccod="01"))
    assert moved.ok, moved.error
    assert state()[0][1] == (2.0, 18.0)   # 旧领用按调来的这一批算
    res = _void(book, moved.docnum, "RL", [{"seq": 1, "code": CODE, "loccod": "02", "to_loccod": "01", "qty": "4"}])
    assert res.ok, res.error
    assert state() == before
