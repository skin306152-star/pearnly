# -*- coding: utf-8 -*-
"""一张单里有增有减、几件货同一个科目组：凭证每个科目只记一行净额。补录或作废让其中一行的成本变了，改的是净额那一行——
凭证里的存货净额始终等于这张单在库存卡上的净额（12-26 第三批审查跑出的错账：以前认行不看科目，把对方科目那一行当成存货行，
借 200 应成 50 却写成 350，凭证是平的、存货科目与总货值差 300）。底子用例是第三批的 ``test_review_8d1.py``。"""
from __future__ import annotations

import pytest

from companion import stock_recost
from test_count_loss_in_window import CODE, IN, _do, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
from test_dbf_stock import COGS_ACC, OFFSET_ACC as OTHER
from test_review_8d1 import other
from test_stock_location import INVENTORY_ACC


def _voucher(book, docnum):   # noqa: F811
    return sorted((str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=docnum))


def _stock_in_voucher(book, docnum):   # noqa: F811
    return round(sum(amount if side == "0" else -amount for account, side, amount in _voucher(book, docnum) if account == INVENTORY_ACC), 2)


def _stock_on_card(book, docnum):   # noqa: F811
    return round(sum(float(r["XTRNVAL"]) for r in _rows(book, "STCRD", DOCNUM=docnum)), 2)


def _mixed(book, account, gain):   # noqa: F811
    _open_book(book, "A", False)
    other(book)
    _do(book, IN, "691201", 10, 1000)
    res = _write(book, _entry("JU", [_line("ZZ02", 1, unit_cost=str(gain)), _line(CODE, -1)], docdate_be="691207", account=account))
    assert res.ok, res.error
    return res


@pytest.mark.parametrize("account", [COGS_ACC, OTHER], ids=["对成本科目", "对别的科目"])
@pytest.mark.parametrize("gain", [300, 50], ids=["净额在借方", "净额在贷方"])
def test_the_net_stock_line_of_a_mixed_adjustment_follows_a_late_receipt(book, account, gain):   # noqa: F811
    doc = _mixed(book, account, gain)
    assert _stock_in_voucher(book, doc.docnum) == _stock_on_card(book, doc.docnum) == gain - 100
    late = _do(book, IN, "691203", 10, 4000)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert _stock_in_voucher(book, doc.docnum) == _stock_on_card(book, doc.docnum) == gain - 250
    lines = _voucher(book, doc.docnum)
    assert round(sum(amount if side == "0" else -amount for _a, side, amount in lines), 2) == 0 and all(amount > 0 for *_x, amount in lines)


@pytest.mark.usefixtures("as_recorded")   # 各写路自己记的（整件算不了时）；整件重算会照科目净额改，见 test_stock_settle
@pytest.mark.parametrize("gain,why", [(200, "净额要从借方翻到贷方")])
def test_a_mixed_adjustment_whose_net_line_cannot_be_rewritten_is_left_alone_and_said(book, gain, why):   # noqa: F811
    """没有 Express 样本的一种：不重算、回执提示，旧行与旧凭证一分不动（绝不写错）。"""
    doc = _mixed(book, COGS_ACC, gain)
    before = _voucher(book, doc.docnum)
    late = _do(book, IN, "691203", 10, 4000)
    assert [one["why"] for one in late.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_VOUCHER], why
    assert _voucher(book, doc.docnum) == before
    assert _stock_in_voucher(book, doc.docnum) == _stock_on_card(book, doc.docnum) == gain - 100


@pytest.mark.parametrize("settled", [True, False], ids=["whole", "as recorded"])
def test_a_mixed_adjustment_that_came_to_nothing_gets_a_voucher_when_it_no_longer_does(book, settled, request):   # noqa: F811
    """净额原来每个科目都刚好 0、本来就没有凭证：补录以后又有了，照新的净额补一张，不当成人删的。"""
    if not settled:
        request.getfixturevalue("as_recorded")
    doc = _mixed(book, COGS_ACC, 100)
    assert not _voucher(book, doc.docnum)
    late = _do(book, IN, "691203", 10, 4000)
    assert stock_recost.NOTE_LEFT not in (late.notes or {})
    assert _stock_in_voucher(book, doc.docnum) == _stock_on_card(book, doc.docnum) == 100 - 250


def test_voiding_the_late_document_puts_the_net_line_back(book):   # noqa: F811
    """作废路径走同一个认行：补录一张调增（12-03，10 × 400）后净额行 200 → 50；作废它，回到 200。"""
    from test_dbf_void import _void
    doc = _mixed(book, OTHER, 300)
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="400")], docdate_be="691203", account=COGS_ACC))
    assert late.ok, late.error
    assert _stock_in_voucher(book, doc.docnum) == _stock_on_card(book, doc.docnum) == 50.0
    gone = _void(book, late.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert _stock_in_voucher(book, doc.docnum) == _stock_on_card(book, doc.docnum) == 200.0
