# -*- coding: utf-8 -*-
"""一件货整件重算（纯函数，不读写文件）：照 Express「重算结存」（4 → 7 → 4）从年初把这件货所有仓的行走一遍，给出每一行应有的栏、各仓与主档停在哪里。

准绳是 Express 重算以后的整本（12-30 用户定）。规则逐条来自真写入程序写成、再由 Express 重算的场景（1230/cost-fix-3/scene），不推：

- 起点：平均成本 = 年初结存与货值（分仓 STLOC.BEGBAL / BEGVAL，不分仓 STMAS.OPNBAL / OPNVAL）；先进先出 = 库存卡里留着的旧年进货行，LOTBAL / LOTVAL 就是剩下的。
- 盘点：差数 = 实盘 − 排到它时这个仓的结存；盘盈一律按盘点当天及以前这个仓最近一次进货或调增的单价（旧年留下的也算，按包装单位记的、整批退掉的不算；没有这种行的仓按标准成本，再没有按主档的最近进价），单价填过别的也不留。
  同一天同一仓盘了两次，只留后一张的行。
- 不分仓：调拨不动成本链，两行都记写前的整条链、没有金额。
- 客户退货的货值跟原销货的单价走；同一天的退货排在销货前面，两边互相依赖，走到不再变为止。先进先出、卖超的销货取的正是它自己后来退回的那一批时也这样算；
  Express 这时报「3677 退货的成本要自己填」，数留着原样（同我们的），只把 FLAG 改成 4 或 1，两次不一样——标记不跟。
- 调入的货值 = 同一张单调出的成本。
- 单价栏：结存不是 0 时是货值 / 结存（取正），是 0 就是 0。
"""
from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from . import price_digits, stock_chain, stock_replay
from .stock_chain import AVERAGE, FIFO, Chain, Lot

ZERO, _CENT = Decimal(0), Decimal("0.01")
PURCHASE, MAKE, RETURN, IN, OUT, ISSUE, GIVE_BACK, LESS, SALE, GAIN, LOSS = "0", "1", "2", "3", "4", "6", "7", "8", "9", ":", ";"
SIGNED = (MAKE, LESS, GAIN, LOSS)   # 数量自带正负
BY_COST, BY_SALE, NO_SALE, MANUAL = "1", "2", "3", "4"   # 退货行的取价法（FLAG）：按当时的成本、跟原销货的单价、原销货已经不在卡上、人自己填的（平均成本不动它；先进先出找得到原销货的照样跟）
AVERAGE_PRICE, LAST_PRICE, STANDARD = "AVGPR", "LPURPR", "STNPR"   # 退货行、盘盈行的来源（RDOCNUM）：按均价、主档的最近进价、标准成本
ROUNDS, STEPS = 80, 300_000   # 至少走这么多轮；行少的货走到这么多行次为止（卖超的销货由它自己的退货来补，每轮只缩一点，要几百轮才到底）
TIRED = 40   # 走了这么多轮还在两个数之间来回换（差一位尾数，Express 每点一次重算也换一次）：停在账上记着的那一个；还在往一边走的照走


@dataclass
class Row:
    """库存卡上的一行。``raw``：原样的栏（DOCDAT 是日期）。"""

    number: int
    raw: Dict[str, Any]

    def text(self, name: str) -> str:
        return str(self.raw.get(name) or "").strip()

    def num(self, name: str) -> Decimal:
        value = stock_chain._dec(self.raw.get(name))
        return value if value.is_finite() else ZERO


@dataclass
class Item:
    """一件货要走的全部东西。``since``：会计年度第一天；``openings``：仓 → 年初（结存, 货值）；``opening``：主档的年初。"""

    method: str
    digits: int
    by_place: bool
    main: str
    since: Any
    rows: List[Row]
    openings: Dict[str, Tuple[Decimal, Decimal]] = field(default_factory=dict)
    opening: Tuple[Decimal, Decimal] = (ZERO, ZERO)
    standard: Decimal = ZERO
    unit: str = ""   # 库存单位码（STMAS.QUCOD）
    last_price: Decimal = ZERO   # 主档的最近进价（STMAS.LPURPR / LPURFAC），每个库存单位，不舍
    last_factor: Decimal = Decimal(1)   # 那个进价的单位换算率（STMAS.LPURFAC）
    turn: Any = None   # 下一会计年度第一天：那以后的行取前一年度的价，来源记单号 + LY
    given: Dict[int, Decimal] = field(default_factory=dict)   # 行号 → 人给这一行填的单位成本（没有成本基础的销货）


@dataclass
class Whole:
    """走完的样子。"""

    rows: Dict[int, Dict[str, Any]]                 # 行号 → 该改成什么（只有不同的栏）
    dropped: List[int]                              # 同一天盘了两次、前一张的行
    chains: Dict[Optional[str], Chain]              # 仓（不分仓是 None）→ 走完的链
    held: Dict[str, Decimal]                        # 仓 → 结存
    worth: Dict[Optional[str], Decimal]             # 仓（不分仓是 None）→ 货值
    worths: Dict[int, Decimal]                      # 行号 → 这一行给存货货值加多少（带正负，含补回负结存的差额）
    shown: Optional[str] = None                     # 主档的批次三栏抄哪个仓


def _q2(value: Decimal) -> Decimal:
    return stock_chain._q2(value)


@dataclass
class _Now:
    """走的时候这一行此刻的样子。"""

    row: Row
    place: str
    kind: str
    qty: Decimal            # 带正负（库存单位）
    value: Decimal = ZERO   # 增加行的货值
    price: Decimal = ZERO
    source: Optional[str] = None
    flag: Optional[str] = None   # 退货：来源那张销货已经不在卡上、单价又没变的，取价法改记 3（:data:`NO_SALE`）
    found: str = ""   # 盘盈：这次取价找到的来源（写不写进那一栏另说）
    latest: Optional[Decimal] = None   # 盘点：排到它时最近一次进货或调增的单价，没有就是主档的最近进价
    follows: bool = False   # 退货：成本跟着原销货
    off_lot: Optional[Tuple[Decimal, Decimal]] = None   # 先进先出退供应商：从原来那一批里扣掉的（数量, 货值）；进货行记被退掉的，退的那行记自己退的
    seen: Optional[stock_replay.Seen] = None
    last: Optional[Tuple[Decimal, Decimal]] = None   # 上一轮的货值与单价
    held: bool = False   # 退货：在两个数之间来回换，已经停住（:data:`TIRED`）
    ran: Decimal = ZERO   # 排到它以前，这条链最后一次有价时的单价（平均成本：有货时的均价；先进先出：不是它自己的那一批的）

    @property
    def head(self) -> str:
        return stock_chain.lot_id(self.row.raw["DOCDAT"], self.kind, self.row.raw.get("DOCNUM") or "", self.row.raw.get("SEQNUM") or "")

    @property
    def priced(self) -> bool:
        """盘盈、退货取最近进价时认不认这一行：进货或调增、没有整批退掉。"""
        return self.kind in PRICED and self.qty > 0 and not self.returned

    @property
    def factor(self) -> Decimal:
        """这一行单位的换算率：取价只认换算率相同的（12-31 云端：退货按包退的认按包进的，盘点是单件的不认；单位码不同不要紧）。盘点一律单件。"""
        return Decimal(1) if self.kind in (GAIN, LOSS) else self.row.num("TFACTOR") or Decimal(1)

    @property
    def returned(self) -> bool:
        """先进先出：整批退给供应商的进货。批还占着位置（0 个），取价不看它。"""
        return self.kind == PURCHASE and self.off_lot is not None and self.off_lot[0] >= self.qty

    @property
    def line(self) -> Tuple[str, str]:
        return self.row.text("DOCNUM"), self.row.text("SEQNUM")

    @property
    def cost(self) -> Decimal:
        if self.off_lot and self.kind == GIVE_BACK:
            return self.value
        return self.seen.cost if self.seen is not None else abs(self.row.num("XTRNVAL"))


def _start(item: Item, row: Row) -> _Now:
    kind, qty = row.text("POSOPR"), row.num("XTRNQTY")
    signed = qty if kind in SIGNED else qty if kind in stock_chain.RECEIPT_POSOPR else -qty
    if kind == GAIN and signed < 0:   # 1.12.79 及以前的 CC 把盘亏也记成盘盈的行型
        kind = LOSS
    now = _Now(row, row.text("LOCCOD") or item.main, kind, signed, source=None)
    if signed > 0:
        now.value = abs(row.num("XTRNVAL"))
        now.price = stock_chain.lot_price(now.value, signed, item.digits)
        if item.method == FIFO and row.num("LOTBAL") == signed:
            now.value, now.price = row.num("LOTVAL"), row.num("LUNITPR") or now.price
    elif not signed and kind not in stock_chain.RECEIPT_POSOPR:
        now.value = abs(row.num("XTRNVAL"))
    return now


PRICED = (PURCHASE, MAKE)   # 盘盈照这两种行的单价：分仓计价看这个仓最近的一行，不分仓看所有仓最近的一行


class _Receipts:
    """取价看的进货与调增行（:attr:`_Now.priced`），按仓、按换算率、按批号排好：找排在某一行之前的最近一行。"""

    def __init__(self, item: Item, rows: List[_Now]):
        self.by_place, self.found = item.by_place, {}
        for head, at, one in sorted((one.head, at, one) for at, one in enumerate(rows) if one.priced):
            heads, ones = self.found.setdefault((one.place if item.by_place else None, one.factor), ([], []))
            heads.append(head)
            ones.append(one)

    def before(self, one: _Now, worth: bool = False) -> Optional[_Now]:
        """``worth``：只要有价的。"""
        heads, ones = self.found.get((one.place if self.by_place else None, one.factor), ([], []))
        at = bisect_left(heads, one.head)
        while at and worth and ones[at - 1].price <= 0:
            at -= 1
        return ones[at - 1] if at else None


def _count(item: Item, rows: List[_Now], bought: _Receipts) -> Tuple[List[_Now], List[int]]:
    """各仓按次序数一遍，盘点的差数按实盘重定 → (各行, 拿掉的行号)。"""
    dropped: List[int] = []
    last: Dict[Tuple[Any, str], _Now] = {}
    for one in rows:
        if one.kind in (GAIN, LOSS):
            key = (one.row.raw["DOCDAT"], one.place)
            other = last.get(key)
            if other is not None and other is not one:   # 一张单里同一仓写了两行也一样
                first, second = sorted((other, one), key=lambda x: (x.line[0], x.line[1].rjust(3)))
                dropped.append(first.row.number)
                one = second
            last[key] = one
    rows = [one for one in rows if one.row.number not in dropped]
    for place in {one.place for one in rows}:
        held = was = item.openings.get(place, (ZERO, ZERO))[0]   # was：照账上原来的差数数，排到这一行时有多少
        for one in sorted((one for one in rows if one.place == place), key=lambda x: (x.row.raw["DOCDAT"], x.kind in (GAIN, LOSS), x.head)):
            recorded = one.qty
            # 实盘数记着 0、差数却是正的，而那时仓里并不欠：是没记实盘数（盘盈盘不出 0），差数不动
            if one.kind in (GAIN, LOSS) and one.row.raw.get("PHYBAL") is not None and not (recorded > 0 and was >= 0 and not one.row.num("PHYBAL")):
                one.qty = one.row.num("PHYBAL") - held
                one.kind = GAIN if one.qty >= 0 else LOSS
                last = bought.before(one)
                one.latest = price_digits.rounded(last.value / last.qty, item.digits) if last else item.standard or item.last_price or None
                if one.kind == GAIN:
                    price, source = (one.latest, _source(item, last, one)) if last else \
                        (item.standard, STANDARD) if item.standard else (item.last_price, LAST_PRICE if item.last_price > 0 else "")
                    one.found = source
                    # 不分仓：单价没变的、先进先出差数变成 0 的，来源那一栏不动
                    if item.by_place or (_differ(price, one.row.num("XUNITPR")) or _differ(one.qty, recorded)) and (one.qty or item.method != FIFO or not one.row.text("RDOCNUM")):
                        one.source = source
                    one.price = price
                    one.value = _q2(one.qty * one.price)
            held += one.qty
            was += recorded
    return rows, dropped


def recalculate(item: Item) -> Whole:
    old = [row for row in item.rows if row.raw["DOCDAT"] < item.since]
    rows = [_start(item, row) for row in item.rows if row.raw["DOCDAT"] >= item.since]
    if item.method == FIFO:
        _back_to_supplier(rows)
    kept = [_start(item, row) for row in old if row.text("POSOPR") in PRICED]   # 旧年留下的进货、调增行：先进先出的年初，取价也看它们
    bought = _Receipts(item, [*kept, *rows])
    rows, dropped = _count(item, rows, bought)
    by_line = {(one.line, one.kind): one for one in [*(_start(item, row) for row in old if row.text("POSOPR") == SALE), *rows]}   # 往年的销货只给退货认来源，成本是定的
    on_card = {one.line for one in [*(_start(item, row) for row in old), *rows]}
    slots = sorted({one.place for one in rows} | set(item.openings) | {row.text("LOCCOD") or item.main for row in old}) if item.by_place else [None]
    ends: Dict[Optional[str], Chain] = {}
    lots0: Dict[Optional[str], List[Lot]] = {slot: [] for slot in slots}
    if item.method == FIFO:
        for row in old:
            if row.text("POSOPR") in stock_chain.RECEIPT_POSOPR and row.num("LOTBAL") > 0:
                slot = (row.text("LOCCOD") or item.main) if item.by_place else None
                lots0[slot].append(Lot(stock_chain.lot_id(row.raw["DOCDAT"], row.text("POSOPR"), row.raw["DOCNUM"], row.raw["SEQNUM"]), row.num("LOTBAL"),
                                       row.num("LOTVAL"), row.num("LUNITPR")))
        for slot in slots:
            lots0[slot].sort()
    been = set()
    for _round in range(max(ROUNDS, STEPS // max(len(rows), 1))):
        for slot in slots:
            mine = [one for one in rows if slot is None or one.place == slot]
            chain, waiting = _opening(item, slot), lots0[slot]
            if waiting:   # 先进先出：旧年留下的头一批就是当前批
                chain, waiting = Chain(waiting[0].head, waiting[0].qty, waiting[0].value, price=waiting[0].price), waiting[1:]
            moves = [_move(item, one) for one in mine]
            if not mine:   # 这个仓今年没有行：平均成本的链空着
                ends[slot] = chain if item.method == FIFO else Chain("", ZERO, ZERO)
                continue
            seen, ends[slot], _left = stock_replay.walk(moves, chain, waiting, method=item.method, digits=item.digits, standard=item.standard)
            ran, lots_seen = ZERO, [("", ZERO), ("", ZERO)]   # 先进先出：最近两个有价的当前批
            for step in seen:
                step.move.ref.seen = step
                step.move.ref.ran = ran if item.method != FIFO else next(price for head, price in [*lots_seen, ("", ZERO)] if head != step.move.head)
                if item.method == FIFO:
                    if step.before.price and step.before.head != lots_seen[0][0]:
                        lots_seen = [(step.before.head, step.before.price), lots_seen[0]]
                elif step.before.bal and step.before.val:
                    ran = stock_chain.lot_price(abs(step.before.val), abs(step.before.bal), item.digits)
            if slot is None and item.method != FIFO and not ends[slot].head:   # 不分仓、今年只有调拨：主档的批号是 B/F
                ends[slot] = replace(ends[slot], head=stock_chain.EMPTY_HEAD)
        if not _settle(item, rows, by_line, on_card, bought, _round >= TIRED):
            break
        if _round >= ROUNDS:   # 还没停的：回到走过的样子就是在绕圈，不用走满
            now = tuple((one.value, one.price) for one in rows if one.kind in (IN, RETURN))
            if now in been:
                raise ValueError("the item goes round in a circle")
            been.add(now)
    else:
        raise ValueError("the item does not settle")
    out = Whole({}, dropped, ends, {}, {}, {})
    for one in rows:
        out.rows[one.row.number] = _fields(item, one)
        out.worths[one.row.number] = _worth(item, one)
    for place in {one.place for one in rows} | set(item.openings):
        out.held[place] = item.openings.get(place, (ZERO, ZERO))[0] + sum((one.qty for one in rows if one.place == place), ZERO)
    for slot in slots:
        # 总货值从各仓的年初货值加起来（不分仓计价也是；平常它等于主档的 OPNVAL）
        opening = sum((value for _qty, value in item.openings.values()), ZERO) if slot is None else item.openings.get(slot, (ZERO, ZERO))[1]
        out.worth[slot] = opening + sum((_worth(item, one) for one in rows if slot is None or one.place == slot), ZERO)
    if item.by_place:   # 逐仓算，主档留着最后算的那个仓（真账：今年没有行、还留着旧年批的仓也算）；一个都没有的，主档不动
        out.shown = max({one.place for one in rows} | {slot for slot in slots if lots0[slot]}, default=None)
    return out


def _move(item: Item, one: _Now) -> stock_replay.Move:
    """这一行在链上动多少。不分仓的调拨、先进先出从原批扣的退供应商不动链，只记写前的样子；被退掉一部分的进货批只剩下没退的。"""
    if not item.by_place and one.kind in (IN, OUT) or one.off_lot and one.kind == GIVE_BACK:
        return stock_replay.Move(one.head, ZERO, ZERO, ZERO, one)
    if one.off_lot:
        return stock_replay.Move(one.head, one.qty - one.off_lot[0], one.value - one.off_lot[1], one.price, one)
    change = _q2(one.row.num("VALCHG")) if item.method != FIFO and one.qty > 0 else ZERO
    return stock_replay.Move(one.head, one.qty, one.value, _lot_price(item, one), one, change or None, item.given.get(one.row.number))


def _lot_price(item: Item, one: _Now) -> Decimal:
    """这一批后来取价用的单价：盘盈按主档进价取价时单价不舍，成批以后是货值 / 数量舍到位数（12-31 云端 11-70）；别的来源的单价本来就是舍过的，照它。"""
    return stock_chain.lot_price(one.value, one.qty, item.digits) if one.kind == GAIN and one.qty > 0 and one.found == LAST_PRICE else one.price


def _differ(one: Decimal, other: Decimal) -> bool:
    return abs(one - other) > Decimal("0.00001")


def _back_to_supplier(rows: List[_Now]) -> None:
    """先进先出：退供应商指着今年的一行进货的（RDOCNUM 记「进货单号 + 行号」），从那一批里直接扣，不出当前批（12-30 云端实测）。没指着、指着往年的照出库走。"""
    bought = {one.line: one for one in rows if one.kind == PURCHASE and one.qty > 0}
    for one in rows:
        parts = str(one.row.raw.get("RDOCNUM") or "")
        lot = bought.get((parts[:12].strip(), parts[12:].strip())) if one.kind == GIVE_BACK and one.qty < 0 else None
        if lot is None or lot.place != one.place:
            continue
        taken = lot.off_lot or (ZERO, ZERO)
        value = min(_q2(-one.qty * lot.price), lot.value - taken[1])
        if taken[0] - one.qty > lot.qty:
            continue
        lot.off_lot = taken[0] - one.qty, taken[1] + value
        one.off_lot, one.value, one.price = (-one.qty, value), value, lot.price


def _opening(item: Item, slot: Optional[str]) -> Chain:
    if item.method == FIFO:
        return Chain("", ZERO, ZERO)
    bal, val = item.opening if slot is None else item.openings.get(slot, (ZERO, ZERO))
    return Chain(stock_chain.EMPTY_HEAD if bal or val else "", bal, val)   # 年初就欠的，第一行记 B/F，不带「负」标记


def _worth(item: Item, one: _Now) -> Decimal:
    if not item.by_place and one.kind in (IN, OUT):
        return ZERO
    return (one.value if one.qty > 0 else -one.cost) + (one.seen.change if one.seen else ZERO)


def _settle(item: Item, rows: List[_Now], by_line, on_card: set, bought: _Receipts, tired: bool = False) -> bool:
    """调入跟调出、退货跟原销货：货值变了就再走一轮。"""
    again = False
    for one in rows:
        if one.kind == IN and item.by_place:
            value = by_line[one.line, OUT].cost if (one.line, OUT) in by_line else one.value
            price = stock_chain.lot_price(value, one.qty, item.digits)
        elif one.kind == RETURN:
            sale = _sale_of(one, by_line)
            if one.row.text("FLAG") == MANUAL and (item.method != FIFO or sale is None):
                continue
            if sale is not None:
                price, one.follows = price_digits.rounded(sale.cost / -sale.qty, item.digits), True
            else:
                flag, named = one.row.text("FLAG"), one.row.text("RDOCNUM")
                if flag == NO_SALE:   # 原销货已经不在卡上的：一栏都不动
                    continue
                # 跟销货、那张销货却不在卡上：单价不动，取价法改记 3。挂着 AVGPR 的除外：那是 1.12.80 及以前的 CC 写跨年退货时记错的，原生记 1
                if flag == BY_SALE and named not in ("", AVERAGE_PRICE) and not _on_card(one, on_card):
                    one.flag = NO_SALE
                    continue
                if named == STANDARD or item.method == FIFO and "LY*" in str(one.row.raw.get("RDOCNUM") or ""):   # 当初照标准成本记的、年结以后的往年来源：留着
                    continue
                price, one.source = _price_then(item, one, bought)
                if one.source and abs(price - one.row.num("XUNITPR")) <= Decimal("0.0051"):   # 差一位尾数的不改
                    price = one.row.num("XUNITPR")
                    if one.value == abs(one.row.num("XTRNVAL")):
                        continue
            value = _q2(price * one.qty) if sale is None or one.qty != -sale.qty else sale.cost   # 整张退回：就是原销货的成本，不经单价
        else:
            continue
        near = abs(price - one.price) <= Decimal(1).scaleb(-item.digits)
        if one.held and not (near and abs(value - one.value) <= one.qty * Decimal(1).scaleb(-item.digits) + _CENT):
            one.held = False   # 停住以后原销货又变了（不只差尾数）：接着跟
        if tired and one.kind == RETURN and (one.held or (value, price) == one.last and near):
            if not one.held and value == abs(one.row.num("XTRNVAL")):   # 两个数里有一个就是账上记着的：停在它上，再算一遍也不动
                one.value, one.price, again = value, price, True
            one.held = True
            continue
        if value != one.value or price != one.price:
            one.last = one.value, one.price
            one.value, one.price, again = value, price, True
    return again


def _sale_of(one: _Now, by_line) -> Optional[_Now]:
    """这张退货退的是哪一行销货（RDOCNUM 记「原单号 + 原行号」），库存卡上还在的往年的行也算；找不到回 None。"""
    parts = str(one.row.raw.get("RDOCNUM") or "")
    sale = by_line.get(((parts[:12].strip(), parts[12:].strip()), SALE))
    return sale if sale is not None and sale.qty else None


def _price_then(item: Item, one: _Now, bought: _Receipts) -> Tuple[Decimal, str]:
    """按成本取价的退货（取价法 1 或空着；说是跟销货、来源却空着或指着进货行）→（单价, 来源该记什么）。12-31 云端，取价法 × 来源 × 每一级退路逐格录过。

    平均成本：排到它时链上的货值 / 数量，欠着货时也这样除、取正（真账两千多行）→ 上一次有价时的均价 → 最近一次进货或调增 → 标准成本 → 主档的最近进价。
    先进先出：最近一次有价的进货或调增（旧年留下的也算）→ 标准成本 → 当前批（前面卖超的先取走的就是它自己这一批时，是它原来记着的单价）→ 主档的最近进价。
    按包退的只认同样包装的主档进价，按单件退的都认。什么都没有：0、来源空着。"""
    before = one.seen.before
    if item.method != FIFO:
        if before.bal and before.val:
            return stock_chain.lot_price(abs(before.val), abs(before.bal), item.digits), AVERAGE_PRICE
        if one.ran:
            return one.ran, AVERAGE_PRICE
    last = bought.before(one, worth=True)
    if last is not None:
        return last.price, _source(item, last, one)
    if item.standard > 0:
        return item.standard, STANDARD
    price = one.row.num("XUNITPR") or one.ran if before.head == one.head else before.price
    if item.method == FIFO and price > 0:
        return price, AVERAGE_PRICE
    if item.last_price > 0 and one.factor in (Decimal(1), item.last_factor):
        return price_digits.rounded(item.last_price, item.digits), AVERAGE_PRICE if item.method == FIFO and before.head == one.head else LAST_PRICE
    return ZERO, ""


def _on_card(one: _Now, on_card: set) -> bool:
    """来源指着的那一行还在库存卡上（年结以后只留还有剩的进货批；上一年度的记 LY）。"""
    parts = str(one.row.raw.get("RDOCNUM") or "")
    return parts[12:].strip().startswith("LY") or (parts[:12].strip(), parts[12:].strip()) in on_card


def _source(item: Item, one: _Now, by: _Now) -> str:
    if item.turn is not None and one.row.raw["DOCDAT"] < item.turn <= by.row.raw["DOCDAT"]:
        return f"{one.row.text('DOCNUM'):<12}LY "
    return f"{one.row.text('DOCNUM'):<12}{str(one.row.raw.get('SEQNUM') or '').ljust(3)[:3]}"


def _fields(item: Item, one: _Now) -> Dict[str, Any]:
    """这一行该是什么（只列成本相关的栏）。"""
    row, seen, digits = one.row, one.seen, item.digits
    left = one.off_lot if one.kind == PURCHASE else None
    out: Dict[str, Any] = {"POSOPR": one.kind, "MREMBAL": seen.before.bal, "MREMVAL": seen.before.val, "MLOTNUM": seen.head, "VALCHG": -left[1] if left else seen.change}
    if item.method == FIFO and one.kind == PURCHASE:   # 被退掉几个（同 VALCHG，记负数）
        out["BALCHG"] = -left[0] if left else ZERO
    if not item.by_place and one.kind in (IN, OUT):
        if one.kind == IN:   # 不分仓的调入不是一批（12-30 真机 F8）
            out["LOTBAL"] = ZERO
        return out
    trade = row.num("TRNQTY")
    if one.kind in (GAIN, LOSS):
        trade = one.qty
        out.update(TRNQTY=trade, XTRNQTY=one.qty)
        if row.num("TFACTOR") not in (ZERO, Decimal(1)):   # 以前的 CC 按包记的盘点行：换成库存单位，不然 Express 重算会把差数再乘一遍换算率
            out.update(TFACTOR=Decimal(1), **({"TQUCOD": item.unit} if item.unit else {}))
    if one.qty > 0 or one.kind == GAIN:
        if left:
            out.update(LOTBAL=one.qty - left[0], LOTVAL=one.value - left[1], LUNITPR=one.price if one.qty > left[0] else ZERO)
        if one.kind in (IN, RETURN, GAIN):
            out.update(XTRNVAL=one.value, XUNITPR=one.price)
            if one.kind == RETURN and one.source is not None:
                out.update(RDOCNUM=one.source, FLAG=BY_COST)
            elif one.follows and row.text("FLAG") in ("", BY_COST, MANUAL):
                out["FLAG"] = BY_SALE
            elif one.kind == RETURN and one.flag:
                out["FLAG"] = one.flag
            if item.method == FIFO or one.kind == RETURN:   # 平均成本不分批：调入、盘盈的这两栏留着原数
                out.update(LOTVAL=one.value, LUNITPR=one.price)
        if one.kind in (IN, GAIN):
            out.update(TRNVAL=one.value, NETVAL=one.value, UNITPR=price_digits.rounded(one.value / abs(trade), digits) if trade and one.kind == IN else one.price)
        if one.kind == GAIN:
            if one.source is not None:
                out["RDOCNUM"] = one.source
            if item.method == FIFO:
                out.update(LOTBAL=one.qty, LUNITPR=_lot_price(item, one))
                if not one.qty:
                    out["LUNITPR"] = ZERO
                    if not item.by_place and one.found not in (LAST_PRICE, STANDARD):   # 取主档价的，单价留着
                        out["XUNITPR"] = ZERO
    elif one.qty < 0:
        sign = -1 if one.kind in (LESS, LOSS) else 1
        out.update(XTRNVAL=sign * one.cost, XUNITPR=price_digits.rounded(one.cost / -one.qty, digits))
        if one.kind in (SALE, LOSS) and item.method != FIFO and seen.before.bal == -one.qty and not seen.before.val and one.ran and seen.before.head[8:9] != RETURN:   # 货值是 0 的几个刚好卖完：成本 0，单价栏留着上一次有货时的均价（卖超的、前面刚退回来的是 0）
            out["XUNITPR"] = one.ran
        if one.kind == GIVE_BACK and item.method != FIFO:
            if row.num("LOTVAL"):   # 与退的钱（LOTVAL）差多少记在 LUNITPR（12-27 真机 GRb；真账 182 行全是这样，LOTVAL 空着的 2 行这一栏也空着）
                out["LUNITPR"] = one.cost - row.num("LOTVAL")
            if abs(one.cost - abs(row.num("XTRNVAL"))) > Decimal("0.005"):
                out["XSALVAL"] = ZERO
        if one.kind == GIVE_BACK and one.off_lot and row.text("FLAG") == "6":
            out["FLAG"] = ""
        if one.kind in (ISSUE, LESS, LOSS, OUT):
            out.update(TRNVAL=sign * seen.cost, UNITPR=price_digits.rounded(seen.cost / abs(trade), digits) if trade else ZERO)
        if one.kind == LOSS:
            out["RDOCNUM"] = ""   # 盘盈翻成盘亏：来源清掉，批次、NETVAL 几栏留着原数
        if one.kind == LOSS and not item.by_place and one.latest is not None and one.latest == out["XUNITPR"]:   # 不分仓、单价正好是最近进价的才抄进 NETVAL，别的留着原数（12-30 云端）
            out["NETVAL"] = out["XTRNVAL"]
    return out


def average(held: Decimal, worth: Decimal, digits: int) -> Decimal:
    """主档、分仓的单价栏。"""
    return price_digits.rounded(abs(worth / held), digits) if held else ZERO


__all__ = ["Item", "Row", "Whole", "average", "recalculate"]
