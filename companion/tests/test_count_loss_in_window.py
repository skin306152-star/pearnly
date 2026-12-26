# -*- coding: utf-8 -*-
"""调减落在重算窗口里（平均成本）：照真机 P 组的次序直写——进 10 × 100（12-01）、调减 1（12-07）、领用 2（12-10），再补录
进 10 × 400（12-03）——之后这件存货与 Express 那一步的整本快照逐栏相同（``p/t1``：调减那行 100 → 250，凭证贷存货 / 借对方科目同改）。

样本里那张减少的单是盘点单 TK0000008，那台 Express 把盘亏行记成行型 8（同调减）；我们写的盘点单盘亏行是行型 ``;``，同一条规则。"""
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


def _loss_line(book, docnum):   # noqa: F811
    row = _rows(book, "STCRD", DOCNUM=docnum)[0]
    lines = sorted((str(r["TRNTYP"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=docnum))
    return (abs(row["XTRNVAL"]), row["XUNITPR"], abs(row["TRNVAL"]), row["MREMBAL"], row["MREMVAL"]), lines


def test_the_loss_line_of_a_stock_count_inside_the_window_follows_the_late_receipt(book):   # noqa: F811
    """盘点单的盘亏行（我们照 12-23 原生 TK2400001 记行型 ``;``）：样本 ``p/t1`` 里那张减少的单就是盘点单 TK0000008（那台 Express 记
    行型 8），补录进货后 100 → 250、写前 20 / 5,000，凭证贷存货 / 借销货成本同改。两种行型同一种单、同一条规则：数与样本那一行相同。"""
    want = next(row for row in SAMPLES["p/t1"]["items"]["A2EN1"]["card"] if row["DOCNUM"].startswith("TK"))
    loss, res = _until_the_late_receipt(book, "TK")
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert str(_rows(book, "STCRD", DOCNUM=loss.docnum)[0]["POSOPR"]).strip() == ";"
    line, voucher = _loss_line(book, loss.docnum)
    assert line == (abs(want["XTRNVAL"]), want["XUNITPR"], abs(want["TRNVAL"]), want["MREMBAL"], want["MREMVAL"]) == (250.0, 250.0, 250.0, 20.0, 5000.0)
    assert voucher == [("0", 250.0), ("1", 250.0)]
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (17.0, 4250.0)
    assert loss.docnum in [doc[0] for doc in res.notes[stock_recost.NOTE_DONE]["docs"]]


def test_voiding_the_late_increase_puts_the_loss_line_back(book):   # noqa: F811
    """写完再作废：补录一张调增（12-03，10 × 400）后盘亏行同样成 250；作废它，盘亏行与凭证两边退回 100，总货值回 700。"""
    from test_dbf_stock import COGS_ACC
    from test_dbf_void import _void
    _open_book(book, "A", False)
    _do(book, IN, "691201", 10, 1000)
    loss = _write(book, _entry("TK", [_line(CODE, -1)], docdate_be="691207"))
    assert loss.ok, loss.error
    _do(book, OUT, "691210", 2, 0)
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="400")], docdate_be="691203", account=COGS_ACC))
    assert late.ok, late.error
    assert _loss_line(book, loss.docnum) == ((250.0, 250.0, 250.0, 20.0, 5000.0), [("0", 250.0), ("1", 250.0)])
    gone = _void(book, late.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert _loss_line(book, loss.docnum) == ((100.0, 100.0, 100.0, 10.0, 1000.0), [("0", 100.0), ("1", 100.0)])
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (7.0, 700.0)


def test_without_the_replay_the_decrease_keeps_its_old_cost(book, monkeypatch):   # noqa: F811
    """拿掉重算就红：不重算旧行，调减那行还是 100，账不是样本的样子。"""
    from companion import stock_costing
    monkeypatch.setattr(stock_costing.Book, "finish", lambda self, **how: stock_costing.Finish())
    _until_the_late_receipt(book, "JU")
    assert _compare(book, SAMPLES["p/t1"]["items"]["A2EN1"])
