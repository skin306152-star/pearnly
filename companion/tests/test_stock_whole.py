# -*- coding: utf-8 -*-
"""一件货整件重算（``stock_whole``）= Express「重算结存」以后的样子。

标准答案是 12-30、12-31 真录的：用写入程序写成的场景账（数是编的），每件货的主档总货值先放一个假数（被改掉才证明 Express 真算过它），装进 Express 按货号重算结存，再整本取回。``before`` 是重算前的行，``after`` /
``places`` / ``master`` 是 Express 重算后的。没收进来的：Express 自己给出 -2 元单价的（先进先出、没有进货行也没有标准成本的盘盈）、它要重算两趟才停的
（同一天销货与退货互相依赖，我们直接给停下来的数），一批都没有的货它把下一件货的批号写进来的。"""
from __future__ import annotations

import datetime as dt
import gzip
import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from companion import stock_chain, stock_whole

_DATA = json.loads(gzip.decompress((Path(__file__).parent / "data" / "express_recalculated_scenes.json.gz").read_bytes()))
COLUMNS, SCENES = _DATA["columns"], _DATA["scenes"]


def _item(one: dict, rows=None) -> stock_whole.Item:
    rows = rows if rows is not None else dict(zip(one["numbers"], one["before"]))
    made = []
    for number, values in rows.items():
        raw = dict(zip(COLUMNS, values))
        raw["DOCDAT"], raw["SEQNUM"] = dt.date.fromisoformat(raw["DOCDAT"]), raw["SEQNUM"].ljust(3)
        made.append(stock_whole.Row(int(number), raw))
    pair = lambda two: (D(str(two[0])), D(str(two[1])))  # noqa: E731
    return stock_whole.Item(one["method"], one["digits"], one["by_place"], "01", dt.date(2026, 1, 1), made,
                            {place: pair(two) for place, two in one["openings"].items()}, pair(one["opening"]), D(str(one["standard"])),
                            one["unit"], D(str(one["last_price"])), D(str(one["last_factor"])), dt.date(2027, 1, 1))


def _same(mine, theirs) -> bool:
    if isinstance(mine, D):
        return abs(float(mine) - float(theirs or 0)) < .0051
    return str(mine).rstrip() == str(theirs).rstrip()


def _asks_for_the_cost(one: dict, theirs: dict) -> bool:
    """先进先出、卖超的销货取的是它自己后来退回的那一批：Express 报「3677 退货的成本要自己填」，数留着（同我们的），FLAG 有时记 4、有时记 1，不跟。"""
    return one["method"] == "F" and theirs["POSOPR"] == "2" and theirs["RDOCNUM"].startswith("HS") and theirs["FLAG"] in ("1", "4")


def _differences(one: dict, rows=None) -> list:
    item = _item(one, rows)
    whole, out = stock_whole.recalculate(item), []
    after = {int(number): dict(zip(COLUMNS, values)) for number, values in one["after"].items()}
    if set(whole.rows) - set(after) or set(whole.dropped) & set(after):
        out.append(("rows", sorted(whole.rows), sorted(after), whole.dropped))
    for number, mine in whole.rows.items():
        out += [(after[number]["DOCNUM"], name, str(value), after[number][name]) for name, value in mine.items()
                if number in after and not _same(value, after[number][name]) and not (name == "FLAG" and _asks_for_the_cost(one, after[number]))]
    for row in item.rows:   # 算法没给的栏，Express 也不该动
        theirs = after.get(row.number, {})
        out += [(theirs["DOCNUM"], name, "untouched", value) for name, value in theirs.items() if name not in ("DOCDAT", "SEQNUM") and name not in whole.rows.get(row.number, {})
                and row.number not in whole.dropped and not (name == "FLAG" and _asks_for_the_cost(one, theirs)) and not _same(D(str(row.raw[name])) if isinstance(row.raw[name], (int, float)) else row.raw[name] or "", value)]
    total, worth = sum(whole.held.values(), D(0)), sum(whole.worth.values(), D(0))
    chain = whole.chains.get(whole.shown if one["by_place"] else None)   # 一行都不剩的货，主档的批次栏不动
    mine = (total, worth, stock_whole.average(total, worth, one["digits"]), *((stock_chain.stored_head(chain), chain.bal, chain.val) if chain else ()))
    out += [("master", at, str(a), b) for at, (a, b) in enumerate(zip(mine, one["master"])) if not _same(a, b)]
    for place, theirs in one["places"].items():
        if one["by_place"]:
            chain, held, worth = whole.chains[place], whole.held.get(place, D(0)), whole.worth[place]
            mine = (held, worth, stock_whole.average(held, worth, one["digits"]), stock_chain.stored_head(chain), chain.bal, chain.val)
        else:
            mine = (whole.held.get(place, D(0)),)
        out += [("place " + place, at, str(a), b) for at, (a, b) in enumerate(zip(mine, theirs)) if not _same(a, b)]
    return out


def test_enough_scenes_are_here():
    assert len(SCENES) >= 2800


@pytest.mark.parametrize("group", sorted({one["name"].split(" ")[0] for one in SCENES.values()}))
def test_an_item_calculated_as_a_whole_ends_where_express_leaves_it(group):
    wrong = {f"{code} {one['name']}": found for code, one in SCENES.items() if one["name"].split(" ")[0] == group
             for item in one["items"].values() if (found := _differences(item))}
    assert not wrong


def test_calculating_what_express_calculated_changes_nothing():
    wrong = {f"{code} {one['name']}": found for code, one in SCENES.items() for item in one["items"].values()
             if (found := _differences(item, item["after"]))}
    assert not wrong
