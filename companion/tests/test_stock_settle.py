# -*- coding: utf-8 -*-
"""提交前整件重算（``stock_settle``）接在写入与作废后面：写完的整本 = Express 重算以后的整本，凭证跟着走，算不了的照老写法写、不拦单。

算法本身对着 Express 的 976 条场景在 ``test_stock_whole`` 里核；这里核它接进写账以后的样子。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from account_rules_fixture import seed
from companion import shared_write, stock_recost, stock_settle
from test_dbf_stock import COGS_ACC, INVENTORY_ACC, OFFSET_ACC, _entry, _line, _set_master, _set_row, _write  # noqa: F401
from test_dbf_void import _void
from test_native_cost_rules import BOTH, METHODS, _stocked
from test_stock_location import _rows, _stloc, acct  # noqa: F401
from test_void_puts_everything_back import DAY, ITEM, NEW, OLD, _be, _changed, _look, _put, _put_old, _take_back, book, start  # noqa: F401

BEFORE = DAY - dt.timedelta(days=1)


def _card(where, docnum):
    return [row for row in _rows(where, "STCRD", STKCOD=ITEM) if str(row["DOCNUM"]).strip() == docnum]


def _settled(where):
    """再算一遍，一栏都不用改；库存货值 = 凭证里存货科目的净额（没有凭证的开账行除外）。"""
    rec = shared_write.Recorder(where)
    row = _rows(where, "STCRD", STKCOD=ITEM)[0]
    rec.swap("STCRD", 1, {"XTRNQTY": (row["XTRNQTY"], row["XTRNQTY"])})
    with shared_write.recording(rec):
        done = stock_settle.settle(rec)
    assert done is not None and not done.cells
    for doc in {str(row["DOCNUM"]).strip() for row in _rows(where, "STCRD", STKCOD=ITEM)} - {"RR0000050"}:
        lines = [(str(row["ACCNUM"]).strip(), float(row["AMOUNT"] or 0) * (1 if str(row["TRNTYP"]).strip() == "0" else -1)) for row in _rows(where, "GLJNLIT", VOUCHER=doc)]
        worth = sum(row["XTRNVAL"] * (1 if str(row["POSOPR"]).strip() in "018:;" else -1) + row["VALCHG"] for row in _card(where, doc) if str(row["POSOPR"]).strip() not in "34")
        assert round(sum(value for account, value in lines if account == INVENTORY_ACC) - worth, 2) == 0, (doc, lines, worth)
        assert round(sum(value for _account, value in lines), 2) == 0


@BOTH
@METHODS
def test_a_document_put_before_others_and_taken_back_leaves_the_book_calculated(start, method, by_place):  # noqa: F811
    _stocked(start, method, by_place)
    _put(start, "OU", 4, OLD, "")
    _put(start, "TK", -2, OLD, "", DAY + dt.timedelta(days=2))
    before = _look(start)
    early = _put(start, "JU", 6, OLD, "25", BEFORE)
    _settled(start)
    _take_back(start, early, "JU", 6, OLD)
    _settled(start)
    assert not _changed(before, _look(start, early))


@BOTH
@METHODS
def test_rows_an_older_version_left_uncosted_are_costed_again_without_a_note(start, method, by_place, monkeypatch):  # noqa: F811
    """1.12.79 及以前写进没批号的仓的单成本是 0；再写一张，整件从头算，两张都有成本，不再提示「旧单成本未重算」。"""
    _stocked(start, method, by_place, receipt=False)
    if method == "F":   # 先进先出的年初就是旧年留着的那一行进货
        seed(start, "STCRD", [{"STKCOD": ITEM, "LOCCOD": OLD, "DOCNUM": "RR0000009", "SEQNUM": "  1", "DOCDAT": dt.date(2025, 12, 20), "POSOPR": "0", "XTRNQTY": 10.0,
                               "XUNITPR": 10.0, "XTRNVAL": 100.0, "LOTBAL": 10.0, "LOTVAL": 100.0, "LUNITPR": 10.0}])
    _set_master(start, OPNBAL=10.0, OPNVAL=100.0)
    with monkeypatch.context() as patch:
        patch.setattr(stock_settle, "settle", lambda _rec: None)
        old = _put(start, "OU", 3, OLD, "")
    _set_row(start, "STCRD", "DOCNUM", old, XTRNVAL=0.0, TRNVAL=0.0, XUNITPR=0.0, UNITPR=0.0)
    res = _write(start, _entry("OU", [_line(ITEM, 1, loccod=OLD)], docdate_be=_be(DAY + dt.timedelta(days=1)), loccod=OLD))
    assert res.ok and stock_recost.NOTE_LEFT not in (res.notes or {})
    assert [row["XTRNVAL"] for row in _card(start, old)] == [30.0] and _card(start, res.docnum)[0]["XTRNVAL"] == 10.0
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTVAL"] == 60.0


@BOTH
@METHODS
def test_a_surplus_is_priced_at_the_latest_receipt_whatever_was_typed(start, method, by_place):  # noqa: F811
    """盘盈填 7，Express 一重算就换成最近进货的 10：照它的写。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", 2, OLD, "7")
    assert (_card(start, count)[0]["XUNITPR"], _card(start, count)[0]["XTRNVAL"]) == (10.0, 20.0)
    _settled(start)


@BOTH
@METHODS
def test_the_second_count_of_a_day_takes_the_place_of_the_first_and_both_can_be_voided(start, method, by_place):  # noqa: F811
    """同一天同一仓盘两次：只留后一张的行，差数照实盘；前一张的单头还在，作废时不当成被人改过。"""
    _stocked(start, method, by_place)
    first = _put(start, "TK", -3, OLD, "")
    second = _put(start, "TK", 1, OLD, "")
    assert not _card(start, first)
    assert [row["XTRNQTY"] for row in _card(start, second)] == [-2.0] and _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 8.0
    _settled(start)
    _take_back(start, first, "TK", -3, OLD)
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 8.0
    _take_back(start, second, "TK", 1, OLD)
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 10.0


@BOTH
@METHODS
def test_two_lines_of_one_count_for_the_same_warehouse_end_at_what_the_whole_count_found(start, method, by_place):  # noqa: F811
    _stocked(start, method, by_place)
    res = _write(start, _entry("TK", [_line(ITEM, -3, loccod=OLD), _line(ITEM, 1, loccod=OLD)], docdate_be=_be(DAY), loccod=OLD))
    assert res.ok, res.error
    assert [row["XTRNQTY"] for row in _card(start, res.docnum)] == [-2.0] and _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 8.0
    _settled(start)
    done = _void(start, res.docnum, "TK", [{"code": ITEM, "qty": "-3", "loccod": OLD}, {"code": ITEM, "qty": "1", "loccod": OLD}])
    assert done.ok, done.error
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 10.0


@BOTH
@METHODS
def test_a_line_someone_deleted_still_stops_the_void(start, method, by_place):  # noqa: F811
    _stocked(start, method, by_place)
    count = _put(start, "TK", -3, OLD, "")
    rec = shared_write.Recorder(start)
    import dbf
    cards = dbf.Table(str(start / "STCRD.DBF"), codepage="cp874")
    cards.open(dbf.READ_WRITE)
    try:
        for row in cards:
            if (row.DOCNUM or "").strip() == count:
                dbf.delete(row)
    finally:
        cards.close()
    assert rec.ops == [] and not _void(start, count, "TK", [{"code": ITEM, "qty": "-3", "loccod": OLD}]).ok


@METHODS
def test_a_book_whose_opening_and_rows_do_not_add_up_is_left_as_recorded(start, method):  # noqa: F811
    """缺了年初或缺了行的账，从头走会改掉结存：不走，照老写法记，数量一个不动。"""
    _stocked(start, method, True)
    _set_master(start, TOTBAL=13.0)
    _put(start, "OU", 1, OLD, "")
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 12.0


@METHODS
def test_an_item_that_cannot_be_calculated_does_not_stop_the_document(start, method, monkeypatch):  # noqa: F811
    _stocked(start, method, True)
    from companion import stock_whole
    monkeypatch.setattr(stock_whole, "recalculate", lambda _item: 1 / 0)
    _put(start, "OU", 1, OLD, "")
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 9.0


def test_a_document_without_stock_reads_nothing(start, monkeypatch):  # noqa: F811
    monkeypatch.setattr(stock_settle, "View", None)
    rec = shared_write.Recorder(start)
    rec.append("GLJNL", {"VOUCHER": "JV0000001"})
    assert stock_settle.settle(rec) is None


@METHODS
def test_a_voucher_that_cannot_be_planned_takes_the_stock_changes_back_too(start, method, monkeypatch):  # noqa: F811
    """凭证那一步出错：库存那边已经记下的也退回，写出来的和没有这一步时一样，不留一半。"""
    _stocked(start, method, True)
    late = _put(start, "OU", 4, OLD, "", DAY + dt.timedelta(days=2))

    def broken(*_args):
        raise RuntimeError("no")
    monkeypatch.setattr(stock_settle, "_vouchers", broken)
    rec = shared_write.Recorder(start)
    number = next(at for at, row in enumerate(_rows(start, "STCRD"), start=1) if str(row["DOCNUM"]).strip() == late)
    rec.swap("STCRD", number, {"XTRNVAL": (40.0, 35.0), "TRNVAL": (40.0, 35.0)})
    before = rec.ops
    with shared_write.recording(rec):
        assert stock_settle.settle(rec) is None
    assert rec.ops == before


# ── 12-30 代码审查提的 ──

@BOTH
def test_a_line_worth_nothing_that_is_taken_out_does_not_fail_the_count(start, by_place):  # noqa: F811
    """先进先出、没有进货价的货，一张盘点里同一仓两行都值 0：拿掉前一行不是读回失败。"""
    _stocked(start, "F", by_place)
    _set_row(start, "STCRD", "DOCNUM", "RR0000050", XTRNVAL=0.0, XUNITPR=0.0, LOTVAL=0.0, LUNITPR=0.0)
    res = _write(start, _entry("TK", [_line(ITEM, 2, loccod=OLD), _line(ITEM, 3, loccod=OLD)], docdate_be=_be(DAY), loccod=OLD))
    assert res.ok, res.error
    assert [row["XTRNQTY"] for row in _card(start, res.docnum)] == [5.0]


@METHODS
def test_the_first_count_can_be_voided_after_the_second_one_was(start, method):  # noqa: F811
    _stocked(start, method, True)
    first, second = _put(start, "TK", -3, OLD, ""), _put(start, "TK", 1, OLD, "")
    _take_back(start, second, "TK", 1, OLD)
    _take_back(start, first, "TK", -3, OLD)
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["TOTBAL"] == 10.0


@BOTH
@METHODS
def test_a_voucher_somebody_deleted_is_not_made_up_from_the_difference(start, method, by_place):  # noqa: F811
    """旧领用的凭证被人删了，补录进货让它的成本变了：不拿差额新建一张，照旧提示。"""
    import dbf
    _stocked(start, method, by_place)
    late = _put(start, "OU", 4, OLD, "", DAY)
    for name in ("GLJNLIT", "GLJNL"):
        table = dbf.Table(str(start / f"{name}.DBF"), codepage="cp874")
        table.open(dbf.READ_WRITE)
        try:
            for row in table:
                if (row.VOUCHER or "").strip() == late:
                    dbf.delete(row)
        finally:
            table.close()
    res = _write(start, _entry("OU", [_line(ITEM, 8, loccod=OLD)], docdate_be=_be(BEFORE), loccod=OLD)) if method == "F" else \
        _write(start, _entry("JU", [_line(ITEM, 10, loccod=OLD, unit_cost="30")], docdate_be=_be(BEFORE), loccod=OLD))
    assert res.ok, res.error
    assert not _rows(start, "GLJNLIT", VOUCHER=late) and _card(start, late)[0]["XTRNVAL"] != 40.0
    assert [one["why"] for one in res.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_VOUCHER]


def test_the_stock_line_kept_on_the_default_account_is_the_one_that_changes(start, monkeypatch):  # noqa: F811
    """存货科目不能记账、当初记的是默认存货科目：改的是那一行，不另补一行到不能记账的科目上。"""
    _stocked(start, "A", True)
    late = _put(start, "OU", 4, OLD, "", DAY)
    lines = _rows(start, "GLJNLIT", VOUCHER=late)
    stock = next(row for row in lines if str(row["ACCNUM"]).strip() == INVENTORY_ACC)
    _set_row(start, "GLJNLIT", "ACCNUM", str(stock["ACCNUM"]).strip(), ACCNUM="99-99")
    monkeypatch.setattr(stock_settle.account_rules, "default_account", lambda _dir, _name: "99-99")

    def none(*_args, **_kwargs):
        raise stock_recost.Left(stock_recost.WHY_VOUCHER, "x", late)
    monkeypatch.setattr(stock_recost, "journal_plan", none)
    rec = shared_write.Recorder(start)
    number = next(at for at, row in enumerate(_rows(start, "STCRD"), start=1) if str(row["DOCNUM"]).strip() == "RR0000050")
    rec.swap("STCRD", number, {"XTRNVAL": (100.0, 150.0)})
    with shared_write.recording(rec):
        assert stock_settle.settle(rec) is not None
    shared_write.commit(rec)
    now = {str(row["ACCNUM"]).strip(): row["AMOUNT"] for row in _rows(start, "GLJNLIT", VOUCHER=late)}
    assert now["99-99"] == 60.0 and INVENTORY_ACC not in now and len(now) == 2


def test_a_credit_that_stays_a_credit_is_not_turned_into_a_debit():
    """进货凭证的存货行本来在贷方、改完还在贷方：给了哪一边就写哪一边，不套「进货的存货行归借方」那条。"""
    from companion import dbf_schema as S
    seen = []

    class Rec:
        swap = staticmethod(lambda _table, _number, changes: seen.append(changes))
    row = {"SEQIT": S.SEQIT["purchase"], "TRNTYP": S.TRNTYP_CREDIT, "AMOUNT": 300.0, "VOUCHER": "RR1", "ACCNUM": "1", "DEPCOD": "", "VOUDAT": DAY}
    stock_recost.journal_record(None, [(5, {**row, stock_recost.SIDE: S.TRNTYP_CREDIT}, stock_recost._q2(250))], rec=Rec)
    stock_recost.journal_record(None, [(5, row, stock_recost._q2(250))], rec=Rec)
    assert [one["TRNTYP"][1] for one in seen] == [S.TRNTYP_CREDIT, S.TRNTYP_DEBIT]


def _whole(*rows, method="A", since=dt.date(2026, 1, 1)):
    from decimal import Decimal as D

    from companion import stock_whole
    made = [stock_whole.Row(at, {"DOCDAT": day, "POSOPR": kind, "LOCCOD": "01", "DOCNUM": doc, "SEQNUM": seq, "XTRNQTY": qty, "TRNQTY": qty, "XTRNVAL": value,
                                 "XUNITPR": value / qty if qty else 0, "LOTBAL": 0, "LOTVAL": 0, "LUNITPR": 0, **more})
            for at, (day, kind, doc, seq, qty, value, more) in enumerate(rows, start=1)]
    return stock_whole.recalculate(stock_whole.Item(method, 2, True, "01", since, made, {"01": (D(0), D(0))}, (D(0), D(0))))


def test_the_tenth_line_of_a_count_comes_after_the_ninth():
    day = dt.date(2026, 3, 1)
    whole = _whole((day, "0", "RR1", "  1", 20, 200, {}), (day, ";", "TK1", "  9", -15, -150, {"PHYBAL": 5}), (day, ";", "TK1", " 10", -12, -120, {"PHYBAL": 8}))
    assert whole.dropped == [2] and whole.held["01"] == 8


@pytest.mark.parametrize("method", ["A", "F"])
def test_a_return_of_a_sale_from_last_year_keeps_pointing_at_it(method):
    """原销货在往年、行还在库存卡上：成本跟它，RDOCNUM 不改——再退同一行时靠它数已经退了几个。"""
    whole = _whole((dt.date(2025, 11, 1), "9", "HS1", "  1", 5, 60, {}), (dt.date(2026, 2, 1), "0", "RR1", "  1", 10, 300, {}),
                   (dt.date(2026, 3, 1), "2", "SR1", "  1", 5, 150, {"RDOCNUM": f"{'HS1':<12}  1", "FLAG": "2"}), method=method)
    assert whole.rows[3]["XTRNVAL"] == 60 and "RDOCNUM" not in whole.rows[3]


@BOTH
@METHODS
def test_a_count_in_packs_is_recorded_in_stock_units(start, method, by_place):  # noqa: F811
    """盘点按一包 5 个录：行上记 5 个、换算率 1。记成 1 包的话，Express 重算会把差数再乘一遍（12-30 实测）。旧版写成包的行，下次整件算时换正。"""
    _stocked(start, method, by_place)
    _set_master(start, QUCOD="ถุ", SQUCOD="ลง", SFACTOR=5.0)
    seed(start, "ISTAB", [{"TABTYP": "20", "TYPCOD": "ลง", "TYPDES": "ลง", "SHORTNAM": "ลง"}])
    count = _put(start, "TK", -4, OLD, "")
    _set_row(start, "STCRD", "DOCNUM", count, TRNQTY=-2.0, TFACTOR=2.0, UNITPR=20.0, TQUCOD="ลง")
    _put(start, "OU", 2, OLD, "", BEFORE)
    row = _card(start, count)[0]
    assert (row["XTRNQTY"], row["TRNQTY"], row["TFACTOR"], row["UNITPR"], str(row["TQUCOD"]).strip()) == (-2.0, -2.0, 1.0, 10.0, "ถุ")
    from companion import stock_units
    from decimal import Decimal as D
    assert stock_units.in_stock_units(start, ITEM, stock_units.Units("ลง", D(5), D(2), D(10))) == stock_units.Units("ถุ", D(1), D(10), D(10))


@METHODS
def test_the_last_moved_date_is_pushed_the_same_way_every_writer_pushes_it(start, method):  # noqa: F811
    """主档的最后变动日空着、后面已有更晚的单：写路推到本单那天，整件算再推到最晚那天。两处都用「取较晚」，不混进比对后改（混了整单当冲突退回）。"""
    _stocked(start, method, True)
    _put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=2))
    _set_master(start, LASUPD=None)
    _put(start, "OU", 2, OLD, "")
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["LASUPD"] == DAY + dt.timedelta(days=2)


@BOTH
@pytest.mark.parametrize("account", [COGS_ACC, OFFSET_ACC], ids=["cost account", "another account"])
def test_an_increase_whose_worth_was_all_eaten_by_the_shortage_gets_its_voucher_when_the_shortage_goes(start, by_place, account):  # noqa: F811
    """欠 5 个时调增 5 个 @12：货值 60、差额 -60，净额 0，没有凭证。前面补进货以后不欠了，差额没了：补出一张 60 的，不当成人删的。"""
    _stocked(start, "A", by_place)
    _put(start, "OU", 15, OLD, "", BEFORE)
    late = _write(start, _entry("JU", [_line(ITEM, 5, loccod=OLD, unit_cost="12")], docdate_be=_be(DAY), loccod=OLD, account=account)).docnum
    assert _card(start, late)[0]["VALCHG"] == -60.0 and bool(_rows(start, "GLJNLIT", VOUCHER=late)) == (account == OFFSET_ACC)
    res = _write(start, _entry("JU", [_line(ITEM, 8, loccod=OLD, unit_cost="10")], docdate_be=_be(DAY - dt.timedelta(days=3)), loccod=OLD))
    assert res.ok and stock_recost.NOTE_LEFT not in (res.notes or {})
    assert _card(start, late)[0]["VALCHG"] == 0.0
    _settled(start)


def _voucher_gone(where, voucher):
    import dbf
    for name in ("GLJNLIT", "GLJNL"):
        table = dbf.Table(str(where / f"{name}.DBF"), codepage="cp874")
        table.open(dbf.READ_WRITE)
        try:
            for row in table:
                if (row.VOUCHER or "").strip() == voucher:
                    dbf.delete(row)
        finally:
            table.close()


@BOTH
@pytest.mark.parametrize("account", [COGS_ACC, OFFSET_ACC], ids=["cost account", "another account"])
def test_the_voucher_of_an_increase_somebody_deleted_is_not_made_up_when_a_shortage_comes_before_it(start, by_place, account):  # noqa: F811
    """调增 5 个 @12 本来有凭证 60，被人删了；前面补一张领用使它欠着，差额从 0 变成负数：不拿差额新建一张，提示凭证要人看。"""
    _stocked(start, "A", by_place)
    late = _write(start, _entry("JU", [_line(ITEM, 5, loccod=OLD, unit_cost="12")], docdate_be=_be(DAY), loccod=OLD, account=account)).docnum
    _voucher_gone(start, late)
    res = _write(start, _entry("OU", [_line(ITEM, 15, loccod=OLD)], docdate_be=_be(BEFORE), loccod=OLD))
    assert res.ok and _card(start, late)[0]["VALCHG"] == -60.0
    assert not _rows(start, "GLJNLIT", VOUCHER=late)
    assert [one["why"] for one in res.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_VOUCHER]


@BOTH
@METHODS
def test_a_voucher_made_up_for_a_count_carries_the_department_of_its_head(start, method, by_place):  # noqa: F811
    """盘点的明细行上部门是空的，凭证行的部门跟单头。"""
    _stocked(start, method, by_place)
    count = _put(start, "TK", -4, OLD, "", BEFORE)
    _set_row(start, "STTRN", "DOCNUM", count, DEPCOD="D1")
    for view in (None, stock_settle.View(start, shared_write.Recorder(start))):
        assert stock_recost._department(start, count, view) == "D1" and stock_recost._department(start, "TK9999999", view) is None
    _set_row(start, "STTRN", "DOCNUM", count, DEPCOD="")
    assert stock_recost._department(start, count) == ""   # 单头上空着就是空着，不拿明细行的


def test_an_unrounded_price_is_not_taken_for_the_rounded_one():
    """盘盈按主档进价取价（100 一包 3 个）：Express 记不舍的 33.3333…，盘上写着舍过的 33.33 时要换成它；换过以后再算一遍不再动。舍到位数的照旧，差不到半分不写。"""
    third = Decimal(100) / 3
    assert not stock_settle._same(33.33, third) and stock_settle._same(33.3333, third) and stock_settle._same(float(third), third)
    assert stock_settle._same(33.333, Decimal("33.33"))


def test_an_item_that_goes_round_in_a_circle_is_given_up_at_once(monkeypatch):
    """两轮以后回到走过的样子：不走满几万轮。"""
    from companion import stock_whole
    turns = []

    def flip(_item, rows, *_more):
        turns.append(1)
        for one in rows:
            if one.kind == stock_whole.RETURN:
                one.value, one.price = (Decimal(5), Decimal(1)) if len(turns) % 2 else (Decimal(9), Decimal(2))
        return True
    monkeypatch.setattr(stock_whole, "_settle", flip)
    with pytest.raises(ValueError):
        _whole((dt.date(2026, 3, 1), "9", "HS1", "  1", 5, 60, {}), (dt.date(2026, 3, 2), "2", "SR1", "  1", 5, 60, {}))
    assert len(turns) < 100


@pytest.mark.parametrize("method", ["A", "F"])
def test_a_sale_made_good_by_its_own_return_is_calculated_to_the_end(method):
    """领 11 个先把 10 个取光还欠 1 个，后面卖 28 个、退 28 个：销货吃的是它自己的退货，每走一轮成本缩到 27/28，要几百轮才停。停下来的数再算一遍不动。"""
    def rows(sold, back):
        return (dt.date(2026, 1, 5), "0", "RR1", "  1", 10, 100, {}), (dt.date(2026, 2, 1), "6", "OU1", "  1", 11, 100, {}), \
            (dt.date(2026, 3, 1), "9", "HS1", "  1", 28, sold, {}), (dt.date(2026, 3, 3), "2", "SR1", "  1", 28, back, {"RDOCNUM": f"{'HS1':<12}  1", "FLAG": "2"})
    whole = _whole(*rows(100, 99.96), method=method)
    sold, back = (float(whole.rows[at].get("XTRNVAL", 0)) for at in (3, 4))
    assert sold == back and sold < 1
    again = _whole(*rows(sold, back), method=method)
    assert [float(again.rows[at].get("XTRNVAL", value)) for at, value in ((3, sold), (4, back))] == [sold, back]


@BOTH
def test_a_document_that_comes_to_nothing_on_two_accounts_had_a_voucher(start, by_place):  # noqa: F811
    """欠 5 个时调增 5 个 @12、对方是别的科目：整张合计 0，但两个科目各有 60 的凭证。被人删了、欠货后来又没了：不补一张科目不对的。"""
    _stocked(start, "A", by_place)
    _put(start, "OU", 15, OLD, "", BEFORE)
    late = _write(start, _entry("JU", [_line(ITEM, 5, loccod=OLD, unit_cost="12")], docdate_be=_be(DAY), loccod=OLD, account=OFFSET_ACC)).docnum
    assert _rows(start, "GLJNLIT", VOUCHER=late)
    _voucher_gone(start, late)
    res = _write(start, _entry("JU", [_line(ITEM, 8, loccod=OLD, unit_cost="10")], docdate_be=_be(DAY - dt.timedelta(days=3)), loccod=OLD))
    assert res.ok and _card(start, late)[0]["VALCHG"] == 0.0 and not _rows(start, "GLJNLIT", VOUCHER=late)
    assert [one["why"] for one in res.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_VOUCHER]


@BOTH
@METHODS
def test_a_void_goes_through_when_the_last_moved_date_stopped_at_it_though_later_rows_exist(start, method, by_place):  # noqa: F811
    """最后变动日停在要作废的那天、后面还有更晚的行（不分仓的调拨、别处写的单没推）：推到最晚那天，不当冲突退回。"""
    _stocked(start, method, by_place)
    gone = _put(start, "OU", 1, OLD, "")
    last = DAY + dt.timedelta(days=4)
    _put(start, "OU", 2, OLD, "", last)
    _set_master(start, LASUPD=DAY)
    for row in _rows(start, "STLOC", STKCOD=ITEM):
        if str(row["LOCCOD"]).strip() == OLD and "LMOVDAT" in row:
            _set_row(start, "STLOC", "LOCCOD", str(row["LOCCOD"]).strip(), LMOVDAT=DAY)
    _take_back(start, gone, "OU", 1, OLD)
    assert _rows(start, "STMAS", STKCOD=ITEM)[0]["LASUPD"] == last


def test_a_voucher_the_writer_took_out_on_the_way_comes_back_with_the_cost(start):  # noqa: F811
    """写路先当旧调减单取空、把它的成本改成 0、凭证打了删除标记，整件重算算出它还有成本：另建一张，不当成人删的（随机场景 4-116，补录销货）。"""
    _stocked(start, "F", True)
    late = _put(start, "JU", -5, OLD, "", DAY)
    rec = shared_write.Recorder(start)
    number = next(at for at, row in enumerate(_rows(start, "STCRD"), start=1) if str(row["DOCNUM"]).strip() == late)
    rec.swap("STCRD", number, {"XTRNVAL": (-50.0, 0.0), "TRNVAL": (-50.0, 0.0), "XUNITPR": (10.0, 0.0)})
    for name in ("GLJNL", "GLJNLIT"):
        for at, row in enumerate(_rows(start, name), start=1):
            if str(row["VOUCHER"]).strip() == late:
                rec.delete(name, at)
    with shared_write.recording(rec):
        assert stock_settle.settle(rec) is not None
    assert {(str(row["ACCNUM"]).strip(), float(row["AMOUNT"])) for row in rec.pending("GLJNLIT")} == {(INVENTORY_ACC, 50.0), ("51-05-00-00", 50.0)}
    assert stock_recost.NOTE_LEFT not in rec.notes


@BOTH
@METHODS
def test_the_last_moved_date_that_had_stopped_too_late_is_set_to_the_latest_row(start, method, by_place):  # noqa: F811
    """分仓的最后变动日停在早就没有了的一天：写一张更早的单，写成剩下各行里最晚的那天（同 Express 重算），写后核对认它。"""
    _stocked(start, method, by_place)
    kept = DAY + dt.timedelta(days=2)
    _put(start, "OU", 1, OLD, "", kept)
    for row in _rows(start, "STLOC", STKCOD=ITEM):
        if str(row["LOCCOD"]).strip() == OLD:
            _set_row(start, "STLOC", "LOCCOD", OLD, LMOVDAT=DAY + dt.timedelta(days=9))
    _put(start, "OU", 2, OLD, "")
    assert [row["LMOVDAT"] for row in _rows(start, "STLOC", STKCOD=ITEM) if str(row["LOCCOD"]).strip() == OLD] == [kept]


@METHODS
def test_another_count_of_the_day_does_not_hide_a_line_someone_deleted(start, method):  # noqa: F811
    """同一天还有一张盘别的仓的盘点（已作废）：这一张少掉的行不是被它取代的，照旧转人工；真被取代的、取代它的那一行后来又被删了，照样能作废。"""
    import dbf

    def cut(docnum):
        cards = dbf.Table(str(start / "STCRD.DBF"), codepage="cp874")
        cards.open(dbf.READ_WRITE)
        try:
            for row in cards:
                if (row.DOCNUM or "").strip() == docnum:
                    dbf.delete(row)
        finally:
            cards.close()
    _stocked(start, method, True)
    first, other = _put(start, "TK", -3, OLD, ""), _put(start, "TK", 2, NEW, "")
    _take_back(start, other, "TK", 2, NEW)
    cut(first)
    assert not _void(start, first, "TK", [{"code": ITEM, "qty": "-3", "loccod": OLD}]).ok


@METHODS
def test_the_first_count_can_be_voided_after_the_line_that_took_its_place_was_deleted(start, method):  # noqa: F811
    import dbf
    _stocked(start, method, True)
    first, second = _put(start, "TK", -3, OLD, ""), _put(start, "TK", 1, OLD, "")
    cards = dbf.Table(str(start / "STCRD.DBF"), codepage="cp874")
    cards.open(dbf.READ_WRITE)
    try:
        for row in cards:
            if (row.DOCNUM or "").strip() == second:
                dbf.delete(row)
    finally:
        cards.close()
    assert _void(start, first, "TK", [{"code": ITEM, "qty": "-3", "loccod": OLD}]).ok


@METHODS
@pytest.mark.parametrize("where", ["_settle", "_one", "_vouchers"])
def test_a_table_express_holds_while_calculating_sends_the_document_back_to_wait(start, method, where, monkeypatch):  # noqa: F811
    """整件重算读表时撞上 Express 独占（或停在重算画面）：整单一个字节不写、按「等账套」稍后再写，不悄悄换成老算法写下去。"""
    _stocked(start, method, True)
    _put(start, "OU", 2, OLD, "", DAY + dt.timedelta(days=2))
    before = _look(start)

    def held(*_a, **_k):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(stock_settle, where, held)
    res = _write(start, _entry("JU", [_line(ITEM, 3, loccod=OLD, unit_cost="30")], docdate_be=_be(BEFORE), loccod=OLD))
    assert not res.ok and res.error_code == "ACCOUNT_BUSY_LOCKED" and "nothing written" in res.error, (res.error_code, res.error)   # 没有哪张真被独占：有次数上限
    assert not _changed(before, _look(start))
    from companion import account_lock
    calm = account_lock.exclusive_tables
    monkeypatch.setattr(account_lock, "exclusive_tables", lambda where_, tables: ["GLJNLIT"] if "ISACC" in tables else calm(where_, tables))
    res = _write(start, _entry("JU", [_line(ITEM, 3, loccod=OLD, unit_cost="30")], docdate_be=_be(BEFORE), loccod=OLD))
    assert not res.ok and "held exclusively in Express (GLJNLIT)" in res.error, (res.error_code, res.error)   # 真被独占：报真实的表名，一直等
    assert not _changed(before, _look(start))


def test_many_new_items_are_not_looked_up_and_long_lists_are_asked_in_parts(start, monkeypatch):  # noqa: F811
    """随单新建的货盘上没有行，不去问索引；要问的多了分批问，不至于退回整表读。"""
    from companion import cdx_lookup
    asked = []
    monkeypatch.setattr(cdx_lookup, "_find_many", lambda where, table, field, values, **how: asked.append((table, len(values))) or {value: [] for value in values})
    monkeypatch.setattr(cdx_lookup.cdx_reindex, "runner_available", lambda: True)
    monkeypatch.setattr(cdx_lookup, "MAX_SPACED", 20)
    monkeypatch.setattr(cdx_lookup, "_widths", lambda *_a: {"VOUCHER": 12})
    view = stock_settle.View(start, shared_write.Recorder(start))
    view.none("STCRD", "STKCOD", {"NEW1", "NEW2"})
    assert view.rows("STCRD", "STKCOD", {"NEW1", "NEW2"}) == {} and not asked
    view.load("GLJNLIT", "VOUCHER", {f"JV{n:07d}" for n in range(45)})
    assert asked[:3] == [("GLJNLIT", 20), ("GLJNLIT", 20), ("GLJNLIT", 5)]   # 原值成批问，没命中的再小批补查前导空格
    assert max(size for _table, size in asked[3:]) * 3 <= 20


def test_items_and_vouchers_of_one_document_are_asked_of_the_index_once(start, monkeypatch):  # noqa: F811
    """一张单动几件货、连带改几张旧凭证：库存卡、分仓、凭证各查一次索引，不一件一件、一张一张查。"""
    from companion import stock_location
    _stocked(start, "A", True)
    other = "SECOND"
    seed(start, "STMAS", [{**_rows(start, "STMAS", STKCOD=ITEM)[0], "STKCOD": other}])
    seed(start, "STLOC", [{**row, "STKCOD": other} for row in _rows(start, "STLOC", STKCOD=ITEM)])
    seed(start, "STCRD", [{**_rows(start, "STCRD", STKCOD=ITEM)[0], "STKCOD": other, "DOCNUM": "RR0000051"}])
    days = [DAY + dt.timedelta(days=n) for n in (1, 2, 3)]
    late = [_write(start, _entry("OU", [_line(ITEM, 1, loccod=OLD), _line(other, 1, loccod=OLD)], docdate_be=_be(day), loccod=OLD)).docnum for day in days]
    for doc in late:   # 旧单的成本是错的：三张凭证都要跟着改
        for item in (ITEM, other):
            _set_row(start, "STCRD", "DOCNUM", doc, XTRNVAL=5.0, TRNVAL=5.0)
    asked, real, inside = [], stock_location.rows_where, stock_settle._settle

    def rows_where(where, table, name, field, values, **how):
        asked.append((name, field))
        return real(where, table, name, field, values, **how)

    def settle(rec):
        with monkeypatch.context() as patch:
            patch.setattr(stock_location, "rows_where", rows_where)
            return inside(rec)
    monkeypatch.setattr(stock_settle, "_settle", settle)
    res = _write(start, _entry("JU", [_line(ITEM, 5, loccod=OLD, unit_cost="30"), _line(other, 5, loccod=OLD, unit_cost="40")], docdate_be=_be(DAY), loccod=OLD))
    assert res.ok and all(_card(start, doc)[0]["XTRNVAL"] != 10.0 for doc in late)
    counted = {key: asked.count(key) for key in set(asked)}
    assert counted[("STCRD", "STKCOD")] == counted[("STLOC", "STKCOD")] == counted[("GLJNLIT", "VOUCHER")] == 1, counted


@BOTH
@METHODS
def test_the_rows_of_an_item_are_read_once_for_the_whole_calculation(start, method, by_place, monkeypatch):  # noqa: F811
    """整件重算要把一件货今年的每一行都读到，热门货一遍就是几十 MB（``dbf_schema.ONE_PASS_PURPOSES`` 按这个理由单独登记）：写一张、作废一张，
    每件货都只许去盘上问一遍。计量那边按读过的段判重复（01-02 起），这里守的是连问都只问一次。"""
    from companion import cdx_lookup

    _stocked(start, method, by_place)
    _put(start, "OU", 2, OLD, "")
    asked, real = [], cdx_lookup.find_long
    monkeypatch.setattr(cdx_lookup, "find_long", lambda where, table, by, values: asked.extend(value for value in values if (table, by) == ("STCRD", "STKCOD")) or real(where, table, by, values))
    early = _put(start, "JU", 3, OLD, "12", BEFORE)
    assert asked == [ITEM]
    asked.clear()
    _take_back(start, early, "JU", 3, OLD)
    assert asked == [ITEM]


@BOTH
@METHODS
def test_the_disk_is_asked_no_more_often_when_more_old_vouchers_change(start, method, by_place, monkeypatch):  # noqa: F811
    """逐张算旧凭证时，「凭证表在不在」「是不是永续盘存」一次计算里各问一次盘：每张都问，网络盘上几千张旧单就多出几千次往返（12-31 服务器
    测试账套，约 2,250 张凭证，写前计算 34 秒对本机盘 7 秒）。"""
    from companion import dbf_stock, stock_location

    _stocked(start, method, by_place)
    asked, inside = [], stock_settle._settle
    file, perpetual, plan = stock_location._file, dbf_stock._perpetual, stock_recost.journal_plan
    planned = []

    def settle(rec):
        with monkeypatch.context() as patch:
            patch.setattr(stock_location, "_file", lambda where, name: asked.append(name) or file(where, name))
            patch.setattr(dbf_stock, "_perpetual", lambda where: asked.append("perpetual") or perpetual(where))
            patch.setattr(stock_recost, "journal_plan", lambda *a, **k: planned.append(1) or plan(*a, **k))
            return inside(rec)
    monkeypatch.setattr(stock_settle, "_settle", settle)

    def once(late):
        docs = [_put(start, "OU", 1, OLD, "", DAY + dt.timedelta(days=n % 3)) for n in range(late)]
        for doc in docs:   # 旧单的成本是错的：每张凭证都要改
            _set_row(start, "STCRD", "DOCNUM", doc, XTRNVAL=5.0, TRNVAL=5.0)
        asked.clear(), planned.clear()
        _put(start, "JU", 3, OLD, "12", BEFORE)
        return len(planned), {name: asked.count(name) for name in set(asked)}
    few, many = once(2), once(7)
    assert few[0] >= 2 and many[0] >= few[0] + 4   # 真的多算了几张凭证
    assert few[1] == many[1] and many[1]["perpetual"] == 1, (few, many)
