# -*- coding: utf-8 -*-
"""库存成本照 Express 自己写的记录定的几条规则（12-30）。

依据是真账副本逐行重算与手录快照的前后对照：全量在本机跑 ``scripts/express-native-cost.py``（发版关卡 native-cost），真账进不了公开仓库；
这里把每条规则用最小的数写成用例，改坏一条就红。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal as D

import dbf
import pytest

from companion import dbf_schema as S
from companion import stock_chain, stock_recost, stock_replay
from companion.stock_chain import AVERAGE, FIFO, Chain, Lot
from account_rules_fixture import cost_method, isinfo, seed
from test_dbf_stock import _chain, _entry, _line, _set_master, _set_row, _write
from test_dbf_void import _void
from test_stock_location import _buy, _item, _purchase, _rows, _stloc, acct  # noqa: F401
from test_void_puts_everything_back import DAY, ITEM, NEW, OLD, _be, _changed, _cost, _look, _put, _put_old, _take_back, _worn, book, start  # noqa: F401

HEAD = stock_chain.lot_id(dt.date(2026, 3, 2), "0", "RR0000002", "  1")


def _raw(**fields) -> dict:
    return {"DOCDAT": dt.date(2026, 3, 2), "POSOPR": "0", "DOCNUM": "RR0000002", "SEQNUM": "  1", "XTRNQTY": 0, "XTRNVAL": 0, "LOTBAL": 0, "LOTVAL": 0,
            "LUNITPR": 0, **fields}


# ── 平均成本：进货补回负结存 ──

def test_goods_that_make_up_a_shortage_are_revalued_at_their_own_price_not_the_lot_price_express_rewrote():
    """欠 4 个，进 10 个共 123.45：剩 6 个按这一行自己的单价 12.345 重定，差额 -49.38。Express 随后把这一行的 LUNITPR 改成「剩下的货值 / 整批数量」
    7.407；重走旧行时拿它当单价，算出来是 -79.01，整条链就接不上、不重算（真账副本里一百多行都这样，数是编的）。"""
    move = stock_recost._move(_raw(XTRNQTY=10, XTRNVAL=123.45, LOTBAL=10, LOTVAL=74.07, LUNITPR=7.407), AVERAGE, 3, 1)
    (seen,), after, _lots = stock_replay.walk([move], Chain("B/F", D(-4), D(0), True), method=AVERAGE, digits=3)
    assert (seen.change, after.bal, after.val) == (D("-49.38"), D(6), D("74.07"))


def test_the_first_in_first_out_lot_keeps_the_price_recorded_on_it():
    move = stock_recost._move(_raw(XTRNQTY=3, XTRNVAL=10, LOTBAL=3, LOTVAL=10, LUNITPR=3.334), FIFO, 3, 1)
    assert move.price == D("3.334")


@pytest.mark.parametrize("owed, qty, value, change", [("-5", "8", "9.88", "-6.18"), ("-7", "10", "12.35", "-8.65")])
def test_half_a_cent_is_rounded_on_the_difference_not_on_what_is_left(owed, qty, value, change):
    """3 × 1.235 = 3.705：舍在剩下的货值上是 3.71、差额 -6.17；Express 舍差额，记 -6.18（真账副本里三十多行只有这样对得上，数是编的）。"""
    after, _lots = stock_chain.put(Chain("B/F", D(owed), D(0), True), D(qty), D(value), HEAD, method=AVERAGE, digits=3)
    assert after.val - D(value) == D(change)


# ── 只减金额的行 ──

def test_a_supplier_credit_without_goods_comes_off_the_average_chain_when_old_rows_are_costed_again():
    """退供应商只退钱、不退货：10 个 100 元减 25 以后，卖 1 个是 7.50，不是 10。补录那条路早有这条规则，重走旧行漏了。"""
    credit = stock_recost._move(_raw(POSOPR="7", DOCNUM="GR0000003", XTRNVAL=25), AVERAGE, 3, 1)
    sale = stock_recost._move(_raw(POSOPR="9", DOCNUM="HS0000001", XTRNQTY=1), AVERAGE, 3, 2)
    seen, after, _lots = stock_replay.walk([credit, sale], Chain(HEAD, D(10), D(100)), method=AVERAGE, digits=3)
    assert (seen[1].before.val, seen[1].cost) == (D(75), D("7.50"))
    assert (after.bal, after.val) == (D(9), D("67.50"))


def test_goods_that_came_in_without_a_quantity_do_not_come_off_the_chain():
    receipt = stock_recost._move(_raw(XTRNVAL=50), AVERAGE, 3, 1)
    _seen, after, _lots = stock_replay.walk([receipt], Chain(HEAD, D(4), D(100)), method=AVERAGE, digits=3)
    assert after.val == D(100)


# ── 批号里的行号 ──

@pytest.mark.parametrize("seqnum, tail", [("  1", "  1"), (1, "  1"), ("1", "  1"), (" 10", " 10"), ("10 ", "10"), ("9  ", "9")])
def test_a_lot_number_keeps_the_line_number_the_way_the_stock_card_has_it(seqnum, tail):
    """库存卡的行号栏多数靠右，客户账套里也有靠左写的调整单；后面各行的批次栏照原样抄它（读出来不带尾部空格）。"""
    assert stock_chain.lot_id(dt.date(2024, 2, 3), "1", "JU000000002", seqnum) == "202402031JU000000002 " + tail


def test_the_lot_in_use_is_found_whichever_way_its_line_number_is_written(start):  # noqa: F811
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    _put(start, "JU", 3, NEW, "10")
    head = _stloc(start, ITEM, NEW)["MLOTNUM"].rstrip()
    left = head[:21] + head[21:].strip()
    found, _later = stock_chain.fifo_cards(start, {(ITEM, NEW): Chain(left, D(1), D(10))})[ITEM, NEW]
    assert left != head and found.price == D(10)


# ── 没批号的仓：当天已有行 ──

def _native_row_that_day(where, bal, val):
    """没批号的仓当天已有一行 Express 自己写的减少行，行上记着写前结存与批号（12-29 真机 S10 乙的样子：先前不分仓计价，后来才勾上）。"""
    _worn(where)
    _chain(where, ITEM, OLD, LOCBAL=15.0, LOCVAL=1000.0, BEGBAL=10.0, BEGVAL=1000.0)
    seed(where, "STCRD", [{"STKCOD": ITEM, "LOCCOD": OLD, "DOCNUM": "RR0000112", "SEQNUM": "  1", "DOCDAT": DAY - dt.timedelta(days=2), "POSOPR": "0",
                           "XTRNQTY": 15.0, "XUNITPR": 125.0, "XTRNVAL": 1875.0, "LOTBAL": 15.0, "LOTVAL": 1875.0, "LUNITPR": 125.0}])
    docnum = _put(where, "JU", -2, OLD, "", DAY)
    cards = dbf.Table(str(where / "STCRD.DBF"), codepage=S.CODEPAGE)
    cards.open(dbf.READ_WRITE)
    try:
        for row in S.live_rows(cards):
            if (row.DOCNUM or "").strip() == docnum:
                with row as one:
                    one.MREMBAL, one.MREMVAL, one.XTRNVAL = bal, val, -250.0 if val else 0.0
                    one.MLOTNUM = stock_chain.lot_id(DAY - dt.timedelta(days=2), "0", "RR0000112", "  1") if bal else "B/F"
    finally:
        cards.close()
    _chain(where, ITEM, OLD, MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCBAL=15.0, LOCVAL=1000.0)


@pytest.mark.parametrize("recorded, days, cost", [((13.0, 1625.0), 0, 125.0), ((13.0, 1625.0), 1, 100.0), ((0.0, 0.0), 0, 100.0)],
                         ids=["same day goes on from the row", "next day starts from the year opening", "a row that recorded nothing is not a start"])
def test_a_warehouse_without_a_lot_number_goes_on_from_the_rows_of_that_day(start, recorded, days, cost):  # noqa: F811
    """S10 乙：当天的行记着 13 个 1,625，同一天领 1 个成本 125；S10 甲：隔一天，从年初结存起。行上记成 0 的是旧版 CC 写的，照旧从年初起。"""
    _native_row_that_day(start, *recorded)
    assert _cost(start, _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=days))) == cost


def test_rows_of_that_day_that_recorded_another_warehouses_lot_are_not_a_start():
    """当天那行抄的批在这个仓的卡上查不到（别的仓的，或别的仓往年的）：不接。"""
    now = Chain("B/F", D(10), D(1000), held=D(15), derived=True)
    row = stock_chain.DayRow(ITEM, OLD, ("8", "JU0000001", 1), HEAD, D(13), D(1625), D(-2), D(250))

    class Cards:
        has_lot = staticmethod(lambda *_a: False)
    kept = stock_chain.joined(None, (ITEM, OLD), now, [row], DAY, method=AVERAGE, digits=2, standard=D(0), cards=Cards)
    assert kept is now


def test_lots_waiting_behind_are_still_taken_in_order():
    cost, after, lots = stock_chain.take(Chain(HEAD, D(1), D(10), price=D(10)), D(2), method=FIFO, digits=2, lots=[Lot(HEAD + "x", D(4), D(80), D(20))])
    assert (cost, after.bal, after.val, lots) == (D(30), D(3), D(60), [])


# ── 一张单里同一件货有加有减 ──

@pytest.mark.parametrize("by_place", ["Y", "N"], ids=["places", "whole"])
@pytest.mark.parametrize("method, cost, left", [("F", 10.0, (1.0, 10.0)), ("A", 10.0, (1.0, 10.0))])
def test_a_document_that_takes_and_adds_the_same_goods_counts_what_it_adds_first(start, method, cost, left, by_place):  # noqa: F811
    """空仓，一张调整单第 1 行减 1、第 2 行加 2 @10：Express 重算时加的在前，减的那 1 个成本 10，剩 1 个 10。原来先减，成本记 0、先进先出的批还剩 2 个。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST=by_place)
    cost_method(start, method)
    _set_master(start, MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0)
    _chain(start, ITEM, OLD, LOCBAL=0.0, LOCVAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    res = _write(start, _entry("JU", [_line(ITEM, -1, loccod=OLD), _line(ITEM, 2, loccod=OLD, unit_cost="10")], loccod=OLD))
    assert res.ok, res.error
    rows = _rows(start, "STCRD", DOCNUM=res.docnum)
    assert [(str(row["SEQNUM"]).strip(), row["XTRNQTY"], abs(row["XTRNVAL"])) for row in rows] == [("1", -1.0, cost), ("2", 2.0, 20.0)]
    kept = _stloc(start, ITEM, OLD) if by_place == "Y" else _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (kept["MREMBAL"], kept["MREMVAL"]) == left


def test_a_backdated_issue_taken_back_from_an_oversold_warehouse_gives_the_lot_nothing(start):  # noqa: F811
    """分仓、先进先出、没批号的仓年初 5 个，已经领了 8 个；补录一张领 1 个再作废：链回到 0、还欠着，不多出 1 个（12-30 随机对照，12-29 改坏的）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    _put(start, "JU", -8, OLD, "", DAY)
    late = _put(start, "JU", -1, OLD, "", DAY - dt.timedelta(days=2))
    _put(start, "JU", -48, OLD, "", DAY + dt.timedelta(days=30))
    _take_back(start, late, "JU", -1, OLD)
    place = _stloc(start, ITEM, OLD)
    assert (place["MREMBAL"], str(place["MLOTNUM"]).strip()) == (0.0, "-/F")


# ── 12-30 独立审查带出的 ──

def test_a_fifo_document_that_only_made_the_shortage_deeper_is_still_on_the_chain(start):  # noqa: F811
    """先进先出、年初 5 个：领 2，补录更早的盘亏 4，再领 1（欠 2）。作废中间那张领 2：后一张的成本回到 10，仓里与主档都是 0，不剩 10 元。
    以前把「欠着、链停在 0」当成了「链从补录那张起、正好出完」，以为领 2 没动过链。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    _chain(start, ITEM, OLD, LOCBAL=5.0, LOCVAL=50.0, BEGBAL=5.0, BEGVAL=50.0)
    first = _put(start, "OU", 2, OLD, "", DAY + dt.timedelta(days=1))
    _put(start, "TK", -4, OLD, "", DAY)
    last = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=2))
    _take_back(start, first, "OU", 2, OLD)
    place, master = _stloc(start, ITEM, OLD), _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (_cost(start, last), place["LOCBAL"], place["LOCVAL"], master["TOTVAL"]) == (10.0, 0.0, 0.0, 0.0)
    assert str(place["MLOTNUM"]).strip() == "B/F", "正好出完、不欠货，不带「负」标记"


@pytest.mark.parametrize("kind, qty, loc", [("OU", 3, OLD), ("JU", -3, OLD), ("RL", 3, (OLD, NEW))])
def test_every_kind_goes_on_from_the_rows_of_that_day_and_a_void_puts_them_back(start, kind, qty, loc):  # noqa: F811
    """当天已有一张盘亏（记着 13 / 1,625），同一天领、调减、调出 3 个成本都是 375；作废后别的单、链与货值都回到写之前。调拨以前没接上，成本记 0，
    还把当天那张旧单改成了 0。"""
    _native_row_that_day(start, 13.0, 1625.0)
    before = _look(start)
    docnum = _put(start, kind, qty, loc, "", DAY)
    assert _cost(start, docnum) == 375.0
    _take_back(start, docnum, kind, qty, loc)
    left = {key: {name: pair for name, pair in change.items() if name not in ("MREMBAL", "MREMVAL", "MLOTNUM")} if isinstance(change, dict) else change
            for key, change in _changed(before, _look(start, docnum)).items()}
    assert not {key: change for key, change in left.items() if change}, "链起来以后留着是 Express 的写法（S10），其余都要一样"


def test_rows_of_later_days_are_walked_too(start):  # noqa: F811
    """当天的行之后还有别的日子的单：链要走到最后，不然作废以后链上的货值归零、再领成本是 0。"""
    _native_row_that_day(start, 13.0, 1625.0)
    before = {name: _stloc(start, ITEM, OLD)[name] for name in ("LOCBAL", "LOCVAL")}
    docnum = _put(start, "OU", 1, OLD, "", DAY)
    later = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=2))
    middle = _put(start, "OU", 2, OLD, "", DAY)
    assert (_cost(start, later), _stloc(start, ITEM, OLD)["MREMBAL"]) == (125.0, 13.0 - 2 - 1 - 2 - 1)
    for one, qty in ((middle, 2), (docnum, 1), (later, 1)):
        _take_back(start, one, "OU", qty, OLD)
    assert {name: _stloc(start, ITEM, OLD)[name] for name in before} == before
    assert _cost(start, _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=3))) == 125.0


@pytest.mark.parametrize("kind, qty, loc", [("OU", 3, OLD), ("RL", 3, (OLD, NEW)), ("TK", -3, OLD)])
@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
def test_an_older_document_recosted_by_a_newer_one_does_not_give_its_value_back_twice(start, monkeypatch, kind, qty, loc, method):  # noqa: F811
    """旧版领 2（没记进 LOCVAL），换版后同一天再写一张又作废，把旧行重算成「链刚起」的样子；再作废旧单，仓货值仍是年初的，不多退 20。"""
    _worn(start)
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, method)
    older = _put_old(start, monkeypatch, "OU", 2, OLD, "")
    newer = _put(start, kind, qty, loc, "", DAY)
    _take_back(start, newer, kind, qty, loc)
    _take_back(start, older, "OU", 2, OLD)
    place, master = _stloc(start, ITEM, OLD), _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (place["LOCBAL"], round(place["LOCVAL"], 2), round(master["TOTVAL"], 2)) == (50.0, 500.0, 500.0)


# ── D-269：前面插单、作废，盘点的差数跟着变 ──

def _counted(where, method, by_place):
    """进 10 个 @12，几天后盘点实盘 8（盘亏 2）→ 盘点单号。"""
    isinfo(where, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y" if by_place else "N")
    cost_method(where, method)
    day = DAY - dt.timedelta(days=9)
    state = {"MLOTNUM": stock_chain.lot_id(day, "0", "RR0000050", "1  "), "MREMBAL": 10.0, "MREMVAL": 120.0}
    seed(where, "STCRD", [{"STKCOD": ITEM, "LOCCOD": OLD, "DOCNUM": "RR0000050", "SEQNUM": "  1", "DOCDAT": day, "POSOPR": "0", "XTRNQTY": 10.0,
                           "XUNITPR": 12.0, "XTRNVAL": 120.0, "LOTBAL": 10.0, "LOTVAL": 120.0, "LUNITPR": 12.0, "MREMBAL": 0.0, "MREMVAL": 0.0, "MLOTNUM": "B/F"}])
    _set_master(where, TOTBAL=10.0, TOTVAL=120.0, **state)
    _chain(where, ITEM, OLD, LOCBAL=10.0, LOCVAL=120.0, BEGBAL=0.0, BEGVAL=0.0, **(state if by_place else {}))
    return _put(where, "TK", -2, OLD, "", DAY)


@pytest.mark.parametrize("by_place", [True, False], ids=["places", "whole"])
@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
@pytest.mark.parametrize("days", [0, 1], ids=["same day", "a day before"])
@pytest.mark.parametrize("qty, left", [(1, -1.0), (2, 0.0), (3, 1.0)], ids=["less missing", "nothing missing", "more than expected"])
def test_a_count_still_leaves_what_was_counted_when_a_document_comes_in_before_it(start, method, by_place, days, qty, left):  # noqa: F811
    """实盘 8 个：盘点前补一张领用，差数从 −2 变成 −1 / 0 / +1，仓里仍是 8 个；作废领用，全部回到补之前（12-30 真机 E1–E9）。"""
    count = _counted(start, method, by_place)
    before = _look(start)
    issue = _put(start, "OU", qty, OLD, "", DAY - dt.timedelta(days=days))
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    place, master = _stloc(start, ITEM, OLD), _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (row["XTRNQTY"], row["TRNQTY"], str(row["POSOPR"]).strip()) == (left, left, ";" if left < 0 else ":")
    assert (place["LOCBAL"], master["TOTBAL"]) == (8.0, 8.0)
    entries = {(str(one["TRNTYP"]).strip()): one["AMOUNT"] for one in _rows(start, "GLJNLIT", VOUCHER=count)}
    assert entries == ({} if not left else {"0": abs(row["XTRNVAL"]), "1": abs(row["XTRNVAL"])})
    assert abs(row["XTRNVAL"]) == {-1.0: 12.0, 0.0: 0.0, 1.0: 12.0}[left], "盘盈按最近一次进货的单价"
    _take_back(start, issue, "OU", qty, OLD)
    assert not _changed(before, _look(start, issue))


@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
@pytest.mark.parametrize("by_place", [True, False], ids=["places", "whole"])
def test_a_transfer_before_a_count_changes_it_too_and_a_void_puts_it_back(start, method, by_place):  # noqa: F811
    """实盘 8 个（差 2）：盘点前补一张调出 1 个，差数变 −1，这个仓仍是 8 个、另一个仓多 1 个，总数 9；作废调拨全部回到写之前。"""
    count = _counted(start, method, by_place)
    before = _look(start)
    moved = _put(start, "RL", 1, (OLD, NEW), "", DAY)
    row, master = _rows(start, "STCRD", DOCNUM=count)[0], _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (row["XTRNQTY"], row["XTRNVAL"]) == (-1.0, -12.0)
    assert (_stloc(start, ITEM, OLD)["LOCBAL"], _stloc(start, ITEM, NEW)["LOCBAL"], master["TOTBAL"], master["TOTVAL"]) == (8.0, 1.0, 9.0, 108.0)
    assert {one["AMOUNT"] for one in _rows(start, "GLJNLIT", VOUCHER=count)} == {12.0}
    _take_back(start, moved, "RL", 1, (OLD, NEW))
    assert not _changed(before, _look(start, moved))


# ── 12-30 第二轮独立审查带出的 ──

def _stocked(where, method, by_place, receipt=True):
    """进 10 个 @10；``receipt`` 假：年初就有、没有进货行。"""
    isinfo(where, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y" if by_place else "N")
    cost_method(where, method)
    day = DAY - dt.timedelta(days=9)
    state = {"MLOTNUM": stock_chain.lot_id(day, "0", "RR0000050", "1  ") if receipt else "B/F", "MREMBAL": 10.0, "MREMVAL": 100.0}
    if receipt:
        seed(where, "STCRD", [{"STKCOD": ITEM, "LOCCOD": OLD, "DOCNUM": "RR0000050", "SEQNUM": "  1", "DOCDAT": day, "POSOPR": "0", "XTRNQTY": 10.0,
                               "XUNITPR": 10.0, "XTRNVAL": 100.0, "LOTBAL": 10.0, "LOTVAL": 100.0, "LUNITPR": 10.0, "MREMBAL": 0.0, "MREMVAL": 0.0, "MLOTNUM": "B/F"}])
    _set_master(where, TOTBAL=10.0, TOTVAL=100.0, **state)
    _chain(where, ITEM, OLD, LOCBAL=10.0, LOCVAL=100.0, BEGBAL=0.0 if receipt else 10.0, BEGVAL=0.0 if receipt else 100.0, **(state if by_place else {}))


BOTH = pytest.mark.parametrize("by_place", [True, False], ids=["places", "whole"])
METHODS = pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])


@BOTH
@METHODS
@pytest.mark.parametrize("price", ["", "12"], ids=["its receipt's price", "a price somebody typed"])
@pytest.mark.parametrize("issued", [3, 6])
@pytest.mark.usefixtures("as_recorded")
def test_a_surplus_found_by_a_count_grows_and_shrinks_with_its_lot_and_keeps_its_price(start, method, by_place, price, issued):  # noqa: F811
    """盘盈 5：前面补领以后这一批的数量、货值一起变，单价照原来的；作废后全部回到写之前。以前批上的数量没改，先进先出少了货。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", 5, OLD, price, DAY)
    before, each = _look(start), float(price or 10)
    issue = _put(start, "OU", issued, OLD, "", DAY - dt.timedelta(days=1))
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    assert (row["XTRNQTY"], row["XTRNVAL"], row["LOTBAL"], row["LOTVAL"]) == (5.0 + issued, (5 + issued) * each, 5.0 + issued, (5 + issued) * each)
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 15.0
    _take_back(start, issue, "OU", issued, OLD)
    assert not _changed(before, _look(start, issue))


@BOTH
def test_a_surplus_without_a_receipt_keeps_the_average_price(start, by_place):  # noqa: F811
    _stocked(start, "A", by_place, receipt=False)
    count = _put(start, "TK", 5, OLD, "", DAY)
    before = _look(start)
    issue = _put(start, "OU", 1, OLD, "", DAY - dt.timedelta(days=1))
    assert _rows(start, "STCRD", DOCNUM=count)[0]["XTRNVAL"] == 60.0
    _take_back(start, issue, "OU", 1, OLD)
    assert not _changed(before, _look(start, issue))


@BOTH
def test_a_surplus_that_made_up_a_shortage_gives_the_difference_back(start, by_place):  # noqa: F811
    """进 10，领 14，盘点实盘 12：差 16 个、补回负结存的差额 -40。作废领用：差 2 个，差额退掉，总货值 120。"""
    _stocked(start, "A", by_place)
    issue = _put(start, "OU", 14, OLD, "", DAY - dt.timedelta(days=1))
    count = _put(start, "TK", 16, OLD, "", DAY)
    assert _rows(start, "STCRD", DOCNUM=count)[0]["VALCHG"] == -40.0
    _take_back(start, issue, "OU", 14, OLD)
    row, master = _rows(start, "STCRD", DOCNUM=count)[0], _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (row["XTRNQTY"], row["XTRNVAL"], row["VALCHG"] or 0.0, master["TOTBAL"], master["TOTVAL"]) == (2.0, 20.0, 0.0, 12.0, 120.0)
    assert {str(one["TRNTYP"]).strip(): one["AMOUNT"] for one in _rows(start, "GLJNLIT", VOUCHER=count)} == {"0": 20.0, "1": 20.0}


@METHODS
@pytest.mark.usefixtures("as_recorded")
def test_a_count_whose_voucher_went_away_because_it_evened_out_gets_it_back(start, method):  # noqa: F811
    """一张盘点 01 仓少 2、02 仓多 1；前面补领 1，两边正好抵掉、凭证删了；作废领用，凭证另补一张，账回到写之前。"""
    _stocked(start, method, True)
    res = _write(start, _entry("TK", [_line(ITEM, -2, loccod=OLD), _line(ITEM, 1, loccod=NEW, unit_cost="10")], docdate_be=_be(DAY), loccod=OLD))
    assert res.ok, res.error
    before = _look(start)
    issue = _put(start, "OU", 1, OLD, "", DAY - dt.timedelta(days=1))
    assert _rows(start, "STCRD", DOCNUM=res.docnum)[0]["XTRNQTY"] == -1.0 and not _rows(start, "GLJNLIT", VOUCHER=res.docnum)
    _take_back(start, issue, "OU", 1, OLD)
    assert not _changed(before, _look(start, issue))


def test_a_count_whose_difference_changed_can_still_be_voided(start):  # noqa: F811
    _stocked(start, "A", True)
    count = _put(start, "TK", -2, OLD, "", DAY)
    _put(start, "OU", 1, OLD, "", DAY - dt.timedelta(days=1))
    _take_back(start, count, "TK", -2, OLD)   # 载荷照写入时的数量
    assert (_stloc(start, ITEM, OLD)["LOCBAL"], _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"]) == (9.0, 90.0)


@BOTH
def test_a_back_dated_count_records_what_was_there_that_day(start, by_place):  # noqa: F811
    """进 10、次日领 4，再补录前一天盘亏 1：实盘数是 9，不是此刻的 5。"""
    _stocked(start, "A", by_place)
    _put(start, "OU", 4, OLD, "", DAY + dt.timedelta(days=1))
    assert _rows(start, "STCRD", DOCNUM=_put(start, "TK", -1, OLD, "", DAY))[0]["PHYBAL"] == 9.0


@BOTH
def test_an_issue_costed_again_takes_the_goods_behind_the_years_opening(start, by_place):  # noqa: F811
    """先进先出、年初 10 @10，后来进 10 @20，领 8（80）。补录前一天领 4：旧领用取 6 个 @10、2 个 @20 = 100。以前漏了后来进的货，算成 60。"""
    _stocked(start, "F", by_place, receipt=False)
    _put(start, "JU", 10, OLD, "20", DAY - dt.timedelta(days=5))
    old = _put(start, "OU", 8, OLD, "", DAY)
    before = _look(start)
    late = _put(start, "OU", 4, OLD, "", DAY - dt.timedelta(days=1))
    assert (_cost(start, late), _cost(start, old), _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"]) == (40.0, 100.0, 160.0)
    _take_back(start, late, "OU", 4, OLD)
    assert not _changed(before, _look(start, late))


@BOTH
@pytest.mark.parametrize("issued, value", [(7, 20.0), (12, 0.0)], ids=["goods left", "nothing left"])
def test_a_count_that_turns_into_a_surplus_costs_what_writing_in_date_order_costs(start, by_place, issued, value):  # noqa: F811
    """没有进货行、盘亏翻成盘盈：排到它时还有货按均价，已经取光按 0——同按日期先后写的一样。"""
    _stocked(start, "A", by_place, receipt=False)
    count = _put(start, "TK", -5, OLD, "", DAY)
    before = _look(start)
    issue = _put(start, "OU", issued, OLD, "", DAY - dt.timedelta(days=1))
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    assert (row["XTRNQTY"], row["XTRNVAL"]) == (issued - 5.0, value)
    _take_back(start, issue, "OU", issued, OLD)
    assert not _changed(before, _look(start, issue))


@BOTH
@METHODS
def test_a_shortage_that_becomes_a_surplus_takes_the_price_of_the_receipt_written_before_it(start, method, by_place):  # noqa: F811
    """盘亏翻成盘盈、原来没有自己的单价：前面补进来的是最近一次进货，就按它的单价。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", -1, OLD, "", DAY)
    row = next(one for one in _rows(start, "STCRD", DOCNUM=count))
    move = stock_replay.Move
    head = stock_chain.lot_id(DAY, ";", count, "  1")
    card = stock_recost.Card(1, dict(row), move(head=head, qty=D(-1), value=D(0), price=D(0), ref=1), "")
    day = DAY - dt.timedelta(days=1)
    moved = [(stock_chain.lot_id(day, "0", "RR0000900", "1"), OLD, D(3), D(20)), (stock_chain.lot_id(day, "6", "OU0000900", "1"), OLD, D(-9), D(0))]
    after = stock_recost._recounted(start, stock_chain.Cards(start), [card], moved, method)[0].move
    assert (after.qty, after.price, after.value) == (D(5), D(20), D(100))


# ── 作废以后从年初走一遍剩下的行（12-30，``stock_void_check``）──

def _told(res):
    return [one["code"] for one in (res.notes or {}).get(stock_recost.NOTE_LEFT, [])]


def _undo(where, docnum, kind, qty, loc):
    res = _void(where, docnum, kind, [{"code": ITEM, "qty": str(qty), "loccod": loc[0] if kind == "RL" else loc}])
    assert res.ok, res.error
    return res


def _place(where, loc=OLD):
    row = _stloc(where, ITEM, loc)
    return row["LOCBAL"], round(row["LOCVAL"], 2), row["MREMBAL"], round(row["MREMVAL"], 2)


def _headless(start, method):
    """01 仓年初 10 个 100、没有批号：旧版 CC 往这里写单不动仓链。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, method)
    _chain(start, ITEM, OLD, LOCBAL=10.0, LOCVAL=100.0, BEGBAL=10.0, BEGVAL=100.0)
    _set_master(start, TOTBAL=10.0, TOTVAL=100.0, MREMBAL=10.0, MREMVAL=100.0)


@METHODS
def test_old_and_new_documents_of_one_day_can_be_voided_in_any_order(start, method, monkeypatch):  # noqa: F811
    """旧版领 3，新版两天后领 1、隔天盘亏 2。先作废盘点：剩下的走得出来，仓里 6 个 60。再作废新领用、最后作废旧领用：回到年初那 10 个 100。"""
    _headless(start, method)
    old = _put_old(start, monkeypatch, "OU", 3, OLD, "", DAY)
    issue = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=2))
    count = _put(start, "TK", -2, OLD, "", DAY + dt.timedelta(days=1))
    assert (_told(_undo(start, count, "TK", -2, OLD)), _place(start)) == ([], (6.0, 60.0, 6.0, 60.0))
    _undo(start, issue, "OU", 1, OLD)
    _undo(start, old, "OU", 3, OLD)
    assert _place(start) in ((10.0, 100.0, 10.0, 100.0), (10.0, 100.0, 0.0, 0.0))   # 链退回年初那一笔，或还没有单动过它
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"] == 100.0


def test_a_count_behind_an_old_document_nobody_chained_is_pointed_out(start, monkeypatch):  # noqa: F811
    """旧版的调拨与盘点都没动过仓链；作废调拨，后面盘点的差数该跟着变，旧单不改，要提示。"""
    _headless(start, "F")
    moved = _put_old(start, monkeypatch, "RL", 1, (OLD, NEW), "", DAY)
    _put_old(start, monkeypatch, "TK", -4, OLD, "", DAY + dt.timedelta(days=1))
    assert _told(_undo(start, moved, "RL", 1, (OLD, NEW))) == [ITEM]


def test_voiding_the_last_document_says_nothing_when_nothing_follows(start, monkeypatch):  # noqa: F811
    _headless(start, "A")
    old = _put_old(start, monkeypatch, "OU", 3, OLD, "", DAY)
    assert _told(_undo(start, old, "OU", 3, OLD)) == []


def test_an_issue_taken_before_a_receipt_was_entered_by_hand_is_voided_like_native(start, monkeypatch):  # noqa: F811
    """12-26 真机 N7 r2 → r3（先进先出、不分仓，数是编的）：2 @10、10 @30，领 4 = 80。有人在 Express 补录日期在中间的 5 @20，旧领用不改；再领 3 = 60。
    作废头一张领用：后一张重取 2 @10 + 1 @20 = 40，没有提示。"""
    _stocked(start, "F", False, receipt=False)
    _set_master(start, TOTBAL=0.0, TOTVAL=0.0, MREMBAL=0.0, MREMVAL=0.0, MLOTNUM="")
    _chain(start, ITEM, OLD, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    _put(start, "JU", 2, OLD, "10", DAY - dt.timedelta(days=6))
    later = _put(start, "JU", 10, OLD, "30", DAY - dt.timedelta(days=1))
    first = _put(start, "OU", 4, OLD, "", DAY - dt.timedelta(days=5))
    assert _cost(start, first) == 80.0
    with monkeypatch.context() as patch:   # 手工存：不回头改旧出库，新的一批成为当前批
        patch.setattr(stock_recost, "replay", lambda *_a, **_k: None)
        late = _put(start, "JU", 5, OLD, "20", DAY - dt.timedelta(days=3))
    head = stock_chain.lot_id(DAY - dt.timedelta(days=3), "1", late, "  1")
    for docnum in (late, later):
        _set_row(start, "STCRD", "DOCNUM", docnum, MREMBAL=5.0, MREMVAL=100.0, MLOTNUM=head)
    _set_master(start, MREMBAL=5.0, MREMVAL=100.0, MLOTNUM=head)
    second = _put(start, "OU", 3, OLD, "", DAY)
    assert _cost(start, second) == 60.0
    assert _told(_undo(start, first, "OU", 4, OLD)) == []
    master = _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (_cost(start, second), master["TOTBAL"], master["TOTVAL"], master["MREMBAL"], master["MREMVAL"]) == (40.0, 14.0, 380.0, 4.0, 80.0)


# ── 盘点差数按实盘数核（12-30 第三轮审查）──

def _before_recounts(monkeypatch, write):
    """像 1.12.80 以前那样写：前面插单，后面盘点的差数不跟着变。"""
    with monkeypatch.context() as patch:
        patch.setattr(stock_recost, "_recounted", lambda _dir, _cards, window, *_rest: window)
        patch.setattr(stock_recost, "recount_after_transfer", lambda *_a, **_k: ([], []))
        return write()


@BOTH
@METHODS
@pytest.mark.parametrize("kind, loc", [("OU", OLD), ("RL", (OLD, NEW))], ids=["issue", "transfer"])
@pytest.mark.usefixtures("as_recorded")
def test_a_document_an_older_version_put_before_a_count_is_taken_back_whole(start, method, by_place, kind, loc, monkeypatch):  # noqa: F811
    """盘点实盘 7，旧版在前面补了 1 个、差数没跟着变。作废它：差数本来就是对的，仓里回到 7。再补一张的，差数早就对不上实盘，不改旧单、要提示。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", -3, OLD, "", DAY)
    before = _look(start)
    day = DAY - dt.timedelta(days=1)
    old = _before_recounts(monkeypatch, lambda: _put(start, kind, 1, loc, "", day))
    assert _told(_undo(start, old, kind, 1, loc)) == [] and not _changed(before, _look(start, old))
    _before_recounts(monkeypatch, lambda: _put(start, kind, 1, loc, "", day))
    res = _write(start, _entry("OU", [_line(ITEM, 1, loccod=OLD)], docdate_be=_be(day), loccod=OLD))
    assert _told(res) == [ITEM] and _rows(start, "STCRD", DOCNUM=count)[0]["XTRNQTY"] == -3.0


@BOTH
def test_a_surplus_that_covered_an_oversold_issue_changes_with_the_issue(start, by_place):  # noqa: F811
    """先进先出：进 10 @10，领 11、再领 2，盘成 1（差 +4，先补了前面欠的 3 个）。作废后一张领用：盘盈变 +2，只补前一张欠的 1 个，仓里剩 1 个 10。"""
    _stocked(start, "F", by_place)
    first = _put(start, "OU", 11, OLD, "", DAY - dt.timedelta(days=2))
    issue = _put(start, "OU", 2, OLD, "", DAY - dt.timedelta(days=1))
    count = _put(start, "TK", 4, OLD, "", DAY)
    assert _cost(start, issue) == 20.0
    assert _told(_undo(start, issue, "OU", 2, OLD)) == []
    row, master = _rows(start, "STCRD", DOCNUM=count)[0], _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (row["XTRNQTY"], _cost(start, first)) == (2.0, 110.0)
    assert (master["TOTBAL"], master["TOTVAL"], master["MREMBAL"], master["MREMVAL"]) == (1.0, 10.0, 1.0, 10.0)


@BOTH
@pytest.mark.usefixtures("as_recorded")
def test_an_issue_put_before_a_surplus_that_would_cover_it_is_pointed_out(start, by_place):  # noqa: F811
    """同上，后一张领用是补录的：它的成本要靠随它变大的盘盈来补，不重算，提示。"""
    _stocked(start, "F", by_place)
    _put(start, "OU", 11, OLD, "", DAY - dt.timedelta(days=2))
    _put(start, "TK", 2, OLD, "", DAY)
    assert _told(_write(start, _entry("OU", [_line(ITEM, 2, loccod=OLD)], docdate_be=_be(DAY - dt.timedelta(days=1)), loccod=OLD))) == [ITEM]


@BOTH
@METHODS
def test_a_warehouse_counted_at_nothing_while_it_was_short_is_counted_again(start, method, by_place):  # noqa: F811
    """01 仓欠 2 个盘成 0（差 +2），02 仓有货。前面补进 5 个：差数变 -3，盘完仍是 0。"""
    _stocked(start, method, by_place)
    _put(start, "JU", 4, NEW, "10", DAY - dt.timedelta(days=4))
    _put(start, "OU", 12, OLD, "", DAY - dt.timedelta(days=3))
    count = _put(start, "TK", 2, OLD, "", DAY)
    _put(start, "JU", 5, OLD, "10", DAY - dt.timedelta(days=1))
    assert (_rows(start, "STCRD", DOCNUM=count)[0]["XTRNQTY"], _stloc(start, ITEM, OLD)["LOCBAL"]) == (-3.0, 0.0)


@BOTH
@METHODS
@pytest.mark.usefixtures("as_recorded")
def test_a_second_count_of_the_same_day_leaves_the_first_alone_and_says_so(start, method, by_place):  # noqa: F811
    """先盘成 0、当天重盘成 4：盈排在亏前面，Express 重算以哪张为准没有样本。仓里照最后盘的 4，第一张不改，提示。"""
    _stocked(start, method, by_place)
    first = _put(start, "TK", -10, OLD, "", DAY)
    res = _write(start, _entry("TK", [_line(ITEM, 4, loccod=OLD)], docdate_be=_be(DAY), loccod=OLD))
    assert _told(res) == [ITEM]
    assert (_rows(start, "STCRD", DOCNUM=first)[0]["XTRNQTY"], _stloc(start, ITEM, OLD)["LOCBAL"]) == (-10.0, 4.0)


def test_a_transfer_behind_an_issue_does_not_hide_that_it_was_the_last_one(start):  # noqa: F811
    """先进先出、不分仓：领用跨了两批，后面有一张调拨（不走成本链）。作废领用，当前批回到第一批的 10 个 100，不是两批合起来。"""
    _stocked(start, "F", False)
    _put(start, "JU", 3, OLD, "12", DAY - dt.timedelta(days=1))
    before = _look(start)
    issue = _put(start, "OU", 12, OLD, "", DAY)
    _put(start, "RL", 1, (OLD, NEW), "", DAY + dt.timedelta(days=1))
    _take_back(start, issue, "OU", 12, OLD)
    master = _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (master["MREMBAL"], master["MREMVAL"]) == (10.0, 100.0) and before


@BOTH
@METHODS
def test_a_count_changed_by_a_person_is_not_voided_like_native_records_it(start, method, by_place):  # noqa: F811
    """12-30 真机 F9：在 Express 里把差数 -3 改成 -2，实盘数那一栏不动。这样的单不作废，转人工；差数只是跟着前面的单变的照作废（上面那条）。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", -3, OLD, "", DAY)
    _set_row(start, "STCRD", "DOCNUM", count, TRNQTY=-2.0, XTRNQTY=-2.0)
    _chain(start, ITEM, OLD, LOCBAL=8.0)
    res = _void(start, count, "TK", [{"code": ITEM, "qty": "-3", "loccod": OLD}])
    assert (res.ok, res.error_code) == (False, "VOID_DOCUMENT_CHANGED")


@METHODS
def test_a_shortage_that_becomes_a_surplus_is_a_lot_of_its_own_only_first_in_first_out(start, method):  # noqa: F811
    """12-30 真机 F5（先进先出）翻成盘盈的行记上这一批的数量、货值、单价；E9（平均成本）不记。"""
    _stocked(start, method, False)
    count = _put(start, "TK", -7, OLD, "", DAY)
    _put(start, "OU", 9, OLD, "", DAY - dt.timedelta(days=1))
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    assert (row["POSOPR"], row["XTRNQTY"]) == (":", 2.0)
    assert row["NETVAL"] == 20.0
    assert (row["LOTBAL"], row["LOTVAL"], row["LUNITPR"]) == ((2.0, 20.0, 10.0) if method == "F" else (0.0, 0.0, 0.0))


# ── 以前没有用例守着的规则（12-30 第三轮审查，改坏后不红的）──

@pytest.mark.parametrize("kind, qty, loc", [("JU", 2, OLD), ("RL", 2, (OLD, NEW))], ids=["increase", "transfer"])
def test_a_document_whose_quantity_someone_changed_is_not_voided(start, kind, qty, loc):  # noqa: F811
    _stocked(start, "A", True)
    docnum = _put(start, kind, qty, loc, "10" if kind == "JU" else "", DAY)
    res = _void(start, docnum, kind, [{"code": ITEM, "qty": "5", "loccod": loc[0] if kind == "RL" else loc}])
    assert (res.ok, res.error_code) == (False, "VOID_DOCUMENT_CHANGED")


@METHODS
def test_a_count_without_a_counted_quantity_is_left_as_it_is(start, method):  # noqa: F811
    """老版本 CC 没记实盘数的盘盈（记着 0）：认不出差数从哪来，前面补单不动它。"""
    _stocked(start, method, False)
    count = _put(start, "TK", 2, OLD, "10", DAY)
    _set_row(start, "STCRD", "DOCNUM", count, PHYBAL=0.0)
    _put(start, "OU", 1, OLD, "", DAY - dt.timedelta(days=1))
    assert _rows(start, "STCRD", DOCNUM=count)[0]["XTRNQTY"] == 2.0


@pytest.mark.usefixtures("as_recorded")
def test_a_count_in_packs_keeps_its_pack_size_when_its_difference_changes(start):  # noqa: F811
    """一包 2 个：差 -4 个 = -2 包。前面补领 2，差 -2 个 = -1 包，包的单价不变。"""
    _stocked(start, "A", True)
    count = _put(start, "TK", -4, OLD, "", DAY)
    _set_row(start, "STCRD", "DOCNUM", count, TRNQTY=-2.0, UNITPR=20.0)
    _put(start, "OU", 2, OLD, "", DAY - dt.timedelta(days=1))
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    assert (row["XTRNQTY"], row["TRNQTY"], row["UNITPR"], row["XUNITPR"]) == (-2.0, -1.0, 20.0, 10.0)


@BOTH
@METHODS
@pytest.mark.usefixtures("as_recorded")
def test_a_surplus_priced_by_hand_gets_its_price_back_after_it_was_a_shortage(start, method, by_place):  # noqa: F811
    """盘盈 2 @7（人填的价）。前面补进 5 个，变盘亏 3；作废那张补进的，变回盘盈 2 @7，不是进货价 10。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", 2, OLD, "7", DAY)
    before = _look(start)
    goods = _put(start, "JU", 5, OLD, "10", DAY - dt.timedelta(days=1))
    assert _rows(start, "STCRD", DOCNUM=count)[0]["XTRNQTY"] == -3.0
    _take_back(start, goods, "JU", 5, OLD)
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    assert (row["XTRNQTY"], row["XTRNVAL"], row["XUNITPR"]) == (2.0, 14.0, 7.0)
    assert not _changed(before, _look(start, goods))


@METHODS
def test_a_shortage_that_becomes_a_surplus_takes_a_receipt_of_before_the_count(start, method):  # noqa: F811
    """盘点以后又进了 @50 的货：翻成盘盈时取盘点那天以前最近的一次进货 @10，来源也记那一张。"""
    _stocked(start, method, True)
    count = _put(start, "TK", -5, OLD, "", DAY)
    bought = _buy(start, _purchase([{**_item(ITEM, 1, 50.0, "stock_item"), "loccod": OLD}], docdate=_be(DAY + dt.timedelta(days=2))))
    assert bought.ok, bought.error
    _put(start, "OU", 7, OLD, "", DAY - dt.timedelta(days=1))
    row = _rows(start, "STCRD", DOCNUM=count)[0]
    assert (row["XTRNQTY"], row["XUNITPR"]) == (2.0, 10.0) and row["RDOCNUM"].strip() and bought.docnum not in row["RDOCNUM"]


@METHODS
def test_a_book_that_counts_stock_by_period_recounts_without_a_voucher(start, method):  # noqa: F811
    """定期盘存的账套，盘点没有成本凭证：差数照样跟着变，没有提示。"""
    _stocked(start, method, True)
    isinfo(start, MAINLOC=OLD, ISPERPETUA="N", COSMTD=method, NEGALLOW="Y", LOC_COST="Y")
    count = _put(start, "TK", -3, OLD, "", DAY)
    res = _write(start, _entry("OU", [_line(ITEM, 1, loccod=OLD)], docdate_be=_be(DAY - dt.timedelta(days=1)), loccod=OLD))
    assert _told(res) == [] and _rows(start, "STCRD", DOCNUM=count)[0]["XTRNQTY"] == -2.0 and not _rows(start, "GLJNLIT", VOUCHER=count)


def test_a_transfer_that_changes_a_count_marks_the_balances_of_its_accounts(start, monkeypatch):  # noqa: F811
    """不分仓：调拨自己没有凭证，它带动的那张盘点改了凭证，那两个科目的余额要标待重算；写和作废都要。"""
    from companion import glbal_mark

    _stocked(start, "A", False)
    count = _put(start, "TK", -3, OLD, "", DAY)
    accounts = {row["ACCNUM"].strip() for row in _rows(start, "GLJNLIT", VOUCHER=count)}
    marked, real = [], glbal_mark.ops
    monkeypatch.setattr(glbal_mark, "ops", lambda book, entries: (marked.append({str(one["ACCNUM"]).strip() for one in entries}), real(book, entries))[1])
    moved = _put(start, "RL", 1, (OLD, NEW), "", DAY - dt.timedelta(days=1))
    assert accounts and accounts in marked
    marked.clear()
    _take_back(start, moved, "RL", 1, (OLD, NEW))
    assert accounts in marked


# ── 12-30 第四轮审查 ──

def test_a_warehouse_emptied_this_year_does_not_start_from_the_opening_again(start):  # noqa: F811
    """先进先出：01 仓年初 10 个 100。调进 2（次日），补录前一天领 10，作废调进：仓里 0 个。随后进 5 @20 再领 5，成本 100，不是从年初那批取的 50。"""
    _stocked(start, "F", True, receipt=False)
    _put(start, "JU", 3, NEW, "10", DAY - dt.timedelta(days=3))
    moved = _put(start, "RL", 2, (NEW, OLD), "", DAY)
    _put(start, "OU", 10, OLD, "", DAY - dt.timedelta(days=1))
    _take_back(start, moved, "RL", 2, (NEW, OLD))
    assert (_stloc(start, ITEM, OLD)["MLOTNUM"].strip(), *_place(start)) == ("B/F", 0.0, 0.0, 0.0, 0.0)
    _put(start, "JU", 5, OLD, "20", DAY + dt.timedelta(days=1))
    assert _cost(start, _put(start, "OU", 5, OLD, "", DAY + dt.timedelta(days=2))) == 100.0
    assert _place(start) == (0.0, 0.0, 0.0, 0.0)


def test_an_old_transfer_voided_under_a_lot_of_this_year_is_pointed_out(start, monkeypatch):  # noqa: F811
    """先进先出，年初 10 个没批号：旧版调出 4，新版调整 +1 -4，再补录更早的领 5。作废旧调拨：调减的成本该变、变不了，要提示。"""
    _headless(start, "F")
    old = _put_old(start, monkeypatch, "RL", 4, (OLD, NEW), "", DAY)
    lines = [_line(ITEM, 1, loccod=OLD, unit_cost="5"), _line(ITEM, -4, loccod=OLD)]
    assert _write(start, _entry("JU", lines, docdate_be=_be(DAY + dt.timedelta(days=2)), loccod=OLD)).ok
    _put(start, "OU", 5, OLD, "", DAY + dt.timedelta(days=1))
    assert _told(_undo(start, old, "RL", 4, (OLD, NEW))) == [ITEM]


@BOTH
@METHODS
@pytest.mark.usefixtures("as_recorded")
def test_two_counts_of_one_day_are_not_changed_when_the_first_would_change_sides(start, method, by_place):  # noqa: F811
    """领 3 以后同一天盘成 8（+1）、再盘成 12（+4）。作废领用，第一张要从盘盈翻成盘亏、排到第二张后面去：不改，提示。"""
    _stocked(start, method, by_place)
    issue = _put(start, "OU", 3, OLD, "", DAY - dt.timedelta(days=1))
    first, second = _put(start, "TK", 1, OLD, "", DAY), _put(start, "TK", 4, OLD, "", DAY)
    assert _told(_undo(start, issue, "OU", 3, OLD)) == [ITEM]
    assert [_rows(start, "STCRD", DOCNUM=one)[0]["XTRNQTY"] for one in (first, second)] == [1.0, 4.0]


@METHODS
def test_a_book_without_a_table_of_warehouses_can_void_a_count_that_followed_earlier_documents(start, method):  # noqa: F811
    _stocked(start, method, False)
    for path in list(start.iterdir()):
        if path.stem.upper() == "STLOC":
            path.unlink()
    count = _put(start, "TK", -3, "", "", DAY)
    _put(start, "OU", 2, "", "", DAY - dt.timedelta(days=1))
    assert _rows(start, "STCRD", DOCNUM=count)[0]["XTRNQTY"] == -1.0
    _take_back(start, count, "TK", -3, "")
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 8.0


@BOTH
@pytest.mark.parametrize("head", ["-/F", ""], ids=["marked", "blank"])
def test_the_first_receipt_of_a_year_that_opened_short_is_a_whole_lot(start, by_place, head):  # noqa: F811
    """先进先出，年初就欠 3：进 9 @10、9 @20，领 9 成本 90。以前第一批被扣掉年初欠的 3 个，算成 150。"""
    _stocked(start, "F", by_place, receipt=False)
    state = {"MLOTNUM": head, "MREMBAL": 0.0, "MREMVAL": 0.0}
    _set_master(start, TOTBAL=-3.0, TOTVAL=-30.0, **state)
    _chain(start, ITEM, OLD, LOCBAL=-3.0, LOCVAL=-30.0, BEGBAL=-3.0, BEGVAL=-30.0, **(state if by_place else {}))
    _put(start, "JU", 9, OLD, "10", DAY - dt.timedelta(days=2))
    _put(start, "JU", 9, OLD, "20", DAY - dt.timedelta(days=1))
    assert _cost(start, _put(start, "OU", 9, OLD, "", DAY)) == 90.0
