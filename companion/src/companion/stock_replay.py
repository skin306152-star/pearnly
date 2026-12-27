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
NEVER = stock_chain.unmark("-")[0]   # ``stock_chain.take`` 给从没有过批就出超的先进先出链记的批号（存进表里是一个「-」）


@dataclass(frozen=True)
class Move:
    """链上的一行。``qty`` 带正负（库存单位）；``value`` 增加行的货值（照记，不重算）；``price`` 增加行那一批的单价。"""

    head: str            # 这一行自己的批号（日期 + 动作类别 + 单号 + 行号）= 排序键
    qty: Decimal
    value: Decimal = ZERO
    price: Decimal = ZERO
    ref: object = None   # 调用方自己的标识（行号等），原样带回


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
        if self.blank:
            return ""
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
                                for m in moves if m.qty > 0 and m.head not in known and (chain.head == stock_chain.EMPTY_HEAD or m.head > chain.head))])
    out: List[Seen] = []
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
            out.append(Seen(move, chain, move.value, change=after.val - chain.val - move.value))
            chain = after
        elif move.qty < 0:
            blank = False
            if method == FIFO and chain.head in ("", stock_chain.EMPTY_HEAD, NEVER) and chain.bal <= 0:
                if lots:   # 链上还没有批、后面有已在账上的批：先成为当前批，行上记它整批（真机 N3 q1：出库排在进货之前，记的是那批 10 / 2,000）
                    first = lots.pop(0)
                    chain = replace(chain, head=first.head, bal=first.qty, val=first.value, price=first.price, marked=False)
                else:
                    blank = True
            cost, after, lots = stock_chain.take(chain, -move.qty, method=method, digits=digits, lots=lots, standard=standard)
            out.append(Seen(move, chain, cost, blank=blank))
            chain = after
        else:
            out.append(Seen(move, chain, move.value))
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
