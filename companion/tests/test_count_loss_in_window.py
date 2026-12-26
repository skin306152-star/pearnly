# -*- coding: utf-8 -*-
"""调减落在重算窗口里（平均成本）：照真机 P 组的次序直写——进 10 × 100（12-01）、调减 1（12-07）、领用 2（12-10），再补录
进 10 × 400（12-03）——之后这件存货与 Express 那一步的整本快照逐栏相同（``p/t1``：调减那行 100 → 250，凭证贷存货 / 借对方科目同改）。

样本里那张减少的单行型是 8（调减）。盘点单的盘亏行（行型 ``;``）落在窗口里 Express 怎么改没有样本：不重算、回执提示。"""
from __future__ import annotations

from companion import stock_recost
from test_cost_recalc_samples import CODE, IN, OUT, SAMPLES, _compare, _do, _entry, _line, _open_book, _rows, _write, acct, book  # noqa: F401
from test_stock_location import INVENTORY_ACC


def _until_the_late_receipt(book, doctype):   # noqa: F811
    _open_book(book, "A", False)
    _do(book, IN, "691201", 10, 1000)
    loss = _write(book, _entry(doctype, [_line(CODE, -1)], docdate_be="691207"))
    assert loss.ok, loss.error
    _do(book, OUT, "691210", 2, 0)
    return loss, _do(book, IN, "691203", 10, 4000)


def test_a_decrease_by_adjustment_inside_the_window_follows_the_late_receipt_like_the_sample(book):   # noqa: F811
    loss, res = _until_the_late_receipt(book, "JU")
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    wrong = _compare(book, SAMPLES["p/t1"]["items"]["A2EN1"])
    assert not wrong, wrong
    lines = sorted((str(r["TRNTYP"]).strip(), float(r["AMOUNT"]), str(r["ACCNUM"]).strip() == INVENTORY_ACC)
                   for r in _rows(book, "GLJNLIT", VOUCHER=loss.docnum))
    assert lines == [("0", 250.0, False), ("1", 250.0, True)]


def test_a_count_loss_inside_the_window_has_no_sample_and_is_left_alone(book):   # noqa: F811
    loss, res = _until_the_late_receipt(book, "TK")
    assert [(one["code"], one["why"]) for one in res.notes[stock_recost.NOTE_LEFT]] == [(CODE, stock_recost.WHY_KIND)]
    row = _rows(book, "STCRD", DOCNUM=loss.docnum)[0]
    assert (abs(row["XTRNVAL"]), row["MREMBAL"], row["MREMVAL"]) == (100.0, 10.0, 1000.0)


def test_without_the_replay_the_decrease_keeps_its_old_cost(book, monkeypatch):   # noqa: F811
    """拿掉重算就红：不重算旧行，调减那行还是 100，账不是样本的样子。"""
    from companion import stock_costing
    monkeypatch.setattr(stock_costing.Book, "finish", lambda self, **how: stock_costing.Finish())
    _until_the_late_receipt(book, "JU")
    assert _compare(book, SAMPLES["p/t1"]["items"]["A2EN1"])
