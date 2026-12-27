# -*- coding: utf-8 -*-
"""随机单（12-27）：分仓计价、四个仓、两件货，入库、出库、有增有减的调整、几件货的调拨混着来，再补录几张更早的。判法不是守恒，而是：
**补录之后的账 = 同一批单按日期次序从头录一遍的账**——每一行的成本与写前结存、各仓结存与货值、总货值、每张凭证记在存货上的金额都相同
（Express 的规则就是按日期重排后从头走）。每张单各占一天，次序与单号无关。补录后有作废的，账要回到补录之前。
默认每种计价 5 组；``CHAIN_SEEDS=60`` 放大。"""
from __future__ import annotations

import os
import random
import shutil

import pytest

from companion import stock_recost
from test_cost_recalc_samples import CODE, _entry, _line, _rows, _write, acct, book   # noqa: F401
from test_dbf_stock import COGS_ACC, OFFSET_ACC
from test_dbf_transfer import _line as _moved_line, _transfer, _write as _move
from test_stock_location import INVENTORY_ACC
from test_transfer_chain import _places
from test_transfer_recost import SECOND, _second_item

WHERE = ("01", "02", "03", "04")
ITEMS = (CODE, SECOND)


def _put(book, doc):   # noqa: F811
    day, kind, loc, to, lines = doc
    if kind == "RL":
        res = _move(book, _transfer([_moved_line(code, qty, loccod=loc) for code, qty, _price in lines], docdate_be=day, loccod=loc, to_loccod=to))
    else:
        made = [_line(code, qty, loccod=loc, **({"unit_cost": str(price)} if kind == "JU" and qty > 0 else {})) for code, qty, price in lines]
        res = _write(book, _entry(kind, made, docdate_be=day, loccod=loc, **({"account": to} if kind == "JU" else {})))
    assert res.ok, (doc, res.error)
    return res


def _state(book):   # noqa: F811
    days = {}
    cards = {}
    for r in _rows(book, "STCRD"):
        if str(r["STKCOD"]).strip() not in ITEMS:
            continue
        day = f"{r['DOCDAT']:%m%d}"
        days[str(r["DOCNUM"]).strip()] = day
        before = (round(float(r["MREMBAL"]), 4), round(float(r["MREMVAL"]), 2))
        if str(r["POSOPR"]).strip() in "13" and before == (float(r["XTRNQTY"]), round(abs(float(r["XTRNVAL"])), 2)):
            before = (0.0, 0.0)   # 先进先出、链空着时来的第一批：手工存的调增记写前 0，重走后记它自己这一批（12-27 真机 TR/t3a），是一回事
        cards[day, str(r["STKCOD"]).strip(), str(r["LOCCOD"]).strip(), str(r["POSOPR"]).strip(), str(r["SEQNUM"]).strip()] = \
            (float(r["XTRNQTY"]), round(abs(float(r["XTRNVAL"])), 2), *before)
    places = {(str(r["STKCOD"]).strip(), str(r["LOCCOD"]).strip()): (r["LOCBAL"], round(r["LOCVAL"], 2), round(r["MREMVAL"], 2))
              for r in _rows(book, "STLOC") if str(r["STKCOD"]).strip() in ITEMS}
    totals = {str(r["STKCOD"]).strip(): (r["TOTBAL"], round(r["TOTVAL"], 2)) for r in _rows(book, "STMAS") if str(r["STKCOD"]).strip() in ITEMS}
    stock = {}
    for r in _rows(book, "GLJNLIT"):
        if str(r["ACCNUM"]).strip() == INVENTORY_ACC:
            day = days.get(str(r["VOUCHER"]).strip())
            stock[day] = round(stock.get(day, 0) + float(r["AMOUNT"] or 0) * (1 if str(r["TRNTYP"]).strip() == "0" else -1), 2)
    return {"库存卡": cards, "各仓": places, "总数": totals, "凭证": {day: value for day, value in stock.items() if value}}


def _differ(ours, want):
    return [(name, key, ours[name].get(key), want[name].get(key)) for name in want for key in sorted({*ours[name], *want[name]}, key=str)
            if any(abs(float(a) - float(b)) > 0.011 for a, b in zip(*(one if isinstance(one, tuple) else (one,) for one in
                                                                      (ours[name].get(key, (9e9,) * 4 if name == "库存卡" else 9e9), want[name].get(key, (0,) * 4 if name == "库存卡" else 0)))))]


def _documents(rng, method, short=False):
    """期初之后每天一张；只调走、领走仓里有的货（够不够按次序数着，补录的入库只会更多）。``short``：可以卖超、调超（账套允许负库存）。"""
    held = {(code, loc): 0 for code in ITEMS for loc in WHERE}
    docs = []
    free = [day for day in range(2, 31)]
    rng.shuffle(free)
    late_days = sorted(free[:4])
    for at, loc in enumerate(WHERE[:2]):   # 期初：先进先出用小批，才会跨批
        docs.append((f"6911{25 + at}", "JU", loc, OFFSET_ACC, [(code, rng.randint(6, 9), rng.choice([40, 90, 170])) for code in ITEMS]))
    for day in range(2, 31):
        late = day in late_days
        kind = "JU+" if late else rng.choice(["JU+", "JU", "OU", "RL", "RL", "RL"])
        loc = rng.choice(WHERE)
        docs.append([f"6912{day:02d}", kind, loc, late])
    out = []
    for doc in docs:
        if isinstance(doc, tuple):
            out.append((doc, False))
            for code, qty, _p in doc[4]:
                held[code, doc[2]] += qty
            continue
        day, kind, loc, late = doc
        price = lambda: rng.choice([30, 50, 100, 333, 400])   # noqa: E731
        lines, to = [], OFFSET_ACC
        if kind == "JU+":
            lines = [(code, rng.randint(1, 5), price()) for code in rng.sample(ITEMS, rng.randint(1, 2))]
            kind = "JU"
        else:
            if kind == "JU":
                to = rng.choice([OFFSET_ACC, COGS_ACC])
            for code in ITEMS:
                have = held[code, loc] if not short else max(held[code, loc], 0) + rng.randint(0, 3)
                if kind == "JU" and (have < 1 or rng.random() < .5):
                    lines.append((code, rng.randint(1, 4), price()))   # 一张调整单里一件增、一件减
                elif have:
                    lines.append((code, (-1 if kind == "JU" else 1) * rng.randint(1, min(have, 5)), 0))
            if kind == "RL":
                to = rng.choice([one for one in WHERE if one != loc])
        if not lines:
            continue
        if not late:   # 补录的不算进「有没有货」：没补录之前也不能卖超
            for code, qty, _p in lines:
                held[code, loc] += qty if kind == "JU" else -qty
                if kind == "RL":
                    held[code, to] += qty
        out.append(((day, kind, loc, to, lines), late))
    return out


METHODS = pytest.mark.parametrize("method", ["A", "F"], ids=["avg", "fifo"])
SEEDS = pytest.mark.parametrize("seed", range(int(os.environ.get("CHAIN_SEEDS") or 5)))


@METHODS
@SEEDS
def test_books_with_late_documents_equal_books_keyed_in_order(book, method, seed, tmp_path):   # noqa: F811
    _keyed_late_and_in_order(book, method, random.Random(7000 + seed), tmp_path)


@METHODS
@SEEDS
def test_the_same_when_warehouses_are_oversold(book, method, seed, tmp_path):   # noqa: F811
    """允许负库存：卖超、调超之后再被进货类的单（入库、调入）补回来。"""
    _keyed_late_and_in_order(book, method, random.Random(9000 + seed), tmp_path, short=True)


def _balanced(book):   # noqa: F811
    state = _state(book)
    assert round(sum(state["凭证"].values()), 2) == pytest.approx(sum(value for _qty, value in state["总数"].values()), abs=0.03)
    for code in ITEMS:
        assert sum(value for (item, _loc), (_qty, value, _chain) in state["各仓"].items() if item == code) == pytest.approx(state["总数"][code][1], abs=0.03)


def _keyed_late_and_in_order(book, method, rng, tmp_path, short=False):   # noqa: F811
    from test_dbf_void import _void
    _places(book, method, WHERE)
    _second_item(book)
    fresh = tmp_path / "in-order" / book.name
    shutil.copytree(book, fresh)
    docs = _documents(rng, method, short)
    noted = 0
    for doc, late in docs:
        if not late:
            noted += stock_recost.NOTE_LEFT in (_put(book, doc).notes or {})
    assert short or not noted
    waiting = [doc for doc, late in docs if late]
    rng.shuffle(waiting)
    done, left = 0, []
    for doc in waiting:
        before = _state(book)
        res = _put(book, doc)
        left += [one["why"] for one in (res.notes or {}).get(stock_recost.NOTE_LEFT, [])]
        done += stock_recost.NOTE_DONE in (res.notes or {})
        if stock_recost.NOTE_LEFT not in (res.notes or {}) and rng.random() < .5:   # 作废再写一遍
            gone = _void(book, res.docnum, "JU", [{"seq": at, "code": code, "loccod": doc[2], "qty": str(qty)} for at, (code, qty, _p) in enumerate(doc[4], 1)])
            assert gone.ok, gone.error
            if stock_recost.NOTE_LEFT in (gone.notes or {}):
                assert short, gone.notes
                left.append("void")
            elif not (noted or left):   # 前面已经有没重算的：作废时一起改对了，回不到那个不对的样子
                assert _differ(_state(book), before) == []
            _put(book, doc)
    print(f"CASE {method} 补录 {len(waiting)} 重算 {done} 提示 {noted} {left}")
    if left or noted:
        # 不卖超时只许这一种：一张调整单里有增有减，重算后同一科目的净额要从一边翻到另一边（没有样本，照写、提示）。
        # 卖超时另有几种：旧调增的差额要变、两张调拨的成本互相依赖——单子照写、旧单不动、有提示，账自身要平
        assert short or set(left) == {stock_recost.WHY_VOUCHER}
        _balanced(book)
        return
    unsure = [stock_recost.NOTE_LEFT in (_put(fresh, doc).notes or {}) for doc, _late in sorted(docs)]
    if any(unsure):   # 卖超时按次序录也可能碰上定不了的那几种：没有可比的标准
        assert short
        return
    assert _differ(_state(book), _state(fresh)) == []
