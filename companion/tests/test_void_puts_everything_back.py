# -*- coding: utf-8 -*-
"""库存单写一张、马上作废，账套要回到写之前（D-262）。

写的时候怎么判「动哪条批次链、补哪几张旧单」，作废就要怎么判。以前是两处各判各的，三种都回不去：
- 仓里有结存却没有批号的老存货（链在主档上）：调拨两个仓都有批号才动链，作废却按每个仓各自减；把这个仓领空以后作废，又当成了新仓；
- 先进先出卖超以后隔天进货补上：刚好补平、有剩的那几张旧领用没被找回来，成本、总货值、批号都停在作废的那张上；
- 调到一个从没有过的仓再作废：主档抄了那个空仓。
把单种 × 计价方法 × 分不分仓 × 写之前的样子 × 同天 / 隔天全排开，逐栏比。"""
from __future__ import annotations

import datetime as dt
import shutil
from dataclasses import replace
from decimal import Decimal

import dbf
import pytest

from account_rules_fixture import cost_method, isinfo, seed
from companion import dbf_transfer, stock_chain
from test_dbf_stock import _chain, _entry, _line, _set_master, _set_row, _write, book  # noqa: F401
from test_dbf_transfer import _transfer
from test_dbf_void import _void
from test_stock_location import _rows, _stloc, acct  # noqa: F401

ITEM = "ICE01"
OLD, NEW, THIRD = "01", "02", "03"     # 01：结存 5 / 50、没有批号（真账套很多）；02、03：从没有过这件货
DAY = dt.date(2026, 3, 20)
CARD = ("XTRNQTY", "XTRNVAL", "TRNVAL", "VALCHG", "MREMBAL", "MREMVAL", "MLOTNUM", "LOTBAL", "LOTVAL")

BEFORE = {
    "never": [], "one lot": [("JU", 5, "3")], "two lots": [("JU", 5, "3"), ("JU", 4, "7")], "short": [("OU", 2, "")],
    "short of everything": [("OU", 8, "")], "short, part covered": [("OU", 3, ""), ("JU", 1, "4")], "used up": [("JU", 2, "3"), ("OU", 2, "")],
}
# 单 → (单种, 数量, 仓 / (调出, 调入), 单价)
DOCUMENTS = {
    "in 1": ("JU", 1, NEW, "6"), "in 2": ("JU", 2, NEW, "6"), "in 4": ("JU", 4, NEW, "6"), "down 1": ("JU", -1, NEW, ""),
    "out 1": ("OU", 1, NEW, ""), "out 5": ("OU", 5, NEW, ""), "gain 2": ("TK", 2, NEW, ""), "loss 2": ("TK", -2, NEW, ""),
    "old to new 1": ("RL", 1, (OLD, NEW), ""), "old to new 2": ("RL", 2, (OLD, NEW), ""), "old to new, all of it": ("RL", 5, (OLD, NEW), ""),
    "new to old 1": ("RL", 1, (NEW, OLD), ""), "new to third 1": ("RL", 1, (NEW, THIRD), ""),
    "third with a lot to new 2": ("RL", 2, (THIRD, NEW), ""), "third with a lot to new 3": ("RL", 3, (THIRD, NEW), ""),
    "old in 1": ("JU", 1, OLD, "6"), "old out 1": ("OU", 1, OLD, ""), "old out, all of it": ("OU", 5, OLD, ""), "old out, more than all": ("OU", 6, OLD, ""),
    "old down, all of it": ("JU", -5, OLD, ""), "old gain": ("TK", 1, OLD, ""), "old loss": ("TK", -1, OLD, ""), "old loss, all of it": ("TK", -5, OLD, ""),
}


def _be(day):
    return f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def _put(where, kind, qty, loc, price, day=DAY):
    if kind == "RL":
        payload = _transfer([{**_line(ITEM, qty), "loccod": loc[0]}], loccod=loc[0], to_loccod=loc[1], docdate_be=_be(day))
        res = dbf_transfer.write_transfer(payload, where, selected_dir=str(where))
    else:
        line = _line(ITEM, qty, loccod=loc, **({"unit_cost": price} if price else {}))
        res = _write(where, _entry(kind, [line], docdate_be=_be(day), loccod=loc))
    assert res.ok, (kind, qty, loc, res.error_code, res.error)
    return res.docnum


def _put_old(where, monkeypatch, kind, qty, loc, price, day=DAY):
    """像 1.12.79 及以前那样写：没批号的仓当成链在主档上，仓链、LOCVAL 都不动。"""
    read = stock_chain.read
    with monkeypatch.context() as patch:
        patch.setattr(stock_chain, "read", lambda *args: {
            key: replace(chain, head="", bal=Decimal(0), val=Decimal(0), marked=False, kept=False, derived=False) if chain.derived else chain
            for key, chain in read(*args).items()})
        return _put(where, kind, qty, loc, price, day)


def _take_back(where, docnum, kind, qty, loc):
    item = {"code": ITEM, "qty": str(qty)}
    res = _void(where, docnum, kind, [{**item, "loccod": loc[0] if kind == "RL" else loc}])
    assert res.ok, (res.error_code, res.error)


def _look(where, own=""):
    """主档、各仓（连各期的数量与金额）、别的单的库存卡与凭证。``own``：刚作废的那张自己的凭证不看。"""
    names = lambda row: [name for name in row if name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL", "MLOTNUM")
                         or name[:3] in ("BAL", "VAL") and name[3:4].isdigit()]  # noqa: E731
    master = _rows(where, "STMAS", STKCOD=ITEM)[0]
    seen = {("master",): {name: master[name] for name in ("TOTBAL", "TOTVAL", "MREMBAL", "MREMVAL", "MLOTNUM")}}
    for row in _rows(where, "STLOC", STKCOD=ITEM):
        seen["place", str(row["LOCCOD"]).strip()] = {name: row[name] for name in names(row)}
    for row in _rows(where, "STCRD", STKCOD=ITEM):
        seen["card", str(row["DOCNUM"]).strip(), str(row["SEQNUM"]).strip(), str(row["POSOPR"])] = {
            name: row[name] for name in CARD if name in row and not (str(row["POSOPR"]) == ";" and name[:3] == "LOT")}   # 盘亏行上的这几栏没有意义：翻成过盘盈的 Express 也留着（12-30 真机 F5d）
    for row in _rows(where, "GLJNLIT"):
        if str(row["VOUCHER"]).strip() != own:
            seen["journal", str(row["VOUCHER"]).strip(), str(row["SEQIT"]).strip()] = {name: row[name] for name in ("ACCNUM", "TRNTYP", "AMOUNT")}
    return seen


def _plain(value):
    if isinstance(value, str):
        return value.strip().replace("B/F", "")   # 空链的两种写法；带「-」的不一样，留着
    return round(float(value or 0), 2) + 0.0


def _changed(before, after):
    out = {}
    for key in set(before) | set(after):
        was, now = before.get(key), after.get(key)
        if was is None and key[0] == "place":
            was = dict.fromkeys(now, 0) | {"MLOTNUM": ""}   # 写的时候新开的仓：留着一行空的
        if was is None or now is None:
            out[key] = "gone" if now is None else "extra"
            continue
        differ = {name: (was[name], now[name]) for name in was if _plain(was[name]) != _plain(now[name])}
        if differ:
            out[key] = differ
    return out


@pytest.fixture
def start(book):   # noqa: F811
    cards = dbf.Table(str(book / "STCRD.DBF"), codepage="cp874")
    cards.open(dbf.READ_WRITE)
    cards.add_fields("VALCHG N(14,2)")   # 真表都有这一栏，合成表没有
    cards.close()
    seed(book, "ISTAB", [{"TABTYP": "21", "TYPCOD": THIRD, "TYPDES": "คลังที่สาม"}])
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    _set_master(book, MLOTNUM="202601010RR0000001     1", MREMBAL=5.0, MREMVAL=50.0, TOTBAL=5.0, TOTVAL=50.0, UNITPR=10.0)
    return book


@pytest.mark.parametrize("before, gap", [(before, gap) for before in BEFORE for gap in ((0, 1, 40) if before in ("never", "short") else (0, 1))])
@pytest.mark.parametrize("by_place", [True, False], ids=["places", "whole"])
@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
def test_a_stock_document_voided_right_away_leaves_the_book_as_it_was(start, tmp_path, method, by_place, before, gap):
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", **({"LOC_COST": "Y"} if by_place else {}))
    cost_method(start, method)
    if by_place:
        _chain(start, ITEM, OLD, LOCVAL=50.0, BEGVAL=50.0)
    for kind, qty, price in BEFORE[before]:
        _put(start, kind, qty, NEW, price)
    wrong = {}
    for name, (kind, qty, loc, price) in DOCUMENTS.items():
        where = tmp_path / "try" / "70EXP" / "test"
        shutil.rmtree(tmp_path / "try", ignore_errors=True)
        shutil.copytree(start, where)
        if isinstance(loc, tuple) and loc[0] == THIRD:
            _put(where, "JU", 6, THIRD, "9")
        was = _look(where)
        docnum = _put(where, kind, qty, loc, price, DAY + dt.timedelta(days=gap))
        assert _changed(was, _look(where)), name   # 真写了东西，不是什么都没做
        _take_back(where, docnum, kind, qty, loc)
        now = _look(where, own=docnum)
        differ = _changed(was, now)
        if by_place:
            # 有结存没批号的仓：写过以后自己有了 B/F 链，作废后 Express 留着它、不回空（12-22 NLTTEST 原生销货）
            for key in [key for key in differ if key[0] == "place" and not was.get(key, {}).get("MLOTNUM", "x").strip()]:
                row = now[key]
                if (row["MLOTNUM"].strip(), row["MREMBAL"], round(row["MREMVAL"], 2)) == ("B/F", row["LOCBAL"], round(row["LOCVAL"], 2)):
                    for field in ("MREMBAL", "MREMVAL"):
                        differ[key].pop(field, None)
                    if not differ[key]:
                        del differ[key]
        shown = loc[0] if kind == "RL" else loc
        if kind == "RL" and by_place and now["place", shown]["MREMBAL"] <= 0:
            shown = loc[1]   # 调出仓没有结存：主档抄调入仓，与写入时同一条规则（stock_chain.master_place）
        if by_place and _plain(now["place", shown]["MLOTNUM"] or "") == _plain(now["master",]["MLOTNUM"] or ""):
            # 分仓计价：Express 作废后主档抄的是这个仓（调拨是调出仓）此刻的链，不回写之前抄着的别的仓（11-24 69EXP\\NLTTEST、11-18 原生调拨）
            chain = {field: now["place", shown][field] for field in ("MREMBAL", "MREMVAL", "MLOTNUM")}
            if all(_plain(chain[field]) == _plain(now["master",][field]) for field in chain):
                for field in chain:
                    differ.get(("master",), {}).pop(field, None)
                if not differ.get(("master",), True):
                    del differ["master",]
        if differ:
            wrong[name] = differ
    assert not wrong, wrong


@pytest.mark.parametrize("kind, qty, loc, price", [("OU", 2, OLD, ""), ("OU", 5, OLD, ""), ("JU", 1, OLD, "6"), ("RL", 1, (OLD, NEW), ""), ("RL", 5, (OLD, NEW), "")])
def test_a_document_an_older_version_wrote_without_the_warehouse_chain_is_taken_back_without_it(start, monkeypatch, kind, qty, loc, price):
    """平均成本、没批号的仓：1.12.79 及以前写单没动仓链（D-263）。换版以后作废那张旧单，仓里的结存、货值照旧原样回去，不多退一次。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "A")
    _chain(start, ITEM, OLD, LOCVAL=50.0, BEGVAL=50.0)
    was = _look(start)
    docnum = _put_old(start, monkeypatch, kind, qty, loc, price)
    _take_back(start, docnum, kind, qty, loc)
    assert _changed(was, _look(start, own=docnum)) == {}


@pytest.mark.parametrize("lines", [[("-1", ""), ("2", "7")], [("2", "7"), ("-1", "")]], ids=["less first", "more first"])
@pytest.mark.parametrize("by_place", [True, False], ids=["places", "whole"])
@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
def test_one_document_that_takes_and_adds_the_same_item_is_taken_back_whole(start, method, by_place, lines):
    """同一张调整单里同一件货有增有减：先减后增的，写前的样子记在先写的那一行上，不在 Express 当天次序排最前的那一行（以前少退 1 个）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", **({"LOC_COST": "Y"} if by_place else {}))
    cost_method(start, method)
    _put(start, "JU", 5, NEW, "10")
    was = _look(start)
    res = _write(start, _entry("JU", [_line(ITEM, float(qty), loccod=NEW, **({"unit_cost": price} if price else {})) for qty, price in lines],
                               docdate_be=_be(DAY + dt.timedelta(days=1)), loccod=NEW))
    assert res.ok, res.error
    assert _void(start, res.docnum, "JU", [{"code": ITEM, "qty": qty, "loccod": NEW} for qty, _price in lines]).ok
    assert _changed(was, _look(start, own=res.docnum)) == {}


def test_taking_back_two_of_three_oversold_issues_leaves_the_warehouse_owing_the_first(start):
    """先进先出、从没有过批的仓连领三张，作废后两张：第一张还欠着，「-」要留着，下次进货才补得到它（以前两张都废完记号没了，它的成本一直是 0）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    issued = [_put(start, "OU", qty, NEW, "", DAY + dt.timedelta(days=qty)) for qty in (1, 2, 3)]
    _take_back(start, issued[1], "OU", 2, NEW)
    _take_back(start, issued[2], "OU", 3, NEW)
    assert _stloc(start, ITEM, NEW)["MLOTNUM"].strip() == "-"
    _put(start, "JU", 10, NEW, "7", DAY + dt.timedelta(days=9))
    assert _rows(start, "STCRD", DOCNUM=issued[0])[0]["XTRNVAL"] == 7.0
    assert round(_stloc(start, ITEM, NEW)["LOCVAL"], 2) == 63.0


def test_an_older_transfer_out_of_a_warehouse_that_never_held_the_item_is_taken_back_from_both(start):
    """1.12.49 从没有过这件货的仓调出：调出仓写后没有批号，调入仓的链是这张单那一批。作废两边都退，不留一条指着作废单的批。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "A")
    was = _look(start)
    docnum = _put(start, "RL", 5, (NEW, THIRD), "")
    _chain(start, ITEM, NEW, MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0)
    _take_back(start, docnum, "RL", 5, (NEW, THIRD))
    differ = _changed(was, _look(start, own=docnum))
    assert not [key for key in differ if key[0] == "place"], differ


def test_an_oversold_issue_taken_back_leaves_no_more_in_the_lot_than_there_is(start):
    """先进先出：同一天先减 4、再领 8（只有 1 个可出），作废领用：当前批剩 1 个，不是 8 个。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(start, "F")
    _put(start, "JU", -4, OLD, "")
    docnum = _put(start, "OU", 8, OLD, "")
    _take_back(start, docnum, "OU", 8, OLD)
    master = _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (master["TOTBAL"], master["MREMBAL"], master["MLOTNUM"].strip()[:1]) == (1.0, 1.0, "2")


def _worn(start):
    """分仓计价、平均成本，01 仓 50 个 500 没有批号；主档的批次栏是别的仓留下的 0（真账套的样子）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "A")
    _chain(start, ITEM, OLD, LOCBAL=50.0, LOCVAL=500.0, BEGBAL=50.0, BEGVAL=500.0)
    _set_master(start, MLOTNUM="202604300RR0000104     1", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=50.0, TOTVAL=500.0)


def _cost(where, docnum):
    return abs(_rows(where, "STCRD", DOCNUM=docnum)[0]["XTRNVAL"])


def test_goods_an_older_version_brought_in_are_not_on_the_chain_that_starts_from_the_year_opening(start, monkeypatch):
    """以前的 CC 往没批号的仓调增 50 个 @20：没动仓链，LOCVAL 也没动。换版以后领 2 个：照 Express 从年初 50 / 500 起，成本 20，不把现有的 100 个拿来摊
    （12-29 真机 S8：没批号的仓不看今年已经记下的进出，LOCVAL 也不补）。"""
    _worn(start)
    _put_old(start, monkeypatch, "JU", 50, OLD, "20")
    assert _cost(start, _put(start, "OU", 2, OLD, "", DAY + dt.timedelta(days=1))) == 20.0
    place = _stloc(start, ITEM, OLD)
    assert (place["LOCBAL"], round(place["LOCVAL"], 2), place["MREMBAL"], round(place["MREMVAL"], 2)) == (98.0, 480.0, 48.0, 480.0)


@pytest.mark.parametrize("old_day, day", [(0, 0), (2, 1), (2, 0)], ids=["same day", "a day before", "days before"])
@pytest.mark.parametrize("kind, qty, loc", [("OU", 2, OLD), ("JU", -2, OLD), ("RL", 2, (OLD, NEW))])
def test_a_document_next_to_an_older_versions_row_does_not_start_from_what_that_row_recorded(start, monkeypatch, kind, qty, loc, old_day, day):
    """以前的 CC 写的行记的是主档那条链（0）。换版以后同一天、或补录到它前面的单，从这个仓的年初结存起，不照那一行又记成 0。"""
    _worn(start)
    _put_old(start, monkeypatch, "JU", 5, OLD, "10", DAY + dt.timedelta(days=old_day))
    assert _cost(start, _put(start, kind, qty, loc, "", DAY + dt.timedelta(days=day))) == 20.0


@pytest.mark.parametrize("kind, qty, loc, price", [("OU", 2, OLD, ""), ("JU", 5, OLD, "10"), ("TK", 2, OLD, ""), ("TK", -2, OLD, ""), ("RL", 2, (OLD, NEW), "")])
def test_an_older_document_taken_back_after_a_newer_one_leaves_the_chain_on_the_balance(start, monkeypatch, kind, qty, loc, price):
    """旧版写一张、换版后再写一张、两张先后作废：仓链的结存等于这个仓的结存，各仓货值合计等于主档总货值。"""
    _worn(start)
    first = _put_old(start, monkeypatch, kind, qty, loc, price)
    second = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=1))
    _take_back(start, second, "OU", 1, OLD)
    _take_back(start, first, kind, qty, loc)
    place, master = _stloc(start, ITEM, OLD), _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (place["LOCBAL"], place["MREMBAL"]) == (50.0, 50.0)
    held = sum(round(row["LOCVAL"], 2) for row in _rows(start, "STLOC", STKCOD=ITEM))
    assert abs(held - master["TOTVAL"]) < 0.01, (held, master["TOTVAL"])


def test_a_master_chain_in_a_book_costed_by_warehouse_still_takes_the_lot_a_transfer_brought_in(start):
    """分仓计价、先进先出，链在主档上的货：调入行带着真货值，照样是一批（只有不分仓计价的调入行没有金额）。"""
    main, lot = OLD, "202603013RL0000009     1"
    row = stock_chain.Receipt(1, NEW, DAY, lot, Decimal(3), Decimal(27), Decimal(9))
    assert stock_chain.lot_here(row, None, main, True) and not stock_chain.lot_here(row, None, main, False)
    assert stock_chain.lot_here(row, None, main, False, lot) and stock_chain.lot_here(row, NEW, main, False)


def test_two_oversold_issues_taken_back_in_either_order_do_not_leave_the_standard_cost_in_the_lot(start):
    """先进先出、不分仓、有标准成本 4：5 个 @10，领 7（50 + 2 × 4）、领 3，先废后一张再废前一张：当前批回到 5 / 50，再领 2 = 20（以前 5 / 70，记 28）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(start, "F")
    _set_master(start, STNPR=4.0)
    one, two = _put(start, "OU", 7, OLD, ""), _put(start, "OU", 3, OLD, "", DAY + dt.timedelta(days=9))
    _put(start, "RL", 1, (OLD, NEW), "", DAY + dt.timedelta(days=10))
    _take_back(start, two, "OU", 3, OLD)
    _take_back(start, one, "OU", 7, OLD)
    master = _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (master["MREMBAL"], master["MREMVAL"], master["TOTVAL"]) == (5.0, 50.0, 50.0)
    assert _cost(start, _put(start, "OU", 2, OLD, "", DAY + dt.timedelta(days=11))) == 20.0


def test_a_count_loss_whose_cost_went_to_zero_and_came_back_keeps_its_sign(start):
    """平均成本：盘点两行，盘亏 5 之后同一天领 6，领用排在前面，盘亏的成本变 0；作废领用退回 50，表里照旧是负数，再作废盘点才回得到 5 / 50。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "A")
    _chain(start, ITEM, OLD, LOCVAL=50.0, BEGVAL=50.0)
    was = _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"]
    lines = [_line(ITEM, 8, loccod=THIRD, unit_cost="10"), _line(ITEM, -5, loccod=OLD)]   # 两行：盘亏的成本归 0 时凭证还在
    res = _write(start, _entry("TK", lines, docdate_be=_be(DAY), loccod=OLD))
    assert res.ok, res.error
    count = res.docnum
    issue = _put(start, "OU", 6, OLD, "")
    _take_back(start, issue, "OU", 6, OLD)
    assert [row["XTRNVAL"] for row in _rows(start, "STCRD", DOCNUM=count) if row["XTRNQTY"] < 0] == [-50.0]
    assert _void(start, count, "TK", [{"code": ITEM, "qty": "8", "loccod": THIRD}, {"code": ITEM, "qty": "-5", "loccod": OLD}]).ok
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"] == was == round(_stloc(start, ITEM, OLD)["LOCVAL"], 2) == 50.0


def test_a_warehouse_still_owing_after_a_void_carries_the_mark_even_when_the_older_row_did_not(start):
    """先进先出：领 1（没有货）、调增 1 补平、作废调增：仍欠 1 个，仓链带「-」；行上没记过「-」的旧单也一样。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    _put(start, "OU", 1, NEW, "")
    _chain(start, ITEM, NEW, MLOTNUM="B/F")
    docnum = _put(start, "JU", 1, NEW, "7", DAY + dt.timedelta(days=1))
    _take_back(start, docnum, "JU", 1, NEW)
    assert _stloc(start, ITEM, NEW)["MLOTNUM"].strip()[:1] == "-"


def _voucher(where, docnum):
    """凭证：单头几张、分录 (科目, 借贷, 金额, SEQIT, 摘要) 照表里的先后。"""
    heads = [(row["JNLTYP"].strip(), row["DESCRP"].strip(), row["DOCSTAT"]) for row in _rows(where, "GLJNL") if row["VOUCHER"].strip() == docnum]
    return heads, [(row["ACCNUM"].strip(), row["TRNTYP"], row["AMOUNT"], row["SEQIT"].strip(), row["DESCRP"].strip())
                   for row in _rows(where, "GLJNLIT") if row["VOUCHER"].strip() == docnum]


@pytest.mark.parametrize("lot", [True, False], ids=["lot", "no lot"])
@pytest.mark.parametrize("by_place", [True, False], ids=["places", "whole"])
@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
@pytest.mark.parametrize("kind, down", [("JU", -3), ("JU", -5), ("TK", -4)])
def test_a_cost_that_went_to_zero_comes_back_with_a_new_voucher_like_native(start, method, by_place, lot, kind, down):
    """12-29 真机 S9（TEST2）：调减 / 盘亏之后同一天领用、把货取光：前一张成本变 0，Express 把它的凭证单头与两行都打删除标记；作废领用：成本回来，
    另建一整张凭证——日记账 00、贷存货在前、借对方在后、SEQIT 1、摘要「ปรับปรุงสินค้า + 单号」（盘点单也是这一句）。以前退不回来，成本停在 0（D-266）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", **({"LOC_COST": "Y"} if by_place else {}))
    cost_method(start, method)
    if by_place:
        chain = {"MLOTNUM": "202601010RR0000001     1", "MREMBAL": 5.0, "MREMVAL": 50.0} if lot else {}
        _chain(start, ITEM, OLD, LOCVAL=50.0, BEGVAL=50.0, BEGBAL=5.0, **chain)
    first = _put(start, kind, down, OLD, "")
    was, (heads, lines) = _look(start), _voucher(start, first)
    assert len(heads) == 1 and len(lines) == 2
    issue = _put(start, "OU", 6, OLD, "")
    assert _cost(start, first) == 0 and _voucher(start, first) == ([], [])   # 单头也删，不留一张空凭证
    _take_back(start, issue, "OU", 6, OLD)
    assert _changed(was, _look(start, own=issue)) == {}
    text, amount = f"ปรับปรุงสินค้า {first}", -down * 10.0
    assert _voucher(start, first) == ([("00", text, "N")], [(account, side, amount, "1", text)
                                                            for side, account in sorted(((line[1], line[0]) for line in lines), reverse=True)])


@pytest.mark.parametrize("newer_first", [True, False], ids=["newer first", "older first"])
@pytest.mark.parametrize("method", ["A", "F"], ids=["average", "fifo"])
@pytest.mark.parametrize("kind, qty, loc, price", [("OU", 2, OLD, ""), ("JU", -2, OLD, ""), ("TK", -2, OLD, ""), ("RL", 2, (OLD, NEW), ""), ("RL", 5, (OLD, NEW), ""),
                                                   ("JU", 3, OLD, "10"), ("TK", 3, OLD, "")])
def test_an_older_document_and_a_newer_one_taken_back_in_either_order_leave_the_opening_chain(start, monkeypatch, kind, qty, loc, price, method, newer_first):
    """没批号的仓 5 / 50：旧版写一张（没动仓链），换版后领 1（仓链照年初 5 / 50 起），两张都作废，先后都行：仓、仓链、主档总数都回到 5 / 50，下一张领 5 成本 50。
    以前先废旧的那张，仓链停在 3 / 30（审查 12-29，两位都报）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, method)
    _chain(start, ITEM, OLD, LOCVAL=50.0, BEGVAL=50.0, BEGBAL=5.0)
    older = _put_old(start, monkeypatch, kind, qty, loc, price)
    newer = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=1))
    assert _cost(start, newer) == 10.0
    for which in (newer, older) if newer_first else (older, newer):
        _take_back(start, which, *(("OU", 1, OLD) if which == newer else (kind, qty, loc)))
    place, master = _stloc(start, ITEM, OLD), _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert [round(place[name], 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")] == [5.0, 50.0, 5.0, 50.0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (5.0, 50.0)
    assert _cost(start, _put(start, "OU", 5, OLD, "", DAY + dt.timedelta(days=2))) == 50.0


@pytest.mark.parametrize("old_day, day", [(0, 0), (2, 1), (2, 0)], ids=["same day", "a day before", "days before"])
@pytest.mark.parametrize("kind, qty, loc", [("OU", 2, OLD), ("JU", -2, OLD), ("RL", 2, (OLD, NEW))])
def test_a_fifo_document_next_to_an_older_versions_row_starts_from_the_year_opening_too(start, monkeypatch, kind, qty, loc, old_day, day):
    """先进先出同上（审查 12-29）：旧版那一行记的是主档那条链的 0，换版后同一天或补录的单照它起算成本又是 0；仓链的货值与 LOCVAL 也要是一个数。"""
    _worn(start)
    cost_method(start, "F")
    _put_old(start, monkeypatch, "OU", 3, OLD, "", DAY + dt.timedelta(days=old_day))
    docnum = _put(start, kind, qty, loc, "", DAY + dt.timedelta(days=day))
    place = _stloc(start, ITEM, OLD)
    assert (_cost(start, docnum), round(place["MREMVAL"], 2), round(place["LOCVAL"], 2)) == (20.0, 480.0, 480.0)
    _take_back(start, docnum, kind, qty, loc)
    place = _stloc(start, ITEM, OLD)
    assert (place["LOCBAL"], round(place["LOCVAL"], 2), place["MREMBAL"], round(place["MREMVAL"], 2)) == (47.0, 500.0, 50.0, 500.0)


def test_a_new_document_worth_as_much_as_an_older_one_is_not_taken_for_it(start, monkeypatch):
    """旧版盘亏 1（没记进 LOCVAL）、换版后领 1，两张货值都是 10：作废领用，不会认成那张旧盘亏。
    剩下的只有年初 5 个 50 和盘亏的 1 个，走得出来：仓里 4 个 40，与主档的总货值相同（12-30；以前退回写领用之前的 50，那是旧版漏记的数）。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "A")
    _chain(start, ITEM, OLD, LOCVAL=50.0, BEGVAL=50.0, BEGBAL=5.0)
    _put_old(start, monkeypatch, "TK", -1, OLD, "")
    issue = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=1))
    assert _cost(start, issue) == 10.0
    _take_back(start, issue, "OU", 1, OLD)
    place = _stloc(start, ITEM, OLD)
    assert (place["LOCBAL"], round(place["LOCVAL"], 2), place["MREMBAL"], place["MREMVAL"]) == (4.0, 40.0, 4.0, 40.0)
    assert round(_rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"], 2) == 40.0


def test_an_oversold_transfer_keeps_the_master_on_the_warehouse_it_left_like_native(start):
    """12-29 真机 S5（先进先出）：01 仓从没有过这件货、先领 2，再调 1 到 02：主档的批次栏抄 01 仓（0、「-」），不抄 02 仓；第二张出超的行记「-」。作废后 02 仓批号空着。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    _put(start, "OU", 2, NEW, "")
    moved = _put(start, "RL", 1, (NEW, THIRD), "", DAY + dt.timedelta(days=1))
    master = _rows(start, "STMAS", STKCOD=ITEM)[0]
    assert (master["MREMBAL"], master["MLOTNUM"].strip()) == (0.0, "-")
    assert next(row for row in _rows(start, "STCRD", DOCNUM=moved) if row["POSOPR"] == "4")["MLOTNUM"].strip() == "-"
    _take_back(start, moved, "RL", 1, (NEW, THIRD))
    assert (_stloc(start, ITEM, NEW)["MLOTNUM"].strip(), _stloc(start, ITEM, THIRD)["MLOTNUM"].strip()) == ("-", "")


@pytest.mark.parametrize("lines", [(4, 24.0, 2.0, 12.0), (2, 12.0, 0.0, 0.0)], ids=["some left", "just enough"])
def test_goods_that_covered_an_oversold_issue_give_it_back_whole_like_native(start, lines):
    """12-29 真机 S1、S2（先进先出）：领 2（没货，成本 0、没有凭证）→ 隔天调增 4 或 2 @6 → 领用成本 12、长出凭证、行上记那一批 → 作废调增：成本回 0、凭证单头与两行都删、
    行上空着、仓链「-」。"""
    qty, value, left, worth = lines
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    issue = _put(start, "OU", 2, NEW, "")
    was = _look(start)
    assert (_cost(start, issue), _voucher(start, issue)) == (0.0, ([], []))
    goods = _put(start, "JU", qty, NEW, "6", DAY + dt.timedelta(days=1))
    row = _rows(start, "STCRD", DOCNUM=issue)[0]
    assert (row["XTRNVAL"], row["MREMBAL"], row["MREMVAL"]) == (12.0, qty, value)
    assert (_stloc(start, ITEM, NEW)["MREMBAL"], _stloc(start, ITEM, NEW)["LOCVAL"]) == (left, worth)
    assert len(_voucher(start, issue)[1]) == 2
    _take_back(start, goods, "JU", qty, NEW)
    assert _changed(was, _look(start, own=goods)) == {}
    assert (_voucher(start, issue), _rows(start, "STCRD", DOCNUM=issue)[0]["MLOTNUM"].strip()) == (([], []), "")


def test_a_book_that_keeps_stock_by_count_has_no_cost_voucher_to_change(start):
    """定期盘存的账套出库没有凭证：成本重算、作废退回都不去补一张。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="N", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    first = _put(start, "JU", -2, NEW, "")
    was = _look(start)
    goods = _put(start, "JU", 4, NEW, "6", DAY + dt.timedelta(days=1))
    assert (_cost(start, first), _voucher(start, first)) == (12.0, ([], []))
    _take_back(start, goods, "JU", 4, NEW)
    assert _changed(was, _look(start, own=goods)) == {}


@pytest.mark.parametrize("newer_first", [True, False], ids=["newer first", "older first"])
def test_older_goods_brought_in_for_nothing_do_not_come_out_of_the_chain(start, monkeypatch, newer_first):
    """旧版调增 5 个 @0（没动仓链，也没有货值可认）、换版后领 1，两张作废，先后都行：仓链回到年初的 50 个，不被那 5 个减成 45。"""
    _worn(start)
    older = _put_old(start, monkeypatch, "JU", 5, OLD, "0")
    newer = _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=1))
    for which in (newer, older) if newer_first else (older, newer):
        _take_back(start, which, *(("OU", 1, OLD) if which == newer else ("JU", 5, OLD)))
    place = _stloc(start, ITEM, OLD)
    assert (place["LOCBAL"], place["MREMBAL"], round(place["MREMVAL"], 2)) == (50.0, 50.0, 500.0)


@pytest.mark.parametrize("day", [2, 1], ids=["same day", "a day before"])
def test_a_fifo_document_beside_an_older_row_after_the_chain_has_started_does_not_start_from_it(start, monkeypatch, day):
    """先进先出：旧版领 3（记的是主档的 0）→ 换版后隔天领 1（仓链照年初起了）→ 再补录到旧那张的同一天或前面：照样从年初那一笔取，领 2 成本 20。"""
    _worn(start)
    cost_method(start, "F")
    _put_old(start, monkeypatch, "OU", 3, OLD, "", DAY + dt.timedelta(days=2))
    assert _cost(start, _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=3))) == 10.0
    assert _cost(start, _put(start, "OU", 2, OLD, "", DAY + dt.timedelta(days=day))) == 20.0


def test_what_a_backdated_issue_cost_comes_off_a_carried_lot_as_it_was_costed():
    """先进先出、当前批没有进货单价（年初结转来的）：排在前面位置上算出的成本 90，此刻的链也减 90，不按此刻的均价减 100（链与 LOCVAL 会差 10）。"""
    now = stock_chain.Chain("B/F", Decimal(200), Decimal("10000.00"))
    after = stock_chain.take(now, Decimal(2), method="F", digits=2)[1]
    assert after.val == Decimal("9900.00")
    assert stock_chain.taken_there(now, after, Decimal("90.00"), method="F").val == Decimal("9910.00")
    priced = replace(now, price=Decimal(100))
    assert stock_chain.taken_there(priced, replace(after, price=Decimal(100)), Decimal("90.00"), method="F").val == after.val


def test_the_second_oversold_issue_gets_its_owing_mark_back(start):
    """先进先出、从没有过批：连领两张，第二张行上记「-」（12-29 真机 S5 的调出行）；调增把两张都补上再作废，第一张回到空着、第二张回到「-」。"""
    isinfo(start, MAINLOC=OLD, ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y", LOC_COST="Y")
    cost_method(start, "F")
    first, second = _put(start, "OU", 1, NEW, ""), _put(start, "OU", 2, NEW, "", DAY + dt.timedelta(days=1))
    heads = lambda: [_rows(start, "STCRD", DOCNUM=docnum)[0]["MLOTNUM"].strip() for docnum in (first, second)]  # noqa: E731
    assert heads() == ["", "-"]
    goods = _put(start, "JU", 9, NEW, "7", DAY + dt.timedelta(days=2))
    assert (_cost(start, first), _cost(start, second)) == (7.0, 14.0)
    _take_back(start, goods, "JU", 9, NEW)
    assert heads() == ["", "-"]
