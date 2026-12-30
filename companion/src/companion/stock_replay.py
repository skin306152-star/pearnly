# -*- coding: utf-8 -*-
"""成本链重放（纯函数，不读写文件）：一条链从某一行起按 Express 的规则重走，给出每一行应有的栏。

规则来自 12-26 真机样本（D-102、A1 第 1、3、4、5 组）：手工存补录单与「重算结存」是同一套算法，按
「单据日 → 动作类别 → 单号 → 行号」把这条链的行重排后从头走。取价只调 ``stock_chain.take`` / ``put``。

- 平均成本：链三栏是整条链。出库按货值 / 结存（单价先舍到账套位数）；卖超只带走剩下的货值；之后的增加把负结存补回来时，
  剩下的按这批单价重定，差额记在这一行（VALCHG）。行上记写前的链，负数照记、批号带「-」。
- 先进先出：链三栏是当前这一批还剩多少。出库不够时接着取日期更晚、已在账上的批（所以后来的进货会回头补足卖超的那张）。
  进货行记写前的当前批；链空着（或卖超过）时这一批自己成为当前批，记它自己此刻还剩多少。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Iterable, List, Tuple

from . import stock_chain
from .stock_chain import FIFO, Chain, Lot

ZERO = Decimal(0)
EMPTY_LOTS = (stock_chain.COUNT_LOT, "0")   # 数量是 0 也占一个批的行型：盘盈、进货
NEVER = stock_chain.unmark("-")[0]   # ``stock_chain.take`` 给从没有过批就出超的先进先出链记的批号（存进表里是一个「-」）


@dataclass(frozen=True)
class Move:
    """链上的一行。``qty`` 带正负（库存单位）；``value`` 增加行的货值（照记，不重算），数量 0 的行是从链上减掉的金额；``price`` 增加行那一批的单价。"""

    head: str            # 这一行自己的批号（日期 + 动作类别 + 单号 + 行号）= 排序键
    qty: Decimal
    value: Decimal = ZERO
    price: Decimal = ZERO
    ref: object = None   # 调用方自己的标识（行号等），原样带回
    change: Decimal | None = None   # 账上记着的差额（VALCHG）：与算出来的只差 1 分时认它——正好半分钱时 Express 的浮点误差两边都有（真账 650 行里 4 行）
    standard: Decimal | None = None   # 这一行自己的标准成本（没有成本基础、由人填的）；不给用整件货的


@dataclass(frozen=True)
class Seen:
    """重走到这一行时它应有的栏。"""

    move: Move
    before: Chain        # 写前的链（行上的 MREMBAL / MREMVAL / MLOTNUM）
    cost: Decimal        # 减少行：成本；增加行：照记的货值
    change: Decimal = ZERO   # 平均成本的增加行：重定货值的差额（VALCHG）
    own: bool = False    # 先进先出的增加行：记的是它自己这一批
    blank: bool = False  # 先进先出的减少行：链上从没有过批，也没有后来的批可取——批号栏空着（真机 N3 q0）

    @property
    def head(self) -> str:
        """行上记的批号（MLOTNUM）：先进先出记自己这一批的，被前面卖超的出库取空了还不够时照带「负」标记（客户账套副本里的进货、调入行）。"""
        if self.blank:   # 头一张空着；前面已经欠着的记「-」（同 ``stock_costing`` 写这种行时）
            return "-" if self.before.marked else ""
        if self.own:
            return stock_chain.stored_head(self.before)
        return stock_chain.row_head(stock_chain.stored_head(self.before), self.before.bal)


def walk(moves: Iterable[Move], chain: Chain, lots: Iterable[Lot] = (), *, method: str, digits: int,
         standard: Decimal = ZERO) -> Tuple[List[Seen], Chain, List[Lot]]:
    """从 ``chain``（起点那一行写前的链）起把 ``moves`` 走一遍 → (各行, 走完的链, 还剩的后续批)。

    先进先出：``lots`` 是起点时排在当前批后面、已在账上的批；``moves`` 里的增加行自己会排进去，不要重复给。"""
    moves = sorted(moves, key=lambda move: move.head)
    lots = sorted(lots)
    if method == FIFO:
        known = {lot.head for lot in lots}
        # 起点的当前批与排在它前面的批已经在链上（或出完了），不再排进来
        lots = sorted([*lots, *(Lot(m.head, m.qty, m.value, m.price or stock_chain.lot_price(m.value, m.qty, digits))
                                # 差数刚好是 0 的盘盈、整批退给供应商的进货也占一个批（0 个）：链空着时后面的行先记它，卖超时停在它上（12-30 云端）
                                for m in moves if (m.qty > 0 or not m.qty and m.head[8:9] in EMPTY_LOTS) and m.head not in known and (chain.head == stock_chain.EMPTY_HEAD or m.head > chain.head))])
    out: List[Seen] = []
    used = chain.head == stock_chain.EMPTY_HEAD and (chain.bal > 0 or chain.marked)   # 年初结存那一批在用，或已经用完

    def fresh(chain: Chain) -> bool:   # 链上从来没有过批
        return chain.bal <= 0 and (chain.head in ("", NEVER) or chain.head == stock_chain.EMPTY_HEAD and not used)

    for move in moves:
        if move.qty > 0 and method == FIFO:
            own = False
            if not stock_chain.goes_behind(chain) and lots and lots[0].head == move.head:
                first = lots.pop(0)   # 链空着：这一批成为当前批
                chain, own = replace(chain, head=first.head, bal=first.qty, val=first.value, price=first.price, marked=False), True
            elif chain.head == move.head:
                own = True            # 已被前面卖超的出库取成当前批：记它此刻还剩多少
            out.append(Seen(move, chain, move.value, own=own))
        elif move.qty > 0:
            after, _ = stock_chain.put(chain, move.qty, move.value, move.head, method=method, digits=digits, price=move.price)
            if move.change is not None and move.change != after.val - chain.val - move.value and abs(move.change - (after.val - chain.val - move.value)) <= Decimal("0.01"):
                after = replace(after, val=chain.val + move.value + move.change)
            out.append(Seen(move, chain, move.value, change=after.val - chain.val - move.value))
            chain = after
        elif move.qty < 0:
            blank = False
            # 年初那一批（``B/F``）出完以后和普通的一批一样，照记它（带「负」标记）；只有起点就空着的 ``B/F`` 才是从没有过批
            if method == FIFO and fresh(chain):
                if lots:   # 链上还没有批、后面有已在账上的批：先成为当前批，行上记它整批（真机 N3 q1：出库排在进货之前，记的是那批 10 / 2,000）
                    first = lots.pop(0)
                    chain = replace(chain, head=first.head, bal=first.qty, val=first.value, price=first.price, marked=False)
                else:
                    blank = True
            cost, after, lots = stock_chain.take(chain, -move.qty, method=method, digits=digits, lots=lots, standard=standard if move.standard is None else move.standard)
            out.append(Seen(move, chain, cost, blank=blank))
            chain = after
        else:   # 数量 0：只减金额的行（退供应商只退钱），平均成本的链跟着减（12-30：真账里后面的销货照减后的单价）
            if method == FIFO and lots and fresh(chain):   # 不分仓的调拨不动数，但它排在头一批前面时，那一批同样先成为当前批（12-30 云端随机 NF078）；0 个的批走到自己那一行时也是
                first = lots.pop(0)
                chain = replace(chain, head=first.head, bal=first.qty, val=first.value, price=first.price, marked=False)
            out.append(Seen(move, chain, move.value, blank=method == FIFO and fresh(chain) and chain.head != stock_chain.EMPTY_HEAD))   # 从来没有过批：空着（12-31 云端随机 4-28）
            if method != FIFO and move.value:
                chain = replace(chain, val=chain.val - move.value)
            elif method != FIFO and move.head[8:9] == stock_chain.COUNT_LOT:   # 盘点差数刚好是 0：批号照样换成它（12-30 真机 E8）
                chain = replace(chain, head=move.head, marked=False)
    return out, chain, lots


def start_chain(head: str, bal: Decimal, val: Decimal, *, own: str = "", qty: Decimal = ZERO, method: str, price: Decimal = ZERO) -> Chain:
    """一行上记的写前三栏 → 从它起重走要用的链。先进先出的第一批记的是它自己、还没动过：写前是空链。"""
    raw, marked = stock_chain.unmark(head)
    # 表里只有一个「-」：从来没有过批就卖超的先进先出链（12-26 真机 JY s1），没有当前批。12-26 以前我们自己写的这种行记的是 B/F、
    # 写前结存 0（客户账里就是这种）：同样当空链，走完才停得到主档的「-」上
    if raw == NEVER or method == FIFO and raw == stock_chain.EMPTY_HEAD and not bal:
        raw = ""
    if method == FIFO and own and raw == own and bal == qty and not marked:
        return Chain("", ZERO, ZERO)
    return Chain(raw, bal, val, marked, price=price)


__all__ = ["Move", "Seen", "start_chain", "walk"]
