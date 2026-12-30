# -*- coding: utf-8 -*-
"""补录的调拨，后面的旧行跟着重算（先进先出、分仓计价）：照真机第 6 组的次序直写——01 仓进 10 × 99.80（12-01）、02 仓进
10 × 199.80（12-01）、01 仓再进 10 × 399.80（12-03）、两仓各出 3（12-05）、01 仓出 6、02 仓出 7（12-06），再补录 12-04 调拨
01 → 02 共 5 件——之后两个仓的库存卡、各仓结存与批次链、总货值都与 Express 那一步的整本快照相同（``g6/w2``）：调拨按 01 仓第一批
99.80 带走 499，01 仓 12-06 的出库 598.80 → 1,798.80；调入的 5 件排在 02 仓原来那一批之后，02 仓旧单不变。"""
from __future__ import annotations

from decimal import Decimal

import pytest

from account_rules_fixture import seed
from companion import stock_chain, stock_recost
from test_cost_recalc_samples import CODE, SAMPLES, _buy, _chain, _entry, _item, _line, _open_book, _purchase, _rows, _write, acct, book   # noqa: F401
from test_dbf_transfer import _line as _moved_line, _transfer, _write as _move
from test_stock_location import _stloc

W1, W2 = SAMPLES["g6/w1"]["items"], SAMPLES["g6/w2"]["items"]


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _book(book):   # noqa: F811
    _open_book(book, "F", True)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    if _stloc(book, CODE, "02") is None:
        seed(book, "STLOC", [{"STKCOD": CODE, "LOCCOD": "02"}])
    _chain(book, CODE, "02", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    for day, loc, amount in (("691201", "01", 998.0), ("691201", "02", 1998.0), ("691203", "01", 3998.0)):
        res = _buy(book, _purchase([_item(CODE, 10, amount, "stock_item", loccod=loc)], docdate=day, ref_no=f"0{day}{loc}"))
        assert res.ok, res.error
    for day, loc, qty in (("691205", "01", 3), ("691205", "02", 3), ("691206", "01", 6), ("691206", "02", 7)):
        res = _write(book, _entry("OU", [_line(CODE, qty, loccod=loc)], docdate_be=day, loccod=loc))
        assert res.ok, res.error


def _wrong(book, loc, snap=None, sample="A2FF1"):   # noqa: F811
    """这个仓的库存卡、结存与批次链与样本不同的地方（行按日期、行型、数量对；批号里的单号换成各自的）。"""
    snap = snap or W2
    item = snap[f"{sample}@{loc}"]
    key = lambda row: (row["DOCDAT"] if isinstance(row["DOCDAT"], str) else f"{row['DOCDAT']:%Y%m%d}", str(row["POSOPR"]).strip(), abs(float(row["XTRNQTY"])))  # noqa: E731
    lot = lambda row: f"{key(row)[0]}{key(row)[1]}{str(row['DOCNUM']).strip():<12}{str(row['SEQNUM']).strip():>3}"  # noqa: E731
    ours = {key(row): row for row in _rows(book, "STCRD", STKCOD=CODE) if str(row["LOCCOD"]).strip() == loc}
    theirs = {key(row): row for row in item["card"]}
    assert set(ours) == set(theirs), (sorted(ours), sorted(theirs))
    names = {}   # 样本的批号 → 我们的（两个仓的行分开对：日期、行型、数量在两个仓里会重）
    for place_name, other in ((name, one) for name, one in snap.items() if name.startswith(sample)):
        mine = {key(row): row for row in _rows(book, "STCRD", STKCOD=CODE) if str(row["LOCCOD"]).strip() == place_name[-2:]}
        for row in other["card"]:
            names[lot(row)] = lot(mine[key(row)])

    def head(raw):
        raw = str(raw or "").rstrip()
        if not raw or raw == "B/F":
            return raw
        plain, marked = stock_chain.unmark(raw)
        return ("-" + names[plain][1:]) if marked else names[plain]

    out = []
    for k, want in theirs.items():
        got = ours[k]
        for name in ("XTRNVAL", "MREMBAL", "MREMVAL", "LOTBAL", "LOTVAL"):
            if abs(abs(_d(got[name])) - abs(_d(want[name]))) > Decimal("0.005"):
                out.append((k, name, got[name], want[name]))
        if str(got["MLOTNUM"] or "").rstrip() != head(want["MLOTNUM"]):
            out.append((k, "MLOTNUM", got["MLOTNUM"], head(want["MLOTNUM"])))
    place = _stloc(book, CODE, loc)
    his = next(row for row in item["loc"] if row["LOCCOD"] == loc)
    for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL"):
        if abs(_d(place[name]) - _d(his[name])) > Decimal("0.005"):
            out.append(("STLOC", loc, name, place[name], his[name]))
    if str(place["MLOTNUM"] or "").rstrip() != head(his["MLOTNUM"]):
        out.append(("STLOC", loc, "MLOTNUM", place["MLOTNUM"], head(his["MLOTNUM"])))
    return out


def test_a_back_dated_transfer_leaves_both_warehouses_as_express_left_them(book):   # noqa: F811
    _book(book)
    res = _move(book, _transfer([_moved_line(CODE, 5)], docdate_be="691204"))
    assert res.ok, res.error
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert _wrong(book, "01") == []
    assert _wrong(book, "02") == []
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (11.0, 2897.8)
    assert [doc[:1] + [round(doc[1], 2), round(doc[2], 2)] for doc in res.notes[stock_recost.NOTE_DONE]["docs"]][0][1:] == [598.8, 1798.8]


def test_voiding_the_back_dated_transfer_puts_both_warehouses_back(book):   # noqa: F811
    """写完再作废：作废补录的那张调拨，两个仓回到补录之前的样子（样本 ``g6/w1``），01 仓 12-06 的出库退回 598.80。"""
    from test_dbf_void import _void
    _book(book)
    assert _wrong(book, "01", W1) == [] and _wrong(book, "02", W1) == []
    res = _move(book, _transfer([_moved_line(CODE, 5)], docdate_be="691204"))
    assert res.ok, res.error
    gone = _void(book, res.docnum, "RL", [{"seq": 1, "code": CODE, "loccod": "01", "to_loccod": "02", "qty": "5"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert _wrong(book, "01", W1) == []
    assert _wrong(book, "02", W1) == []
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (11.0, 4097.8)


def test_a_back_dated_transfer_with_two_lines_of_one_item_ends_where_one_line_does(book):   # noqa: F811
    """一张调拨里同一件货分两行（2 件 + 3 件）：两行各自的成本加起来就是样本那一行的 499，后面的旧行、两个仓的结存与批次链、
    总货值都与一行调 5 件时（``g6/w2``）相同。"""
    _book(book)
    res = _move(book, _transfer([_moved_line(CODE, 2), _moved_line(CODE, 3)], docdate_be="691204"))
    assert res.ok, res.error
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    rows = {(str(r["LOCCOD"]).strip(), str(r["POSOPR"]).strip(), abs(float(r["XTRNQTY"])), f"{r['DOCDAT']:%m%d}"): r
            for r in _rows(book, "STCRD", STKCOD=CODE)}
    assert [round(abs(rows["01", "4", qty, "1204"]["XTRNVAL"]), 2) for qty in (2.0, 3.0)] == [199.6, 299.4]
    assert [round(abs(rows["02", "3", qty, "1204"]["XTRNVAL"]), 2) for qty in (2.0, 3.0)] == [199.6, 299.4]
    assert round(abs(rows["01", "6", 6.0, "1206"]["XTRNVAL"]), 2) == 1798.8
    assert (round(abs(rows["02", "6", 3.0, "1205"]["XTRNVAL"]), 2), round(abs(rows["02", "6", 7.0, "1206"]["XTRNVAL"]), 2)) == (599.4, 1398.6)
    for loc in ("01", "02"):
        place, his = _stloc(book, CODE, loc), next(row for row in W2[f"A2FF1@{loc}"]["loc"] if row["LOCCOD"] == loc)
        assert [round(float(place[name]), 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")] == \
            [round(float(his[name]), 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")], loc
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (11.0, 2897.8)


def _place_like_w2(book):   # noqa: F811
    for loc in ("01", "02"):
        place, his = _stloc(book, CODE, loc), next(row for row in W2[f"A2FF1@{loc}"]["loc"] if row["LOCCOD"] == loc)
        assert [round(float(place[name]), 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")] == \
            [round(float(his[name]), 2) for name in ("LOCBAL", "LOCVAL", "MREMBAL", "MREMVAL")], loc
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (11.0, 2897.8)


def test_two_back_dated_transfers_on_one_day_end_where_one_transfer_does(book):   # noqa: F811
    """同一天补录两张调拨（12-04，先 3 件、再 2 件；当天按单号排，后一张排在前一张后面）：各按 01 仓第一批取价（299.40、199.60），
    后一张写的时候前一张已经在账上、它后面的旧行已经重算过一次；两张写完，旧行、两个仓的结存与批次链、总货值与一张调 5 件时
    （``g6/w2``）相同。"""
    _book(book)
    first = _move(book, _transfer([_moved_line(CODE, 3)], docdate_be="691204"))
    assert first.ok, first.error
    second = _move(book, _transfer([_moved_line(CODE, 2)], docdate_be="691204"))
    assert second.ok, second.error
    assert first.docnum < second.docnum
    for res in (first, second):
        assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert (_value(book, first.docnum, CODE, "4"), _value(book, first.docnum, CODE, "3")) == ([299.4], [299.4])
    assert (_value(book, second.docnum, CODE, "4"), _value(book, second.docnum, CODE, "3")) == ([199.6], [199.6])
    issued = {(str(r["LOCCOD"]).strip(), f"{r['DOCDAT']:%m%d}"): round(abs(float(r["XTRNVAL"])), 2)
              for r in _rows(book, "STCRD", STKCOD=CODE) if str(r["POSOPR"]).strip() == "6"}
    assert issued == {("01", "1205"): 299.4, ("01", "1206"): 1798.8, ("02", "1205"): 599.4, ("02", "1206"): 1398.6}
    _place_like_w2(book)


def test_a_transfer_out_and_back_on_one_day_leaves_the_old_rows_alone(book):   # noqa: F811
    """同一天补录一去一回（12-04：01 → 02 调 5 件，再 02 → 01 调回 5 件）。第二张的调出行排在 02 仓，它调走的是哪一批、
    调回 01 仓后排在哪，没有 Express 样本：不管重算成没成，凭证里的存货净额都要等于总货值、两个仓的货值之和等于总货值、
    总数量不变，调出调入两行货值相等。"""
    from test_stock_location import INVENTORY_ACC
    _book(book)
    first = _move(book, _transfer([_moved_line(CODE, 5)], docdate_be="691204"))
    assert first.ok, first.error
    back = _move(book, _transfer([_moved_line(CODE, 5, loccod="02")], docdate_be="691204", loccod="02", to_loccod="01"))
    assert back.ok, back.error
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    places = [_stloc(book, CODE, loc) for loc in ("01", "02")]
    stock = round(sum(float(r["AMOUNT"]) * (1 if str(r["TRNTYP"]).strip() == "0" else -1)
                      for r in _rows(book, "GLJNLIT") if str(r["ACCNUM"]).strip() == INVENTORY_ACC), 2)
    assert master["TOTBAL"] == 11.0 == sum(place["LOCBAL"] for place in places)
    assert round(master["TOTVAL"], 2) == round(sum(place["LOCVAL"] for place in places), 2) == stock
    assert _value(book, back.docnum, CODE, "4") == _value(book, back.docnum, CODE, "3")


# —— 跨仓连带（真机 6c）：调拨落在别人的重算窗口里 ——
X0, X1 = SAMPLES["g6c/x0"]["items"], SAMPLES["g6c/x1"]["items"]


def _moved_before(book, method):   # noqa: F811
    """样本 ``g6c/x0``：01 仓进 10 × 100（12-02）、调拨 01 → 02 共 5 件（12-04）、01 仓出 2、02 仓出 3（12-06）。"""
    _open_book(book, method, True)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    if _stloc(book, CODE, "02") is None:
        seed(book, "STLOC", [{"STKCOD": CODE, "LOCCOD": "02"}])
    _chain(book, CODE, "02", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    res = _buy(book, _purchase([_item(CODE, 10, 1000.0, "stock_item", loccod="01")], docdate="691202", ref_no="0691202"))
    assert res.ok, res.error
    moved = _move(book, _transfer([_moved_line(CODE, 5)], docdate_be="691204"))
    assert moved.ok, moved.error
    out = {}
    for loc, qty in (("01", 2), ("02", 3)):
        out[loc] = _write(book, _entry("OU", [_line(CODE, qty, loccod=loc)], docdate_be="691206", loccod=loc))
        assert out[loc].ok, out[loc].error
    return moved, out


def _credit(book, docnum):   # noqa: F811
    from test_stock_location import INVENTORY_ACC
    return sorted(float(r["AMOUNT"]) for r in _rows(book, "GLJNLIT", VOUCHER=docnum)
                  if str(r["ACCNUM"]).strip() == INVENTORY_ACC and str(r["TRNTYP"]).strip() == "1")


@pytest.mark.parametrize("method,sample,total,issued", [("A", "A2EN1", 3750.0, (500.0, 750.0)), ("F", "A2FF1", 3000.0, (800.0, 1200.0))],
                         ids=["平均", "先进先出"])
def test_a_late_receipt_changes_the_transfer_and_the_rows_after_it_in_the_other_warehouse(book, method, sample, total, issued):   # noqa: F811
    """补录 01 仓 12-01 进 10 × 400：调出行 500 → 1,250（先进先出 2,000），调入行同改，02 仓 12-06 的出库 300 → 750（1,200），
    两张出库的凭证同改。两个仓逐栏与样本 ``g6c/x1`` 相同。"""
    moved, out = _moved_before(book, method)
    assert _wrong(book, "01", X0, sample) == [] and _wrong(book, "02", X0, sample) == []
    late = _buy(book, _purchase([_item(CODE, 10, 4000.0, "stock_item", loccod="01")], docdate="691201", ref_no="0691201"))
    assert late.ok, late.error
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert _wrong(book, "01", X1, sample) == []
    assert _wrong(book, "02", X1, sample) == []
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (15.0, total)
    assert (_credit(book, out["01"].docnum), _credit(book, out["02"].docnum)) == ([issued[0]], [issued[1]])
    assert moved.docnum in [doc[0] for doc in late.notes[stock_recost.NOTE_DONE]["docs"]]


def _costs(book, moved, out):   # noqa: F811
    rows = {(str(r["DOCNUM"]).strip(), str(r["POSOPR"]).strip()): abs(float(r["XTRNVAL"])) for r in _rows(book, "STCRD", STKCOD=CODE)}
    return rows[moved.docnum, "4"], rows[moved.docnum, "3"], rows[out["01"].docnum, "6"], rows[out["02"].docnum, "6"]


@pytest.mark.parametrize("method,sample,after", [("A", "A2EN1", (1250.0, 1250.0, 500.0, 750.0)), ("F", "A2FF1", (2000.0, 2000.0, 800.0, 1200.0))],
                         ids=["平均", "先进先出"])
def test_voiding_the_late_increase_puts_the_transfer_and_the_other_warehouse_back(book, method, sample, after):   # noqa: F811
    """写完再作废：补录一张调增（01 仓 12-01，10 × 400；库存单可以作废）后调出、调入、两仓的出库同样改成样本 ``g6c/x1`` 的数；作废它，
    两个仓回到 ``g6c/x0``（库存卡、结存、批次链逐栏），出库凭证退回 200 / 300。"""
    from test_dbf_stock import COGS_ACC
    from test_dbf_void import _void
    moved, out = _moved_before(book, method)
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="400", loccod="01")], docdate_be="691201", account=COGS_ACC, loccod="01"))
    assert late.ok, late.error
    assert _costs(book, moved, out) == after
    gone = _void(book, late.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert _wrong(book, "01", X0, sample) == []
    assert _wrong(book, "02", X0, sample) == []
    assert _costs(book, moved, out) == (500.0, 500.0, 200.0, 300.0)
    assert (_credit(book, out["01"].docnum), _credit(book, out["02"].docnum)) == ([200.0], [300.0])
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (5.0, 500.0)


@pytest.mark.usefixtures("as_recorded")
def test_when_the_other_warehouse_cannot_be_replayed_neither_chain_is_touched(book, monkeypatch):   # noqa: F811
    """连带走不通（调入仓那条链接不上）：这件货两条链都不重算，调出行、调入行、两仓的出库一分不动，回执说一次。"""
    def cannot(*_args, **_how):
        raise stock_recost.Left(stock_recost.WHY_UNEXPLAINED, "test")
    moved, out = _moved_before(book, "A")
    monkeypatch.setattr(stock_recost, "replay_changed", cannot)
    late = _buy(book, _purchase([_item(CODE, 10, 4000.0, "stock_item", loccod="01")], docdate="691201", ref_no="0691201"))
    assert late.ok, late.error
    assert late.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-01", "why": stock_recost.WHY_UNEXPLAINED}]
    assert stock_recost.NOTE_DONE not in late.notes
    assert _costs(book, moved, out) == (500.0, 500.0, 200.0, 300.0)


def test_a_second_transfer_further_on_follows_as_well(book):   # noqa: F811
    """调入仓后面又把货调走（这里 12-07 调回 01 仓 1 件）：接着往下带（12-27 真机 W3，见 ``test_transfer_chain``）。"""
    moved, out = _moved_before(book, "A")
    on = _move(book, _transfer([_moved_line(CODE, 1, loccod="02")], docdate_be="691207", loccod="02", to_loccod="01"))
    assert on.ok, on.error
    late = _buy(book, _purchase([_item(CODE, 10, 4000.0, "stock_item", loccod="01")], docdate="691201", ref_no="0691201"))
    assert late.ok, late.error
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert _costs(book, moved, out) == (1250.0, 1250.0, 500.0, 750.0)
    assert (_value(book, on.docnum, CODE, "4"), _value(book, on.docnum, CODE, "3")) == ([250.0], [250.0])


# —— 一张调拨几件货 ——
SECOND = "ZZ02"


def _second_item(book):   # noqa: F811
    """第二件货：照第一件复制主档与两个仓的分仓行（同一个存货科目组）。"""
    import dbf
    from companion import dbf_schema as S
    for name in ("STMAS", "STLOC"):
        table = dbf.Table(str(book / f"{name}.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            rows = [{field: rec[field] for field in table.field_names} for rec in S.live_rows(table) if (rec.STKCOD or "").strip() == CODE]
            for row in rows:
                table.append({**row, "STKCOD": SECOND})
        finally:
            table.close()


def _two_items(book):   # noqa: F811
    """两件货都在 01 仓进 10 × 99.80（12-01）、10 × 399.80（12-03）；第一件 12-06 在 01 仓出 6，第二件后面没有行。"""
    _open_book(book, "F", True)
    seed(book, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    if _stloc(book, CODE, "02") is None:
        seed(book, "STLOC", [{"STKCOD": CODE, "LOCCOD": "02"}])
    _chain(book, CODE, "02", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    _second_item(book)
    for day, amount in (("691201", 998.0), ("691203", 3998.0)):
        res = _buy(book, _purchase([_item(CODE, 10, amount, "stock_item", loccod="01"), _item(SECOND, 10, amount, "stock_item", loccod="01")],
                                   docdate=day, ref_no=f"0{day}"))
        assert res.ok, res.error
    out = _write(book, _entry("OU", [_line(CODE, 6, loccod="01")], docdate_be="691206", loccod="01"))
    assert out.ok, out.error
    return out


def _value(book, docnum, code, posopr):   # noqa: F811
    return [round(abs(float(r["XTRNVAL"])), 2) for r in _rows(book, "STCRD", DOCNUM=docnum)
            if str(r["STKCOD"]).strip() == code and str(r["POSOPR"]).strip() == posopr]


def _totals(book, code):   # noqa: F811
    master = _rows(book, "STMAS", STKCOD=code)[0]
    return (master["TOTBAL"], round(master["TOTVAL"], 2),
            *[(_stloc(book, code, loc)["LOCBAL"], round(_stloc(book, code, loc)["LOCVAL"], 2)) for loc in ("01", "02")])


def test_a_back_dated_transfer_of_two_items_recalculates_only_the_one_with_rows_after_it(book):   # noqa: F811
    """一张补录的调拨两件货各 5 件：第一件后面有出库，跟着重算（6 件 598.80 → 5 × 99.80 + 1 × 399.80 = 898.80）；第二件后面没有行，
    不重算也不提示。两件货各自的总货值 = 两个仓的货值之和，调拨前后总货值只少掉重算出来的那一笔。"""
    out = _two_items(book)
    assert _value(book, out.docnum, CODE, "6") == [598.8]
    res = _move(book, _transfer([_moved_line(CODE, 5), _moved_line(SECOND, 5)], docdate_be="691204"))
    assert res.ok, res.error
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert [doc for doc in res.notes[stock_recost.NOTE_DONE]["docs"]] == [[out.docnum, 598.8, 898.8]]
    assert (_value(book, res.docnum, CODE, "4"), _value(book, res.docnum, CODE, "3")) == ([499.0], [499.0])
    assert (_value(book, res.docnum, SECOND, "4"), _value(book, res.docnum, SECOND, "3")) == ([499.0], [499.0])
    assert _value(book, out.docnum, CODE, "6") == [898.8]
    assert _totals(book, CODE) == (14.0, 4097.2, (9.0, 3598.2), (5.0, 499.0))      # 4,996 − 898.80
    assert _totals(book, SECOND) == (20.0, 4996.0, (15.0, 4497.0), (5.0, 499.0))   # 没出过货：只是挪了仓


def test_a_transfer_of_two_items_inside_the_window_carries_each_item_to_the_other_warehouse(book):   # noqa: F811
    """跨仓连带也按件分开：一张调拨两件货（12-07 各 5 件），之后 02 仓各出 3（12-08）；只给第一件补录 01 仓 11-30 进 10 × 49.80。
    先进先出按日期重取：第一件 12-06 的出库 598.80 → 298.80，调出的 5 件 799.00 → 299.00（4 × 49.80 + 1 × 99.80），调入行同改，
    02 仓出库 479.40 → 179.40。第二件一分不动。凭证里的存货净额 = 两件货的总货值。"""
    _two_items(book)
    moved = _move(book, _transfer([_moved_line(CODE, 5), _moved_line(SECOND, 5)], docdate_be="691207"))
    assert moved.ok, moved.error
    issued = _write(book, _entry("OU", [_line(CODE, 3, loccod="02"), _line(SECOND, 3, loccod="02")], docdate_be="691208", loccod="02"))
    assert issued.ok, issued.error
    before = (_value(book, moved.docnum, SECOND, "4"), _value(book, moved.docnum, SECOND, "3"), _value(book, issued.docnum, SECOND, "6"),
              _totals(book, SECOND))
    was = (_value(book, moved.docnum, CODE, "4"), _value(book, issued.docnum, CODE, "6"))
    late = _buy(book, _purchase([_item(CODE, 10, 498.0, "stock_item", loccod="01")], docdate="691130", ref_no="0691130"))
    assert late.ok, late.error
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    now = (_value(book, moved.docnum, CODE, "4"), _value(book, issued.docnum, CODE, "6"))
    assert (was, now) == (([799.0], [479.4]), ([299.0], [179.4])) and _value(book, moved.docnum, CODE, "3") == [299.0]
    assert (_value(book, moved.docnum, SECOND, "4"), _value(book, moved.docnum, SECOND, "3"), _value(book, issued.docnum, SECOND, "6"),
            _totals(book, SECOND)) == before
    total, value, one, two = _totals(book, CODE)
    assert round(one[1] + two[1], 2) == value   # 两个仓的货值之和 = 总货值
    from test_stock_location import INVENTORY_ACC
    stock = round(sum(float(r["AMOUNT"]) * (1 if str(r["TRNTYP"]).strip() == "0" else -1)
                      for r in _rows(book, "GLJNLIT") if str(r["ACCNUM"]).strip() == INVENTORY_ACC), 2)
    assert stock == round(value + _totals(book, SECOND)[1], 2)   # 凭证里的存货净额 = 两件货的总货值
