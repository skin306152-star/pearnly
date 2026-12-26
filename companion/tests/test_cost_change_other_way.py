# -*- coding: utf-8 -*-
"""差额反过来（平均成本、有标准成本）：照真机 Q 组直写。卖超的那几个按标准成本 300 出（比后来的进价 200 贵），进货把负结存
补回来时差额是正的：样本 ``q/u1`` 的 RR0000123 记 VALCHG +300，凭证存货借 2,300、另加一行**贷**销货成本 300；结存 7、货值 1,400。"""
from __future__ import annotations

import dbf

from companion import dbf_schema as S
from companion import stock_recost
from test_cost_recalc_samples import CODE, IN, OUT, SAMPLES, _compare, _do, _open_book, _rows, acct, book  # noqa: F401
from test_stock_location import COGS_ACC, INVENTORY_ACC

STANDARD = 300.0


def _standard(book, value):   # noqa: F811
    table = dbf.Table(str(book / "STMAS.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in S.live_rows(table):
            if (rec.STKCOD or "").strip() == CODE:
                with rec as row:
                    row.STNPR = value
    finally:
        table.close()


def _oversold_at_standard(book):   # noqa: F811
    _open_book(book, "A", False)
    _standard(book, STANDARD)
    _do(book, IN, "691201", 5, 500)
    _do(book, OUT, "691205", 8, 0)
    wrong = _compare(book, SAMPLES["q/u0"]["items"]["A2EN1"])
    assert not wrong, wrong


def test_a_receipt_after_an_oversell_at_a_dearer_standard_cost_credits_the_difference_like_the_sample(book):   # noqa: F811
    _oversold_at_standard(book)
    res = _do(book, IN, "691210", 10, 2000)
    wrong = _compare(book, SAMPLES["q/u1"]["items"]["A2EN1"])
    assert not wrong, f"{wrong} notes={res.notes}"
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["MREMBAL"], row["MREMVAL"], row["VALCHG"]) == (-3.0, -900.0, 300.0)
    lines = sorted((str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]), str(r["DESCRP"]).strip() == stock_recost.COST_CHANGE_TEXT)
                   for r in _rows(book, "GLJNLIT", VOUCHER=res.docnum) if str(r["ACCNUM"]).strip() in (INVENTORY_ACC, COGS_ACC))
    assert lines == sorted([(INVENTORY_ACC, "0", 2300.0, False), (COGS_ACC, "1", 300.0, True)])


def test_a_late_receipt_that_ends_the_oversell_takes_the_credit_off_the_old_receipt_like_the_sample(book):   # noqa: F811
    """样本 ``q/u2``：补录 12-03 进 5 × 160，那天之后不再卖超——领用 1,400 → 1,040，旧进货 RR0000123 的差额 300 → 0，存货借方回 2,000，
    那行贷销货成本的调整行不再算数。"""
    _oversold_at_standard(book)
    old = _do(book, IN, "691210", 10, 2000)
    res = _do(book, IN, "691203", 5, 800)
    wrong = _compare(book, SAMPLES["q/u2"]["items"]["A2EN1"])
    assert not wrong, f"{wrong} notes={res.notes}"
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    live = sorted((str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
                  for r in _rows(book, "GLJNLIT", VOUCHER=old.docnum) if str(r["ACCNUM"]).strip() in (INVENTORY_ACC, COGS_ACC))
    assert live == [(INVENTORY_ACC, "0", 2000.0)]


def test_a_late_issue_that_oversells_gives_the_old_receipt_a_credit_line_like_the_sample(book):   # noqa: F811
    """同样三张单换个次序写（样本 ``q/u3`` 是旧进货重新长出反向差额的样子，整本与 ``q/u1`` 相同）：先进两张货，再补录 12-05 领用 8。
    那天卖超 3 个、按标准成本出；旧进货 RR（12-10）长出差额 +300：存货借 2,300，追加一行贷销货成本 300。"""
    _open_book(book, "A", False)
    _standard(book, STANDARD)
    _do(book, IN, "691201", 5, 500)
    old = _do(book, IN, "691210", 10, 2000)
    res = _do(book, OUT, "691205", 8, 0)
    wrong = _compare(book, SAMPLES["q/u3"]["items"]["A2EN1"])
    assert not wrong, f"{wrong} notes={res.notes}"
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    lines = sorted((str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]), str(r["DESCRP"]).strip() == stock_recost.COST_CHANGE_TEXT)
                   for r in _rows(book, "GLJNLIT", VOUCHER=old.docnum) if str(r["ACCNUM"]).strip() in (INVENTORY_ACC, COGS_ACC))
    assert lines == sorted([(INVENTORY_ACC, "0", 2300.0, False), (COGS_ACC, "1", 300.0, True)])
