# -*- coding: utf-8 -*-
"""作废以后再从年初起走一遍这个仓剩下的行，看链停的地方对不对（12-30）。

仓里没有批号时，1.12.79 及以前的 CC 写的单不动仓链，之后的单从年初结存起链（``stock_chain.read``）。两种单混在一个仓里、再乱序作废时，
一张单当初动没动链只能从账上的数推（``dbf_void._Story``），推不准的约 5%。这里不推：年初结存加上剩下的每一行，该走到哪里是定的。

- 剩下的行都走得出来（成本、写前三栏、盘点的实盘数逐行相同，数量加起来就是这个仓的结存）：链停在走完的地方，算出来的不同就用它；
- 走不出来、又确实夹着没算进链的旧行：以重算结存后的数为准，这几行 Express 会重算（12-30 真机 E7：成本 0 的那张重算后 116.66），
  我们照 12-26 的口径不改旧行，回执提示。"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Dict, List, Optional

from . import account_rules, stock_chain, stock_recost, stock_replay

_CENT = Decimal("0.01")


@dataclass(frozen=True)
class Found:
    """走一遍的结论。"""

    end: Optional[stock_chain.Chain] = None   # 每一行都走得出来：链该停在这里
    worth: Decimal = Decimal(0)               # 同上：这个仓的货值（年初 + 各行）
    wrong: object = None                      # 走不出来：最早那一行的日期


def rows_left(account_dir, cards: stock_chain.Cards, key, since, gone: set, swaps: Dict[int, dict], *, method: str, digits: int) -> List[stock_recost.Card]:
    """作废后这个仓 ``since`` 起剩下的行，已经按这次重算要改的数换过。``gone``：要打删除标记的行号（1 起）。"""
    out = []
    for card in stock_recost.read_cards(account_dir, cards, key, since, method=method, digits=digits):
        if card.number in gone:
            continue
        if card.number in swaps:
            raw = {**card.raw, **{name: new for name, (_old, new) in swaps[card.number].items()}}
            card = stock_recost.Card(card.number, raw, stock_recost._move(raw, method, digits, card.number))
        out.append(card)
    return sorted(out, key=lambda card: card.move.head)


def first_head(cards: stock_chain.Cards, key, rows: List[stock_recost.Card], opening) -> str:
    """年初结存那一笔在行上记的批号：``B/F``，或这个仓的卡上查不到的一批（往年的批；1.12.79 及以前的 CC 抄的主档那条链的批）。没有行记着年初的数回空。"""
    bal, val = opening
    for card in rows:
        head = stock_chain.unmark(str(card.raw.get("MLOTNUM") or ""))[0]
        if head and stock_recost._near(stock_recost._dec(card.raw.get("MREMBAL")), bal) and stock_recost._near(stock_recost._dec(card.raw.get("MREMVAL")), val) \
                and (head == stock_chain.EMPTY_HEAD or head != card.move.head and not cards.has_lot(key, head)):
            return head
    return ""


def walk(rows: List[stock_recost.Card], opening, held: Decimal, *, method: str, digits: int, standard: Decimal, head: str = "") -> Found:
    """从年初 ``opening``（结存, 货值）起走 ``rows``；``held``：作废后这个仓的结存；``head``：年初那一笔的批号（:func:`first_head`）。"""
    bal, val = opening
    chain = stock_chain.Chain("", Decimal(0), Decimal(0)) if method == stock_chain.FIFO and bal <= 0 else \
        stock_chain.Chain(head or stock_chain.EMPTY_HEAD, bal, val, bal < 0)
    seen, end, _left = stock_replay.walk([card.move for card in rows], chain, [], method=method, digits=digits, standard=standard)
    by_number = {card.number: card for card in rows}
    stock, worth = bal, val
    for one in seen:
        card = by_number[one.move.ref]
        stock += one.move.qty
        worth += (one.move.value if one.move.qty > 0 else -one.cost) + one.change
        counted = card.raw.get("PHYBAL")
        if not stock_recost._same(one, card, "VALCHG" in card.raw) or card.posopr in stock_recost.COUNTS and counted is not None \
                and not stock_recost._near(stock_recost._dec(counted), stock):
            return Found(wrong=card.raw["DOCDAT"])
    if not stock_recost._near(stock, held):
        return Found(wrong=rows[0].raw["DOCDAT"] if rows else None)
    return Found(end=end, worth=worth.quantize(_CENT))


__all__ = ["Found", "first_head", "rows_left", "walk"]
