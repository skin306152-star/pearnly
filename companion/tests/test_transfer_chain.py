# -*- coding: utf-8 -*-
"""调拨链连带到第三个及以后的仓（12-27 真机 W3，测试机 2 + 服务器测试账套，Express 界面手工录）：01 仓进 10 × 100（12-02）、调拨
01 → 02 共 5 件（12-04）、02 → 03 共 3 件（12-05）、三个仓各出 1（12-06），再补录 01 仓 12-01 进 10 × 400。Express「重算结存」把成本
一路带过去：平均成本三张出库都 100 → 250、先进先出 100 → 400，两张调拨、三个仓的货值与凭证同改（``w3/w0`` → ``w3/w1c``）。
别的走法（四个仓、一仓调去两仓、调回原仓、一张单几件货）没有单独的样本，同一条规则推的，用守恒与逐仓手算核。"""
from __future__ import annotations

from decimal import Decimal

import pytest

from account_rules_fixture import seed
from companion import stock_recost
from test_cost_recalc_samples import CODE, SAMPLES, _buy, _chain, _entry, _item, _line, _open_book, _purchase, _rows, _write, acct, book   # noqa: F401
from test_dbf_transfer import _line as _moved_line, _transfer, _write as _move
from test_stock_location import INVENTORY_ACC, _stloc
from test_transfer_recost import _wrong

METHODS = pytest.mark.parametrize("method,sample", [("A", "A2EN1"), ("F", "A2FF1")], ids=["平均", "先进先出"])


def _places(book, method, places=("01", "02", "03")):   # noqa: F811
    _open_book(book, method, True)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    known = {str(row["TYPCOD"]).strip() for row in _rows(book, "ISTAB") if str(row["TABTYP"]).strip() == "21"}
    seed(book, "ISTAB", [{"TABTYP": "21", "TYPCOD": loc} for loc in places if loc not in known])
    for loc in places[1:]:
        if _stloc(book, CODE, loc) is None:
            seed(book, "STLOC", [{"STKCOD": CODE, "LOCCOD": loc}])
        _chain(book, CODE, loc, MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)


def _in(book, day, qty, price, loc="01"):   # noqa: F811
    res = _buy(book, _purchase([_item(CODE, qty, float(qty * price), "stock_item", loccod=loc)], docdate=day, ref_no=f"0{day}{loc}{qty}"))
    assert res.ok, res.error
    return res


def _tr(book, day, qty, source, target):   # noqa: F811
    res = _move(book, _transfer([_moved_line(CODE, qty, loccod=source)], docdate_be=day, loccod=source, to_loccod=target))
    assert res.ok, res.error
    return res


def _out(book, day, qty, loc):   # noqa: F811
    res = _write(book, _entry("OU", [_line(CODE, qty, loccod=loc)], docdate_be=day, loccod=loc))
    assert res.ok, res.error
    return res


def _cost(book, res, posopr=None):   # noqa: F811
    return {str(r["POSOPR"]).strip(): round(abs(float(r["XTRNVAL"])), 2) for r in _rows(book, "STCRD", DOCNUM=res.docnum)}[posopr or "6"]


def _even(book, places=("01", "02", "03")):   # noqa: F811
    """守恒：凭证里的存货净额 = 总货值 = 各仓货值之和；数量同；每张调拨调出、调入两行相等；平均成本各仓的链货值 = 这个仓的货值。"""
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    held = [_stloc(book, CODE, loc) for loc in places]
    stock = sum(float(r["AMOUNT"] or 0) * (1 if str(r["TRNTYP"]).strip() == "0" else -1)
                for r in _rows(book, "GLJNLIT") if str(r["ACCNUM"]).strip() == INVENTORY_ACC)
    assert round(stock, 2) == round(master["TOTVAL"], 2) == round(sum(one["LOCVAL"] for one in held), 2)
    assert master["TOTBAL"] == sum(one["LOCBAL"] for one in held)
    pairs: dict = {}
    for r in _rows(book, "STCRD", STKCOD=CODE):
        if str(r["POSOPR"]).strip() in "34":
            pairs.setdefault((r["DOCNUM"], r["SEQNUM"]), []).append(round(abs(float(r["XTRNVAL"])), 2))
    assert all(len(set(pair)) == 1 for pair in pairs.values()), pairs


def _w3(book, method):   # noqa: F811
    _places(book, method)
    _in(book, "691202", 10, 100)
    moved = [_tr(book, "691204", 5, "01", "02"), _tr(book, "691205", 3, "02", "03")]
    return moved, [_out(book, "691206", 1, loc) for loc in ("01", "02", "03")]


@METHODS
def test_a_late_receipt_reaches_the_third_warehouse_as_express_left_it(book, method, sample):   # noqa: F811
    _w3(book, method)
    for loc in ("01", "02", "03"):
        assert _wrong(book, loc, SAMPLES["w3/w0"]["items"], sample) == [], loc
    late = _in(book, "691201", 10, 400)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    for loc in ("01", "02", "03"):
        wrong = _wrong(book, loc, SAMPLES["w3/w1c"]["items"], sample)
        if method == "A":
            # 平均成本调入行的 LOTVAL：Express 手工存补录单时会改（``g6c/x1``：500 → 1,250，我们照它），「重算结存」不碰这一栏——
            # 这个样本是重算出来的，还留着旧数；写成新数后再重算也不动（12-27 真机 T2）
            wrong = [one for one in wrong if one[1] != "LOTVAL"]
        assert wrong == [], loc
    assert round(_rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"], 2) == {"A": 4250.0, "F": 3800.0}[method]
    assert late.notes[stock_recost.NOTE_DONE]["count"] == 5   # 两张调拨、三张出库
    _even(book)


def test_a_first_in_first_out_transfer_waiting_behind_other_stock_is_taken_at_its_new_cost(book):   # noqa: F811
    """先进先出：调入仓原来就有货，调入的那一批排在后面，等前面的出完才轮到它。它改了价，轮到它时要按新价出。"""
    _places(book, "F", ("01", "02"))
    _in(book, "691201", 4, 50, "02")
    _in(book, "691202", 10, 100)
    moved = _tr(book, "691204", 5, "01", "02")
    out = _out(book, "691206", 6, "02")
    assert _cost(book, out) == 400.0      # 4 × 50 + 2 × 100
    late = _in(book, "691201", 10, 400)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert (_cost(book, moved, "4"), _cost(book, moved, "3")) == (2000.0, 2000.0)
    assert _cost(book, out) == 1000.0     # 4 × 50 + 2 × 400
    place = _stloc(book, CODE, "02")
    assert (place["MREMBAL"], round(place["MREMVAL"], 2), round(place["LOCVAL"], 2)) == (3.0, 1200.0, 1200.0)
    _even(book, ("01", "02"))


@METHODS
def test_voiding_the_late_receipt_puts_every_warehouse_back(book, method, sample):   # noqa: F811
    """写完再作废：补录的是调增（库存单可以作废），三个仓逐栏回到 ``w3/w0``，五张旧单的成本与凭证都退回。"""
    from test_dbf_stock import COGS_ACC
    from test_dbf_void import _void
    moved, outs = _w3(book, method)
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="400", loccod="01")], docdate_be="691201", account=COGS_ACC, loccod="01"))
    assert late.ok, late.error
    assert [_cost(book, out) for out in outs] == [{"A": 250.0, "F": 400.0}[method]] * 3
    gone = _void(book, late.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert gone.notes[stock_recost.NOTE_DONE]["count"] == 5
    for loc in ("01", "02", "03"):
        assert _wrong(book, loc, SAMPLES["w3/w0"]["items"], sample) == [], loc
    _even(book)


@METHODS
def test_a_chain_through_four_warehouses_and_back_to_the_first(book, method, sample):   # noqa: F811
    """01 → 02 → 03 → 04 → 01，各在不同的日子：成本带一整圈，回到 01 仓的那一批也换成新价，01 仓后来的出库跟着变。"""
    where = ("01", "02", "03", "04")
    _places(book, method, where)
    _in(book, "691202", 10, 100)
    moved = [_tr(book, day, qty, a, b) for day, qty, a, b in (("691203", 8, "01", "02"), ("691204", 6, "02", "03"), ("691205", 4, "03", "04"),
                                                              ("691206", 2, "04", "01"))]
    outs = [_out(book, "691208", 1, loc) for loc in where]
    late = _in(book, "691201", 10, 400)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    unit = {"A": 250, "F": 400}[method]
    assert [_cost(book, one, "3") for one in moved] == [8.0 * unit, 6.0 * unit, 4.0 * unit, 2.0 * unit]
    assert [_cost(book, out) for out in outs[1:]] == [float(unit)] * 3
    _even(book, where)


@METHODS
def test_one_warehouse_sends_to_two_and_both_send_to_a_third(book, method, sample):   # noqa: F811
    """菱形：01 → 02、01 → 03（同一天），02 → 04、03 → 04（后一天）：04 仓两张调入行都换新价，只重走到最后一致为止。"""
    where = ("01", "02", "03", "04")
    _places(book, method, where)
    _in(book, "691202", 10, 100)
    _in(book, "691202", 2, 70, "04")
    moved = [_tr(book, "691203", 3, "01", "02"), _tr(book, "691203", 3, "01", "03"), _tr(book, "691204", 2, "02", "04"),
             _tr(book, "691204", 1, "03", "04")]
    out = _out(book, "691205", 5, "04")
    assert _cost(book, out) == 440.0          # 2 × 70 + 3 × 100
    late = _in(book, "691201", 10, 400)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    unit = {"A": 250, "F": 400}[method]
    assert [_cost(book, one, "3") for one in moved] == [3.0 * unit, 3.0 * unit, 2.0 * unit, 1.0 * unit]
    assert _cost(book, out) == 140.0 + 3 * unit
    _even(book, where)


@METHODS
def test_a_back_dated_transfer_whose_goods_moved_on_changes_the_later_transfers(book, method, sample):   # noqa: F811
    """补录的就是调拨：02 仓的货后来调去了 03 仓，再补录更早的一张 01 → 02（贵的货先到 02 仓），02 → 03 那张与 03 仓的出库跟着变。"""
    _places(book, method)
    _in(book, "691201", 10, 400)
    _in(book, "691202", 4, 100, "02")
    on = _tr(book, "691205", 2, "02", "03")
    out = _out(book, "691206", 1, "03")
    late = _tr(book, "691201", 4, "01", "02")
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    unit = {"A": 250.0, "F": 400.0}[method]
    assert (_cost(book, on, "4"), _cost(book, on, "3"), _cost(book, out)) == (2 * unit, 2 * unit, unit)
    _even(book)


@METHODS
@pytest.mark.usefixtures("as_recorded")
def test_transfers_of_one_day_that_go_round_are_left_with_a_note(book, method, sample):   # noqa: F811
    """同一天一去一回（01 → 02、02 → 01）：谁先谁后定不了、没有样本——单子照写，旧单一分不动，回执说一次。"""
    _places(book, method, ("01", "02"))
    _in(book, "691202", 10, 100)
    if method == "A":   # 先进先出时 02 仓不能先有自己的货：那样调走的是它自己那一批，成本本来就不变，不成圈
        _in(book, "691202", 10, 100, "02")
    moved = [_tr(book, "691204", 5, "01", "02"), _tr(book, "691204", 2, "02", "01")]
    outs = [_out(book, "691206", 1, "01"), _out(book, "691206", 1, "02")]
    late = _in(book, "691201", 10, 400)
    assert late.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-01", "why": stock_recost.WHY_KIND}]
    assert stock_recost.NOTE_DONE not in late.notes
    assert [_cost(book, one, "3") for one in moved] == [500.0, 200.0] and [_cost(book, out) for out in outs] == [100.0, 100.0]
    _even(book, ("01", "02"))


def test_increases_keyed_backwards_into_an_empty_first_in_first_out_warehouse(book):   # noqa: F811
    """先进先出、空仓：先录 12-06 调增 3 × 50（那一行记 B/F、0），12-08 出 1，再补录 12-04 调增 5 × 80。出库改取早的那一批 80，
    12-06 那一行记前面那一批还剩 5 个 400。"""
    from test_dbf_stock import OFFSET_ACC
    _places(book, "F", ("01", "02"))

    def increase(day, qty, price):
        res = _write(book, _entry("JU", [_line(CODE, qty, unit_cost=str(price), loccod="02")], docdate_be=day, account=OFFSET_ACC, loccod="02"))
        assert res.ok, res.error
        return res
    old = increase("691206", 3, 50)
    out = _out(book, "691208", 1, "02")
    late = increase("691204", 5, 80)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert _cost(book, out) == 80.0
    row = _rows(book, "STCRD", DOCNUM=old.docnum)[0]
    assert (row["MREMBAL"], row["MREMVAL"], str(row["MLOTNUM"]).strip()) == (5.0, 400.0, f"202612041{late.docnum:<12}  1")
    place = _stloc(book, CODE, "02")
    assert (place["LOCBAL"], place["LOCVAL"], place["MREMBAL"], place["MREMVAL"]) == (7.0, 470.0, 4.0, 320.0)
    _even(book, ("01", "02"))


# —— 调入把卖超的仓补回来（平均成本，12-27 真机 RLb）——

def _refill(book):   # noqa: F811
    """样本 ``rlb/pre``：01 仓进 10 × 200、02 仓进 5 × 100（12-01），02 仓出 8（12-05，卖超 3）。"""
    _places(book, "A", ("01", "02"))
    _in(book, "691201", 10, 200)
    _in(book, "691201", 5, 100, "02")
    return _out(book, "691205", 8, "02")


def _same_as(book, step):   # noqa: F811
    items = SAMPLES[f"rlb/{step}"]["items"]
    return [(loc, one) for loc in ("01", "02") for one in _wrong(book, loc, items, "A2EN1")]


def _refill_voucher(book, docnum):   # noqa: F811
    """还算数的：(单头 [(日记账, 过账, 状态)], 分录 [(SEQIT, 科目, 借贷, 金额)])；打了删除标记的分录行数。"""
    import dbf
    from companion import dbf_schema as S
    heads = [tuple(str(r[name] or "").strip() for name in ("JNLTYP", "TRNSTAT", "DOCSTAT")) for r in _rows(book, "GLJNL", VOUCHER=docnum)]
    lines = [(str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), r["AMOUNT"] and float(r["AMOUNT"]))
             for r in _rows(book, "GLJNLIT", VOUCHER=docnum)]
    table = dbf.Table(str(book / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        gone = sum(dbf.is_deleted(r) and str(r["VOUCHER"]).strip() == docnum for r in table)
    finally:
        table.close()
    return heads, lines, gone


def test_a_transfer_that_covers_an_oversold_warehouse_records_the_difference_and_its_voucher(book):   # noqa: F811
    """调拨 12-10 共 10 件（02 仓 -3 → 7）：调入行 VALCHG -600，总货值 2,000 → 1,400，长出一张只有两行的凭证；再补录 02 仓 12-03 进 5 件，
    那天不再卖超：差额没了，单头与两行打删除标记；作废补录的，另建一整张；作废调拨，单头 C、金额清空，总货值回 2,000。
    逐步与样本 ``rlb/pre``–``r4`` 相同。"""
    from test_dbf_stock import OFFSET_ACC
    from test_dbf_void import _void
    from test_stock_location import COGS_ACC
    out = _refill(book)
    assert _same_as(book, "pre") == []
    moved = _tr(book, "691210", 10, "01", "02")
    full = [("**", INVENTORY_ACC, "1", 600.0), ("**", COGS_ACC, "0", 600.0)]
    total = lambda: round(_rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"], 2)   # noqa: E731
    changed = lambda: [float(r["VALCHG"] or 0) for r in _rows(book, "STCRD", DOCNUM=moved.docnum) if str(r["POSOPR"]).strip() == "3"]   # noqa: E731
    assert _same_as(book, "r1") == [] and (total(), changed()) == (1400.0, [-600.0])
    assert _refill_voucher(book, moved.docnum) == ([("00", "P", "N")], full, 0)
    _even(book, ("01", "02"))
    late = _write(book, _entry("JU", [_line(CODE, 5, unit_cost="100", loccod="02")], docdate_be="691203", account=OFFSET_ACC, loccod="02"))
    assert late.ok and stock_recost.NOTE_LEFT not in (late.notes or {}), (late.error, late.notes)
    assert (_cost(book, out), total(), changed()) == (800.0, 2200.0, [0.0])        # 样本 r2 补录的是进货，这里用能作废的调增，数相同
    assert _refill_voucher(book, moved.docnum) == ([], [], 2)
    _even(book, ("01", "02"))
    gone = _void(book, late.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "02", "qty": "5"}])
    assert gone.ok and stock_recost.NOTE_LEFT not in (gone.notes or {}), (gone.error, gone.notes)
    assert _same_as(book, "r3") == [] and (total(), changed()) == (1400.0, [-600.0])
    assert _refill_voucher(book, moved.docnum) == ([("00", "P", "N")], full, 2)
    _even(book, ("01", "02"))
    gone = _void(book, moved.docnum, "RL", [{"seq": 1, "code": CODE, "loccod": "01", "to_loccod": "02", "qty": "10"}])
    assert gone.ok, gone.error
    assert _same_as(book, "r4") == [] and total() == 2000.0
    assert _refill_voucher(book, moved.docnum) == ([("00", "P", "C")], [(seq, acc, side, None) for seq, acc, side, _a in full], 2)
    _even(book, ("01", "02"))


def test_a_first_in_first_out_transfer_into_an_oversold_warehouse_goes_back_and_covers_the_issue(book):   # noqa: F811
    """先进先出没有差额：调入的这批回头补足卖超那张（同进货补回，真机第 3 组 n0；调入补回没有单独样本，同一条规则）。"""
    _places(book, "F", ("01", "02"))
    _in(book, "691201", 5, 50, "02")
    _in(book, "691202", 20, 100)
    short = _out(book, "691203", 8, "02")
    assert _cost(book, short) == 250.0
    moved = _tr(book, "691204", 10, "01", "02")
    assert stock_recost.NOTE_LEFT not in (moved.notes or {}), moved.notes
    assert _cost(book, short) == 550.0                       # 5 × 50 + 3 × 100
    place = _stloc(book, CODE, "02")
    assert (place["LOCBAL"], place["LOCVAL"], place["MREMBAL"], place["MREMVAL"]) == (7.0, 700.0, 7.0, 700.0)
    after = _out(book, "691206", 1, "02")
    late = _in(book, "691201", 20, 400)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert (_cost(book, moved, "3"), _cost(book, short), _cost(book, after)) == (4000.0, 1450.0, 400.0)
    _even(book, ("01", "02"))


@pytest.mark.parametrize("later", [False, True], ids=["后面没有单", "后面还有出库"])
def test_voiding_the_lot_that_covered_an_oversold_issue_uncovers_it_again(book, later):   # noqa: F811
    """先进先出：调增 12-10 补上了 12-05 卖超的 3 件（250 → 550）；作废它，那张出库回到只有 5 件的成本。"""
    from test_dbf_stock import OFFSET_ACC
    from test_dbf_void import _void
    _places(book, "F", ("01", "02"))
    _in(book, "691201", 5, 50, "02")
    short = _out(book, "691205", 8, "02")
    more = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="100", loccod="02")], docdate_be="691210", account=OFFSET_ACC, loccod="02"))
    assert more.ok, more.error
    assert _cost(book, short) == 550.0
    out = _out(book, "691212", 2, "02") if later else None
    gone = _void(book, more.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "02", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert _cost(book, short) == 250.0
    if later:
        assert _cost(book, out) == 0.0
    place, master = _stloc(book, CODE, "02"), _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (place["LOCBAL"], place["LOCVAL"], round(master["TOTVAL"], 2)) == (-5.0 if later else -3.0, 0.0, 0.0)
    _even(book, ("01", "02"))


def test_a_lot_dated_between_an_oversold_issue_and_the_lot_that_covered_it_covers_it_first(book):   # noqa: F811
    """先进先出：12-05 卖超（一件没有，出 2），12-20 进 5 × 300 补上（600）；再补录 12-10 进 5 × 100：那张出库改取早的这一批（200）。
    以前不改也不提示。"""
    _places(book, "F", ("01", "02"))
    short = _out(book, "691205", 2, "02")
    _in(book, "691220", 5, 300, "02")
    assert _cost(book, short) == 600.0
    late = _in(book, "691210", 5, 100, "02")
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert _cost(book, short) == 200.0
    place = _stloc(book, CODE, "02")
    assert (place["LOCBAL"], place["LOCVAL"], place["MREMBAL"], place["MREMVAL"]) == (8.0, 1800.0, 3.0, 300.0)
    _even(book, ("01", "02"))


# —— 12-27 审查 ——

def _edit(book, table, change, **where):   # noqa: F811
    import dbf
    from companion import dbf_schema as S
    opened = dbf.Table(str(book / f"{table}.DBF"), codepage=S.CODEPAGE)
    opened.open(dbf.READ_WRITE)
    try:
        for rec in list(S.live_rows(opened)):
            if all(str(rec[name] or "").strip() == value for name, value in where.items()):
                change(rec)
    finally:
        opened.close()


def _set(**values):
    def change(rec):
        with rec as row:
            for name, value in values.items():
                setattr(row, name, value)
    return change


def test_a_refill_without_the_two_accounts_is_written_as_before_with_a_note(book):   # noqa: F811
    """科目组没有成本科目：差额没处记，单子照写（以前就能写）、不记差额、提示。"""
    _refill(book)
    _edit(book, "ISACC", _set(ACCNUM02=""))
    moved = _tr(book, "691210", 10, "01", "02")
    assert [one["why"] for one in moved.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_VOUCHER]
    assert [float(r["VALCHG"] or 0) for r in _rows(book, "STCRD", DOCNUM=moved.docnum)] == [0.0, 0.0]
    assert _refill_voucher(book, moved.docnum) == ([], [], 0)


@pytest.mark.usefixtures("as_recorded")
def test_a_refill_whose_voucher_is_gone_is_left_alone(book):   # noqa: F811
    """旧调拨记着差额、那张凭证却被人删了：不凭空建一张反方向的，整条链不重算、提示。"""
    import dbf
    from test_dbf_stock import OFFSET_ACC
    out = _refill(book)
    moved = _tr(book, "691210", 10, "01", "02")
    for table in ("GLJNL", "GLJNLIT"):
        _edit(book, table, dbf.delete, VOUCHER=moved.docnum)
    late = _write(book, _entry("JU", [_line(CODE, 5, unit_cost="100", loccod="02")], docdate_be="691203", account=OFFSET_ACC, loccod="02"))
    assert late.ok, late.error
    assert [one["why"] for one in late.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_VOUCHER]
    assert _refill_voucher(book, moved.docnum)[:2] == ([], []) and _cost(book, out) == 500.0


def test_a_periodic_book_keeps_the_difference_without_a_voucher(book):   # noqa: F811
    """定期盘存的账套不记存货：差额照记在库存卡上，没有凭证。"""
    _refill(book)
    _edit(book, "ISINFO", _set(ISPERPETUA="N"))
    moved = _tr(book, "691210", 10, "01", "02")
    assert sorted(float(r["VALCHG"] or 0) for r in _rows(book, "STCRD", DOCNUM=moved.docnum)) == [-600.0, 0.0]
    assert _refill_voucher(book, moved.docnum) == ([], [], 0)


def test_voiding_a_transfer_without_value_gives_the_difference_back_in_the_warehouse_too(book):   # noqa: F811
    """调入的货成本是 0、02 仓结存 -1 / 货值 -62.50：调入行货值 0、差额 +62.50；作废后总货值与 02 仓的货值都退回。"""
    from test_dbf_void import _void
    _places(book, "A", ("01", "02"))
    _edit(book, "STMAS", _set(TOTBAL=4.0, TOTVAL=-62.5), STKCOD=CODE)
    _edit(book, "STLOC", _set(LOCBAL=5.0, BEGBAL=5.0), STKCOD=CODE, LOCCOD="01")
    _edit(book, "STLOC", _set(LOCBAL=-1.0, BEGBAL=-1.0, LOCVAL=-62.5, BEGVAL=-62.5, MREMBAL=-1.0, MREMVAL=-62.5, MLOTNUM="-/F"), STKCOD=CODE, LOCCOD="02")
    _chain(book, CODE, "01", MLOTNUM="B/F", MREMBAL=5.0, MREMVAL=0.0)

    def worth():
        return round(_rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"], 2), round(_stloc(book, CODE, "02")["LOCVAL"], 2)
    before = worth()
    moved = _tr(book, "691210", 5, "01", "02")
    assert (before, worth()) == ((-62.5, -62.5), (0.0, 0.0))
    gone = _void(book, moved.docnum, "RL", [{"seq": 1, "code": CODE, "loccod": "01", "to_loccod": "02", "qty": "5"}])
    assert gone.ok, gone.error
    assert worth() == before


def test_the_refill_voucher_carries_the_department_of_the_transfer(book):   # noqa: F811
    """分部门的科目带单上的部门，同进货的差额行；不分部门的不带。"""
    from test_stock_location import COGS_ACC
    lines = stock_recost.refill_voucher(book, "RL0000009", __import__("datetime").date(2026, 12, 10),
                                        {INVENTORY_ACC: Decimal(-600), COGS_ACC: Decimal(600)}, "01")
    assert [row.get("DEPCOD") for _table, row in lines[1:]] == [None, None]
    from unittest import mock
    from companion import dbf_writer
    with mock.patch.object(dbf_writer, "_department_accounts", return_value=frozenset({COGS_ACC})):
        lines = stock_recost.refill_voucher(book, "RL0000009", __import__("datetime").date(2026, 12, 10),
                                            {INVENTORY_ACC: Decimal(-600), COGS_ACC: Decimal(600)}, "01")
    assert [(row["ACCNUM"], row.get("DEPCOD")) for _table, row in lines[1:]] == [(INVENTORY_ACC, None), (COGS_ACC, "01")]


def test_a_sale_takes_the_next_lot_waiting_in_its_warehouse_when_another_warehouse_is_oversold(book):   # noqa: F811
    """12-29（D-244）：先进先出、分仓，01 仓当前那一批刚好出完、后面还有一批在等，02 仓卖超把两仓合计拖成负数：01 仓这张销货的成本按等着的
    那一批（150），原来看「合计 ≤ 0、当前批没货」就当没有成本、记 0，也不提示。真没货的照旧记 0。"""
    from test_stock_location import _sale, _sell

    def sold(day, qty, loc):
        res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale", loccod=loc)], docdate=day, ref_no=f"S{day}{loc}"))
        assert res.ok, res.error
        return res
    _places(book, "F", ("01", "02"))
    _in(book, "691201", 1, 100)
    _in(book, "691202", 2, 150)
    first = sold("691203", 1, "01")
    empty = sold("691204", 5, "02")
    assert _rows(book, "STMAS", STKCOD=CODE)[0]["TOTBAL"] == -3.0
    after = sold("691205", 1, "01")
    assert [_cost(book, res, "9") for res in (first, empty, after)] == [100.0, 0.0, 150.0]
    assert [_cost(book, res, "9") for res in (sold("691206", 1, "01"), sold("691207", 1, "01"))] == [150.0, 0.0]   # 剩的一个，再卖就真没货了
    _even(book, ("01", "02"))


@pytest.mark.parametrize("by_place", [True, False], ids=["分仓", "不分仓"])
def test_lots_left_on_the_card_are_not_stock_when_the_warehouse_itself_is_short(book, monkeypatch, by_place):   # noqa: F811
    """独立审查（D-244）：卖超后进货、旧行却重算不了（留提示）时，进来的批早被欠货占掉，还挂在链上：仓里仍欠着，再卖的照旧没有成本，
    不能因为后面有批在等就当有货。"""
    from test_stock_location import _sale, _sell

    def sold(day, qty):
        res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale", loccod="01")], docdate=day, ref_no=f"S{day}"))
        assert res.ok, res.error
        return res

    def no_sample(*_args, **_kw):
        raise stock_recost.Left(stock_recost.WHY_KIND, "forced")
    if by_place:
        _places(book, "F", ("01", "02"))
    else:
        _open_book(book, "F", False)
    sold("691201", 5)
    monkeypatch.setattr(stock_recost, "replay", no_sample)
    _in(book, "691202", 2, 150)
    _in(book, "691203", 2, 150)
    assert _rows(book, "STMAS", STKCOD=CODE)[0]["TOTBAL"] == -1.0
    assert _cost(book, sold("691204", 1), "9") == 0.0
