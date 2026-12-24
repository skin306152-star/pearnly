#!/usr/bin/env python3
"""补录以前日期的减少行（销货、现销、领用、盘亏……）：拿 Express 自己存过的行当标准答案，逐行用直写现在的算法重算，比成本与写前批次栏（D-102，12-24）。

只读账套副本，不写任何文件；真实账套只留在本机，输出不带物料与单号（``--detail`` 才列，只给本机看）。

补录 = 写这一行时，表里已经有这条链日期更晚的行（按记录号）。把这一行从账本里拿掉，再问 ``stock_chain`` 「现在补一张这样的单，成本是多少」。
CC 写的行（录入人标记 PEARNLY）单列：那是要修的，不是标准答案。

用法：python scripts/express-backdate-cost-replay.py --companion companion/src --source <账套根目录> [--source …] [--skip 名字片段] [--detail N]
与标准答案不同的行多过 ``--known``，退出码 1。"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import os
import sys
from decimal import Decimal
from pathlib import Path

ap = argparse.ArgumentParser(description=__doc__)
ap.add_argument("--companion", default=str(Path(__file__).resolve().parents[1] / "companion/src"))
ap.add_argument("--source", action="append", required=True)
ap.add_argument("--skip", action="append", default=[])
ap.add_argument("--detail", type=int, default=0)
ap.add_argument("--known", type=int, default=8, help="Express 存的行里已知对不上的行数（12-24：本机 105 份副本 10,815 行里 8 行，逐行看过）")
args = ap.parse_args()
sys.path.insert(0, args.companion)

import dbf  # noqa: E402

from companion import account_rules, price_digits, stock_costing  # noqa: E402
from companion import dbf_schema as S  # noqa: E402
from companion import stock_chain as K  # noqa: E402

text = lambda value: str(value or "").strip()  # noqa: E731
Row = collections.namedtuple("Row", "number day row receipt unit cost")


class Memory(K.Cards):
    """整张库存卡读进内存，可以拿掉一行。"""

    def __init__(self, account_dir, cards):
        super().__init__(account_dir)
        self.cards, self.out, self.places, self.sorted = cards, None, price_digits.places(account_dir), {}

    digits = property(lambda self: self.places)

    def _of(self, code):
        return [row for row in self.cards.get(code, ()) if row.number != self.out]

    def on(self, docdat, codes):
        return {code: [row.row for row in self._of(code) if row.day == docdat] for code in codes}

    def receipts(self, codes):
        return {code: [row.receipt for row in self._of(code) if row.receipt] for code in codes}

    def gather(self, chains, before=None):
        return self.receipts({key[0] for key in chains})

    def index_moves(self, codes):
        for code in codes:
            if code not in self.sorted:
                self.sorted[code] = sorted((row.day, row.row.order[0], row.number) for row in self.cards.get(code, ()))
                self._rows.update({row.number: row.row for row in self.cards.get(code, ())})
            self._moves[code] = [move for move in self.sorted[code] if move[2] != self.out]


def books(root):
    for path, folders, files in os.walk(root):
        if any(part.lower() in path.lower() for part in args.skip):
            folders[:] = []
            continue
        if {"STCRD.DBF", "STMAS.DBF", "ISINFO.DBF", "ISACC.DBF", "GLJNL.DBF"} <= {name.upper() for name in files}:
            yield Path(path)


def table(book, name):
    found = next((path for path in book.iterdir() if path.name.upper() == f"{name}.DBF"), None)
    if found is None:
        return None
    opened = S.Table(str(found), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    opened.open(dbf.READ_ONLY)
    return opened


def written_by_us(book):
    out = set()
    for name, key in (("GLJNL", "VOUCHER"), ("ARTRN", "DOCNUM"), ("APTRN", "DOCNUM"), ("STTRN", "DOCNUM")):
        opened = table(book, name)
        if opened is None:
            continue
        marks = [mark for mark in ("CREBY", "USERID") if mark in {field.upper() for field in opened.field_names}]
        out |= {text(row[key]) for row in S.live_rows(opened) if any(S.is_pearnly(row[mark]) for mark in marks)}
        opened.close()
    return out


total, money, listed = collections.Counter(), collections.Counter(), []
for root in args.source:
    for book in books(root):
        ours = written_by_us(book)
        opened = table(book, "STCRD")
        names = {name.upper() for name in opened.field_names}
        if not {"MLOTNUM", "MREMBAL", "MREMVAL"} <= names:
            opened.close()
            continue
        total["账套"] += 1
        digits, cards = price_digits.places(book), collections.defaultdict(list)
        for record in S.live_rows(opened):
            if record.DOCDAT and text(record.POSOPR) and text(record.STKCOD):
                row = K._day_row(record, names, digits, True)
                cards[row.code].append(Row(dbf.recno(record) + 1, record.DOCDAT, row, K._receipt(record, names, digits),
                                           K._dec(record.XTRNQTY), (K._dec(record.MREMBAL), K._dec(record.MREMVAL), text(record.MLOTNUM))))
        opened.close()
        by_place, main = K.applies(book), account_rules.main_location(book)
        memory = Memory(book, cards)
        late = []
        for code, rows in cards.items():
            slots = collections.defaultdict(list)
            for row in rows:
                if not by_place and row.row.order[0] in K.TRANSFER_POSOPR:
                    continue
                slots[(code, (row.row.loccod or main) if by_place else None)].append(row)
            for slot, own in slots.items():
                own.sort(key=lambda row: row.number)
                seen = None
                for row in own:
                    if row.row.qty < 0 and seen and seen > row.day:
                        late.append((slot, row, own))
                    seen = max(seen or row.day, row.day)
        if not late:
            continue
        methods, wanted = K.methods(book, {slot[0] for slot, _row, _own in late}), {slot[0] for slot, _row, _own in late}
        masters = table(book, "STMAS")
        standards = {text(record.STKCOD): K._dec(record.STNPR) for record in S.live_rows(masters) if text(record.STKCOD) in wanted}
        masters.close()
        for slot, row, own in late:
            method, standard = methods[slot[0]], standards.get(slot[0], Decimal(0))
            memory.out = row.number
            held = sum((one.row.qty for one in own if one.number != row.number), Decimal(0))
            now = K.Chain("", Decimal(0), Decimal(0), held=held)
            day = K.day_rows(book, {slot}, row.day, cards=memory)
            if day.get(slot) and row.row.order < day[slot][0].order:
                day = {}  # 排在当天最前：后面那行记的写前值已经扣过它，写它之前应是前一天收尾的数
            back = K.back_rows(book, {slot}, row.day, day, cards=memory)
            then = K.place_of(book, slot, now, day.get(slot), row.row.order, row.day, back.get(slot), method=method, digits=digits,
                                     standard=standard, cards=memory)
            if then is None:
                total["接不上：之前最后一行没有批次数据，照此刻的链"] += 1
                continue
            chain, lots = then
            cost, _after, _lots = K.take(chain, -row.row.qty, method=method, digits=digits, lots=lots, standard=standard)
            mine = "CC 写的" if row.row.order[1] in ours else "Express 存的"
            what = f"{mine}·{'先进先出' if method == K.FIFO else '平均'}·{'分仓' if by_place else '不分仓'}"
            if row.cost == (0, 0, ""):
                total[what, "Express 没算过这一行（批次栏全空），不比"] += 1
                continue
            total[what, "行"] += 1
            same_cost = abs(cost - row.row.value) <= Decimal("0.02")
            near = same_cost or abs(cost - row.row.value) <= Decimal("0.02") * max(cost, Decimal("0.01"))
            same_chain = abs(chain.bal - row.cost[0]) <= Decimal("0.001") and abs(chain.val - row.cost[1]) <= Decimal("0.02")
            short = chain.bal + sum((lot.qty for lot in lots), Decimal(0)) < -row.row.qty
            total[what, "成本", "一样" if same_cost else "差 2% 以内" if near else "不同", "不够扣" if short else "够扣"] += 1
            total[what, "写前批次栏", "一样" if same_chain else "不同"] += 1
            if not same_cost:
                money[what, "记的"] += row.row.value
                money[what, "重算"] += cost
                listed.append((what, "不够扣" if short else "够扣", book.name, slot, str(row.day), row.row.order, str(row.row.qty), "记", str(row.row.value),
                               "算", str(cost), "写前 记", [str(part) for part in row.cost], "算", str(chain.bal), str(chain.val), chain.head))
for key, count in sorted(total.items(), key=str):
    print(key, count)
print({" ".join(key): str(value) for key, value in money.items()})
for item in listed[:args.detail]:
    print(*item)
off = sum(item[0].startswith("Express") for item in listed)
print(f"Express 存的行：对不上 {off}，已知 {args.known}")
sys.exit(1 if off > args.known else 0)
