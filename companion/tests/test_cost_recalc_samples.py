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
def test_without_the_replay_the_old_rows_are_not_what_express_left(book, group, monkeypatch):  # noqa: F811
    """拿掉重算就红：同样的单、不重算旧行，账就不是 Express 的样子（上面那条用例分得出来）。"""
    from companion import stock_costing
    item, last = _until_last(book, group)
    monkeypatch.setattr(stock_costing.Book, "finish", lambda self: stock_costing.Finish())
    _do(book, *last)
    assert _compare(book, item)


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


def test_a_row_kind_not_wired_yet_leaves_the_chain_alone(book):  # noqa: F811
    """盘亏落在补录的进货后面：这一种的凭证改法还没接，整条链不重算，后面的销货也不动，回执点出来。"""
    _mixed(book)
    assert _write(book, _entry("TK", [_line(CODE, -1)], docdate_be="691207")).ok
    before = {_key(row): row["XTRNVAL"] for row in _rows(book, "STCRD", STKCOD=CODE)}
    res = _do(book, IN, "691203", 10, 4000)
    after = {_key(row): row["XTRNVAL"] for row in _rows(book, "STCRD", STKCOD=CODE)}
    assert {key: after[key] for key in before} == before
    assert res.notes[stock_recost.NOTE_LEFT] == [{"code": CODE, "from": "2026-12-03", "why": stock_recost.WHY_KIND}]


def test_a_customer_return_after_a_changed_row_stops_the_replay():
    """拿掉这道保险就红：退货的货值跟着原销货的成本走，哪张对哪张还没接——退货前面有行的成本变了，这条链不重走。"""
    from companion import stock_replay

    def card(number, head, posopr):
        return stock_recost.Card(number, {"POSOPR": posopr, "DOCNUM": head[9:21]}, stock_replay.Move(head, Decimal(1)))

    sale, back = card(1, "202612059IV0000045     1", "9"), card(2, "202612062SR0000001     1", "2")
    changed = stock_recost.Result(None, [], {}, costs=[(sale, Decimal(300), Decimal(750))])
    with pytest.raises(stock_recost.Left) as left:
        stock_recost._no_return_after_a_change([sale, back], changed)
    assert left.value.why == stock_recost.WHY_KIND
    stock_recost._no_return_after_a_change([back, sale], stock_recost.Result(None, [], {}))                       # 没有行变：不拦
    early = card(3, "202612012SR0000000     1", "2")
    stock_recost._no_return_after_a_change([early, sale], changed)                                                  # 退货在变了的行前面：不拦
