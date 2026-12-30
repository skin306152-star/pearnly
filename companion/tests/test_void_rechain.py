# -*- coding: utf-8 -*-
"""作废库存单时批次链回到写前（``dbf_void._rechain``；11-24 原生作废实录，库存 5.1 收口）。

两次原生实录（测试机1，服务器测试账套，写前整本快照、写后整本还原）逐字段做成期望：
- 70EXP\\test（平均成本、不分仓）：501780 主档链 25 / 1,200、批号 TK0000001；原生录 JU 再原生作废 → 主档链、批号、总结存、单价全回写前。
- 69EXP\\NLTTEST（先进先出 + 分仓计价）：40003046 的 01 仓空链（结存 0、无批号）、主档抄的是陈旧的 02 仓链；原生录 JU +2 @15 →
  明细行记写前 0 / 0、批号 B/F，01 仓链 2 / 30、LOCVAL 30，主档抄 01 仓链；原生作废 → 01 仓结存、LOCVAL、链回 0、批号 B/F，主档重抄 01 仓链（0 / 0 / B/F），总结存回写前。
以前 CC 作废只把结存加回，批号、仓链、LOCVAL 都停在被作废的单上（作废探针 150 次里 148 次）。
"""

from __future__ import annotations

import datetime as dt

import pytest

from account_rules_fixture import cost_method, isinfo
from test_dbf_stock import _chain, _entry, _line, _receipt, _set_master, _write, book  # noqa: F401
from test_dbf_void import _void
from test_stock_location import _buy, _item, _purchase, _rows, _stloc, acct  # noqa: F401

TK_LOT = "20261026:TK0000001     1"
STALE = "202208113RL002200034   1"


def _master(acct):
    row = _rows(acct, "STMAS", STKCOD="ICE01")[0]
    return {k: (row[k].rstrip() if isinstance(row[k], str) else row[k]) for k in ("MLOTNUM", "MREMBAL", "MREMVAL", "TOTBAL", "TOTVAL")}


def _patch_rows(acct, docnum, **fields):
    import dbf as _dbf
    table = _dbf.Table(str(acct / "STCRD.DBF"), codepage="cp874")
    table.open(_dbf.READ_WRITE)
    try:
        for record in table:
            if record["DOCNUM"].strip() == docnum:
                with record:
                    for key, value in fields.items():
                        record[key] = value
    finally:
        table.close()


def _place(acct, loc="01"):
    row = _stloc(acct, "ICE01", loc)
    return (row["LOCBAL"], round(row["LOCVAL"], 2), row["MREMBAL"], round(row["MREMVAL"], 2), row["MLOTNUM"].rstrip())


def _average(book):
    """70EXP\\test 那样：平均成本、不分仓，主档链 25 / 1,200、批号指盘点 TK 那一批。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _set_master(book, MLOTNUM=TK_LOT, MREMBAL=25.0, MREMVAL=1200.0, TOTBAL=25.0, TOTVAL=1200.0, UNITPR=48.0)
    return book


def _by_place(book):
    """69EXP\\NLTTEST 那样：先进先出 + 分仓计价，01 仓空链，主档抄着别的仓的陈旧链。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", LOC_COST="Y", NEGALLOW="Y")
    _set_master(book, MLOTNUM=STALE, MREMBAL=6.0, MREMVAL=49.04, TOTBAL=5.0, TOTVAL=50.0)
    _chain(book, "ICE01", "01", LOCBAL=0.0, LOCVAL=0.0, BEGBAL=0.0, BEGVAL=0.0, MREMBAL=0.0, MREMVAL=0.0, MLOTNUM="")
    return book


def test_voiding_the_last_adjustment_in_an_average_cost_book_puts_the_master_chain_back_like_native(book):
    acct = _average(book)
    before = _master(acct)
    res = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15")]))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == (25.0, 1200.0, TK_LOT)  # 原生：行上记写前链
    assert _master(acct)["MLOTNUM"] != TK_LOT
    assert _void(acct, res.docnum, "JU", [{"code": "ICE01", "qty": "2"}]).ok
    assert _master(acct) == before  # 原生作废：批号、链、总结存全回写前（以前批号停在被作废的 JU 上）


def test_voiding_the_last_adjustment_in_a_book_costed_by_warehouse_puts_the_warehouse_chain_back_like_native(book):
    acct = _by_place(book)
    res = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15")]))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    # 原生增加行：空链记写前 0 / 0、批号 B/F
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == (0.0, 0.0, "B/F")
    lot = f"202603201{res.docnum:<12}  1"
    assert _place(acct) == (2.0, 30.0, 2.0, 30.0, lot)
    assert _master(acct) == {"MLOTNUM": lot, "MREMBAL": 2.0, "MREMVAL": 30.0, "TOTBAL": 7.0, "TOTVAL": 80.0}
    assert _void(acct, res.docnum, "JU", [{"code": "ICE01", "qty": "2"}]).ok
    # 原生作废：仓结存、LOCVAL、仓链回 0、批号 B/F；主档重抄这个仓的链，总结存回写前（不回那条陈旧的主档链）
    assert _place(acct) == (0.0, 0.0, 0.0, 0.0, "B/F")
    assert _master(acct) == {"MLOTNUM": "B/F", "MREMBAL": 0.0, "MREMVAL": 0.0, "TOTBAL": 5.0, "TOTVAL": 50.0}


def test_a_document_written_after_a_void_continues_the_restored_chain(book):
    acct = _by_place(book)
    first = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15")]))
    assert _void(acct, first.docnum, "JU", [{"code": "ICE01", "qty": "2"}]).ok
    again = _write(acct, _entry("JU", [_line("ICE01", 1, unit_cost="20")], docdate_be="690321"))
    assert again.ok, again.error
    line = _rows(acct, "STCRD", DOCNUM=again.docnum)[0]
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == (0.0, 0.0, "B/F")
    lot = f"202603211{again.docnum:<12}  1"
    assert _place(acct) == (1.0, 20.0, 1.0, 20.0, lot)
    assert _master(acct)["MLOTNUM"] == lot


def test_voiding_an_adjustment_that_is_not_the_last_on_the_chain_takes_only_its_own_part_out(book):
    """链上后面还有别的单：链回到没有这张单的样子，后面那张单记的写前结存跟着退回（12-26 真机 f3 / f4：Express 作废补录的单，
    后面各行的写前三栏一起改；以前没有实录，不动别的单的明细）。"""
    acct = _by_place(book)
    first = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15")]))
    second = _write(acct, _entry("JU", [_line("ICE01", 1, unit_cost="20")], docdate_be="690321"))
    assert first.ok and second.ok
    lot = f"202603211{second.docnum:<12}  1"
    assert _void(acct, first.docnum, "JU", [{"code": "ICE01", "qty": "2"}]).ok
    assert _place(acct) == (1.0, 20.0, 1.0, 20.0, lot)
    assert _master(acct)["MLOTNUM"] == lot
    assert _rows(acct, "STCRD", DOCNUM=second.docnum)[0]["MREMBAL"] == 0.0  # 后面那张单写前不再有这 2 个


def test_a_row_that_does_not_lead_to_the_current_chain_falls_back_to_taking_the_difference_out(book):
    """老版本 CC 写的行记的是写后值（或增加行写前为负记了 0）：按行回会错，退回按差额回；批号指着本单的批就回行上记的批号。"""
    acct = _average(book)
    res = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15")]))
    import dbf
    from companion import dbf_schema
    table = dbf.Table(str(acct / "STCRD.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in dbf_schema.live_rows(table):
            if (rec.DOCNUM or "").strip() == res.docnum:
                with rec as row:
                    row["MREMBAL"], row["MREMVAL"] = 27.0, 1230.0  # 写后值
    finally:
        table.close()
    assert _void(acct, res.docnum, "JU", [{"code": "ICE01", "qty": "2"}]).ok
    assert _master(acct) == {"MLOTNUM": TK_LOT, "MREMBAL": 25.0, "MREMVAL": 1200.0, "TOTBAL": 25.0, "TOTVAL": 1200.0}



def _add_place(acct, code, loc, **fields):
    """STLOC 加一行（老账套那样：有结存、没批号 → 这个仓不记链，链在主档上）。"""
    import dbf
    from companion import dbf_schema
    table = dbf.Table(str(acct / "STLOC.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        names = {name.upper() for name in table.field_names}
        table.append({k: v for k, v in {"STKCOD": code, "LOCCOD": loc, **fields}.items() if k in names})
    finally:
        table.close()


def test_a_document_on_a_warehouse_with_its_chain_and_one_without_leaves_the_master_on_the_warehouse_chain(book):
    """先进先出，同一件存货一张单动两个仓：01 仓空着，02 仓有年初结存、没批号（写的时候照年初起链，D-263）。作废后各回各的，主档抄最后动的 02 仓，
    两个仓的差额都不重复算进主档（审查 11-25）。"""
    acct = _by_place(book)
    cost_method(acct, "F")
    _add_place(acct, "ICE01", "02", LOCBAL=5.0, LOCVAL=50.0, BEGBAL=5.0, BEGVAL=50.0)
    res = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15"), _line("ICE01", 3, loccod="02", unit_cost="10")]))
    assert res.ok, res.error
    assert _void(acct, res.docnum, "JU", [{"code": "ICE01", "qty": "2"}, {"code": "ICE01", "qty": "3"}]).ok
    assert _place(acct) == (0.0, 0.0, 0.0, 0.0, "B/F")
    assert _place(acct, "02") == (5.0, 50.0, 5.0, 50.0, "B/F")
    assert _master(acct) == {"MLOTNUM": "B/F", "MREMBAL": 5.0, "MREMVAL": 50.0, "TOTBAL": 5.0, "TOTVAL": 50.0}


def test_an_increase_on_a_master_chain_left_negative_on_an_earlier_day_records_it_as_stored_and_a_void_puts_it_back(book):
    """11-25 原生实录（70EXP\\test 物料 000004，平均成本、不分仓）：主档链 -2 / 0、批号 -/F（10-26 起，当天没有别的明细）→ 原生 JU +15
    明细记写前原值 -2 / 0、批号 -/F（带标记原样），主档 13、批号换成本单的批；原生作废 → 主档原样回 (-2, 0, -2, 0, -/F)。
    以前 CC 行上记 0 / B/F，作废后回成 0 / B/F、标记丢了（101 本回放里 8 本）。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _set_master(book, MLOTNUM="-/F", MREMBAL=-2.0, MREMVAL=0.0, TOTBAL=-2.0, TOTVAL=0.0, UNITPR=0.0)
    before = _master(book)
    res = _write(book, _entry("JU", [_line("ICE01", 15, unit_cost="0")]))
    assert res.ok, res.error
    line = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["POSOPR"], line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == ("1", -2.0, 0.0, "-/F")
    assert _master(book) == {"MLOTNUM": f"202603201{res.docnum:<12}  1", "MREMBAL": 13.0, "MREMVAL": 0.0, "TOTBAL": 13.0, "TOTVAL": 0.0}
    assert _void(book, res.docnum, "JU", [{"code": "ICE01", "qty": "15"}]).ok
    assert _master(book) == before


def test_a_purchase_on_a_master_chain_left_negative_records_the_negative_balance_and_the_mark(acct):
    """进货 RR 行遇到跨日的负链，照记负数与标记（12-26 真机 RR0000123：卖超 3 个后进货，行上 -3、批号带「-」；以前没有实录，记 0）。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _set_master(acct, MLOTNUM="-/F", MREMBAL=-2.0, MREMVAL=0.0, TOTBAL=-2.0, TOTVAL=0.0)
    res = _buy(acct, _purchase([_item("ICE01", 5, 100.0, "stock_item")]))
    assert res.ok, res.error
    line = [r for r in _rows(acct, "STCRD", STKCOD="ICE01") if r["POSOPR"] == "0"][-1]
    assert (line["MREMBAL"], line["MLOTNUM"].rstrip()) == (-2.0, "-/F")


def test_voiding_a_count_loss_puts_the_master_lot_back_whether_or_not_the_row_records_it(book):
    """盘亏行照原生记写前的批号（12-23 原生 TK2400001）；以前的 CC 不记，那种行作废时主档批号留着现在的，不回成空（审查 11-25）。"""
    lot = "20261026:TK0000099     1"  # 写前那一批；不用 TK_LOT：夹具这张新单也编成 TK0000001
    for head, old in ((lot, False), ("-/F", False), (lot, True), ("-/F", True)):
        isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
        _set_master(book, MLOTNUM=head, MREMBAL=5.0, MREMVAL=50.0, TOTBAL=5.0, TOTVAL=50.0, UNITPR=10.0)
        before = _master(book)
        res = _write(book, _entry("TK", [_line("ICE01", -2)]))
        assert res.ok, res.error
        assert _rows(book, "STCRD", DOCNUM=res.docnum)[0]["MLOTNUM"].strip() == head
        if old:
            _patch_rows(book, res.docnum, MLOTNUM="", POSOPR=":")
            _set_master(book, MLOTNUM=head)  # 旧写法盘亏不碰主档批号
        assert _void(book, res.docnum, "TK", [{"code": "ICE01", "qty": "-2"}]).ok
        assert _master(book) == before


def test_a_count_gain_records_the_lot_before_writing_and_its_void_puts_it_back(book):
    """11-28 70EXP\\test 原生实录 TK0000002（501780 盘盈 +5）：行上 MLOTNUM 记写前主档那一批（20261026:TK0000001），挂靠的进货批只记
    RDOCNUM（RR0000014）；原生作废主档五栏原样回写前，批号就是行上记的那一批，不是挂靠的进货批。"""
    import datetime as dt
    from test_dbf_stock import _receipt
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _receipt(book, "RR0000009", dt.date(2026, 3, 1), 10, 400)
    first = _write(book, _entry("JU", [_line("ICE01", 1, unit_cost="40")], docdate_be="690310"))
    assert first.ok, first.error
    ju_lot = f"202603101{first.docnum:<12}  1"
    before = _master(book)
    assert before["MLOTNUM"] == ju_lot
    res = _write(book, _entry("TK", [_line("ICE01", 2)]))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["MLOTNUM"].strip(), row["RDOCNUM"].strip()) == (ju_lot.strip(), "RR0000009     1".strip())
    assert _void(book, res.docnum, "TK", [{"code": "ICE01", "qty": "2"}]).ok
    assert _master(book) == before


def test_voiding_an_older_cc_count_gain_that_recorded_the_linked_lot_finds_the_lot_before_it(book):
    """11-28 前 CC 写的盘盈行记的是挂靠的进货批（= RDOCNUM）：那种行作废时仍按库存卡写入顺序找本单之前的链头，不回到那张进货的批。"""
    import datetime as dt
    from test_dbf_stock import _receipt
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _receipt(book, "RR0000009", dt.date(2026, 3, 1), 10, 400)
    first = _write(book, _entry("JU", [_line("ICE01", 1, unit_cost="40")], docdate_be="690310"))
    assert first.ok, first.error
    before = _master(book)
    res = _write(book, _entry("TK", [_line("ICE01", 2)]))
    assert res.ok, res.error
    _patch_rows(book, res.docnum, MLOTNUM="202603010RR0000009     1")  # 旧版写法
    assert _void(book, res.docnum, "TK", [{"code": "ICE01", "qty": "2"}]).ok
    assert _master(book) == before


def test_voiding_a_count_in_a_book_costed_by_warehouse_puts_the_warehouse_chain_back(book):
    """盘点再作废：仓链、LOCVAL 与主档都回写前（101 本回放 T7HENG15：以前倒扣成 -84）。旧写法的盘点见 ``test_count_lots``。"""
    acct = _by_place(book)
    first = _write(acct, _entry("JU", [_line("ICE01", 2, unit_cost="15")]))
    assert first.ok, first.error
    place_before, master_before = _place(acct), _master(acct)
    for qty in ("-1", "1"):
        res = _write(acct, _entry("TK", [_line("ICE01", int(qty), unit_cost="99")]))
        assert res.ok, res.error
        assert _void(acct, res.docnum, "TK", [{"code": "ICE01", "qty": qty}]).ok
        assert _place(acct) == place_before
        assert _master(acct) == master_before


def test_the_head_before_a_document_follows_write_order():
    """``_previous_lot``：按记录号往前找；进货类正数行是它自己的新批，其余记了批号的行是它记的批号，没记的跳过。"""
    import datetime as dt
    from decimal import Decimal as Dc
    from companion import dbf_void
    day = dt.date(2026, 3, 1)
    rr = ((day, ("0", "RR0000009", 1)), "0", "RR0000009", "1", day, Dc(10), 1, "")
    later_by_date = ((dt.date(2026, 4, 1), ("0", "RR0000010", 1)), "0", "RR0000010", "1", dt.date(2026, 4, 1), Dc(5), 2, "")
    issue = ((day, ("6", "OU0000001", 1)), "6", "OU0000001", "1", day, Dc(-1), 3, "202603010RR0000009     1")
    loss = ((day, (":", "TK0000001", 1)), ":", "TK0000001", "1", day, Dc(-1), 4, "")
    gain = ((day, (":", "TK0000002", 1)), ":", "TK0000002", "1", day, Dc(1), 5, "")
    rows = [rr, later_by_date, issue, loss, gain]
    assert dbf_void._previous_lot(rows, 4) == "202603010RR0000009     1"  # 出库记的批号，不是日期更晚的 RR0000010
    assert dbf_void._previous_lot(rows, 6) == "20260301:TK0000002     1"  # 盘盈成新批，主档链与仓链都是（12-23）
    assert dbf_void._previous_lot(rows, 1) == ""


@pytest.mark.usefixtures("as_recorded")
def test_voiding_a_count_gain_with_no_earlier_rows_goes_back_to_the_purchase_lot_it_links(book):
    """库存卡上没有更早的行（清过卡的账套，101 本回放 T 副本 39 本）：盘盈作废退回行上挂靠的进货批，不回 B/F。"""
    import datetime as dt
    from test_dbf_stock import _receipt
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _receipt(book, "RR0000009", dt.date(2026, 3, 21), 10, 400)  # 在盘盈单之后写入的行不算「之前」
    lot = "202603210RR0000009     1"
    _set_master(book, MLOTNUM=lot, MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0)
    before = _master(book)
    res = _write(book, _entry("TK", [_line("ICE01", 2)], docdate_be="690322"))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert row["MLOTNUM"].strip() == lot
    import dbf
    from companion import dbf_schema
    t = dbf.Table(str(book / "STCRD.DBF"), codepage=dbf_schema.CODEPAGE); t.open(dbf.READ_WRITE)
    try:  # 模拟清过卡：把那张进货行删掉，只留主档上的批号
        for rec in dbf_schema.live_rows(t):
            if (rec.DOCNUM or "").strip() == "RR0000009":
                dbf.delete(rec)
    finally:
        t.close()
    assert _void(book, res.docnum, "TK", [{"code": "ICE01", "qty": "2"}]).ok
    assert _master(book)["MLOTNUM"] == lot


def test_a_count_gain_on_a_master_chain_like_70exp_test_matches_the_native_record(book):
    """照 11-28 原生 TK0000002：主档 25 / 1,200、批号 20261026:TK0000001；盘盈 +5 挂进货批 → 行记写前批号与写前结存，主档换成本单的批；
    作废后主档五栏回到写前。"""
    import datetime as dt
    from test_dbf_stock import _receipt
    acct = _average(book)
    PRE_LOT = "20261026:TK0000009     1"  # 写前那一批（原生是 TK0000001；夹具这张新单也编成 TK0000001，换个号免得撞号）
    _receipt(acct, "RR0000014", dt.date(2026, 10, 26), 1, 60)
    _set_master(acct, MLOTNUM=PRE_LOT, MREMBAL=25.0, MREMVAL=1200.0, TOTBAL=25.0, TOTVAL=1200.0, UNITPR=48.0)
    before = _master(acct)
    res = _write(acct, _entry("TK", [_line("ICE01", 5)], docdate_be="691128"))
    assert res.ok, res.error
    row = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["MLOTNUM"].rstrip(), row["MREMBAL"], row["MREMVAL"], row["RDOCNUM"].rstrip()) == (PRE_LOT, 25.0, 1200.0, "RR0000014     1")
    assert _master(acct)["MLOTNUM"] == f"20261128:{res.docnum:<12}  1"
    assert _void(acct, res.docnum, "TK", [{"code": "ICE01", "qty": "5"}]).ok
    assert _master(acct) == before


def test_voiding_an_older_cc_count_gain_with_no_lot_on_the_row_does_not_leave_the_master_on_the_voided_lot(book, caplog):
    """11-28 前 CC 写盘盈、挂不上进货批时行上批号是空的；写入时主档已换成本单的批。作废不能照「行上没记批号就不动」留着那一批
    （101 本回放 T7HENG15 / T7PREMIU：主档指着已作废的 TK），按库存卡写入顺序找回之前的链头；日志留「旧版盘盈行」标记（已知限制，便于以后定位）。"""
    import datetime as dt
    import logging
    from test_dbf_stock import _receipt
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _receipt(book, "RR0000009", dt.date(2026, 3, 1), 10, 400)
    first = _write(book, _entry("JU", [_line("ICE01", 1, unit_cost="40")], docdate_be="690310"))
    assert first.ok, first.error
    before = _master(book)
    res = _write(book, _entry("TK", [_line("ICE01", 2)]))
    assert res.ok, res.error
    _patch_rows(book, res.docnum, MLOTNUM="", RDOCNUM="")  # 旧版写法：没挂上批
    with caplog.at_level(logging.INFO):
        assert _void(book, res.docnum, "TK", [{"code": "ICE01", "qty": "2"}]).ok
    assert _master(book) == before
    assert any("旧版盘盈行" in record.getMessage() and res.docnum in record.getMessage() for record in caplog.records)


def _marked_master(book, bal):
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _set_master(book, MLOTNUM="-/F", MREMBAL=float(bal), MREMVAL=0.0, TOTBAL=float(bal), TOTVAL=0.0, UNITPR=0.0)
    return _master(book)


def test_an_issue_on_a_master_chain_with_the_negative_mark_records_the_marked_lot_and_a_void_puts_it_back(book):
    """11-25 原生实录（70EXP\\test 000004，主档 -2 / 0、-/F）：原生 OU0000002 出 1 → 明细记 -2 / 0、批号 -/F；原生作废 → 主档原样回。"""
    before = _marked_master(book, -2)
    res = _write(book, _entry("OU", [_line("ICE01", 1)]))
    assert res.ok, res.error
    line = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["POSOPR"], line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == ("6", -2.0, 0.0, "-/F")
    assert _master(book)["MLOTNUM"] == "-/F" and _master(book)["TOTBAL"] == -3.0
    assert _void(book, res.docnum, "OU", [{"code": "ICE01", "qty": "1"}]).ok
    assert _master(book) == before


def test_a_count_loss_on_a_master_chain_with_the_negative_mark_keeps_the_mark_through_a_void(book):
    """盘亏行同领用，记写前的批号、带「负」标记；作废后主档批号带标记原样留着。"""
    before = _marked_master(book, 5)
    res = _write(book, _entry("TK", [_line("ICE01", -2)]))
    assert res.ok, res.error
    assert _rows(book, "STCRD", DOCNUM=res.docnum)[0]["MLOTNUM"].strip() == "-/F"
    assert _void(book, res.docnum, "TK", [{"code": "ICE01", "qty": "-2"}]).ok
    assert _master(book) == before


def test_a_sale_on_a_master_chain_with_the_negative_mark_records_the_marked_lot(acct):
    """11-25 原生实录（70EXP\\test 000004，主档 -2 / -/F）：原生 IV0000051 销 1 → 明细记 -2 / 0、批号 -/F，原生作废按行原样回写主档。
    CC 不作废销货单（作废由财务在 Express 里做），所以这里只核行上记的写前状态与原生一致。"""
    from test_stock_location import _sale, _sell
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _set_master(acct, MLOTNUM="-/F", MREMBAL=-2.0, MREMVAL=0.0, TOTBAL=-2.0, TOTVAL=0.0)
    res = _sell(acct, _sale([_item("ICE01", 1, 10.0, "stock_sale")]))
    assert res.ok, res.error
    line = [r for r in _rows(acct, "STCRD", STKCOD="ICE01") if r["POSOPR"] == "9"][-1]
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == (-2.0, 0.0, "-/F")


# —— 先进先出的链只记当前批的剩余（12-23）：作废照样回到写前 ——

def _fifo_place(book):
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", LOC_COST="Y", NEGALLOW="Y")
    cost_method(book, "F")
    _receipt(book, "RR0000009", dt.date(2026, 3, 1), 10, 400)
    _receipt(book, "RR0000010", dt.date(2026, 3, 5), 10, 450)
    head = "202603010RR0000009     1"
    _chain(book, "ICE01", "01", MLOTNUM=head, MREMBAL=2.0, MREMVAL=80.0, LOCVAL=530.0, LOCBAL=12.0)
    return head


@pytest.mark.parametrize("kind, qty", [("OU", 1), ("OU", 2), ("OU", 5), ("OU", 14), ("JU", 3)])
def test_voiding_in_a_fifo_place_goes_back_to_the_lot_before_it(book, kind, qty):
    head = _fifo_place(book)
    before = _stloc(book, "ICE01", "01")
    line = _line("ICE01", qty, **({"unit_cost": "50"} if kind == "JU" else {}))
    res = _write(book, _entry(kind, [line]))
    assert res.ok, res.error
    assert _void(book, res.docnum, kind, [{"code": "ICE01", "qty": str(qty)}]).ok
    after = _stloc(book, "ICE01", "01")
    assert (after["MLOTNUM"].strip(), after["MREMBAL"], after["MREMVAL"], after["LOCVAL"]) == (head, 2.0, 80.0, 530.0)
    assert after["LOCBAL"] == before["LOCBAL"]


@pytest.mark.parametrize("pooled", [False, True])
def test_voiding_an_earlier_increase_in_a_fifo_place_with_a_later_receipt(book, pooled):
    """后面还有别的单：现行写法的调增没动当前批，作废也不动；12-23 前的 CC 把调增并进了结存栏（结存比当前批还大），照旧减回。"""
    head = _fifo_place(book)
    res = _write(book, _entry("JU", [_line("ICE01", 5, unit_cost="50")]))
    assert res.ok, res.error
    later = _write(book, _entry("JU", [_line("ICE01", 10, unit_cost="60")], docdate_be="690321"))
    assert later.ok, later.error
    if pooled:
        head = f"202603211{later.docnum:<12}  1"
        _chain(book, "ICE01", "01", MLOTNUM=head, MREMBAL=15.0, MREMVAL=850.0)
    assert _void(book, res.docnum, "JU", [{"code": "ICE01", "qty": "5"}]).ok
    after = _stloc(book, "ICE01", "01")
    assert (after["MLOTNUM"].strip(), after["MREMBAL"], after["MREMVAL"]) == ((head, 10.0, 600.0) if pooled else (head, 2.0, 80.0))


@pytest.mark.parametrize("doctype, unit_cost", [("JU", "0"), ("TK", None)])
def test_voiding_an_increase_dated_before_later_rows_puts_the_negative_mark_back(book, doctype, unit_cost):
    """写前主档链为负、批号带标记，单据日之后又有别的行（按差额回的那条路）：作废回到行上记的批号时标记也回（12-23，TEST70 000004：
    1.12.49 回 -/F，按仓结存重写作废后一度回成 B/F）。"""
    import datetime as dt
    from test_dbf_stock import _receipt
    before = _marked_master(book, -2)
    _receipt(book, "RR0000009", dt.date(2026, 12, 1), 1, 0)
    res = _write(book, _entry(doctype, [_line("ICE01", 1, **({"unit_cost": unit_cost} if unit_cost else {}))]))
    assert res.ok, res.error
    assert _void(book, res.docnum, doctype, [{"code": "ICE01", "qty": "1"}]).ok
    assert _master(book) == before


def test_voiding_the_receipt_that_covered_an_oversell_brings_the_shortage_back(book):
    """12-24 D-102：平均成本，出超 5 个后调增 10 个 @100，剩的按这批单价重定（5 / 500）；作废回到出超时的样子，不多出一个负的货值。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _set_master(book, MLOTNUM="B/F", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0, UNITPR=0.0)
    assert _write(book, _entry("OU", [_line("ICE01", 5)])).ok
    before = _master(book)
    res = _write(book, _entry("JU", [_line("ICE01", 10, unit_cost="100")], ref_no="JU-2"))
    assert res.ok, res.error
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"]) == (5.0, 500.0)
    assert _void(book, res.docnum, "JU", [{"code": "ICE01", "qty": "10"}]).ok
    assert {name: _master(book)[name] for name in ("MREMBAL", "MREMVAL", "TOTBAL", "TOTVAL")} == \
        {name: before[name] for name in ("MREMBAL", "MREMVAL", "TOTBAL", "TOTVAL")}


@pytest.mark.parametrize("method", ["A", "F"])
def test_voiding_an_issue_entered_for_an_earlier_day_puts_the_master_back(book, method):
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y")
    cost_method(book, method)
    _set_master(book, MLOTNUM="B/F", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0, UNITPR=0.0)
    for day, doc, qty, cost in (("690105", "JU", 10, "100"), ("690110", "OU", 10, ""), ("690310", "JU", 10, "300")):
        entry = _entry(doc, [_line("ICE01", qty, **({"unit_cost": cost} if cost else {}))], ref_no=f"{doc}-{day}", docdate_be=day)
        assert _write(book, entry).ok
    before = _master(book)
    res = _write(book, _entry("OU", [_line("ICE01", 2)], ref_no="LATE", docdate_be="690106"))
    assert res.ok, res.error
    line = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["MREMBAL"], line["XTRNVAL"]) == (10.0, 200.0)
    assert _void(book, res.docnum, "OU", [{"code": "ICE01", "qty": "2"}]).ok
    after = _master(book)
    # 先进先出也整个回到写前：补录时 1 月 10 日那张旧领用跟着改成跨批取（12-26 起，同 Express），作废时一起退回，当前批仍是出完的旧批
    assert after == before


def test_voiding_a_fifo_issue_that_crossed_lots_gives_back_what_it_took(book):
    """先进先出：旧批 5 个 @10、新批 10 个 @20，领用 8 个（110）后又有进货，再作废领用：加回 110，不是 8 个都按新批的 20。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(book, "F")
    _set_master(book, MLOTNUM="B/F", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0, UNITPR=0.0)
    _chain(book, "ICE01", "01", BEGVAL=0.0)
    for day, qty, cost in (("690105", 5, "10"), ("690110", 10, "20")):
        assert _write(book, _entry("JU", [_line("ICE01", qty, unit_cost=cost)], ref_no=day, docdate_be=day)).ok
    issue = _write(book, _entry("OU", [_line("ICE01", 8)], ref_no="OUT", docdate_be="690115"))
    assert issue.ok and _rows(book, "STCRD", DOCNUM=issue.docnum)[0]["XTRNVAL"] == 110.0
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"]) == (7.0, 140.0)
    assert _write(book, _entry("JU", [_line("ICE01", 4, unit_cost="30")], ref_no="IN", docdate_be="690120")).ok
    assert _void(book, issue.docnum, "OU", [{"code": "ICE01", "qty": "8"}]).ok
    # 主档记的是当前那一批还剩多少：领用拿掉后旧批 5 个 @10 都在（12-26 真机 f4：作废后主档回到最早那一批）。总货值照样加回 110
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"], _master(book)["TOTVAL"]) == (5.0, 50.0, 370.0)


def test_voiding_a_fifo_issue_after_a_later_one_gives_back_its_own_cost(book):
    """按先后录的两张领用：前一张 4 个从旧批出（40），后一张 3 个把旧批出完、换到新批（50）；作废前一张加回 40，不按新批的单价。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(book, "F")
    _set_master(book, MLOTNUM="B/F", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0, UNITPR=0.0)
    _chain(book, "ICE01", "01", BEGVAL=0.0)
    for day, qty, cost in (("690105", 5, "10"), ("690110", 10, "20")):
        assert _write(book, _entry("JU", [_line("ICE01", qty, unit_cost=cost)], ref_no=day, docdate_be=day)).ok
    first = _write(book, _entry("OU", [_line("ICE01", 4)], ref_no="ONE", docdate_be="690115"))
    assert _write(book, _entry("OU", [_line("ICE01", 3)], ref_no="TWO", docdate_be="690116")).ok
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"]) == (8.0, 160.0)
    assert _void(book, first.docnum, "OU", [{"code": "ICE01", "qty": "4"}]).ok
    # 后一张领用跟着重算：前一张拿掉后它的 3 个都从旧批出（30，原来 50），旧批还剩 2 个（12-26 真机 f3：作废后旧出库 1,099 → 699）
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"], _master(book)["TOTVAL"]) == (2.0, 20.0, 220.0)


def test_voiding_a_late_fifo_issue_that_crossed_lots_in_the_chain(book):
    """补录的领用：行上按那天的批记 20，此刻的链却是从 3 月的批（剩 1 个 @30）跨到 4 月的批（@40）扣的 70；作废加回 70。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(book, "F")
    _set_master(book, MLOTNUM="B/F", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0, UNITPR=0.0)
    for day, doc, qty, cost in (("690105", "JU", 5, "10"), ("690110", "OU", 5, ""), ("690305", "JU", 3, "30"), ("690306", "OU", 2, ""), ("690405", "JU", 9, "40")):
        assert _write(book, _entry(doc, [_line("ICE01", qty, **({"unit_cost": cost} if cost else {}))], ref_no=day, docdate_be=day)).ok
    late = _write(book, _entry("OU", [_line("ICE01", 2)], ref_no="LATE", docdate_be="690106"))
    assert late.ok and _rows(book, "STCRD", DOCNUM=late.docnum)[0]["XTRNVAL"] == 20.0
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"]) == (8.0, 320.0)
    assert _void(book, late.docnum, "OU", [{"code": "ICE01", "qty": "2"}]).ok
    # 补录时后面两张旧领用跟着改成跨批取，作废时一起退回：当前批回到 3 月那一批剩的 1 个 @30（12-26 起，同 Express）
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"]) == (1.0, 30.0)


def test_voiding_a_late_fifo_issue_after_a_receipt_dated_between_took_over_its_oversell(book):
    """1 月 1 日的批剩 2 个 @10、1 月 20 日的批 10 个 @30；1 月 5 日补录领用 4 个扣了 80。之后补录 1 月 15 日进货 5 个 @20：那天卖超的 2 个
    改由它补（12-27 起，同按日期从头录），领用改成 60、当前批是它剩的 3 个；作废领用，三批都整批回来，当前批回到第一批。"""
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(book, "F")
    _set_master(book, MLOTNUM="B/F", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=0.0, TOTVAL=0.0, UNITPR=0.0)
    _chain(book, "ICE01", "01", BEGVAL=0.0)
    for day, qty, cost in (("690101", 2, "10"), ("690120", 10, "30")):
        assert _write(book, _entry("JU", [_line("ICE01", qty, unit_cost=cost)], ref_no=day, docdate_be=day)).ok
    late = _write(book, _entry("OU", [_line("ICE01", 4)], ref_no="LATE", docdate_be="690105"))
    assert late.ok and (_master(book)["MREMBAL"], _master(book)["MREMVAL"]) == (8.0, 240.0)
    assert _write(book, _entry("JU", [_line("ICE01", 5, unit_cost="20")], ref_no="BEHIND", docdate_be="690115")).ok
    assert _rows(book, "STCRD", DOCNUM=late.docnum)[0]["XTRNVAL"] == 60.0      # 2 × 10 + 2 × 20
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"], _master(book)["TOTVAL"]) == (3.0, 60.0, 360.0)
    assert _void(book, late.docnum, "OU", [{"code": "ICE01", "qty": "4"}]).ok
    assert (_master(book)["MREMBAL"], _master(book)["MREMVAL"], _master(book)["TOTVAL"]) == (2.0, 20.0, 420.0)
