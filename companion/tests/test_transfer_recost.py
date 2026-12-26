# -*- coding: utf-8 -*-
"""补录的调拨，后面的旧行跟着重算（先进先出、分仓计价）：照真机第 6 组的次序直写——01 仓进 10 × 99.80（12-01）、02 仓进
10 × 199.80（12-01）、01 仓再进 10 × 399.80（12-03）、两仓各出 3（12-05）、01 仓出 6、02 仓出 7（12-06），再补录 12-04 调拨
01 → 02 共 5 件——之后两个仓的库存卡、各仓结存与批次链、总货值都与 Express 那一步的整本快照相同（``g6/w2``）：调拨按 01 仓第一批
99.80 带走 499，01 仓 12-06 的出库 598.80 → 1,798.80；调入的 5 件排在 02 仓原来那一批之后，02 仓旧单不变。"""
from __future__ import annotations

from decimal import Decimal

import pytest

from account_rules_fixture import seed
from companion import stock_chain, stock_recost
from test_cost_recalc_samples import CODE, SAMPLES, _buy, _chain, _entry, _item, _line, _open_book, _purchase, _rows, _write, acct, book   # noqa: F401
from test_dbf_transfer import _line as _moved_line, _transfer, _write as _move
from test_stock_location import _stloc

W1, W2 = SAMPLES["g6/w1"]["items"], SAMPLES["g6/w2"]["items"]


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _book(book):   # noqa: F811
    _open_book(book, "F", True)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    if _stloc(book, CODE, "02") is None:
        seed(book, "STLOC", [{"STKCOD": CODE, "LOCCOD": "02"}])
    _chain(book, CODE, "02", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    for day, loc, amount in (("691201", "01", 998.0), ("691201", "02", 1998.0), ("691203", "01", 3998.0)):
        res = _buy(book, _purchase([_item(CODE, 10, amount, "stock_item", loccod=loc)], docdate=day, ref_no=f"0{day}{loc}"))
        assert res.ok, res.error
    for day, loc, qty in (("691205", "01", 3), ("691205", "02", 3), ("691206", "01", 6), ("691206", "02", 7)):
        res = _write(book, _entry("OU", [_line(CODE, qty, loccod=loc)], docdate_be=day, loccod=loc))
        assert res.ok, res.error


def _wrong(book, loc, snap=None):   # noqa: F811
    """这个仓的库存卡、结存与批次链与样本不同的地方（行按日期、行型、数量对；批号里的单号换成各自的）。"""
    snap = snap or W2
    item = snap[f"A2FF1@{loc}"]
    key = lambda row: (row["DOCDAT"] if isinstance(row["DOCDAT"], str) else f"{row['DOCDAT']:%Y%m%d}", str(row["POSOPR"]).strip(), abs(float(row["XTRNQTY"])))  # noqa: E731
    lot = lambda row: f"{key(row)[0]}{key(row)[1]}{str(row['DOCNUM']).strip():<12}{str(row['SEQNUM']).strip():>3}"  # noqa: E731
    ours = {key(row): row for row in _rows(book, "STCRD", STKCOD=CODE) if str(row["LOCCOD"]).strip() == loc}
    theirs = {key(row): row for row in item["card"]}
    assert set(ours) == set(theirs), (sorted(ours), sorted(theirs))
    names = {}   # 样本的批号 → 我们的（两个仓的行分开对：日期、行型、数量在两个仓里会重）
    for place_name, other in snap.items():
        mine = {key(row): row for row in _rows(book, "STCRD", STKCOD=CODE) if str(row["LOCCOD"]).strip() == place_name[-2:]}
        for row in other["card"]:
            names[lot(row)] = lot(mine[key(row)])

    def head(raw):
        raw = str(raw or "").rstrip()
        if not raw or raw == "B/F":
            return raw
        plain, marked = stock_chain.unmark(raw)
        return ("-" + names[plain][1:]) if marked else names[plain]

    out = []
    for k, want in theirs.items():
        got = ours[k]
        for name in ("XTRNVAL", "MREMBAL", "MREMVAL", "LOTBAL", "LOTVAL"):
            if abs(abs(_d(got[name])) - abs(_d(want[name]))) > Decimal("0.005"):
                out.append((k, name, got[name], want[name]))
        if str(got["MLOTNUM"] or "").rstrip() != head(want["MLOTNUM"]):
            out.append((k, "MLOTNUM", got["MLOTNUM"], head(want["MLOTNUM"])))
    place = _stloc(book, CODE, loc)
    his = next(row for row in item["loc"] if row["LOCCOD"] == loc)
    for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL"):
        if abs(_d(place[name]) - _d(his[name])) > Decimal("0.005"):
            out.append(("STLOC", loc, name, place[name], his[name]))
    if str(place["MLOTNUM"] or "").rstrip() != head(his["MLOTNUM"]):
        out.append(("STLOC", loc, "MLOTNUM", place["MLOTNUM"], head(his["MLOTNUM"])))
    return out


def test_a_back_dated_transfer_leaves_both_warehouses_as_express_left_them(book):   # noqa: F811
    _book(book)
    res = _move(book, _transfer([_moved_line(CODE, 5)], docdate_be="691204"))
    assert res.ok, res.error
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert _wrong(book, "01") == []
    assert _wrong(book, "02") == []
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (11.0, 2897.8)
    assert [doc[:1] + [round(doc[1], 2), round(doc[2], 2)] for doc in res.notes[stock_recost.NOTE_DONE]["docs"]][0][1:] == [598.8, 1798.8]


def test_voiding_the_back_dated_transfer_puts_both_warehouses_back(book):   # noqa: F811
    """写完再作废：作废补录的那张调拨，两个仓回到补录之前的样子（样本 ``g6/w1``），01 仓 12-06 的出库退回 598.80。"""
    from test_dbf_void import _void
    _book(book)
    assert _wrong(book, "01", W1) == [] and _wrong(book, "02", W1) == []
    res = _move(book, _transfer([_moved_line(CODE, 5)], docdate_be="691204"))
    assert res.ok, res.error
    gone = _void(book, res.docnum, "RL", [{"seq": 1, "code": CODE, "loccod": "01", "to_loccod": "02", "qty": "5"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert _wrong(book, "01", W1) == []
    assert _wrong(book, "02", W1) == []
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (11.0, 4097.8)
