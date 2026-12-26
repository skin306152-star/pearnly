"""真机样本 JY（12-26，TEST2，1226/device-line-2c/a1/JY）：先赊销后进货（先进先出、平均成本）、平均成本先补一部分再刚好归零。照次序直写，逐栏对。"""
import pytest
from test_cost_recalc_samples import CODE, _open_book, _lot
from test_dbf_stock import COGS_ACC, book  # noqa: F401
from test_stock_location import INVENTORY_ACC, _buy, _item, _purchase, _rows, _sale, _sell, _stloc, acct  # noqa: F401
from test_dbf_stock import _entry, _line, _write
CHANGE = "ปรับต้นทุนโดยโปรแกรม"


def _in(b, day, q, a): r = _buy(b, _purchase([_item(CODE, q, a, "stock_item")], docdate=day, ref_no="P" + day)); assert r.ok, r.error; return r.docnum
def _so(b, day, q): r = _sell(b, _sale([_item(CODE, q, 500.0 * q, "stock_sale")], docdate=day, ref_no="S" + day)); assert r.ok, r.error; return r.docnum
def _card(b, d): r = _rows(b, "STCRD", DOCNUM=d)[0]; return r["XTRNVAL"], r["MREMBAL"], r["MREMVAL"], r["VALCHG"] or 0.0
def _cost(b, d): return [(str(r["SEQIT"]).strip(), {INVENTORY_ACC: "存货", COGS_ACC: "成本"}[str(r["ACCNUM"]).strip()], str(r["TRNTYP"]).strip(), float(r["AMOUNT"]), str(r["DESCRP"]).strip() == CHANGE) for r in _rows(b, "GLJNLIT", VOUCHER=d) if str(r["ACCNUM"]).strip() in (INVENTORY_ACC, COGS_ACC)]
def _master(b): m = _rows(b, "STMAS", STKCOD=CODE)[0]; return m["TOTBAL"], m["TOTVAL"], m["MREMBAL"], m["MREMVAL"]


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
def test_fifo_sold_first(book, by_place):
    _open_book(book, "F", by_place); s = _so(book, "691205", 8); assert _card(book, s)[0] == 0 and not _cost(book, s)
    head = [str(r["DESCRP"]).strip() for r in _rows(book, "GLJNLIT", VOUCHER=s)]; p = _in(book, "691210", 10, 2000.0)
    assert _card(book, s) == (1600.0, 10.0, 2000.0, 0.0) and _card(book, p) == (2000.0, 2.0, 400.0, 0.0)
    assert _cost(book, s) == [("8", "成本", "0", 1600.0, False), ("9", "存货", "1", 1600.0, False)] and _cost(book, p) == [("0", "存货", "0", 2000.0, False)]
    rows = _rows(book, "GLJNLIT", VOUCHER=s); assert [str(r["DESCRP"]).strip() for r in rows[:len(head)]] == head and {str(r["DESCRP"]).strip() for r in rows[len(head):]} <= set(head)
    lot = _rows(book, "STCRD", DOCNUM=p)[0]; assert str(lot["MLOTNUM"]).strip() == _lot(lot).strip() == str(_rows(book, "STCRD", DOCNUM=s)[0]["MLOTNUM"]).strip()
    assert _master(book) == (2.0, 400.0, 2.0, 400.0); assert _card(book, _so(book, "691212", 1))[0] == 200.0 and _master(book) == (1.0, 200.0, 1.0, 200.0)


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
def test_average_sold_first(book, by_place):
    _open_book(book, "A", by_place); s = _so(book, "691205", 8); p = _in(book, "691210", 10, 2000.0)
    assert _card(book, s)[0] == 0 and not _cost(book, s) and _card(book, p) == (2000.0, -8.0, 0.0, -1600.0)
    assert _cost(book, p) == [("0", "存货", "0", 400.0, False), ("1", "成本", "0", 1600.0, True)] and _master(book) == (2.0, 400.0, 2.0, 400.0)
    assert str(_rows(book, "STCRD", DOCNUM=p)[0]["MLOTNUM"]).strip() == "-/F"; assert _card(book, _so(book, "691212", 1))[0] == 200.0


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
def test_average_part_then_exactly(book, by_place):
    _open_book(book, "A", by_place); _in(book, "691201", 5, 500.0); r = _write(book, _entry("OU", [_line(CODE, 8)], docdate_be="691205")); assert r.ok
    a = _in(book, "691210", 2, 400.0); assert _card(book, a) == (400.0, -3.0, 0.0, 0.0) and _master(book) == (-1.0, 400.0, -1.0, 400.0)
    b = _in(book, "691211", 1, 200.0); assert _card(book, b) == (200.0, -1.0, 400.0, -600.0)
    assert _cost(book, b) == [("0", "存货", "1", 400.0, False), ("1", "成本", "0", 600.0, True)] and _master(book) == (0.0, 0.0, 0.0, 0.0)
