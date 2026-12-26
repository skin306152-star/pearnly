"""审 95b73fe59 的边角（cc-b3-integ-5）。只看事实：凭证借贷平、没有负数金额、总账存货 = 总货值、金额都到分。"""
import pytest
from account_rules_fixture import isinfo
from test_oversold_receipt import _book, _in, _out, _journal, _worth, acct  # noqa: F401
from test_stock_location import _rows, _append, _buy, _item, _purchase, _stloc
from test_dbf_stock import _set_row


def _sound(book, voucher):
    rows = _journal(book, voucher); print("@@凭证", rows, "| 三处货值", _worth(book))
    assert all(a > 0 for *_x, a in rows), rows
    assert round(sum(a if s == "0" else -a for _q, _c, s, a in rows), 2) == 0
    assert all(abs(a * 100 - round(a * 100)) < 1e-9 for *_x, a in rows), rows
    (total, months, ledger), (_bal, chain) = _worth(book)
    assert total == months == ledger == chain


@pytest.fixture(params=[False, True], ids=["不分仓", "分仓"])
def book(request, acct):  # noqa: F811
    b = _book(acct, "A")
    isinfo(b, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y", LOC_COST="Y" if request.param else "N")
    return b


def test_part_then_exactly(book):
    _in(book, "691201", 5, 100, "A"); _out(book, "691205", 8, "I1")
    _sound(book, _in(book, "691210", 2, 200, "B")); _sound(book, _in(book, "691211", 1, 200, "C"))


def test_part_then_more(book):
    _in(book, "691201", 5, 100, "A"); _out(book, "691205", 8, "I1")
    _in(book, "691210", 2, 200, "B"); _sound(book, _in(book, "691211", 10, 200, "C"))


def test_odd_price(book):
    _in(book, "691201", 3, 33.33, "A"); _out(book, "691205", 7, "I1"); _sound(book, _in(book, "691210", 9, 11.1111, "B"))


def test_float_tail(book):
    _in(book, "691201", 5, 100, "A"); _out(book, "691205", 8, "I1")
    _set_row(book, "STMAS", "STKCOD", "OV1", MREMVAL=0.004999)
    rows = _journal(book, _in(book, "691210", 10, 200, "B")); print("@@", rows); assert all(abs(a * 100 - round(a * 100)) < 1e-9 for *_x, a in rows)


def test_same_item_two_lines(book):
    _in(book, "691201", 5, 100, "A"); _out(book, "691205", 8, "I1")
    r = _buy(book, _purchase([_item("OV1", 2, 400.0, "stock_item"), _item("OV1", 10, 2000.0, "stock_item")], docdate="691210", ref_no="B")); assert r.ok, r.error
    _sound(book, r.docnum)


def test_late_receipt_into_a_book_now_negative(book):
    _in(book, "691201", 5, 100, "A"); _out(book, "691205", 8, "I1"); v = _in(book, "691203", 5, 160, "LATE"); print("@@ 补录行", {k: _rows(book, "STCRD", DOCNUM=v)[0].get(k) for k in ("MREMBAL", "MREMVAL", "VALCHG")}); _sound(book, v)
