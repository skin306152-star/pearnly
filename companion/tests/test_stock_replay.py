# -*- coding: utf-8 -*-
"""成本链重放对真机样本：Express 1.0.1.94 界面手工录、每步整本快照（12-26，测试机 1 的 D-102 与测试机 2 的 A1 第 1–8 组、N1：
两种计价、销货、卖超与卖光、锁月、两件货跨月、退货 / 调减 / 退供应商夹在中间、除不尽、成本为 0 的旧出库、分仓计价加调拨；
``tests/data/express-recalc-samples.json`` 只留样本物料的库存卡、主档、凭证金额）。手工存补录单与「重算结存」是同一套算法，所以每个
快照都是标准答案：这条链从头走、从任何一行记的写前栏起往后走，走出来的成本、写前三栏、差额与主档三栏都要与快照逐栏相同。"""
from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from companion import stock_chain, stock_replay

SAMPLES = json.loads((Path(__file__).parent / "data" / "express-recalc-samples.json").read_text(encoding="utf-8"))
# N7 的 r1、r2 是 Express 手工存、还没跑「重算结存」的样子（旧出库仍 80）；准绳是重算之后的整本（r1c：60），这两个快照不比
NOT_RECALCULATED = {"n7/r1", "n7/r2"}
CASES = [(snap, code) for snap, book in sorted(SAMPLES.items()) if snap not in NOT_RECALCULATED for code in sorted(book["items"])]


def _d(value) -> Decimal:
    return Decimal(str(value or 0))


def _moves(item):
    out = []
    for row in item["card"]:
        posopr, qty = row["POSOPR"], _d(row["XTRNQTY"])
        signed = qty if posopr in (":", ";", "8") else qty if posopr in stock_chain.RECEIPT_POSOPR else -qty
        value = (_d(row["LOTVAL"]) if item["method"] == "F" else abs(_d(row["XTRNVAL"]))) if signed > 0 else Decimal(0)
        out.append(stock_replay.Move(f"{row['DOCDAT']}{posopr}{row['DOCNUM']:<12}{row['SEQNUM']:>3}", signed, value,
                                     _d(row["LUNITPR"]) if signed > 0 else Decimal(0), row))
    return sorted(out, key=lambda move: move.head)


def _wrong(seen, end, item):
    """与快照不同的地方（空 = 逐栏相同）。"""
    out = []
    for one in seen:
        row = one.move.ref
        got = {"MLOTNUM": one.head.rstrip(), "MREMBAL": one.before.bal, "MREMVAL": one.before.val, "VALCHG": one.change}
        if one.move.qty < 0:
            got["XTRNVAL"] = one.cost
        for name, value in got.items():
            # 调减（POSOPR 8）的金额在表里带负号，成本按绝对值比
            if name == "MLOTNUM" and one.blank and row["POSOPR"] == "9":
                value = "-"   # 从没有过批的销货行，批号记「-」（真机 JY s1、s2；写入层 ``stock_costing`` 记的也是这个）
            same = row[name].rstrip() == value if name == "MLOTNUM" else \
                abs((abs(_d(row[name])) if name == "XTRNVAL" else _d(row[name])) - value) <= Decimal("0.005")
            if not same:
                out.append((row["DOCNUM"], name, row[name], str(value)))
    master = item["master"]
    for name, value in (("MREMBAL", end.bal), ("MREMVAL", end.val)):
        if abs(_d(master[name]) - value) > Decimal("0.005"):
            out.append(("STMAS", name, master[name], str(value)))
    if master["MLOTNUM"].rstrip() != stock_chain.stored_head(end).rstrip():
        out.append(("STMAS", "MLOTNUM", master["MLOTNUM"], stock_chain.stored_head(end)))
    return out


@pytest.mark.parametrize("snap,code", CASES)
def test_the_whole_card_walked_from_nothing_is_what_express_recorded(snap, code):
    book, item = SAMPLES[snap], SAMPLES[snap]["items"][code]
    seen, end, _lots = stock_replay.walk(_moves(item), stock_chain.Chain("", Decimal(0), Decimal(0)), method=item["method"],
                                         digits=book["digits"], standard=_d(item["standard"]))
    assert _wrong(seen, end, item) == []


@pytest.mark.parametrize("snap,code", CASES)
def test_walking_on_from_any_row_gives_the_same_rows_after_it(snap, code):
    """写入时就是这样用的：从某一行记的写前栏起，把它与后面的行重走。"""
    book, item = SAMPLES[snap], SAMPLES[snap]["items"][code]
    moves, method = _moves(item), item["method"]
    price = {move.head: move.price for move in moves if move.qty > 0}
    for at, first in enumerate(moves):
        row = first.ref
        head = stock_chain.unmark(row["MLOTNUM"])[0]
        chain = stock_replay.start_chain(row["MLOTNUM"], _d(row["MREMBAL"]), _d(row["MREMVAL"]), own=first.head, qty=first.qty,
                                         method=method, price=price.get(head, Decimal(0)))
        lots = [stock_chain.Lot(m.head, m.qty, m.value, m.price) for m in moves[:at] if m.qty > 0 and m.head > chain.head] \
            if method == "F" else []
        seen, end, _lots = stock_replay.walk(moves[at:], chain, lots, method=method, digits=book["digits"], standard=_d(item["standard"]))
        assert _wrong(seen, end, item) == [], f"from {row['DOCNUM']}"


def test_the_samples_cover_both_methods_the_oversell_and_the_revaluation():
    """样本要真的在：两种计价、卖超后先进先出回头补足的那张、平均成本记在进货上的差额。少了哪样，上面的用例就没在测它。"""
    methods = {item["method"] for book in SAMPLES.values() for item in book["items"].values()}
    assert methods == {"A", "F"}
    n0 = SAMPLES["g3/n0"]["items"]
    assert [row["XTRNVAL"] for row in n0["A2FF1"]["card"] if row["DOCDAT"] == "20261205"] == [1100.0]
    assert [row["VALCHG"] for row in n0["A2EN1"]["card"] if row["DOCDAT"] == "20261210"] == [-600.0]
    assert [row["MREMBAL"] for row in n0["A2EN1"]["card"] if row["DOCDAT"] == "20261210"] == [-3.0]


def test_an_average_receipt_row_keeps_the_negative_balance_and_the_mark():
    """拿掉「负数照记」就红：卖超后的进货行，Express 记写前结存 -3、批号带「-」（真机 RR0000123）。"""
    lot = "202612010RR0000121     1"
    seen, end, _lots = stock_replay.walk(
        [stock_replay.Move("202612056OU0000002     1", Decimal(-8)), stock_replay.Move("202612100RR0000123     1", Decimal(10), Decimal(2000))],
        stock_chain.Chain(lot, Decimal(5), Decimal(500)), method="A", digits=2)
    assert (seen[0].cost, seen[1].before.bal, seen[1].head, seen[1].change) == (Decimal(500), Decimal(-3), "-" + lot[1:], Decimal(-600))
    assert (end.bal, end.val) == (Decimal(7), Decimal(1400))


def test_a_first_in_first_out_issue_that_ran_short_takes_the_later_lot():
    """拿掉「接着取更晚的批」就红：卖超的那张在后来的进货存进来之后是 1,100，不是 500（真机 OU0000003）。"""
    moves = [stock_replay.Move("202612056OU0000003     1", Decimal(-8)), stock_replay.Move("202612100RR0000124     1", Decimal(10), Decimal(2000), Decimal(200))]
    chain = stock_chain.Chain("202612010RR0000122     1", Decimal(5), Decimal(500), price=Decimal(100))
    seen, end, _lots = stock_replay.walk(moves, chain, method="F", digits=2)
    assert seen[0].cost == Decimal(1100)
    assert (seen[1].own, seen[1].before.bal, seen[1].before.val) == (True, Decimal(7), Decimal(1400))
    short, _end, _lots = stock_replay.walk(moves[:1], chain, method="F", digits=2)
    assert short[0].cost == Decimal(500)
