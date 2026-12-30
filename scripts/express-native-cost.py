#!/usr/bin/env python3
"""库存成本与 Express 自己写的记录逐张对（发版关卡 native-cost，12-30）。

直写的成本、写前批次栏、差额对不对，由 Express 说了算。这里拿 Express 自己写的记录当标准答案，用正式代码重算一遍再逐栏比，三份：

- rows：真账副本的库存卡，每条链从头走一遍（``stock_replay.walk``，旧单重算走的就是它），比每一行的成本、写前数量 / 货值 / 批号、差额；
- insert：逐格抽样，把 Express 写的一行从卡上拿掉，用写单那条路（``stock_chain.back_rows`` / ``place_of`` / ``take``）问「现在补这张，成本多少」；
- pairs：手录前后两份整本快照只差一张单的，从「前」起用正式入口写 / 作废同一张，与「后」比主档、分仓、库存卡、存货与成本科目的凭证净额。
  准绳是重算结存以后的整本（12-30 用户定）：「后」是重算过的（清单里标 recosted）直接比；是手工存那一刻的，先把这几件货整件重算
  （``stock_settle``，算法另有 976 条 Express 重算过的场景核着，``companion/tests/test_stock_whole.py``）再比。

对不上的行要么改代码，要么在 :data:`KNOWN` 逐条登记为什么 Express 自己那样。没登记的一条就红。真账与快照只留本机：输出与结果文件只有条数，
例外用哈希记，不带单号、存货码、金额。``--detail`` 才列明细，只给本机看。

用法：
    python3 scripts/express-native-cost.py run --corpus <语料.json> [--only rows,insert,pairs] [--detail]   # 三份都跑且全过才写结果
    python3 scripts/express-native-cost.py check [--ref HEAD]                                             # 结果是不是这棵 companion/src 跑的
语料.json：{"salt": "<随便一串，换了要重登例外>", "books": [["<账套目录>", 起始年, "停算日或空"], …], "pairs": "<pairs.json>", "borrow": {"F": "<目录>", "A": "<目录>"}}
"""
from __future__ import annotations

import argparse
import bisect
import collections
import contextlib
import datetime as dt
import hashlib
import importlib.util
import io
import json
import logging
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import warnings
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "companion" / "src"
RESULTS = ROOT / "companion" / "native_cost_results.json"
sys.path.insert(0, str(SRC))

ZERO, NEAR = Decimal(0), Decimal("0.0051")
KIND = {"0": "进货", "1": "调增", "2": "客户退货", "3": "调入", "4": "调出", "6": "领用", "7": "退供应商", "8": "调减", "9": "销货", ":": "盘盈", ";": "盘亏"}
SAMPLE = 150          # insert：每格抽几行
SPAN = 400            # rows：一次走多少行
# 少于这些就不算跑过（语料没给全时不能当成通过）：就是现有语料的条数，少一步手录、少半本账都不行；语料加了就跟着加
LEAST = {"rows": 369_286, "insert": 12_700, "pairs": 179}

# Express 自己就那样、我们不跟的（reason → 行的哈希）。12-30 逐条看过，加一条要写得出依据。
REASONS = {
    "cent": "半分钱的舍入尾差：Express 用浮点，差 1 分，两种舍入写法都不能全解释",
    "stale_transfer": "调拨行的成本后来被改过、调入仓后面的行还停在旧数，Express 自己没连带",
    "bad_number": "Express 自己留下的坏数（单价不是数）",
    "after_itself": "补插那份：这一行前面没有别的行，后面的行又已经按有它算过，拿掉它就没有标准答案（逐行那份里它是一致的）",
    "test_book": "测试账套：同一条链上夹着旧版 CC 写的单，或没算过成本的行",
    "drifted_start": "起点的账从没重算过，仓链与仓结存本来就不是一个数（TEST2 的 S10 底子：链 11、仓 15）：手工存那一刻照链算；我们的差数与重算后（E1）相同，差的货值是起点以前就有的。从重算过的底子起录同一张（E6 → E1）完全一致",
    "empty_place": "仓里一行都不剩了：手工作废留着旧的单价或 B/F，重算结存清成 0、空着；没有行的仓「后」那一份算不到，两边只差这一栏",
    "first_count_voucher": "同一天同一仓盘了两次：重算结存拿掉前一张的库存行，凭证却留着（12-30 真机 F10）；我们的凭证跟着库存行一起撤，后一张盘亏行上没有用的批次两栏也不同",
    "voucher_left": "重算结存把盘亏翻成盘盈时，Express 只改了库存行，凭证还停在手工存那一刻的数（12-30 真机 F5：库存行 +40，凭证仍贷 20）；我们的凭证跟着库存行走",
}


SALT = ""   # 语料.json 里的 salt：例外清单是公开的，不加盐能拿单号去试


def salted(salt: str) -> None:
    """每个子进程起来时先拿到盐：macOS 的子进程重新导入本文件，主进程里设的带不过去（12-30 审查：登记的哈希等于没加盐）。"""
    global SALT
    SALT = salt


def h(*parts) -> str:
    if not SALT:
        raise RuntimeError("no salt")
    return hashlib.sha256("|".join([SALT, *(str(part).strip() for part in parts)]).encode()).hexdigest()[:12]


def known() -> dict:
    path = ROOT / "companion" / "native_cost_known.json"
    listed = json.loads(path.read_text(encoding="utf-8"))
    out = {}
    for reason, hashes in listed.items():
        if reason not in REASONS:
            raise SystemExit(f"native_cost_known.json 里的原因 {reason} 没有登记")
        out.update({one: reason for one in hashes})
    return out


# ── 读表（按字节读，只读）─────────────────────────────────────────────────────

def table(book: Path, name: str):
    return next((path for path in book.iterdir() if path.name.upper() == name + ".DBF"), None)


def raw(book: Path, name: str, wanted=None):
    """未删除的各行 → (行号, {栏: 值})。行号栏照原样留空格，其余去掉尾部空格。"""
    path = table(book, name)
    if path is None:
        return
    blob = path.read_bytes()
    count, head, width = struct.unpack("<IHH", blob[4:12])
    fields, at, offset = [], 32, 1
    while blob[at] != 13:
        field, size = blob[at:at + 11].split(b"\0")[0].decode(), blob[at + 16]
        if not wanted or field in wanted:
            fields.append((field, chr(blob[at + 11]), offset, size))
        offset, at = offset + size, at + 32
    for number in range(count):
        row = blob[head + number * width:head + (number + 1) * width]
        if len(row) < width or row[:1] == b"*":
            continue
        out = {}
        for field, kind, start, size in fields:
            piece = row[start:start + size]
            if kind == "B":
                out[field] = struct.unpack("<d", piece)[0]
            else:
                value = piece.decode("cp874", "replace")
                out[field] = value if field == "SEQNUM" else value.rstrip()
        yield number + 1, out


def dec(value) -> Decimal:
    try:
        found = float(value or 0)
    except ValueError:
        return Decimal("NaN")
    return Decimal(repr(round(found, 4))) + 0 if math.isfinite(found) else Decimal("NaN")


def off(theirs, mine) -> str:
    """差多少（进例外的哈希：登记过的行以后错得不一样了，照样红）。"""
    return f"{mine - theirs:.2f}" if theirs.is_finite() and mine.is_finite() else "?"


def near(a, b) -> bool:
    return a.is_finite() and b.is_finite() and abs(a - b) <= NEAR


CARD = {"STKCOD", "LOCCOD", "DOCNUM", "SEQNUM", "DOCDAT", "POSOPR", "XTRNQTY", "XUNITPR", "XTRNVAL", "MLOTNUM", "MREMBAL", "MREMVAL", "VALCHG",
        "LOTBAL", "LOTVAL", "LUNITPR"}


NAMES = frozenset(CARD)


class Book:
    """一本账套副本的库存卡，按链分好（只读）。"""

    def __init__(self, folder: str):
        from companion import price_digits, stock_chain

        self.path = Path(folder)
        info = next(raw(self.path, "ISINFO"))[1]
        self.by_place = info.get("LOC_COST", "").strip() == "Y"
        self.main = info.get("MAINLOC", "").strip() or "01"
        self.digits = price_digits.places(self.path)
        groups = {row["ACCCOD"].strip(): row["METHOD"].strip() for _n, row in raw(self.path, "ISACC") if row["ACCTYP"].strip() == "S"}
        self.items = {row["STKCOD"].strip(): row for _n, row in raw(self.path, "STMAS", {"STKCOD", "ACCCOD", "STNPR", "STKTYP"})}
        default = info.get("COSMTD", "").strip() or "A"
        self.method = {code: groups.get(row["ACCCOD"].strip(), "") or default for code, row in self.items.items()}
        self.ours = {row["VOUCHER"].strip() for _n, row in raw(self.path, "GLJNL", {"VOUCHER", "CREBY"}) if row["CREBY"].strip() == "PEARNLY"}
        for name in ("STTRN", "ARTRN", "APTRN"):
            self.ours |= {row["DOCNUM"].strip() for _n, row in raw(self.path, name, {"DOCNUM", "USERID"}) if row["USERID"].strip() == "PEARNLY"}
        self.chains = collections.defaultdict(list)
        for number, row in raw(self.path, "STCRD", CARD):
            code, posopr, day = row["STKCOD"].strip(), row["POSOPR"].strip(), row["DOCDAT"].strip()
            if not posopr or not day or code not in self.items or self.items[code]["STKTYP"].strip() != "0":
                continue   # 不计库存的货（服务、杂项）没有成本链
            if not self.by_place and posopr in stock_chain.TRANSFER_POSOPR:
                continue
            row.update(number=number, code=code, posopr=posopr, doc=row["DOCNUM"].strip(), day=dt.date(int(day[:4]), int(day[4:6]), int(day[6:])))
            row["head"] = stock_chain.lot_id(row["day"], posopr, row["DOCNUM"], row["SEQNUM"])
            self.chains[code, (row["LOCCOD"].strip() or self.main) if self.by_place else None].append(row)
        for rows in self.chains.values():
            rows.sort(key=lambda row: (row["day"], row["posopr"], row["DOCNUM"], row["SEQNUM"]))


def uncosted(row) -> bool:
    """Express 还没给这一行算过成本：批次栏全空、单价是 0 除出来的。"""
    return not row["MLOTNUM"].strip() and not dec(row["MREMBAL"]) and not dec(row["XUNITPR"]).is_finite()


def cell_of(book: Book, row) -> tuple:
    """这一行落在表的哪一格：单种、计价、分不分仓、写前是什么样。"""
    from companion import stock_chain

    qty, bal, head = dec(row["XTRNQTY"]), dec(row["MREMBAL"]), row["MLOTNUM"].strip()
    if row["posopr"] in stock_chain.RECEIPT_POSOPR:
        state = "写前欠" if bal < 0 or head[:1] == "-" else "写前空" if bal == 0 else "写前有"
    else:
        qty = abs(qty)
        state = "本来就欠或空" if bal <= 0 else "够" if qty < bal else "刚好" if qty == bal else "超当前批"
    return KIND.get(row["posopr"], row["posopr"]), "先进先出" if book.method[row["code"]] == "F" else "平均", "分仓" if book.by_place else "不分仓", state


# ── 一、逐行重算 ──────────────────────────────────────────────────────────────

def check_rows(job) -> dict:
    from companion import stock_chain, stock_recost, stock_replay

    folder, since, stopped = job
    book, name = Book(folder), Path(folder).name
    stopped = dt.date.fromisoformat(stopped) if stopped else dt.date.max   # 从这天起这本账 Express 没再回算（后面有没算过成本的行）
    counts, skipped, bad = collections.Counter(), 0, []
    for (code, place), rows in book.chains.items():
        method, standard = book.method[code], dec(book.items[code]["STNPR"])
        moves = {row["number"]: stock_recost._move(_as_decimal(row), method, book.digits, row["number"]) for row in rows if dec(row["XTRNQTY"]).is_finite()
                 and dec(row["XTRNVAL"]).is_finite()}
        live = [row for row in rows if row["day"].year >= since and row["number"] in moves]
        cut = next((at for at, row in enumerate(live) if uncosted(row) or row["day"] >= stopped), len(live))
        skipped, live = skipped + len(live) - cut, live[:cut]
        lots = sorted(stock_chain.Lot(move.head, move.qty, move.value, move.price) for move in moves.values() if move.qty > 0)
        heads = [lot.head for lot in lots]
        by_number, at, again = {row["number"]: row for row in live}, 0, False
        while at < len(live):   # 有一行不同就记下，从它自己记的写前值接着走：一处不同不带累后面
            row = live[at]
            chain = stock_replay.start_chain(row["MLOTNUM"], dec(row["MREMBAL"]), dec(row["MREMVAL"]), own=row["head"], qty=moves[row["number"]].qty, method=method)
            behind = []
            if method == stock_chain.FIFO:
                here = bisect.bisect_left(heads, chain.head)
                chain = stock_chain.replace(chain, price=lots[here].price if here < len(lots) and heads[here] == chain.head else ZERO)
                behind = lots[bisect.bisect_right(heads, chain.head):] if chain.head not in ("", stock_chain.EMPTY_HEAD) else []
            window, stop = live[at:at + SPAN], None
            seen, _end, _left = stock_replay.walk([moves[one["number"]] for one in window], chain, behind, method=method, digits=book.digits, standard=standard)
            for step, one in enumerate(seen):
                row = by_number[one.move.ref]
                if not step and again:   # 上一段的最后一行，已经比过
                    continue
                wrong = _wrong(one, row)
                if row["doc"] not in book.ours:
                    counts[(*cell_of(book, row), "不同" if wrong else "一致")] += 1
                    if wrong:
                        bad.append((h(name, row["doc"], row["SEQNUM"], code, place, row["posopr"], *wrong), "+".join(wrong), f"{name} {code} {place} {row['doc']} {row['day']}"))
                if wrong:
                    stop = step
                    break
            if stop is None:
                if at + SPAN >= len(live):
                    break
                at, again = at + SPAN - 1, True
            else:   # 只是接不上前一行的：从它自己记的写前值再走一次，它自己的成本已经比在里面
                at, again = at + max(stop, 1), stop > 0
    return {"counts": counts, "skipped": skipped, "bad": bad}


def _as_decimal(row) -> dict:
    """``stock_recost._move`` 要的栏；坏数当 0（它遇到坏数整条链不重走）。"""
    out = dict(row, DOCDAT=row["day"], POSOPR=row["posopr"])
    for name in ("XTRNQTY", "XTRNVAL", "LOTBAL", "LOTVAL", "LUNITPR"):
        value = dec(row[name])
        out[name] = value if value.is_finite() else ZERO
    return out


def _wrong(one, row) -> list:
    """重算出来的与 Express 记的不同在哪几栏（同 ``stock_recost._same`` 的判法，逐栏列）。"""
    from companion import stock_chain, stock_recost

    out = []
    if one.move.qty < 0 and not near(abs(dec(row["XTRNVAL"])), one.cost):
        out.append("成本 " + off(abs(dec(row["XTRNVAL"])), one.cost))
    if not stock_recost._first_lot(one, _as_decimal(row)):
        if not near(dec(row["MREMBAL"]), one.before.bal):
            out.append("写前数量 " + off(dec(row["MREMBAL"]), one.before.bal))
        if not near(dec(row["MREMVAL"]), one.before.val):
            out.append("写前货值 " + off(dec(row["MREMVAL"]), one.before.val))
        head = row["MLOTNUM"].rstrip()
        if head != one.head.rstrip() and not (one.blank and head in ("", "-", stock_chain.EMPTY_HEAD)):
            out.append("批号")
    if not near(dec(row["VALCHG"]), one.change):
        out.append("差额 " + off(dec(row["VALCHG"]), one.change))
    return out


# ── 二、把一行拿掉再补 ────────────────────────────────────────────────────────

def check_insert(job) -> dict:
    from companion import account_rules, stock_chain

    folder, since, stopped = job
    book, name = Book(folder), Path(folder).name
    stopped = dt.date.fromisoformat(stopped) if stopped else dt.date.max
    account_rules.main_location = lambda *_a: book.main
    stock_chain.applies = lambda *_a: book.by_place
    stock_chain.dbf.recno = lambda one: one["number"] - 1   # 行是内存里的，不是表里读来的；这个进程只干这一件事
    held = {(row["STKCOD"].strip(), None): row for _n, row in raw(book.path, "STMAS", {"STKCOD", "TOTBAL", "MREMBAL", "MREMVAL", "MLOTNUM"})} if not book.by_place else \
        {(row["STKCOD"].strip(), row["LOCCOD"].strip()): row for _n, row in raw(book.path, "STLOC", {"STKCOD", "LOCCOD", "LOCBAL", "MREMBAL", "MREMVAL", "MLOTNUM"})}
    pool, by_code = collections.defaultdict(list), collections.defaultdict(list)
    for key, rows in book.chains.items():
        by_code[key[0]] += rows
        days, last, earliest_after = collections.Counter(row["day"] for row in rows), None, []
        low = None
        for row in reversed(rows):
            earliest_after.append(low)
            low = row["number"] if low is None else min(low, row["number"])
        earliest_after.reverse()
        for at, row in enumerate(rows):
            first, last = row["day"] != last, row["day"]
            # 当天第一行、后面还有同天的：起点就是它自己记的数，拿掉以后没有标准答案；整条链的第一行同理
            if not at or row["day"].year < since or row["day"] >= stopped or uncosted(row) or row["doc"] in book.ours or first and days[row["day"]] > 1:
                continue
            place = "最后" if at == len(rows) - 1 else "当天中间" if not first and rows[at + 1]["day"] == row["day"] else "当天最后" if not first else "单独一天"
            late = earliest_after[at] is not None and earliest_after[at] < row["number"]
            pool[(*cell_of(book, row), place, late)].append((key, row))
    pick, counts, bad, chosen = random.Random(7), collections.Counter(), [], collections.defaultdict(list)
    for cell, found in pool.items():
        for key, row in pick.sample(found, min(SAMPLE, len(found))):
            chosen[key[0]].append((cell, key, row))
    for code, found in chosen.items():   # 一件货的卡只读一次，抽到的行逐个拿掉
        whole, method = sorted(by_code[code], key=lambda one: one["number"]), book.method[code]
        both = {one["number"]: _day_row(one, book.digits) for one in whole}
        every = sorted((one["day"], one["posopr"], one["number"]) for one in whole)
        that_day = collections.defaultdict(list)
        for one in whole:
            that_day[one["day"]].append(one["number"])
        for cell, key, row in found:
            gone = row["number"]
            me = both[gone][0]
            cards = stock_chain.Cards(book.path)
            cards._moves = {code: [one for one in every if one[2] != gone]}
            cards._rows = {number: pair[0] for number, pair in both.items() if number != gone}
            cards._receipts = {code: [pair[1] for number, pair in both.items() if pair[1] and number != gone]}
            cards._days = {row["day"]: {code: [both[number][0] for number in that_day[row["day"]] if number != gone]}}
            place = held.get(key)
            if place is None:   # 这个仓在 STLOC 上没有行
                counts[(*cell[:4], "没比")] += 1
                continue
            head, marked = stock_chain.unmark(place["MLOTNUM"])
            now = stock_chain.Chain(head, dec(place["MREMBAL"]) - (me.qty if method == stock_chain.AVERAGE else 0), dec(place["MREMVAL"]), marked,
                                    held=dec(place["LOCBAL" if key[1] is not None else "TOTBAL"]) - me.qty)
            standard, day = dec(book.items[code]["STNPR"]), stock_chain.day_rows(book.path, [key], row["day"], cards=cards)
            back = stock_chain.back_rows(book.path, [key], row["day"], day, cards=cards).get(key)
            got = stock_chain.place_of(book.path, key, now, day.get(key), me.order, row["day"], back, method=method, digits=book.digits, standard=standard,
                                       adding=me.qty > 0, cards=cards)
            wrong = []
            if got is None:   # 接在链的最后，不走这条路（rows 那一份比过）；不在最后却没按它的位置算的，照此刻的链取价就是错
                if not back and not stock_chain.ahead(day.get(key), me.order):
                    counts[(*cell[:4], "接在最后")] += 1
                    continue
                got = stock_chain.fifo_cards(book.path, {key: now}, cards=cards)[key] if method == stock_chain.FIFO else (now, [])
                wrong.append("位置")
            chain, behind = got
            if me.qty < 0 and not near(stock_chain.take(chain, -me.qty, method=method, digits=book.digits, lots=behind, standard=standard)[0], abs(dec(row["XTRNVAL"]))):
                wrong.append("成本 " + off(abs(dec(row["XTRNVAL"])), stock_chain.take(chain, -me.qty, method=method, digits=book.digits, lots=behind, standard=standard)[0]))
            if row["MLOTNUM"].rstrip() != row["head"]:   # 先进先出记自己这一批的另有一套（rows 那一份比）
                wrong += [] if near(chain.bal, dec(row["MREMBAL"])) else ["写前数量 " + off(dec(row["MREMBAL"]), chain.bal)]
                wrong += [] if near(chain.val, dec(row["MREMVAL"])) else ["写前货值 " + off(dec(row["MREMVAL"]), chain.val)]
            counts[(*cell[:4], "不同" if wrong else "一致")] += 1
            if wrong:
                bad.append((h("insert", name, row["doc"], row["SEQNUM"], code, key[1], row["posopr"], *wrong), "+".join(wrong), f"{name} {code} {key[1]} {row['doc']} {row['day']}"))
    return {"counts": counts, "skipped": 0, "bad": bad}


class _Rec(dict):
    """让 ``stock_chain`` 读表的那几个函数能吃内存里的一行。"""

    __getattr__ = dict.__getitem__


def _day_row(row, digits: int):
    from companion import stock_chain

    rec = _Rec(dict(row, DOCDAT=row["day"], POSOPR=row["posopr"]))
    return stock_chain._day_row(rec, NAMES, digits, True), stock_chain._receipt(rec, NAMES, digits)


# ── 三、手录前后对照 ──────────────────────────────────────────────────────────

def _plugin(name: str):
    folder = ROOT / "scripts" / "express_regression_types"
    sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location("native_" + name, folder / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(book: Path, what: str, kind: str, doc: str, lines: list):
    """用正式入口写 / 作废这张单（开发回落：本机没有 runner）→ 回执。单号照原单：同一天按单号排，号不同次序就不同。"""
    from companion import cdx_reindex, dbf_transfer, dbf_void

    cdx_reindex.runner_available = lambda: False
    os.environ[cdx_reindex.DBF_FALLBACK_ENV] = "1"
    # 有的模块自己按名字导入了取号函数：每个都换，不然同一进程里第二张退货单拿到的是前一张的号
    importlib.import_module("companion.dbf_refund")
    for module in [one for name, one in list(sys.modules.items()) if name.startswith("companion.") and hasattr(one, "_next_docnum")]:
        module._next_docnum = lambda *_a, **_k: doc
    common = _plugin("_stock_common")
    day = lines[0]["DOCDAT"]
    be = f"{(int(day[:4]) + 543) % 100:02d}{day[4:]}"
    qty = lambda row: format(dec(row["TRNQTY"]).normalize(), "f")  # noqa: E731
    base = lambda row: {"code": row["STKCOD"].strip(), "name": "x", "unit": row["TQUCOD"].strip(), "factor": format(dec(row["TFACTOR"] or 1).normalize(), "f"),  # noqa: E731
                        "qty": qty(row), "loccod": row["LOCCOD"].strip()}
    if what == "void":
        return dbf_void.void_stock_entry({"payload_version": 8, "direction": "stock", "action": "void", "doctype": kind, "docnum": doc,
                                          "items": [{key: base(row)[key] for key in ("code", "loccod", "qty")} for row in lines]}, book, selected_dir=str(book))
    if kind in ("OU", "JU", "TK"):
        items = [{**base(row), **({"unit_cost": str(round(row["XTRNVAL"] / row["TRNQTY"], 4))} if kind != "OU" and row["TRNQTY"] > 0 else {})} for row in lines]
        payload, why = common.entry(book, kind, items)
        if payload is None:
            raise ValueError(why)
        return common.write_entry({**payload, "docdate_be": be}, book)
    if kind == "RL":
        return dbf_transfer.write_transfer({"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": be, "ref_no": "RV", "remark": "",
                                            "loccod": lines[0]["LOCCOD"].strip(), "to_loccod": lines[0]["to"], "items": [base(row) for row in lines]},
                                           book, selected_dir=str(book))
    if kind == "SR":
        return _refund(book, doc, lines, be)
    amount = lambda row: f"{abs(row['NETVAL'] if kind in ('IV', 'HS') else row['XTRNVAL']):.2f}"  # noqa: E731
    if kind in ("IV", "HS"):
        sales = _plugin("sales")
        (_day, accounts, cash, customer), _why = sales.basics(book)
        items = [{**sales.line("x", base(row)["code"], Decimal(qty(row)), amount(row), "stock_sale"), **{key: base(row)[key] for key in ("unit", "factor", "loccod")}}
                 for row in lines]
        return sales.write(sales.payload(book, kind, dt.datetime.strptime(day, "%Y%m%d").date(), accounts, cash, sales.existing(customer), items, ref="RV1"), book)
    purchase = _plugin("purchase")
    payload, why = purchase.build(book, doctype=kind)
    if payload is None:
        raise ValueError(why)
    net = sum(Decimal(amount(row)) for row in lines)
    vat = (net * Decimal("0.07")).quantize(Decimal("0.01"))
    sums = [net, vat, net + vat]
    payload.update(docdate_be=be, vat_period_be=be[:4] + "01", ref_no="RV1", base_amount=str(net), vat_amount=str(vat), total_amount=str(net + vat),
                   lines=[{**line, "amount": str(value)} for line, value in zip(payload["lines"], sums)],
                   items=[{**base(row), "unit_price": str(Decimal(amount(row)) / Decimal(qty(row))), "amount": amount(row), "item_mode": "stock_item"} for row in lines])
    return purchase.write(payload, book)


class NoSuchAction(Exception):
    """直写没有这个动作。"""


def _refund(book: Path, doc: str, lines: list, be: str):
    """退现销（直写只有退现销的入口，``dbf_refund``）：照原单退这几行。"""
    from companion import dbf_refund, dbf_sales

    refund = _plugin("refund")
    against, _seq = str(lines[0]["RDOCNUM"]).split()
    head = next((row for row in refund._rows(book, "ARTRN", ("DOCNUM", "RECTYP", "CUSCOD", "DOCDAT", "NETAMT", "VATRAT", "VATAMT", "CUSNAM"))
                 if refund._text(row["DOCNUM"]) == against), None)
    if head is None or refund._text(head["RECTYP"]) != dbf_refund.ORIGINAL_RECTYP:
        raise NoSuchAction("only a cash sale can be returned")
    masters = {refund._text(row["STKCOD"]): row for row in refund._rows(book, "STMAS", ("STKCOD", "STKDES", "STKTYP"))}
    cash, back, tax = refund._accounts(book)
    net = sum(dec(row["NETVAL"]) for row in lines)
    payload = refund._payload(book, head, against, lines[0]["STKCOD"].strip(), masters[lines[0]["STKCOD"].strip()], lines[0]["LOCCOD"].strip(),
                              net, ZERO, net, ZERO, True, cash, back, tax)
    item = payload["items"][0]
    payload["items"] = [{**item, "code": row["STKCOD"].strip(), "qty": format(dec(row["TRNQTY"]).normalize(), "f"), "loccod": row["LOCCOD"].strip(),
                         "unit": row["TQUCOD"].strip(), "factor": format(dec(row["TFACTOR"] or 1).normalize(), "f"), "amount": f"{dec(row['NETVAL']):.2f}",
                         "unit_price": str(dec(row["NETVAL"]) / dec(row["TRNQTY"]))} for row in lines]
    payload.update(docdate_be=be, ref_no="RV-" + doc, pos={**payload["pos"], "first": "RV-" + doc, "last": "RV-" + doc})
    return dbf_sales.write_sale(payload, book, allowed_sets=(book.name,), selected_dir=str(book), make_backup=False)


def _number(value):
    try:
        found = float(value)
    except (TypeError, ValueError):
        return None
    return round(found, 4) + 0.0 if math.isfinite(found) and abs(found) < 1e14 else None


def _snapshot(book: Path, accounts: set) -> dict:
    """成本相关的各栏：主档、分仓（含各期）、库存卡、存货与成本科目的凭证净额。"""
    out = {}
    shown = lambda row, names: {name: row[name].strip() if isinstance(row[name], str) and name in ("STKCOD", "MLOTNUM", "DOCDAT", "POSOPR") else _number(row[name])  # noqa: E731
                                for name in names if name in row}
    for _n, row in raw(book, "STMAS"):
        out["主档", row["STKCOD"].strip()] = shown(row, ("TOTBAL", "TOTVAL", "MREMBAL", "MREMVAL", "MLOTNUM", "UNITPR"))
    for _n, row in raw(book, "STLOC"):
        out["分仓", row["STKCOD"].strip(), row["LOCCOD"].strip()] = shown(row, [name for name in row if name in ("LOCBAL", "LOCVAL", "UNITPR", "MREMBAL", "MREMVAL", "MLOTNUM")
                                                                              or re.fullmatch(r"(QTY|VAL)\d+(NY)?", name)])
    seq = collections.Counter()
    for _n, row in raw(book, "STCRD"):
        key = ("库存卡", row["DOCNUM"].strip(), row["SEQNUM"].strip(), "盘" if row["POSOPR"] in (":", ";") else row["POSOPR"], row["LOCCOD"].strip())
        seq[key] += 1
        out[(*key, seq[key])] = shown(row, sorted(CARD - {"LOCCOD", "DOCNUM", "SEQNUM"}))
    net = collections.defaultdict(float)
    for _n, row in raw(book, "GLJNLIT"):
        if row["ACCNUM"].strip() in accounts and _number(row["AMOUNT"]):
            net[row["VOUCHER"].strip(), row["ACCNUM"].strip()] += _number(row["AMOUNT"]) * (1 if row["TRNTYP"].strip() == "0" else -1)
    out.update({("凭证", *key): {"净额": round(value, 2) + 0.0} for key, value in net.items() if abs(value) > .004})
    return out


def _differs(theirs: dict, mine: dict) -> list:
    return [name for name, value in theirs.items() if value != mine.get(name)
            and not (isinstance(value, float) and isinstance(mine.get(name), float) and abs(value - mine[name]) < .0051)]


def _lend(book: Path, pair: dict, borrow: dict) -> None:
    """老快照只存了几张表：会计期、科目表这些与成本无关的向同一家的副本借。"""
    have = {path.stem.upper() for path in book.iterdir() if path.suffix.upper() == ".DBF"}
    if not {"ISPRD", "GLACC", "ISTAB", "ARMAS", "APMAS"} <= have:
        for path in Path(borrow[pair["mode"][0]]).iterdir():
            if path.is_file() and path.stem.upper() not in have and path.suffix.upper() in (".DBF", ".CDX", ".FPT"):
                shutil.copy(path, book / path.name)


def _recalculated(after: Path, codes: set, folder: Path, pair: dict, borrow: dict) -> Path:
    """手工存那一刻的整本 → 这几件货重算结存以后的整本（抄一份再算，原件不动）。"""
    from companion import shared_write

    book = folder / "after" / after.name
    shutil.copytree(after, book, dirs_exist_ok=True)
    _lend(book, pair, borrow)
    rec, wanted = shared_write.Recorder(book), set(codes)
    for number, row in raw(book, "STCRD"):
        if row["STKCOD"].strip() in wanted:
            wanted.discard(row["STKCOD"].strip())
            rec.swap("STCRD", number, {"XTRNQTY": (row["XTRNQTY"], row["XTRNQTY"])})
    if rec.ops:
        shared_write.commit(rec)
    return book


def _typed(before: Path, lines: list) -> None:
    """盘点：重算过的「后」里，差数已经照实盘重定；录的人填的是实盘数，照「前」的结存换回当时的差数。"""
    held = {(row["STKCOD"].strip(), row["LOCCOD"].strip()): dec(row["LOCBAL"]) for _n, row in raw(before, "STLOC")}
    for _n, row in raw(before, "STCRD"):
        key = row["STKCOD"].strip(), row["LOCCOD"].strip()
        if key in held and row["DOCDAT"] > lines[0]["DOCDAT"]:
            held[key] -= dec(row["XTRNQTY"]) * (1 if row["POSOPR"] in ("0", "1", "2", "3", "8", ":", ";") else -1)
    for row in lines:
        was = dec(row["XTRNQTY"])
        now = dec(row["PHYBAL"]) - held.get((row["STKCOD"].strip(), row["LOCCOD"].strip()), ZERO)
        if now != was and dec(row["TFACTOR"] or 1) == 1:
            row["TRNQTY"], row["XTRNVAL"] = float(now), abs(row["XTRNVAL"])


def _costed_by(book: Path) -> dict:
    return {row["ACCCOD"].strip(): row["METHOD"].strip() for _n, row in raw(book, "ISACC") if row["ACCTYP"].strip() == "S"}


def check_pair(job) -> dict:
    pair, borrow = job
    logging.disable(logging.CRITICAL)
    warnings.filterwarnings("ignore")
    before, after = Path(pair["a"]), Path(pair["z"])
    doc, voiding = pair["doc"], pair["what"] == "作废"
    step = (pair["what"], doc, re.sub(r"(?<=\d)c$", "", "/".join(before.parts[-3:])))
    if any(table(before, name) is None for name in ("ISACC", "ISINFO", "ISRUN", "GLJNLIT", "STLOC", "STMAS")) or \
            any(table(after, name) is None for name in ("ISACC", "GLJNLIT", "STLOC", "STMAS")):
        return {"step": step, "result": "快照不全"}
    if _costed_by(before) != _costed_by(after):
        return {"step": step, "result": "中间换过计价方法"}
    kinds = {row["STKCOD"].strip(): row["STKTYP"].strip() for _n, row in raw(after, "STMAS", {"STKCOD", "STKTYP"})}
    rows = sorted((row for _n, row in raw(before if voiding else after, "STCRD") if row["DOCNUM"].strip() == doc and kinds.get(row["STKCOD"].strip()) == "0"),
                  key=lambda row: (row["SEQNUM"].strip().rjust(3), row["POSOPR"]))
    moves = {row["POSOPR"] for row in rows}
    kind = "RL" if moves & {"3", "4"} else "TK" if moves & {":", ";"} else "OU" if "6" in moves else "JU" if moves & {"1", "8"} and doc[:2] != "PI" else doc[:2]
    held = {row["STKCOD"].strip() for _n, row in raw(before, "STMAS", {"STKCOD"})}
    if not rows or kind not in (("OU", "JU", "TK", "RL") if voiding else ("OU", "JU", "TK", "RL", "IV", "HS", "RR", "HP", "SR")) or {row["STKCOD"].strip() for row in rows} - held:
        return {"step": step, "result": "直写没有这个动作"}
    step = (*step[:2], rows[0]["DOCDAT"], step[2])
    target = {row["SEQNUM"]: row["LOCCOD"].strip() for row in rows if row["POSOPR"] == "3"}
    lines = [dict(row, to=target.get(row["SEQNUM"])) for row in rows if kind != "RL" or row["POSOPR"] == "4"]
    if kind == "TK" and not voiding and pair.get("recosted"):
        _typed(before, lines)
    accounts = {value.strip() for _n, row in raw(after, "ISACC") if row["ACCTYP"].strip() == "S" for name, value in row.items() if name.startswith("ACCNUM") and value.strip()}
    with tempfile.TemporaryDirectory(prefix="native-cost-") as folder:
        book = Path(folder) / before.name
        if sys.platform != "darwin" or subprocess.run(["cp", "-cR", str(before), str(book)], capture_output=True).returncode:
            shutil.copytree(before, book, dirs_exist_ok=True)   # macOS 上用写时复制，一份账套几乎不花时间
        _lend(book, pair, borrow)
        from companion import express_repair

        express_repair.PENDING_FILE = Path(folder) / "pending"
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                done = _write(book, "void" if voiding else "write", kind, doc, lines)
        except NoSuchAction:
            return {"step": step, "result": "直写没有这个动作"}
        except Exception as error:  # noqa: BLE001 — 写不成也是一条结果
            return {"step": step, "result": "没写成", "why": repr(error)[:200]}
        if not done.ok:
            return {"step": step, "result": "没写成", "why": f"{done.error_code} {str(done.error)[:200]}"}
        mine = _snapshot(book, accounts)
        codes = {row["STKCOD"].strip() for row in rows}
        theirs = _snapshot(after if pair.get("recosted") else _recalculated(after, codes, Path(folder), pair, borrow), accounts)
        told = bool((done.notes or {}).get("cost_not_recalculated"))
    if done.docnum and done.docnum != doc:
        mine = {tuple(doc if part == done.docnum else part for part in key): {name: value.replace(f"{done.docnum:<12}", f"{doc:<12}") if isinstance(value, str) else value
                                                                               for name, value in row.items()} for key, row in mine.items()}
    wrong = []
    for key in sorted(set(theirs) | set(mine), key=str):
        his, my = theirs.get(key), mine.get(key)
        if his == my or key[0] in ("主档", "分仓") and key[1] not in codes:
            continue
        if key[0] == "凭证" and key[1] == doc and kind in ("IV", "HS", "RR", "HP", "SR"):
            continue   # 票面的税、往来科目不照原单给，单头那张凭证不比；成本在库存卡上比
        if key[0] == "库存卡" and key[1] == doc and kinds.get((his or my)["STKCOD"]) != "0":
            continue
        if his is None or my is None:
            if key[0] != "分仓" or any((his or my).values()):
                wrong.append((key, "Express 没有" if his is None else "我们没有"))
            continue
        names = [name for name in _differs(his, my) if not (key[0] == "库存卡" and key[1] == doc and kind in ("IV", "HS") and name == "LUNITPR")]
        if names:
            wrong.append((key, {name: (his[name], my.get(name)) for name in names}))
    return {"step": step, "lines": [(row["STKCOD"].strip(), row["LOCCOD"].strip(), row["XTRNQTY"]) for row in rows if row["POSOPR"] not in (":", ";")],
            "result": "不同" if wrong else "一致", "why": wrong, "told": told, "cell": ("作废" if voiding else "写", "+".join(sorted({KIND.get(move, move) for move in moves})))}


def check_pairs(steps_of) -> dict:
    """同一步常有两份「后」：手工存完的，和重算结存之后的（清单里标 recosted）。准绳是重算后的整本：有重算后的就只认它，没有才认手工存的。"""
    steps_of, steps = list(steps_of), collections.defaultdict(list)
    for got in steps_of:
        if got["result"] in ("一致", "不同", "没写成"):
            steps[got["step"], str(got.get("lines"))].append(got)   # 同一个起点、同一天、同一个单号录过不同数量的是两步，不能拿一步的对掩掉另一步的错
    left = collections.Counter(got["result"] for got in steps_of if got["result"] not in ("一致", "不同", "没写成"))
    if left:
        print("    没进统计的手录：" + "，".join(f"{why} {number} 对" for why, number in sorted(left.items())))
    judged = sum(any(got.get("recosted") for got in found) for found in steps.values())
    print(f"    {len(steps)} 步里 {judged} 步有重算结存后的快照，只认那一份；其余认手工存的")
    counts, bad = collections.Counter(), []
    for (step, _lines), found in steps.items():
        found = [got for got in found if got.get("recosted")] or found
        same = any(got["result"] == "一致" for got in found)
        counts[(*next((got["cell"] for got in found if "cell" in got), ("写不成", "")), "一致" if same else "不同")] += 1
        if not same:
            bad.append((h("pair", *step, found[-1].get("why")), found[0]["result"], f"{step} {found[-1].get('why')}"[:700], all(got.get("told") for got in found)))
    return {"counts": counts, "skipped": 0, "bad": bad}


# ── 汇总 ──────────────────────────────────────────────────────────────────────

def tree(ref: str = "HEAD") -> str:
    return subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), "rev-parse", f"{ref}:companion/src"], capture_output=True, text=True, check=True).stdout.strip()


def dirty() -> bool:
    return bool(subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), "status", "--porcelain", "--", "companion/src", *RULES], capture_output=True, text=True, check=True).stdout.strip())


RULES = ("scripts/express-native-cost.py", "companion/native_cost_known.json")


def rules(ref: str = "HEAD") -> str:
    """对照脚本与例外清单的版本：改了它们，旧结果同样不算数。"""
    return " ".join(subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), "rev-parse", f"{ref}:{path}"], capture_output=True, text=True).stdout.strip()[:12] for path in RULES)


def run(args) -> int:
    corpus = json.loads(Path(args.corpus).expanduser().read_text(encoding="utf-8"))
    salted(corpus["salt"])
    source, ruled, clean = tree(), rules(), not dirty()   # 开跑时的：跑到一半换了提交，结果不能记到新的头上
    corpus["borrow"] = {key: str(Path(value).expanduser()) for key, value in corpus["borrow"].items()}
    jobs = [(str(Path(folder).expanduser()), since, stopped) for folder, since, stopped in corpus["books"]]
    met: set = set()
    listed, wanted, results, red = known(), args.only.split(","), {}, 0
    pairs = json.loads(Path(corpus["pairs"]).expanduser().read_text(encoding="utf-8")) if "pairs" in wanted else []
    # 三份同时跑，各用各的进程：抽样那份会换掉几个读表的函数，不能和别的混在一个进程里
    ready = {"initializer": salted, "initargs": (SALT,)}
    with ProcessPoolExecutor(2, **ready) as rows, ProcessPoolExecutor(2, **ready) as inserts, ProcessPoolExecutor(max(args.workers - 4, 1), **ready) as writes:
        going = {"rows": rows.map(check_rows, jobs) if "rows" in wanted else (), "insert": inserts.map(check_insert, jobs) if "insert" in wanted else (),
                 "pairs": (dict(got, recosted=pair.get("recosted", False)) for pair, got in zip(pairs, writes.map(check_pair, [(pair, corpus["borrow"]) for pair in pairs])))}
        for part in LEAST:
            if part not in wanted:
                continue
            found = [check_pairs(going["pairs"])] if part == "pairs" else list(going[part])
            counts = sum((one["counts"] for one in found), collections.Counter())
            bad = [row for one in found for row in one["bad"]]
            new = [row for row in bad if row[0] not in listed]
            met |= {row[0] for row in bad}
            same = sum(number for cell, number in counts.items() if cell[-1] == "一致")
            reasons = collections.Counter(listed[row[0]] for row in bad if row[0] in listed)
            enough = same >= LEAST[part]
            red += len(new) + (not enough)
            results[part] = {"same": same, "known": dict(sorted(reasons.items())), "unexplained": len(new), "not_costed_by_express": sum(one["skipped"] for one in found),
                             "cells": {"|".join(cell[:-1]): number for cell, number in sorted(counts.items()) if cell[-1] == "一致"}}
            other = collections.Counter({label: sum(number for cell, number in counts.items() if cell[-1] == label) for label in ("接在最后", "没比")})
            print(f"{part}：一致 {same:,}，{'接在链尾、归逐行那份比的 ' + format(other['接在最后'], ',') + '，没比 ' + format(other['没比'], ',') + '，' if part == 'insert' else ''}已登记的例外 {sum(reasons.values())} {dict(reasons)}，没有解释的 {len(new)}，Express 自己没算过不比的 {results[part]['not_costed_by_express']:,}"
                  + ("" if enough else f"  ← 少于 {LEAST[part]:,}，语料不全，不算跑过"))
            for one in new if args.detail else []:
                print("   ", *one)
            if new and not args.detail:
                print("    明细用 --detail 列（只给本机看）：", " ".join(sorted({f"{row[1]}" for row in new}))[:300])
    gone = sorted(set(listed) - met)
    if gone and set(wanted) == set(LEAST):
        print(f"例外清单里 {len(gone)} 条这次没有出现，已经对上了，要从清单里删掉：", " ".join(gone))
        red += len(gone)
    if red:
        print("NATIVE COST: FAIL")
        return 1
    if set(wanted) == set(LEAST) and clean and not dirty() and (source, ruled) == (tree(), rules()):
        RESULTS.write_text(json.dumps({"tree": source, "rules": ruled, "day": dt.date.today().isoformat(), "parts": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"结果写进 {RESULTS.relative_to(ROOT)}（源码树 {source[:12]}）")
    else:
        print("只跑了一部分，或源码、脚本、例外清单有没提交的改动：不写结果")
    print("NATIVE COST: PASS")
    return 0


def verdict(text: str | None, source: str, ruled: str) -> tuple:
    """登记的结果算不算数 → (过没过, 说明)。预检与发版工作流共用。"""
    try:
        got = json.loads(text or "")
        parts = got["parts"]
        short = [part for part, least in LEAST.items() if parts[part]["same"] < least or parts[part]["unexplained"]]
    except (ValueError, KeyError, TypeError):
        return False, "没有跑过，或结果文件写得不对"
    if got.get("tree") != source:
        return False, f"结果是源码树 {str(got.get('tree'))[:12]} 的，不是这个提交的 {source[:12]}"
    if got.get("rules") != ruled:
        return False, "对照脚本或例外清单在跑过之后改了，要重跑"
    if short:
        return False, "没过或语料不全：" + "、".join(short)
    return True, f"{got['day']} 逐行 {parts['rows']['same']:,}、补插 {parts['insert']['same']:,}、手录 {parts['pairs']['same']} 步一致，例外都登记了原因"


def check(args) -> int:
    shown = subprocess.run(["git", "-c", "core.quotepath=off", "-C", str(ROOT), "show", f"{args.ref}:companion/native_cost_results.json"], capture_output=True, encoding="utf-8").stdout
    passed, note = verdict(shown, tree(args.ref), rules(args.ref))
    print(("NATIVE COST: PASS " if passed else "NATIVE COST: FAIL ") + note)
    return 0 if passed else 1


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):   # GitHub 的 Windows 机器默认不是 utf-8，中文会打不出来
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run")
    runner.add_argument("--corpus", required=True)
    runner.add_argument("--only", default="rows,insert,pairs")
    runner.add_argument("--detail", action="store_true")
    runner.add_argument("--workers", type=int, default=8)
    checker = commands.add_parser("check")
    checker.add_argument("--ref", default="HEAD")
    args = parser.parse_args(argv)
    return run(args) if args.command == "run" else check(args)


if __name__ == "__main__":
    sys.exit(main())
