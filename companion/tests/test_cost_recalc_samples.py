# -*- coding: utf-8 -*-
"""直写与 Express 手工录逐栏对：照真机样本的次序用真写入代码写一遍（合成账套），每一步之后这件存货的库存卡、主档、凭证里的存货金额
都要与 Express 那一步的整本快照相同（``tests/data/express-recalc-samples.json``，12-26 真机 D-102 与 A1 第 1、3、5 组）。

样本里补录的单是在 Express 界面手工存的：它当场把后面旧出库的成本、写前三栏与凭证都改了。我们直写同一张，旧行要改成一样的数。
样本的账套不分仓计价；分仓那一组用同样的数（单仓时两种记法的成本链相同，是推的，没有真机样本）。"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import dbf
import pytest

from account_rules_fixture import cost_method, isinfo
from companion import dbf_schema as S
from companion import stock_chain, stock_recost
from test_dbf_stock import _chain, _entry, _hold, _line, _write, book  # noqa: F401
from test_stock_location import INVENTORY_ACC, _buy, _item, _purchase, _rows, _sale, _sell, acct  # noqa: F401

SAMPLES = json.loads((Path(__file__).parent / "data" / "express-recalc-samples.json").read_text(encoding="utf-8"))
CODE = "ICE01"
IN, OUT, SELL = "0", "6", "9"

# 一组 = (样本物料, [(快照名或 None, 动作类别, 单据日, 数量, 进货额)])：快照名那一步写完后与那个快照比
D102_A = ("A2EN1", [(None, IN, "691220", 10, 1000), (None, IN, "691222", 10, 2000), (None, OUT, "691222", 5, 0), ("d102/a0", OUT, "691223", 1, 0),
                    ("d102/a1", OUT, "691221", 2, 0), ("d102/a2", IN, "691221", 10, 4000)])
D102_F = ("A2FF1", [(None, IN, "691220", 10, 998), (None, IN, "691222", 10, 1998), (None, OUT, "691222", 5, 0), ("d102/f0", OUT, "691223", 5, 0),
                    ("d102/f1", OUT, "691221", 2, 0), ("d102/f2", IN, "691221", 10, 3998)])
G1 = ("A2EN1", [(None, IN, "691201", 10, 1000), (None, SELL, "691205", 3, 0), ("g1/s0", SELL, "691206", 2, 0), ("g1/s1", IN, "691203", 10, 4000)])
_G3 = [(None, IN, "691201", 5, 500), ("g3/npre", OUT, "691205", 8, 0), (None, IN, "691210", 10, 2000), ("g3/n0", OUT, "691212", 2, 0),
       ("g3/n1", IN, "691203", 5, 800), ("g3/n2", OUT, "691202", 2, 0)]
G3_A, G3_F = ("A2EN1", _G3), ("A2FF1", _G3)
G5 = ("A2EN1", [(None, IN, "691105", 10, 1000), (None, OUT, "691120", 2, 0), ("g5/k0", OUT, "691210", 2, 0), ("g5/k2", IN, "691015", 10, 3000)])
G8 = ("A2EN1", [(None, IN, "691201", 3, 99.99), (None, OUT, "691205", 1, 0), (None, OUT, "691206", 1, 0), ("g8/e0", OUT, "691207", 1, 0),
                ("g8/e1", IN, "691202", 7, 77.77), ("g8/e2", OUT, "691208", 7, 0)])
_N1 = [*[(None, *step[1:]) for step in _G3[:4]], ("n1/z1", OUT, "691213", 5, 0)]
N1_A, N1_F = ("A2EN1", _N1), ("A2FF1", _N1)
GROUPS = {"D102 平均": D102_A, "D102 先进先出": D102_F, "销货": G1, "卖超 平均": G3_A, "卖超 先进先出": G3_F, "跨月": G5,
          "除不尽": G8, "卖光 平均": N1_A, "卖光 先进先出": N1_F}


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _open_book(book, method: str, by_place: bool):  # noqa: F811
    cards = dbf.Table(str(book / "STCRD.DBF"), codepage=S.CODEPAGE)
    cards.open(dbf.READ_WRITE)
    cards.add_fields("VALCHG N(14,2)")   # 真表都有这一栏，合成表没有
    cards.close()
    isinfo(book, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", LOC_COST="Y" if by_place else "N", DSIMLPRI="2")
    cost_method(book, method)
    _hold(book, CODE, 0.0, 0.0)
    _chain(book, CODE, "01", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    assert stock_chain.methods(book, {CODE}) == {CODE: method}, "计价方法没设上"
    assert bool(stock_chain.applies(book)) == by_place, "分仓计价没设上"


def _do(book, kind, day, qty, amount):  # noqa: F811
    if kind == IN:
        res = _buy(book, _purchase([_item(CODE, qty, float(amount), "stock_item")], docdate=day, ref_no=f"{kind}{day}"))
    elif kind == SELL:
        res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale")], docdate=day, ref_no=f"{kind}{day}"))
    else:
        res = _write(book, _entry("OU", [_line(CODE, qty)], docdate_be=day))
    assert res.ok, (kind, day, res.error)
    return res


def _key(row):
    day = row["DOCDAT"]
    return (day if isinstance(day, str) else f"{day:%Y%m%d}", str(row["POSOPR"]).strip(), float(row["XTRNQTY"]))


def _lot(row) -> str:
    day = row["DOCDAT"]
    day = day if isinstance(day, str) else f"{day:%Y%m%d}"
    return f"{day}{str(row['POSOPR']).strip()}{str(row['DOCNUM']).strip():<12}{str(row['SEQNUM']).strip():>3}"


def _compare(book, item) -> list:  # noqa: F811
    """我们账上的这件存货与样本那一步不同的地方（空 = 逐栏相同）。行按 (单据日, 动作类别, 数量) 对；批号里的单号换成各自的。"""
    ours = {_key(row): row for row in _rows(book, "STCRD", STKCOD=CODE)}
    theirs = {_key(row): row for row in item["card"]}
    assert set(ours) == set(theirs), (sorted(ours), sorted(theirs))
    names = {_lot(theirs[key]): _lot(ours[key]) for key in theirs}   # 样本的批号 → 我们的

    def head(raw: str) -> str:
        raw = raw.rstrip()
        if not raw or raw == "B/F":
            return raw
        plain, marked = stock_chain.unmark(raw)
        return ("-" + names[plain][1:]) if marked else names[plain]

    wrong = []
    for key, want in theirs.items():
        got = ours[key]
        fields = ["XTRNVAL", "XUNITPR", "MREMBAL", "MREMVAL"] + (["UNITPR", "TRNVAL"] if key[1] == OUT else []) + \
            (["VALCHG"] if "VALCHG" in got else [])
        for name in fields:
            if abs(abs(_d(got[name])) - abs(_d(want[name]))) > Decimal("0.005"):
                wrong.append((key, name, got[name], want[name]))
        if str(got["MLOTNUM"] or "").rstrip() != head(want["MLOTNUM"]):
            wrong.append((key, "MLOTNUM", got["MLOTNUM"], head(want["MLOTNUM"])))
        # 凭证里记在存货科目上的金额（借正贷负）
        mine = round(sum((1 if str(r["TRNTYP"]).strip() == "0" else -1) * float(r["AMOUNT"] or 0)
                         for r in _rows(book, "GLJNLIT", VOUCHER=str(got["DOCNUM"]).strip()) if str(r["ACCNUM"]).strip() == INVENTORY_ACC), 2)
        his = round(sum((1 if r["TRNTYP"] == "0" else -1) * float(r["AMOUNT"] or 0) for r in item["gl"]
                        if r["VOUCHER"] == want["DOCNUM"] and r["ACCNUM"] == item["inventory"]), 2)
        if mine != his:
            wrong.append((key, "凭证存货", mine, his))
        mine_adj = sorted(round(float(r["AMOUNT"] or 0), 2) for r in _rows(book, "GLJNLIT", VOUCHER=str(got["DOCNUM"]).strip())
                          if str(r["DESCRP"] or "").strip() == stock_recost.COST_CHANGE_TEXT)
        his_adj = sorted(round(float(r["AMOUNT"] or 0), 2) for r in item["gl"] if r["VOUCHER"] == want["DOCNUM"] and r["ADJ"])
        if mine_adj != his_adj:
            wrong.append((key, "成本调整行", mine_adj, his_adj))
    master, want = _rows(book, "STMAS", STKCOD=CODE)[0], item["master"]
    for name in ("TOTBAL", "TOTVAL", "MREMBAL", "MREMVAL"):
        if abs(_d(master[name]) - _d(want[name])) > Decimal("0.005"):
            wrong.append(("STMAS", name, master[name], want[name]))
    if str(master["MLOTNUM"] or "").rstrip() != head(want["MLOTNUM"]):
        wrong.append(("STMAS", "MLOTNUM", master["MLOTNUM"], head(want["MLOTNUM"])))
    if _d(want["TOTBAL"]) > 0 and abs(_d(master["UNITPR"]) - _d(want["UNITPR"])) > Decimal("0.005"):
        wrong.append(("STMAS", "UNITPR", master["UNITPR"], want["UNITPR"]))
    # 这个仓的结存与各会计期的数量、货值（样本账套 1 月起账：12 月 = 第 12 期）
    place, his = _rows(book, "STLOC", STKCOD=CODE)[0], item["loc"][0]
    for name in sorted(his):
        if name == "LOCBAL" or name[:3] in ("QTY", "VAL"):
            if name not in place:
                wrong.append(("STLOC", name, "没有这一栏", his[name]))
            elif abs(_d(place[name]) - _d(his[name])) > Decimal("0.005"):
                wrong.append(("STLOC", name, place[name], his[name]))
    return wrong


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
@pytest.mark.parametrize("group", sorted(GROUPS))
def test_writing_the_documents_of_a_sample_leaves_the_books_as_express_left_them(book, group, by_place):  # noqa: F811
    code, steps = GROUPS[group]
    method = SAMPLES[next(snap for snap, *_rest in steps if snap)]["items"][code]["method"]
    _open_book(book, method, by_place)
    for snap, kind, day, qty, amount in steps:
        res = _do(book, kind, day, qty, amount)
        if snap:
            wrong = _compare(book, SAMPLES[snap]["items"][code])
            assert not wrong, f"after {snap}: {wrong} notes={res.notes}"
            assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes


def test_the_receipt_lists_the_old_documents_whose_cost_was_rewritten(book):  # noqa: F811
    """留痕：补录进货那一笔的回执带着改了哪几张旧单、原成本与新成本（D-102 a1 → a2：777.80 → 1,160.70、155.55 → 232.14、200 → 500）。"""
    _open_book(book, "A", False)
    for _snap, kind, day, qty, amount in D102_A[1][:-1]:
        _do(book, kind, day, qty, amount)
    res = _do(book, *D102_A[1][-1][1:])
    done = res.notes[stock_recost.NOTE_DONE]
    assert done["count"] == 3
    assert sorted((old, new) for _doc, old, new in done["docs"]) == [(155.55, 232.14), (200.0, 500.0), (777.8, 1160.7)]


def _until_last(book, group):  # noqa: F811
    code, steps = GROUPS[group]
    _open_book(book, SAMPLES[steps[-1][0]]["items"][code]["method"], False)
    for _snap, kind, day, qty, amount in steps[:-1]:
        _do(book, kind, day, qty, amount)
    return SAMPLES[steps[-1][0]]["items"][code], steps[-1][1:]


@pytest.mark.parametrize("group", ["D102 平均", "D102 先进先出", "销货", "卖超 先进先出", "跨月"])
@pytest.mark.usefixtures("as_recorded")
def test_without_the_replay_the_old_rows_are_not_what_express_left(book, group, monkeypatch):  # noqa: F811
    """拿掉重算就红：同样的单、不重算旧行，账就不是 Express 的样子（上面那条用例分得出来）。"""
    from companion import stock_costing
    item, last = _until_last(book, group)
    monkeypatch.setattr(stock_costing.Book, "finish", lambda self, **how: stock_costing.Finish())
    _do(book, *last)
    assert _compare(book, item)


@pytest.mark.usefixtures("as_recorded")
def test_a_chain_the_rules_cannot_reproduce_is_left_alone_and_the_receipt_says_so(book):  # noqa: F811
    """账上现有的数走不出来（这里把一张旧出库的成本改掉，像人手改过的）：后面的旧单不动，补录的单照写，回执点出哪件货、从哪天起。"""
    from test_dbf_stock import _set_row
    _item_, last = _until_last(book, "D102 平均")
    old = sorted(_rows(book, "STCRD", STKCOD=CODE), key=lambda row: str(row["DOCNUM"]))
    touched = next(row for row in old if _key(row) == ("20261223", OUT, 1.0))
    _set_row(book, "STCRD", "DOCNUM", str(touched["DOCNUM"]).strip(), XTRNVAL=999.0)
    before = {_key(row): (row["XTRNVAL"], row["MREMBAL"], row["MREMVAL"]) for row in _rows(book, "STCRD", STKCOD=CODE)}
    res = _do(book, *last)
    after = {_key(row): (row["XTRNVAL"], row["MREMBAL"], row["MREMVAL"]) for row in _rows(book, "STCRD", STKCOD=CODE)}
    assert {key: after[key] for key in before} == before
    assert res.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-21", "why": stock_recost.WHY_UNEXPLAINED}]
    assert stock_recost.NOTE_DONE not in res.notes


@pytest.mark.usefixtures("as_recorded")
def test_a_chain_longer_than_the_limit_is_left_alone(book, monkeypatch):  # noqa: F811
    _item_, last = _until_last(book, "D102 平均")
    monkeypatch.setattr(stock_recost, "LIMIT", 2)
    res = _do(book, *last)
    assert res.notes[stock_recost.NOTE_LEFT][0]["why"] == stock_recost.WHY_LONG


def test_a_document_with_nothing_after_it_reads_no_old_rows(book, monkeypatch):  # noqa: F811
    """平时的单（后面没有行、不欠货）不进重算：一行旧库存卡都不读。"""
    _open_book(book, "A", False)
    monkeypatch.setattr(stock_recost, "read_cards", lambda *a, **k: (_ for _ in ()).throw(AssertionError("read")))
    for _snap, kind, day, qty, amount in D102_A[1][:4]:
        res = _do(book, kind, day, qty, amount)
        assert not (res.notes or {}).get(stock_recost.NOTE_DONE)


@pytest.mark.parametrize("group,before", [("D102 平均", "d102/a0"), ("D102 先进先出", "d102/f0")])
def test_voiding_the_late_issue_puts_the_old_rows_back_as_express_does(book, group, before):  # noqa: F811
    """作废补录的出库：后面旧出库的成本、写前三栏、凭证、货值都回到补录之前（真机 f4：作废后与 f0 相同；平均成本同理回到 a0）。"""
    from test_void_rechain import _void
    code, steps = GROUPS[group]
    _open_book(book, SAMPLES[before]["items"][code]["method"], False)
    for _snap, kind, day, qty, amount in steps[:4]:
        _do(book, kind, day, qty, amount)
    assert not _compare(book, SAMPLES[before]["items"][code])
    late = _do(book, *steps[4][1:])
    changed = {_key(row): row["XTRNVAL"] for row in _rows(book, "STCRD", STKCOD=CODE)}
    assert changed[("20261222", OUT, 5.0)] != 750.0 and changed[("20261223", OUT, float(steps[3][3]))] not in (150.0, 499.0)   # 补录后旧行已经变了
    res = _void(book, late.docnum, "OU", [{"code": CODE, "qty": "2"}])
    assert res.ok, res.error
    assert not _compare(book, SAMPLES[before]["items"][code])
    # 平均成本两张旧出库都退回；先进先出只有取的批变了的那一张（真机 f1 → f0：12-23 那张 699 → 499）
    assert res.notes[stock_recost.NOTE_DONE]["count"] == (2 if group == "D102 平均" else 1)


def test_two_items_on_one_voucher_line_each_take_their_own_difference(book):  # noqa: F811
    """真机第 2 组：一张领用单两件货、同一个存货科目，凭证借贷各只有一行（300）。补录一张两件货的进货后，两件各自重算
    （甲 200 → 400、乙 100 → 140），每张领用的凭证都是 540；11 月、12 月两张都改。"""
    _open_book(book, "A", False)
    _hold(book, "ICE02", 0.0, 0.0)
    _chain(book, "ICE02", "01", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)
    assert stock_chain.methods(book, {"ICE02"}) == {"ICE02": "A"}

    def buy(day, first, second):
        res = _buy(book, _purchase([_item(CODE, 10, first, "stock_item"), _item("ICE02", 10, second, "stock_item")], docdate=day, ref_no=day))
        assert res.ok, res.error
        return res

    def out(day):
        res = _write(book, _entry("OU", [_line(CODE, 2), _line("ICE02", 2)], docdate_be=day))
        assert res.ok, res.error
        return res.docnum

    def voucher(docnum):
        rows = _rows(book, "GLJNLIT", VOUCHER=docnum)
        return sorted((str(r["TRNTYP"]).strip(), float(r["AMOUNT"])) for r in rows)

    buy("691110", 1000.0, 500.0)
    november, december = out("691120"), out("691210")
    assert voucher(november) == voucher(december) == [("0", 300.0), ("1", 300.0)]
    late = buy("691115", 3000.0, 900.0)
    costs = {(str(r["DOCNUM"]).strip(), str(r["STKCOD"]).strip()): r["XTRNVAL"] for r in _rows(book, "STCRD") if str(r["POSOPR"]).strip() == OUT}
    assert costs == {(november, CODE): 400.0, (november, "ICE02"): 140.0, (december, CODE): 400.0, (december, "ICE02"): 140.0}
    assert voucher(november) == voucher(december) == [("0", 540.0), ("1", 540.0)]
    assert late.notes[stock_recost.NOTE_DONE] == {"count": 2, "docs": [[min(november, december), 300.0, 540.0], [max(november, december), 300.0, 540.0]]}
    for code, worth in ((CODE, 3200.0), ("ICE02", 1120.0)):   # 真机 m1：甲 16 个 3,200；乙 16 个 1,120
        master = _rows(book, "STMAS", STKCOD=code)[0]
        assert (master["TOTBAL"], round(master["TOTVAL"], 2), round(master["MREMVAL"], 2)) == (16.0, worth, worth)


def _mixed(book, *later):  # noqa: F811
    """真机第 7 组的底子：12-01 进 10 × 100、12-05 赊销 3，再接 ``later``。"""
    _open_book(book, "A", False)
    _do(book, IN, "691201", 10, 1000)
    _do(book, SELL, "691205", 3, 0)
    return [later_doc(book) for later_doc in later]


def test_a_decrease_after_the_late_receipt_takes_its_new_cost_like_the_sample(book):  # noqa: F811
    """真机第 7 组 r0 → r1：补录 12-03 进 10 × 400 后，12-07 调减的那 1 个从 100 变 250，货值带负号，凭证贷存货、借对方科目同改。
    （样本里它前面还有一张退货、后面有一张退供应商，这里只有销货与调减：调减时的均价同样是 4,250 ÷ 17 = 250。）"""
    (cut,) = _mixed(book, lambda b: _write(b, _entry("JU", [_line(CODE, -1)], docdate_be="691207")))
    assert cut.ok, cut.error
    row = _rows(book, "STCRD", DOCNUM=cut.docnum)[0]
    assert (row["XTRNVAL"], row["TRNVAL"], row["XUNITPR"]) == (-100.0, -100.0, 100.0)
    res = _do(book, IN, "691203", 10, 4000)
    row = _rows(book, "STCRD", DOCNUM=cut.docnum)[0]
    assert (row["XTRNVAL"], row["TRNVAL"], row["XUNITPR"], row["UNITPR"], row["MREMBAL"], row["MREMVAL"]) == (-250.0, -250.0, 250.0, 250.0, 17.0, 4250.0)
    assert sorted((str(r["TRNTYP"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=cut.docnum)) == [("0", 250.0), ("1", 250.0)]
    assert stock_recost.NOTE_LEFT not in res.notes and res.notes[stock_recost.NOTE_DONE]["count"] == 2
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (16.0, 4000.0)


def test_a_customer_return_after_a_changed_row_stops_the_replay():
    """拿掉这道保险就红：退货的货值跟着原销货的成本走。原销货不在窗口里的退货没有样本——它前面有行的成本变了，
    这条链不重走；原销货也在窗口里的跟着改，不拦（``test_return_in_window.py``）。"""
    from companion import stock_replay

    def card(number, head, posopr, **raw):
        return stock_recost.Card(number, {"POSOPR": posopr, "DOCNUM": head[9:21], "SEQNUM": head[21:], **raw}, stock_replay.Move(head, Decimal(1)))

    sale, back = card(1, "202612059IV0000045     1", "9"), card(2, "202612062SR0000001     1", "2", RDOCNUM="IV0000001     1")
    changed = stock_recost.Result(None, [], {}, costs=[(sale, Decimal(300), Decimal(750))])
    with pytest.raises(stock_recost.Left) as left:
        stock_recost._no_return_after_a_change([sale, back], changed)   # 退的是窗口外的另一张销货
    assert left.value.why == stock_recost.WHY_KIND
    own = card(4, "202612062SR0000002     1", "2", RDOCNUM="IV0000045     1")
    stock_recost._no_return_after_a_change([sale, own], changed)                                                # 退的就是窗口里这张：跟着改，不拦
    stock_recost._no_return_after_a_change([back, sale], stock_recost.Result(None, [], {}))                  # 没有行变：不拦
    early = card(3, "202612012SR0000000     1", "2")
    stock_recost._no_return_after_a_change([early, sale], changed)                                             # 退货在变了的行前面：不拦


def test_two_items_that_share_one_voucher_line_are_added_up_before_it_is_rewritten(monkeypatch):
    """拿掉「按行合起来」就红：两件货科目不同、旧凭证里却合在一行（存货科目不能记账时都记到默认科目），那一行只能改一次，
    金额是两件的差额之和；以前各算一次，后一次盖掉前一次。"""
    from companion import stock_replay

    def card(number, code):
        raw = {"POSOPR": "6", "DOCNUM": "OU0000009", "ACCNUMDR": "53-03-06-00", "STKCOD": code}
        return stock_recost.Card(number, raw, stock_replay.Move(f"202612056OU0000009   {number:>3}", Decimal(-2)))

    lines = [(11, {"VOUCHER": "OU0000009", "SEQIT": "1", "TRNTYP": "0", "ACCNUM": "53-03-06-00", "AMOUNT": 300.0}),
             (12, {"VOUCHER": "OU0000009", "SEQIT": "1", "TRNTYP": "1", "ACCNUM": "11-04-99-00", "AMOUNT": 300.0})]
    monkeypatch.setattr(stock_recost, "_journal", lambda _dir, vouchers: {voucher: lines for voucher in vouchers})
    results = {("A", None): stock_recost.Result(None, [], {}, costs=[(card(1, "A"), Decimal(200), Decimal(400))]),
               ("B", None): stock_recost.Result(None, [], {}, costs=[(card(2, "B"), Decimal(100), Decimal(140))])}
    planned = stock_recost.journal_plan("x", results, {"A": ("11-04-01-00", "51-01"), "B": ("11-04-02-00", "51-02")}, "11-04-99-00")
    assert sorted((number, amount) for number, _row, amount in planned) == [(11, Decimal("540.00")), (12, Decimal("540.00"))]


def test_a_cost_change_finds_the_stock_line_after_an_earlier_group_turned_it_to_a_credit(monkeypatch):
    """拿掉就红：两个科目组共用一个存货科目，前一组的差额把存货那条翻到了贷方，后一组照样记得上，不整单拒写。"""
    from companion import account_rules, purchase_lines
    monkeypatch.setattr(account_rules, "default_account", lambda _dir, _name: "11-04-99-00")
    rows = [("0", "11-04-01-00", "0", Decimal(200)), ("6", "21-02-01-00", "1", Decimal(200))]
    out = purchase_lines.cost_change("x", rows, {("11-04-01-00", "51-01"): Decimal(-600), ("11-04-01-00", "51-02"): Decimal(-50)})
    assert out == [("0", "11-04-01-00", "1", Decimal(450)), ("1", "51-01", "0", Decimal(600)), ("1", "51-02", "0", Decimal(50)),
                   ("6", "21-02-01-00", "1", Decimal(200))]
    assert sum(amount if side == "0" else -amount for _seq, _acc, side, amount in out) == 0


def test_a_first_in_first_out_receipt_dated_before_the_first_lot_goes_in_front_of_it(book):  # noqa: F811
    """拿掉「第一批没动不算正在出的那一批」就红：账上只有 12-10 进的一批和 12-12 的出库，补录 12-05 的进货后，出库改从新的一批取
    （2 × 100），原来那批整批还在。数是按样本的规则推的（同第 3 组 n1：补录的批排到前面、后面的出库重取），没有专门的真机样本。"""
    _open_book(book, "F", False)
    _do(book, IN, "691210", 10, 2000)
    out = _do(book, OUT, "691212", 2, 0)
    res = _do(book, IN, "691205", 5, 500)
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert _rows(book, "STCRD", DOCNUM=out.docnum)[0]["XTRNVAL"] == 200.0
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2), master["MREMBAL"], round(master["MREMVAL"], 2), master["MLOTNUM"][:9]) == \
        (13.0, 2300.0, 3.0, 300.0, "202612050")


@pytest.mark.usefixtures("as_recorded")
def test_later_rows_that_cannot_even_be_joined_are_said_in_the_receipt(book):  # noqa: F811
    """拿掉就红：后面的旧行批次栏全空（很老的写法），连起点都接不上——不重算，但回执要说，不能一声不响。"""
    from test_dbf_stock import _set_row
    _open_book(book, "A", False)
    _do(book, IN, "691210", 10, 2000)
    out = _do(book, OUT, "691212", 2, 0)
    for row in _rows(book, "STCRD", STKCOD=CODE):
        _set_row(book, "STCRD", "DOCNUM", str(row["DOCNUM"]).strip(), MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0)
    res = _do(book, OUT, "691205", 1, 0)
    assert res.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-05", "why": stock_recost.WHY_UNEXPLAINED}]
    assert _rows(book, "STCRD", DOCNUM=out.docnum)[0]["XTRNVAL"] == 400.0


def test_old_rows_whose_period_cannot_be_found_are_left_alone(book, monkeypatch):  # noqa: F811
    """拿掉就红：旧行的日期不在会计日历里，各仓当期货值没处记——不重算，总货值不动，回执说明。"""
    from companion import fiscal_period
    _item_, last = _until_last(book, "D102 平均")
    worth = _rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"]
    real = fiscal_period.load(book)

    class Calendar:
        periods = real.periods

        @staticmethod
        def locate(day):
            return None if f"{day:%m%d}" in ("1222", "1223") else real.locate(day)

    monkeypatch.setattr(fiscal_period, "load", lambda _dir: Calendar)
    res = _do(book, *last)
    assert res.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-21", "why": stock_recost.WHY_PERIOD}]
    costs = {_key(row): row["XTRNVAL"] for row in _rows(book, "STCRD", STKCOD=CODE)}
    assert (costs[("20261222", OUT, 5.0)], costs[("20261223", OUT, 1.0)]) == (777.8, 155.55)
    assert round(_rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"] - worth, 2) == 4000.0


def test_an_ordinary_document_on_a_chain_that_cannot_be_reproduced_says_nothing(book):  # noqa: F811
    """提示只在真的该重算却没重算时出：链上的旧行算不出来（这里批次栏全空），但这张单排在最后、后面没有要改的行——照写，不带提示。"""
    from test_dbf_stock import _set_row
    _open_book(book, "A", False)
    _do(book, IN, "691210", 10, 2000)
    out = _do(book, OUT, "691212", 2, 0)
    _set_row(book, "STCRD", "DOCNUM", out.docnum, MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0)
    for kind, day, qty, amount in ((OUT, "691213", 1, 0), (IN, "691214", 5, 500), (SELL, "691215", 1, 0)):
        res = _do(book, kind, day, qty, amount)
        assert stock_recost.NOTE_LEFT not in (res.notes or {}) and stock_recost.NOTE_DONE not in (res.notes or {}), res.notes


def test_the_stock_line_of_an_old_receipt_goes_comes_back_and_goes_again_like_the_sample(book):  # noqa: F811
    """真机 Q 组（A2EN2，RR0000124）：进 5 × 100、出 8、再进 3 × 200——差额 600 刚好等于进货额，凭证里存货那行没有数、只剩调整行（u1）。
    补录 12-03 进 3 × 160 后差额没了：调整行撤掉，存货那行补回 600、摘要是调整那一句（u2），旧出库 500 → 980。
    再让它回到卖超（样本 u3 是在 Express 里作废那张补录进货；直写不能作废进货，这里改成补录一张 12-04 出 3，旧出库把货出光、
    12-10 那张又成了补回负结存的）：存货那行再撤掉，调整行另起一行 600。拿掉「减到 0 就撤」这一句，最后一步会留下一行 0.00。"""
    from test_dbf_stock import COGS_ACC

    def lines(docnum):   # 这张凭证里还算数的存货 / 成本行：(SEQIT, 哪个科目, 借贷, 金额, 是不是调整那一句)
        return sorted((str(r["SEQIT"]).strip(), "存货" if str(r["ACCNUM"]).strip() == INVENTORY_ACC else "成本", str(r["TRNTYP"]).strip(),
                       float(r["AMOUNT"]), str(r["DESCRP"]).strip() == stock_recost.COST_CHANGE_TEXT)
                      for r in _rows(book, "GLJNLIT", VOUCHER=docnum) if str(r["ACCNUM"]).strip() in (INVENTORY_ACC, COGS_ACC))

    def cost(docnum):
        return _rows(book, "STCRD", DOCNUM=docnum)[0]["XTRNVAL"]

    _open_book(book, "A", False)
    _do(book, IN, "691201", 5, 500)
    out = _do(book, OUT, "691205", 8, 0).docnum
    late = _do(book, IN, "691210", 3, 600).docnum
    assert lines(late) == [("1", "成本", "0", 600.0, True)] and cost(out) == 500.0                    # u1
    _do(book, IN, "691203", 3, 480)
    assert lines(late) == [("0", "存货", "0", 600.0, True)] and cost(out) == 980.0                    # u2
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (3.0, 600.0)
    res = _do(book, OUT, "691204", 3, 0)
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert lines(late) == [("1", "成本", "0", 600.0, True)] and cost(out) == 612.5                    # 同 u3 的样子
    assert _rows(book, "STCRD", DOCNUM=late)[0]["VALCHG"] == -600.0
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (0.0, 0.0)
    every = [(str(r["SEQIT"]).strip(), float(r["AMOUNT"] or 0)) for r in _rows(book, "GLJNLIT", VOUCHER=late)]
    assert all(amount for _seqit, amount in every), every                                              # 没有 0.00 的行留着


def test_the_cost_lines_of_an_old_sale_that_come_to_nothing_are_taken_out(book):  # noqa: F811
    """真机 P/t2：旧销货的成本减到 0 时，成本两行（SEQIT 8、9）撤掉，不留 0.00；收入那几行不动。这里：进 5、销 3（成本 300），
    再补录一张更早的领用把 5 个出光，那张销货就没货可取了。"""
    _open_book(book, "A", False)
    _do(book, IN, "691201", 5, 500)
    sale = _do(book, SELL, "691210", 3, 0).docnum
    before = [(str(r["SEQIT"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=sale)]
    assert ("8", 300.0) in before and ("9", 300.0) in before
    res = _do(book, OUT, "691205", 5, 0)
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert _rows(book, "STCRD", DOCNUM=sale)[0]["XTRNVAL"] == 0.0
    after = [(str(r["SEQIT"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=sale)]
    assert after == [row for row in before if row[0] not in ("8", "9")]


def _oversold(book):  # noqa: F811
    """真机「补负结存」各组的底子：进 5 × 100、出 8，结存 -3、货值 0。"""
    _open_book(book, "A", False)
    _do(book, IN, "691201", 5, 500)
    _do(book, OUT, "691205", 8, 0)


def _cost_lines(book, docnum):  # noqa: F811
    return [(str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]), str(r["DESCRP"]).strip() == stock_recost.COST_CHANGE_TEXT)
            for r in _rows(book, "GLJNLIT", VOUCHER=docnum)]


@pytest.mark.parametrize("doctype,line", [("JU", {"unit_cost": "200"}), ("TK", {"unit_cost": "200"})], ids=["调增", "盘盈"])
@pytest.mark.usefixtures("as_recorded")
def test_an_increase_whose_other_side_is_the_cost_account_takes_the_cost_change_on_both_sides(book, doctype, line):  # noqa: F811
    """真机 B17 调增 JU0000001、B23 盘盈 TK0000008（底子 -3 / 0，补 10 × 200）：库存卡 VALCHG -600、写前 -3 且批号带负标记；
    对方科目就是销货成本，凭证两边都是 1,400、不另加行；结存 7、货值 1,400。拿掉就红：以前不记差额，货值 2,000，卖光后剩 600。"""
    from test_dbf_stock import COGS_ACC
    _oversold(book)
    res = _write(book, _entry(doctype, [_line(CODE, 10, **line)], docdate_be="691210", account=COGS_ACC))
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["XTRNVAL"], row["MREMBAL"], row["MREMVAL"], row["VALCHG"], str(row["MLOTNUM"])[:1]) == (2000.0, -3.0, 0.0, -600.0, "-")
    assert sorted(_cost_lines(book, res.docnum)) == [(INVENTORY_ACC, "0", 1400.0, False), (COGS_ACC, "1", 1400.0, False)]
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2), master["MREMBAL"], round(master["MREMVAL"], 2)) == (7.0, 1400.0, 7.0, 1400.0)
    _do(book, OUT, "691220", 7, 0)
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (0.0, 0.0)


def test_an_increase_whose_other_side_is_another_account_gets_a_cost_change_line(book):  # noqa: F811
    """真机 B23 完工收货 PI0000001：对方是别的科目（样本 11-04-03-00）照记 2,000，存货借 1,400，另加一行借销货成本 600、
    摘要是 Express 那一句。这里用调整单的对方科目（51-05-00-00）当「别的科目」。"""
    from test_dbf_stock import COGS_ACC, OFFSET_ACC as AP_ACC
    _oversold(book)
    res = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="200")], docdate_be="691210", account=AP_ACC))
    assert res.ok, res.error
    assert _rows(book, "STCRD", DOCNUM=res.docnum)[0]["VALCHG"] == -600.0
    assert sorted(_cost_lines(book, res.docnum)) == sorted([(INVENTORY_ACC, "0", 1400.0, False), (AP_ACC, "1", 2000.0, False),
                                                              (COGS_ACC, "0", 600.0, True)])
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (7.0, 1400.0)


# ── D-146（12-27 真机 69EXP\TEST2）：先进先出、不分仓、空着的链上第一批是调增 ─────────────────────────────────────────
# 样本 ju/j1（Express 手工存 JU0000001：12-01 调增 10 × 400）、ju/j2（再手工存 OU0000002：12-05 领用 3）；j1c / j2c 是各自按
# 「重算结存」之后的整本快照。只有不分仓的样本：分仓的照 11-24 NLTTEST 原生调增（记写前 0、B/F），盘盈没有样本、没改。

JU_STEPS = [("ju/j1", "691201", 10), ("ju/j2", "691205", -3)]


def _ju_step(book, day, qty):  # noqa: F811
    from test_dbf_stock import COGS_ACC
    if qty > 0:
        res = _write(book, _entry("JU", [_line(CODE, qty, unit_cost="400")], docdate_be=day, account=COGS_ACC))
    else:
        res = _write(book, _entry("OU", [_line(CODE, -qty)], docdate_be=day))
    assert res.ok, res.error
    return res


def test_express_leaves_the_first_increase_as_it_saved_it_when_it_recalculates():
    """样本自己：重算前后调增那一行、后面的领用、主档都不变——手工存的写法就是重算的写法。"""
    for saved, recalculated in (("ju/j1", "ju/j1c"), ("ju/j2", "ju/j2c")):
        before, after = SAMPLES[saved]["items"]["A2FF1"], SAMPLES[recalculated]["items"]["A2FF1"]
        assert before["card"] == after["card"] and before["master"] == after["master"]
    first = SAMPLES["ju/j1"]["items"]["A2FF1"]["card"][0]
    assert (first["POSOPR"], first["MLOTNUM"].rstrip(), first["MREMBAL"], first["MREMVAL"]) == ("1", _lot(first), 10.0, 4000.0)


def test_the_first_increase_on_an_empty_first_in_first_out_chain_records_its_own_lot_like_the_sample(book):  # noqa: F811
    """直写同样两张：每一步之后库存卡（含批次三栏）、主档、凭证里的存货金额都与手录的那一步相同。以前调增那一行记 B/F、0、0。"""
    _open_book(book, "F", False)
    for snap, day, qty in JU_STEPS:
        res = _ju_step(book, day, qty)
        wrong = _compare(book, SAMPLES[snap]["items"]["A2FF1"])
        assert not wrong, f"after {snap}: {wrong} notes={res.notes}"
    row = next(r for r in _rows(book, "STCRD", STKCOD=CODE) if str(r["POSOPR"]).strip() == "1")
    assert (str(row["MLOTNUM"]).rstrip(), row["MREMBAL"], row["MREMVAL"]) == (_lot(row), 10.0, 4000.0)


@pytest.mark.usefixtures("as_recorded")
def test_voiding_that_first_increase_puts_the_chain_back_to_empty(book):  # noqa: F811
    """作废那张调增：主档链回到空的（B/F、0、0），总结存归零——行上记的是自己这一批，说不出写前的链，按差额回。"""
    from test_void_rechain import _void
    _open_book(book, "F", False)
    res = _ju_step(book, "691201", 10)
    done = _void(book, res.docnum, "JU", [{"code": CODE, "qty": "10"}])
    assert done.ok, done.error
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (str(master["MLOTNUM"]).rstrip(), master["MREMBAL"], master["MREMVAL"], master["TOTBAL"], master["TOTVAL"]) == \
        ("B/F", 0.0, 0.0, 0.0, 0.0)


def test_voiding_the_issue_after_it_gives_the_lot_back_whole(book):  # noqa: F811
    """后面那张领用作废：这一批又是整批（10 / 4,000），与只存了调增的那一步相同。"""
    from test_void_rechain import _void
    _open_book(book, "F", False)
    _ju_step(book, "691201", 10)
    out = _ju_step(book, "691205", -3)
    done = _void(book, out.docnum, "OU", [{"code": CODE, "qty": "3"}])
    assert done.ok, done.error
    master, want = _rows(book, "STMAS", STKCOD=CODE)[0], SAMPLES["ju/j1"]["items"]["A2FF1"]["master"]
    assert (master["MREMBAL"], master["MREMVAL"], master["TOTBAL"], master["TOTVAL"]) == \
        (want["MREMBAL"], want["MREMVAL"], want["TOTBAL"], want["TOTVAL"])


@pytest.mark.parametrize("method,by_place", [("F", True), ("A", False), ("A", True)], ids=["先进先出分仓", "平均不分仓", "平均分仓"])
@pytest.mark.usefixtures("as_recorded")
def test_the_other_cases_still_record_an_empty_chain_as_before(book, method, by_place):  # noqa: F811
    """没有新样本的不动：仓链上的先进先出调增照 11-24 NLTTEST 原生（写前 0、B/F），平均成本也是 0、B/F。"""
    _open_book(book, method, by_place)
    res = _ju_step(book, "691201", 10)
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (str(row["MLOTNUM"]).rstrip(), row["MREMBAL"], row["MREMVAL"]) == ("B/F", 0.0, 0.0)


def test_a_second_increase_points_at_the_lot_in_use_not_at_itself(book):  # noqa: F811
    """链上已有批时不变：第二张调增记写前的链与当前那一批。"""
    _open_book(book, "F", False)
    first = _ju_step(book, "691201", 10)
    second = _ju_step(book, "691202", 10)
    row = _rows(book, "STCRD", DOCNUM=second.docnum)[0]
    lot = _lot(_rows(book, "STCRD", DOCNUM=first.docnum)[0])
    assert (str(row["MLOTNUM"]).rstrip(), row["MREMBAL"], row["MREMVAL"]) == (lot, 10.0, 4000.0)


@pytest.mark.usefixtures("as_recorded")
def test_an_increase_given_no_price_still_books_the_value_it_puts_back(book):  # noqa: F811
    """没给单价的调增（货值 0）把负结存补过零：主档货值照差额动了（-100 → 0），差额要进凭证——借存货 100、贷这件货的销货成本
    100。以前只看货值是不是 0，这种行一分钱不进凭证，库存货值与总账存货科目从此差这一笔（12-27 审查；记法同 B17，没有单独的真机样本）。"""
    from test_dbf_stock import COGS_ACC, OFFSET_ACC, _set_row
    from test_stock_location import _sale, _sell

    def sold(day, qty):
        res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale")], docdate=day, ref_no=f"HS{day}", doctype="HS"))
        assert res.ok, res.error

    _open_book(book, "A", False)
    sold("691205", 3)                                                  # 没货、没标准成本：成本 0
    _set_row(book, "STMAS", "STKCOD", CODE, STNPR=50.0)
    sold("691206", 2)                                                  # 按标准成本出：-5 / -100
    for account in (COGS_ACC, OFFSET_ACC):
        before = _rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"]
        res = _write(book, _entry("JU", [_line(CODE, 6)], docdate_be="691210", account=account))
        assert res.ok, res.error
        row, master = _rows(book, "STCRD", DOCNUM=res.docnum)[0], _rows(book, "STMAS", STKCOD=CODE)[0]
        lines = [(str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=res.docnum)]
        stock = sum(amount if side == "0" else -amount for acc, side, amount in lines if acc == INVENTORY_ACC)
        assert round(stock, 2) == round(master["TOTVAL"] - before, 2), (lines, before, master["TOTVAL"])
        assert round(sum(a if s == "0" else -a for _acc, s, a in lines), 2) == 0.0
        if account == COGS_ACC:
            assert (row["XTRNVAL"], row["VALCHG"], lines) == (0.0, 100.0, [(INVENTORY_ACC, "0", 100.0), (COGS_ACC, "1", 100.0)])
            from test_void_rechain import _void
            assert _void(book, res.docnum, "JU", [{"code": CODE, "qty": "6"}]).ok   # 作废退回 -5 / -100，再换一个对方科目试
            assert _rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"] == -100.0
