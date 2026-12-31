# -*- coding: utf-8 -*-
"""写一张存货单时，同一条成本链上已有的旧行跟着重算（12-26，D-102 / 卖超后进货；docs/work/2026-12-26-cost-chain-replay-评估.md）。

Express 手工存一张单，会当场把这件存货后面的旧出库重算，成本与凭证一起改；先进先出里卖超过的那张，后来有了进货也回头补足
（12-26 真机：测试机 1 的 D-102、测试机 2 的 A1 第 1、3、4、5 组）。直写以前只写自己这张。这里把这条链从该起的那一行起按 Express 的
规则重走（:mod:`stock_replay`，纯算法），走出来与账上不同的旧行记进**同一个记录器**：与本单同一笔写入、同一份撤销日志，
写到一半断掉或读回不符时旧行与新单一起撤回。

什么时候重走（其余的单一行旧数据都不读）：
- 本单的行后面还有这条链的行（补录以前日期，或排在当天已有行的前面）；
- 先进先出：本单有进货，而这条链此刻欠着货（批号带「负」标记）——从欠货的第一张出库起。

**先证明算得出，再动**：窗口里账上现有的行（不含本单）先按同一套规则走一遍，成本与写前三栏必须与账上逐行相同；有一行不同
（人手改过、早年的行没记批次栏、以前直写留下的旧错、录入先后造成而 Express 自己也没改回的）这条链就不重走，本单照以前的写法写，
回执记一条，由人在 Express 对这件存货跑「重算结存」。本机 108 本账套副本上，末尾 20 行算得出的链约六成（12-26 只读量过）。

不拦单：Express 不拦的我们不拦。锁月只看本单自己的日期（各写路原有的判断）；后面的旧单落在锁着的月份里照改，同 Express
（真机 k2 / k4）。

只改这些（真机前后快照逐表比出来的）：
- STCRD 旧领用（POSOPR 6）、旧调减（8）：UNITPR / TRNVAL / XUNITPR / XTRNVAL 与写前三栏；旧销货（9）：只改 XUNITPR / XTRNVAL 与写前三栏，
  UNITPR / TRNVAL 是售价不动；旧的增加行：写前三栏，平均成本的进货（0）另有 VALCHG。
- GLJNLIT：被改出库 / 销货那张凭证的成本借贷两行各加差额（同科目几件货合成一行，只能按差额改）；旧进货的差额变了，存货借方与
  「ปรับต้นทุนโดยโปรแกรม」那一行跟着改，差额没了那一行打删除标记。
- STLOC 的当期货值按**每张旧单自己的会计期**加减；总货值、分仓货值、批次链由 ``stock_costing.Book`` 收尾时一并记。
- 旧的退供应商（7，平均成本）：成本、与退的货值的差额，凭证见 :data:`SUPPLIER_RETURN`；旧调拨的调入行补回负结存的差额（VALCHG）与它那张
  只有两行的凭证（:func:`_refill_lines`）。
- 分仓计价：旧调拨的调出成本变了，调入行与调入仓后面的行跟着改，再调出去的接着往下带，几个仓都行（:func:`carry`）。
还不会改的行型：窗口里有它们无妨，重走后它们的数要变时这条链不重走。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
from . import dbf_schema as S
from . import price_digits
from . import stock_chain
from . import stock_location
from . import stock_replay
from .logger import get_logger

log = get_logger(__name__)

# 一条链一次最多重走这么多行：改的旧行都在同一笔写入里，行越多持锁越久、越容易撞上 Express 正在存的单。本机 108 本账套副本 1,764 条链里
# 超过它的 47 条（12-26）。超过的不重走、记回执。
LIMIT = 2000
BACK_LIMIT = 400  # 先进先出往回找欠货的第一张，最多看这么多行

# 回执 notes 的键：服务端落进写账记录（``push/written_notes.py``）
NOTE_DONE = "cost_recalculated"       # {"count": 改了几张旧单的成本, "docs": [[单号, 原成本, 新成本], …]}（清单最多 LISTED 条）
NOTE_LEFT = "cost_not_recalculated"   # [{"code": 存货, "from": "YYYY-MM-DD", "why": 原因码}, …]
LISTED = 50
CARRY_ROUNDS = 60   # 跨仓连带最多传这么多轮（一条不绕圈的调拨链有几张调拨就传几轮）

WHY_UNEXPLAINED = "unexplained"   # 账上现有的数按规则走不出来
WHY_LONG = "too_many_rows"
WHY_KIND = "kind_without_sample"  # 要改的行型还没有 Express 的样本
WHY_VOUCHER = "voucher_lines"     # 凭证里找不到要改的那一对成本行
WHY_OWN = "own_rows"              # 本单自己的行重走出来与已经记的不同
WHY_PERIOD = "period_values"      # 旧行的日期不在会计日历里（或这张单没带仓位）：各仓当期货值没处记

_CENT = Decimal("0.01")
_NEAR = Decimal("0.005")
ISSUE, SALE, PURCHASE, ADJUST, RETURN = S.STCRD_POSOPR_ISSUE, S.STCRD_POSOPR, S.STCRD_POSOPR_PURCHASE, S.STCRD_POSOPR_ADJUST, "2"
# 成本凭证的 (借, 贷) 行 SEQIT：销货 8 / 9；领用、调减都是 1（真机 OU0000002、JU0000001：贷存货、借单上的对方科目）
# 客户退货也是 8 / 9，方向相反：借存货、贷销货成本（真机第 7 组 SR0000001）
# 盘点单的盘亏行（行型 ``;``，对方是销货成本科目）同调减（真机 P/t1 的盘点单 TK0000008：贷存货 / 借 51-01，SEQIT 都是 1）
COUNT_LOSS = S.STCRD_POSOPR_COUNT_LOSS
TRANSFER_OUT, TRANSFER_IN = S.STCRD_POSOPR_TRANSFER_OUT, S.STCRD_POSOPR_TRANSFER_IN
COUNT_GAIN = S.STCRD_POSOPR_COUNT
COUNTS = frozenset({COUNT_GAIN, COUNT_LOSS})
COST_SEQIT = {SALE: ("8", "9"), ISSUE: ("1", "1"), ADJUST: ("1", "1"), RETURN: ("8", "9"), COUNT_LOSS: ("1", "1"), COUNT_GAIN: ("1", "1")}
# 退供应商（平均成本，12-26 真机第 7 组、12-27 真机 GRb）：应付照原单退不变，存货贷方（SEQIT 6）记新成本，两者之差在 SEQIT 2 记销货成本、
# 摘要空着：成本低于退的钱记贷方、高于记借方；差额变了改原行，没了打删除标记、金额留着
SUPPLIER_RETURN, SUPPLIER_RETURN_SEQIT, SUPPLIER_DIFFERENCE_SEQIT = "7", "6", "2"
# 调拨本来没有凭证；平均成本的调入把负结存补回来时记差额，长出一张只有两行的凭证，SEQIT 是这个（12-26 真机 B5、12-27 真机 RLb）
TRANSFER_SEQIT = "**"
# 凭证按科目记净额的单（调整单、盘点单一张里可以有增有减，同一科目的几行合成一行，借贷看净额在哪边）：按「凭证 + 科目」带符号改
NETTED = frozenset({ADJUST, COUNT_LOSS, COUNT_GAIN})
_COUNTER = {ISSUE: "ACCNUMDR", ADJUST: "ACCNUMCR", S.STCRD_POSOPR_RECEIVE: "ACCNUMCR"}   # 库存单明细上记对方科目的栏
SIDE = "·side"   # 计划里带给 :func:`journal_record` 的：这一行换成哪一边（不是表上的栏）
COST_CHANGE_TEXT = "ปรับต้นทุนโดยโปรแกรม"   # Express 自己记的摘要（``purchase_lines`` 写本单时用同一句）
_FIELDS = ("STKCOD", "LOCCOD", "DOCNUM", "SEQNUM", "DOCDAT", "POSOPR", "TRNQTY", "UNITPR", "TRNVAL", "XTRNQTY", "XUNITPR", "XTRNVAL",
           "MLOTNUM", "MREMBAL", "MREMVAL", "VALCHG", "LOTBAL", "LOTVAL", "LUNITPR", "ACCNUMDR", "ACCNUMCR", "DEPCOD", "RDOCNUM", "NETVAL", "PEOPLE", "XSALVAL", "PHYBAL")


class Left(Exception):
    """这条链不重走（原因码）。"""

    def __init__(self, why: str, detail: str = "", voucher: str = ""):
        super().__init__(f"{why}: {detail}" if detail else why)
        self.why, self.voucher = why, voucher


Moved = Tuple[str, str, Decimal, Decimal]   # (排序键, 仓, 数量变动, 进货类那一批的单价)：插进来的行，或拿掉的行（数量反号）
Values = Dict[Tuple[str, int], Decimal]   # (调拨单号, 行号) → 调入行的新货值


def _q2(value) -> Decimal:
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _dec(value) -> Decimal:
    found = stock_location._dec(value)
    if not found.is_finite():
        raise Left(WHY_UNEXPLAINED, "a number on the stock card is not finite")
    return found


def _near(a, b) -> bool:
    return abs(Decimal(str(a)) - Decimal(str(b))) <= _NEAR


@dataclass
class Card:
    """库存卡上已有的一行（原样的栏 + 它在链上的动作）。"""

    number: int              # 行号（1 起）
    raw: Dict[str, Any]
    move: stock_replay.Move
    source: str = ""         # 差数跟着变成盘盈的盘点行：取的是哪一批的单价（RDOCNUM）

    @property
    def posopr(self) -> str:
        return str(self.raw.get("POSOPR") or "").strip()

    @property
    def docnum(self) -> str:
        return str(self.raw.get("DOCNUM") or "").strip()


@dataclass
class Result:
    """一条链重走的结果，交 ``stock_costing.Book`` 收尾。"""

    end: stock_chain.Chain
    lots: List[stock_chain.Lot]
    own: Dict[str, stock_replay.Seen]                       # 本单各行（批号 → 走到它时的样子）
    swaps: List[Tuple[int, Dict[str, Tuple[Any, Any]]]] = field(default_factory=list)   # STCRD 旧行的比对后改
    worth: List[Tuple[Any, str, Decimal]] = field(default_factory=list)   # (单据日, 仓, 货值变动)：旧行重算带来的存货货值增减
    shifts: List[Tuple[Any, str, Decimal]] = field(default_factory=list)  # (单据日, 仓, 数量变动)：盘点的差数跟着变（:func:`_recounted`）
    costs: List[Tuple[Card, Decimal, Decimal]] = field(default_factory=list)     # (旧出库 / 销货行, 原成本, 新成本)；盘盈记负数
    changes: List[Tuple[Card, Decimal, Decimal]] = field(default_factory=list)   # (旧进货行, 原差额, 新差额)
    # (调拨的调出 / 调入行, 原货值, 新货值)：调拨没有凭证；调出行变了，同一张单的调入行与调入仓后面的行要跟着走（``replay_changed``）
    transfers: List[Tuple[Card, Decimal, Decimal]] = field(default_factory=list)
    method: str = ""


def _move(raw: dict, method: str, digits: int, ref) -> stock_replay.Move:
    posopr = str(raw.get("POSOPR") or "").strip()
    qty, cost = _dec(raw.get("XTRNQTY")), abs(_dec(raw.get("XTRNVAL")))
    head = stock_chain.lot_id(raw["DOCDAT"], posopr, raw.get("DOCNUM") or "", raw.get("SEQNUM") or "")
    if posopr in stock_location.SIGNED_POSOPR:
        signed = qty
    else:
        signed = qty if posopr in stock_chain.RECEIPT_POSOPR else -qty
    if signed <= 0:   # 数量 0、只减金额的行带上金额（增加类的不减，同 ``stock_chain.upto``）
        return stock_replay.Move(head, signed, cost if not signed and posopr not in stock_chain.RECEIPT_POSOPR else Decimal(0), Decimal(0), ref)
    lot_qty, lot_value = _dec(raw.get("LOTBAL")), _dec(raw.get("LOTVAL"))
    if method == stock_chain.FIFO and lot_qty > 0:   # 先进先出按这一批自己的数量与货值；平均成本的链按这一行的金额走（同 ``stock_chain.DayRow.cost``）
        signed, value = lot_qty, lot_value
    else:
        value = cost
    if method == stock_chain.FIFO:
        price = _dec(raw.get("LUNITPR")) or stock_chain.lot_price(value, signed, digits)
    else:   # 平均成本补回过负结存的，LUNITPR 已被 Express 改成「剩下的货值 / 整批数量」（例：每个 12.345 的变成 7.407），重定要用这一行自己的单价
        price = stock_chain.lot_price(value, signed, digits)
    return stock_replay.Move(head, signed, value, price, ref)


def read_cards(account_dir, cards: stock_chain.Cards, slot, since, *, method: str, digits: int, before=None) -> List[Card]:
    """这条链 ``since`` 当天及之后的行（``before`` 给了：只要 ``since`` ≤ 日期 < ``before``），按 Express 的次序。只读这几行。"""
    code, place = slot
    cards.index_moves({code})
    numbers = [number for day, _posopr, number in cards._moves[code] if day >= since and (before is None or day < before)]
    if len(numbers) > LIMIT * 4:
        raise Left(WHY_LONG, f"{len(numbers)} rows")
    main = account_rules.main_location(account_dir)
    out: List[Card] = []
    table = cards._table()
    try:
        names = {name.upper() for name in table.field_names}
        for rec in cdx_lookup.records(table, numbers):
            raw = {name: rec[name] for name in _FIELDS if name in names}
            if str(raw.get("STKCOD") or "").strip() != code or not raw.get("DOCDAT"):
                continue
            posopr = str(raw.get("POSOPR") or "").strip()
            if place is None:
                if posopr in stock_chain.TRANSFER_POSOPR:
                    continue
            elif (str(raw.get("LOCCOD") or "").strip() or main) != place:
                continue
            number = dbf.recno(rec) + 1
            out.append(Card(number, raw, _move(raw, method, digits, number)))
    finally:
        table.close()
    return sorted(out, key=lambda card: card.move.head)


def _recorded(card: Card, method: str, price: Decimal = Decimal(0)) -> stock_chain.Chain:
    raw = card.raw
    return stock_replay.start_chain(str(raw.get("MLOTNUM") or ""), _dec(raw.get("MREMBAL")), _dec(raw.get("MREMVAL")),
                                    own=card.move.head, qty=card.move.qty, method=method, price=price)


def _short(card: Card, lot: str = "", gone: Iterable[str] = ()) -> bool:
    """先进先出：这张出库取的比当前批剩的多，或写的时候已经没货（批号带负标记）——往回找欠货从哪张起。"""
    if stock_chain.unmark(str(card.raw.get("MLOTNUM") or ""))[0] in gone:   # 取的就是要拿掉（要改价）的那一批，刚好够、还有剩也算
        return True
    if lot:   # 写这一行时正在出的那一批比补录的这一批还晚：补录的排到它前面，这一行要重取
        head = stock_chain.unmark(str(card.raw.get("MLOTNUM") or ""))[0]
        if head not in ("", stock_chain.EMPTY_HEAD) and head > lot:
            return True
    if card.move.qty >= 0:
        # 进货类的行：写前当前批一个不剩（它进来就被前面欠着的出库取走了一部分或全部），或行上记的当前批比它自己还晚（它被取空了，
        # 后面的批顶上来）——欠货的那几张还在它前面，接着往回找
        ahead = stock_chain.unmark(str(card.raw.get("MLOTNUM") or ""))[0]
        return _dec(card.raw.get("MREMBAL")) <= 0 or ahead not in ("", stock_chain.EMPTY_HEAD) and ahead > card.move.head
    marked = str(card.raw.get("MLOTNUM") or "").startswith("-")
    return marked or _dec(card.raw.get("MREMBAL")) < -card.move.qty


def _lots_after(account_dir, cards: stock_chain.Cards, slot, chain: stock_chain.Chain) -> Tuple[stock_chain.Chain, List[stock_chain.Lot]]:
    """先进先出：(补上当前批单价的链, 排在当前批后面、已在账上的批)。链空着时后面的批由窗口里的行自己排进来。"""
    # 年初结存那一批（``B/F`` 还有剩）和普通的一批一样：窗口开始之前进的货也排在它后面（12-30 审查：漏了它们，不够的部分按 0 算）
    if chain.head == "" or chain.head == stock_chain.EMPTY_HEAD and chain.bal <= 0:
        return chain, []
    found, lots = stock_chain.fifo_cards(account_dir, {slot: stock_chain.Chain(chain.head, chain.bal, chain.val, chain.marked)},
                                         cards=cards)[slot]
    return stock_chain.Chain(chain.head, chain.bal, chain.val, chain.marked, price=found.price), lots


def _explained(account_dir, cards, slot, window: List[Card], now: Optional[stock_chain.Chain], *, method: str, digits: int,
               standard: Decimal) -> Tuple[stock_chain.Chain, List[stock_chain.Lot]]:
    """账上现有的行从窗口第一行记的写前栏起走一遍，要走得出每一行记的数，走完还要停在链此刻的样子（``now``：主档 / 这个仓记的
    批次三栏）→ (起点的链, 起点时排在后面的批)。走不出来抛 :class:`Left`。"""
    has_change = all("VALCHG" in card.raw for card in window)
    chain, lots = _recorded(window[0], method), []
    if method == stock_chain.FIFO:
        chain, lots = _lots_after(account_dir, cards, slot, chain)
    by_number = {card.number: card for card in window}
    seen, end, _left = stock_replay.walk([card.move for card in window], chain, lots, method=method, digits=digits, standard=standard)
    for one in seen:
        if not _same(one, by_number[one.move.ref], has_change):
            raise Left(WHY_UNEXPLAINED, by_number[one.move.ref].docnum)
    def shown(one: stock_chain.Chain) -> str:   # 还没有批的链：表里空着与记 B/F 是一回事
        head = stock_chain.stored_head(one).rstrip()
        return "" if head == stock_chain.EMPTY_HEAD else head
    if now is not None and not (_near(end.bal, now.bal) and _near(end.val, now.val) and shown(end) == shown(now)):
        raise Left(WHY_UNEXPLAINED, "the chain on the books is not where its rows end")
    if method == stock_chain.FIFO and chain.head[:1].isdigit() and chain.head > window[0].move.head:
        # 卖超的那张出库，行上记的是后来补上它的那一批（真机 N3 q1）。那一批还一件没动：起点当作还没有批、它在后面等着——中间补录进来
        # 更早的批、把它拿掉、它改了价，都按次序重取
        later = next((card.move for card in window if card.move.head == chain.head), None)
        if later is not None and later.qty == chain.bal and not chain.marked:
            lots = sorted([stock_chain.Lot(chain.head, chain.bal, chain.val, chain.price or later.price), *lots])
            chain = stock_chain.Chain("", Decimal(0), Decimal(0))
    return chain, lots


def _first_lot(seen: stock_replay.Seen, raw: dict) -> bool:
    """先进先出、链空着时来的第一批：手工存的调增、盘盈记写前 0、B/F（11-24 原生 JU 实录），进货记它自己这一批——是一回事，两种都认，
    账上记的是前一种时不改它。"""
    return seen.own and seen.before.bal == seen.move.qty and not seen.before.marked \
        and str(raw.get("MLOTNUM") or "").strip() in ("", stock_chain.EMPTY_HEAD) \
        and not _dec(raw.get("MREMBAL")) and not _dec(raw.get("MREMVAL"))


def _same(seen: stock_replay.Seen, card: Card, has_change: bool) -> bool:
    raw = card.raw
    if _first_lot(seen, raw):
        return True
    if seen.move.qty < 0 and not _near(abs(_dec(raw.get("XTRNVAL"))), seen.cost):
        return False
    if not (_near(_dec(raw.get("MREMBAL")), seen.before.bal) and _near(_dec(raw.get("MREMVAL")), seen.before.val)):
        return False
    if has_change and not _near(_dec(raw.get("VALCHG")), seen.change):
        return False
    recorded = str(raw.get("MLOTNUM") or "").rstrip()
    if seen.blank:   # 先进先出、从没有过批的出库：Express 记空或只记一个「-」（真机 N3 q0、JY s1）；12-26 以前我们记的是 B/F
        return recorded in ("", "-", stock_chain.EMPTY_HEAD)
    return recorded == seen.head.rstrip()


def replay(account_dir, cards: stock_chain.Cards, slot, docdat, *, method: str, digits: int, standard: Decimal,
           mine: List[Tuple[stock_replay.Move, stock_chain.Chain]], back: bool, owed: bool,
           now: Optional[stock_chain.Chain] = None, cascade: bool = False, values: Optional[Values] = None,
           moved: Iterable[Moved] = ()) -> Optional[Result]:
    """这条链重走一遍 → 要改的旧行与走完的链；不需要重走回 None；不能重走抛 :class:`Left`。
    ``values``：别的仓连带过来的调入行新货值（:func:`carry`）。

    ``mine``：本单在这条链上的各行与各自写前的链（``Book`` 已经按它的位置算好的）；``back``：本单的行后面还有行；
    ``owed``：先进先出、本单有进货、链此刻欠着货；``now``：这条链写这张单之前在账上的样子。"""
    if not mine:
        return None
    first_own = min(move.head for move, _chain in mine)
    # 当天排在本单第一行之前的行不动（它们写前的状态与本单无关）
    after = read_cards(account_dir, cards, slot, docdat, method=method, digits=digits) if back else []
    taken = {move.head for move, _chain in mine}
    if any(card.move.head in taken for card in after):
        # 账上已有同一天、同一个单号、同一行号的明细（同号单照写）：两行排不出先后，这条链不重走
        raise Left(WHY_UNEXPLAINED, "a row with the same number is already on the card")
    old = [card for card in after if card.move.head > first_own]
    earlier: List[Card] = []
    own_lots = [move.head for move, _chain in mine if move.qty > 0] if method == stock_chain.FIFO else []
    if not (back or owed):
        return None
    if owed or own_lots:
        # 先进先出、本单有进货：往回接上还欠着货的出库（卖超后进货），以及写的时候取的是比这一批还晚的批的那几行（补录的进货
        # 排到它们取的批前面——按日期次序重取，结果同 Express「重算结存」；手工存这样一张时回不回头没有样本，缺样本单 N7）
        earlier = _owed_from(account_dir, cards, slot, docdat, first_own, method=method, digits=digits,
                             lot=min(own_lots) if own_lots else "")
    moved = list(moved)
    if method == stock_chain.FIFO and old:
        covered = _covered_by_a_count(old, _recounted(account_dir, cards, old, moved, method))
        if covered:
            more = _owed_from(account_dir, cards, slot, docdat, first_own, method=method, digits=digits, gone=covered)
            earlier = sorted({card.number: card for card in [*earlier, *more]}.values(), key=lambda card: card.move.head)
    window = sorted([*earlier, *old], key=lambda card: card.move.head)
    if not window:
        _found({}, values)
        if method == stock_chain.FIFO and owed and own_lots:
            # 仓里欠着、今年却没有一张出库在等货：是年初就欠的。新的一批整批都在，不扣年初欠的数（真账里这样的仓第一批都记整批，12-30 审查）
            seen, end, left = stock_replay.walk([move for move, _chain in mine], next(chain for move, chain in mine if move.head == first_own), [],
                                                method=method, digits=digits, standard=standard)
            return Result(end, left, {one.move.head: one for one in seen}, method=method)
        return None
    if len(window) > LIMIT:
        raise Left(WHY_LONG, f"{len(window)} rows")
    has_change = all("VALCHG" in card.raw for card in window)

    # 一、账上现有的行自己走一遍，必须走得出账上的数、停在链此刻的样子
    start = window[0]
    by_number = {card.number: card for card in window}
    chain, lots = _explained(account_dir, cards, slot, window, now, method=method, digits=digits, standard=standard)

    # 二、带上本单的行再走一遍
    own_moves = [move for move, _chain in mine]
    if method == stock_chain.FIFO and not earlier:
        _not_behind_the_lot_in_use(window, own_moves, now)
    if earlier or start.move.head < first_own:
        chain0, lots0 = chain, lots
    else:   # 本单的第一行排在最前：从它写前的链起
        chain0 = next(before for move, before in mine if move.head == first_own)
        chain0, lots0 = _lots_after(account_dir, cards, slot, chain0) if method == stock_chain.FIFO else (chain0, [])
    window, lots0 = _revalued(window, chain0, lots0, values, method, digits)
    window, lots0 = _relotted(window, _recounted(account_dir, cards, window, moved, method), lots0, chain0)
    sources = {card.number: card.source for card in window}
    seen, end, left = _walk(window, own_moves, chain0, lots0, method=method, digits=digits, standard=standard)
    result = Result(end, left, {}, method=method)
    for one in seen:
        card = by_number.get(one.move.ref) if isinstance(one.move.ref, int) else None
        if card is None:
            result.own[one.move.head] = one
            continue
        _diff(card, one, result, digits, has_change, sources.get(card.number, ""))
    _no_return_after_a_change(window, result)
    if result.transfers and not cascade:
        raise Left(WHY_KIND, "a transfer follows a row whose cost changed")
    return result


def _origins(window: List[Card]) -> Dict[int, Card]:
    """窗口里的客户退货各自退的是哪一行销货（行号 → 那张销货的行）；原销货不在窗口里的不在结果里。退货行的 RDOCNUM 记「原单号 +
    右对齐的原单行号」（``dbf_refund.rdocnum``）。平均成本：真机第 7 组。先进先出同一条规则：12-27 测试账套里 Express 自己重算的一段，销货
    2 个 500 → 305.50，退回的那 1 个 250 → 152.75（成本、它这一批的货值与单价、凭证两行同改）。"""
    sales = {(card.docnum, int(str(card.raw.get("SEQNUM") or "0").strip() or 0)): card for card in window if card.posopr == SALE}
    out: Dict[int, Card] = {}
    for card in window:
        parts = str(card.raw.get("RDOCNUM") or "").split()
        if card.posopr != RETURN or len(parts) != 2 or not parts[1].isdigit():
            continue
        origin = sales.get((parts[0], int(parts[1])))
        if origin is not None and origin.move.head < card.move.head:
            out[card.number] = origin
    return out


def _walk(window: List[Card], own_moves, chain, lots, *, method: str, digits: int, standard: Decimal):
    """窗口里的行（连同本单的行）重走 → (各行, 走完的链, 后续批)。客户退货退回的货值跟着原销货的成本走（12-26 真机第 7 组：补录进货后
    销货 3 个 300 → 750，12-06 退回的那 1 个 100 → 250，凭证借存货 / 贷销货成本同改）：原销货也在窗口里的退货，货值按原销货重走出来的
    单价重定，再走一遍，直到不再变。原销货成本没变的退货不动；账上的退货成本本来就对不上原销货的（人改过）不重走。"""
    origins = _origins(window)
    moves = {card.number: card.move for card in window}
    for _round in range(len(origins) + 2):
        seen, end, left = stock_replay.walk([*moves.values(), *own_moves], chain, lots, method=method, digits=digits, standard=standard)
        costs = {one.move.head: one.cost for one in seen}
        again = False
        for card in window:
            origin = origins.get(card.number)
            if origin is None or not origin.move.qty:
                continue
            sold, recorded = -origin.move.qty, abs(_dec(origin.raw.get("XTRNVAL")))
            # 原销货的成本没变：退货照账上的（哪怕它不是「原销货单价 × 数量」——那是人改过的，留着）。前一轮别的退货还是旧货值时算出来变过、
            # 这一轮又回到原数的，也要换回来（12-29 独立审查：原来直接跳过，停在中间那一轮的错数上）
            same = _near(costs[origin.move.head], recorded)
            if not same and not _near(_q2(price_digits.rounded(recorded / sold, digits) * card.move.qty), card.move.value):
                # 退货账上的成本本来就不等于「账上原销货单价 × 数量」：被人改过，不知道该跟到哪个数，这条链不重走
                raise Left(WHY_KIND, "a customer return whose cost was changed by hand follows its sale")
            unit = price_digits.rounded(costs[origin.move.head] / sold, digits)
            value = _q2(unit * card.move.qty)
            if same:
                value, unit = card.move.value, card.move.price
            if not _near(value, moves[card.number].value):
                moves[card.number] = replace(card.move, value=value, price=unit)
                # 先进先出：起点时从账上读来、还没轮到的那一批也是旧货值，一起换
                lots = [lot._replace(value=value, price=unit) if lot.head == card.move.head else lot for lot in lots]
                again = True
        # 有出库的成本变了、又有退回的货先补了卖超的：不管这张退货的货值这次变没变都不重算（12-29 第二轮审查：销货取走了自己的退货、货值
        # 恰好没变的，原来不提示）
        if method == stock_chain.FIFO and any(one.move.ref in origins and _covered_an_issue(one) for one in seen) and any(
                card.move.qty < 0 and not _near(costs[card.move.head], abs(_dec(card.raw.get("XTRNVAL")))) for card in window):
            raise Left(WHY_KIND, "a customer return that covered an oversold issue follows its sale")
        if not again:
            return seen, end, left
    raise Left(WHY_UNEXPLAINED, "customer returns do not settle")


def _covered_an_issue(seen: stock_replay.Seen) -> bool:
    """先进先出的增加行：它一进来就先补了排在前面、卖超的出库（全部或一部分被取走）。退回的货值取自销货、销货的成本又取自退回的
    这一批，两边互相依赖，没有样本。"""
    before = seen.before
    if before.head in ("", stock_chain.EMPTY_HEAD):
        return before.marked
    return before.marked or before.head > seen.move.head or before.head == seen.move.head and before.bal != seen.move.qty


def _no_return_after_a_change(window: List[Card], result: "Result") -> None:
    """客户退货（POSOPR 2）的货值跟着原销货的成本走。原销货也在窗口里的由 :func:`_walk` 跟着改；原销货不在窗口里的
    没有样本：窗口里有成本变了的行、它后面又有这样的退货，这条链不重走，不拿退货的旧货值往下算。"""
    changed = [card.move.head for card, _old, _new in [*result.costs, *result.changes]]
    followed = _origins(window)
    if changed and any(card.posopr == RETURN and card.number not in followed and card.move.head > min(changed) for card in window):
        raise Left(WHY_KIND, "a customer return follows a row whose cost changed")


def _not_behind_the_lot_in_use(window: List[Card], own_moves, now: Optional[stock_chain.Chain]) -> None:
    """先进先出：补录的进货，日期比正在出的那一批还早，而那一批还有剩（前面的出库已经从它取过货）。Express 手工存这样一张时回不回头
    重排，没有样本（客户账套副本里看得到的是不回头）；这种链不重走，照以前的写法把新的一批排在后面。"""
    for move in own_moves:
        if move.qty <= 0:
            continue
        after = next((card for card in window if card.move.head > move.head), None)
        if after is not None:
            head, bal = stock_chain.unmark(str(after.raw.get("MLOTNUM") or ""))[0], _dec(after.raw.get("MREMBAL"))
            if head == after.move.head and bal == after.move.qty:
                continue   # 后面那一行是还一个没动的第一批（记的是它自己）：前面没有出库取过它，补录的这一批排到它前面就是了
        elif now is not None:
            head, bal = now.head, now.bal
        else:
            continue
        if head not in ("", stock_chain.EMPTY_HEAD) and head > move.head and bal > 0:
            raise Left(WHY_KIND, "receipt dated before the lot in use")


def replay_without(account_dir, cards: stock_chain.Cards, slot, gone: set, since, *, method: str, digits: int,
                   standard: Decimal, now: Optional[stock_chain.Chain] = None, cascade: bool = False,
                   values: Optional[Values] = None) -> Optional[Result]:
    """作废：把 ``gone``（行号，1 起）这几行拿掉，这条链从它们的第一行起重走 → 要改的旧行与走完的链；后面没有别的行回 None。
    Express 作废补录的单，后面旧单的成本与凭证全部退回（12-26 真机 a3 / s2 / k4 / f3 / f4）。同样先证明现有的数（连同要作废的行）走得出来。"""
    window = read_cards(account_dir, cards, slot, since, method=method, digits=digits)
    lost = [card for card in window if card.number in gone]
    if not lost:
        return None
    window = [card for card in window if card.move.head >= lost[0].move.head]
    if method == stock_chain.FIFO and any(card.move.qty > 0 for card in lost):   # 拿掉的这一批补过前面卖超的出库：那几张也要退回
        window = [*_owed_from(account_dir, cards, slot, lost[0].raw["DOCDAT"], lost[0].move.head, method=method, digits=digits,
                               gone={card.move.head for card in lost if card.move.qty > 0}), *window]
    main = account_rules.main_location(account_dir)
    moved = [(card.move.head, str(card.raw.get("LOCCOD") or "").strip() or main, -card.move.qty, Decimal(0)) for card in lost]
    if method == stock_chain.FIFO:
        after = [card for card in window if card.number not in gone and card.move.head > lost[0].move.head]
        covered = _covered_by_a_count(after, _recounted(account_dir, cards, after, moved, method))
        if covered:
            more = _owed_from(account_dir, cards, slot, lost[0].raw["DOCDAT"], lost[0].move.head, method=method, digits=digits, gone=covered)
            window = sorted({card.number: card for card in [*more, *window]}.values(), key=lambda card: card.move.head)
    kept = [card for card in window if card.number not in gone]
    if not kept:
        _found({}, values)
        return None
    if len(window) > LIMIT:
        raise Left(WHY_LONG, f"{len(window)} rows")
    has_change = all("VALCHG" in card.raw for card in window)
    by_number = {card.number: card for card in window}
    try:
        chain, lots = _explained(account_dir, cards, slot, window, now, method=method, digits=digits, standard=standard)
    except Left:
        chain, lots = _took_before_a_late_receipt(account_dir, cards, slot, window, lost, now, method=method, digits=digits, standard=standard)
    heads = {card.move.head for card in lost}
    if method == stock_chain.FIFO and chain.head in heads:   # 起点就在拿掉的这一批上、已经出过几件：跟不上
        raise Left(WHY_UNEXPLAINED, "the voided lot was in use before the first row")
    kept, lots = _revalued(kept, chain, [lot for lot in lots if lot.head not in heads], values, method, digits)
    kept, lots = _relotted(kept, _recounted(account_dir, cards, kept, moved, method), lots, chain)
    sources = {card.number: card.source for card in kept}
    seen, end, left = _walk(kept, [], chain, lots, method=method, digits=digits, standard=standard)
    result = Result(end, left, {}, method=method)
    for one in seen:
        _diff(by_number[one.move.ref], one, result, digits, has_change, sources.get(one.move.ref, ""))
    _no_return_after_a_change(kept, result)
    if result.transfers and not cascade:
        raise Left(WHY_KIND, "a transfer follows a row whose cost changed")
    return result


def _took_before_a_late_receipt(account_dir, cards, slot, window: List[Card], lost: List[Card], now, *, method: str, digits: int,
                                standard: Decimal) -> Tuple[stock_chain.Chain, List[stock_chain.Lot]]:
    """先进先出：要拿掉的出库写完以后，才有人在 Express 手工补录日期排在中间的进货。那样存的时候不回头改旧出库，所以这张的成本按现在的卡走不出来；
    作废它时 Express 从它那里起重取（12-26 真机 N7 r3）。它自己照「写的时候账上还没有后来那几批」走得出来、后面剩下的行也都走得出来，才重取。"""
    rest = window[len(lost):]
    if method != stock_chain.FIFO or window[:len(lost)] != lost or not rest or any(card.move.qty >= 0 for card in lost):
        raise Left(WHY_UNEXPLAINED, lost[0].docnum)
    chain, lots = _lots_after(account_dir, cards, slot, _recorded(window[0], method))
    since = min(card.number for card in lost)
    late = {row.head for row in cards.receipts({slot[0]})[slot[0]] if row.number + 1 > since}
    seen, _end, _left = stock_replay.walk([card.move for card in lost], chain, [lot for lot in lots if lot.head not in late], method=method,
                                          digits=digits, standard=standard)
    by_number = {card.number: card for card in lost}
    if not late or not all(_same(one, by_number[one.move.ref], "VALCHG" in lost[0].raw) for one in seen):
        raise Left(WHY_UNEXPLAINED, lost[0].docnum)
    _explained(account_dir, cards, slot, rest, now, method=method, digits=digits, standard=standard)
    return chain, lots


def replay_changed(account_dir, cards: stock_chain.Cards, slot, values: Values, since, *, method: str, digits: int,
                   standard: Decimal, now: Optional[stock_chain.Chain] = None) -> Result:
    """跨仓连带：调出行的成本变了，调入仓这条链从调入行起重走 → 要改的旧行与走完的链。``values``：(调拨单号, 行号) → 调入行的新货值
    （= 同一张单调出行的新成本）；``since``：最早那张调拨的日期。先证明现有的数走得出来；调入行找不到抛 :class:`Left`。
    真机 6c：补录让 01 仓调出成本 500 → 1,250（先进先出 2,000），调入行同改，02 仓后面的出库 300 → 750（1,200），凭证同改。
    这个仓后面再调出去的（真机 W3：01 → 02 → 03）由 :func:`carry` 接着往下带。"""
    window = read_cards(account_dir, cards, slot, since, method=method, digits=digits)
    first = next((at for at, card in enumerate(window) if card.posopr == TRANSFER_IN and _line_key(card) in values), None)
    if first is None:
        _found({}, values)
    window = window[first:]
    if method == stock_chain.FIFO:   # 调入的这一批先补了前面卖超的出库：那几张的成本也跟着变，从欠货的第一张起
        window = [*_owed_from(account_dir, cards, slot, window[0].raw["DOCDAT"], window[0].move.head, method=method, digits=digits,
                               gone={window[0].move.head}), *window]
    if len(window) > LIMIT:
        raise Left(WHY_LONG, f"{len(window)} rows")
    has_change = all("VALCHG" in card.raw for card in window)
    chain, lots = _explained(account_dir, cards, slot, window, now, method=method, digits=digits, standard=standard)
    fresh, lots = _revalued(window, chain, lots, values, method, digits)
    by_number = {card.number: card for card in fresh}
    seen, end, left = _walk(fresh, [], chain, lots, method=method, digits=digits, standard=standard)
    result = Result(end, left, {}, method=method)
    for one in seen:
        _diff(by_number[one.move.ref], one, result, digits, has_change)
    _no_return_after_a_change(fresh, result)
    return result


def _covered_by_a_count(window: List[Card], after: List[Card]) -> set:
    """差数要变的盘盈里，一进来就先补了前面卖超的那几批（行上记着自己、不足整批）：前面取过它的出库也要重走。"""
    now = {card.number: card.move for card in after}
    return {card.move.head for card in window if card.move.qty > 0 and now[card.number] != card.move and card.posopr == COUNT_GAIN
            and _dec(card.raw.get("MREMBAL")) < card.move.qty}


def _relotted(before: List[Card], after: List[Card], lots: List[stock_chain.Lot], start: stock_chain.Chain) -> Tuple[List[Card], List[stock_chain.Lot]]:
    """盘点差数变了，已经从账上读来、还没轮到的那一批（盘盈）跟着换数量；不再是盘盈的拿掉。新翻成盘盈的由窗口里的行自己排进去。"""
    now = {card.number: card.move for card in after}
    changed = {card.move.head: now[card.number] for card in before if now[card.number] != card.move}
    if start.head in changed and start.bal > 0:   # 起点正在出的就是这一批：前面出掉过几件跟不上
        raise Left(WHY_UNEXPLAINED, "the lot of a count was in use before the first row")
    kept = [lot._replace(head=changed[lot.head].head, qty=changed[lot.head].qty, value=changed[lot.head].value, price=changed[lot.head].price)
            if lot.head in changed else lot for lot in lots if lot.head not in changed or changed[lot.head].qty > 0]
    return after, kept


def _held(account_dir, code: str, place: str) -> Tuple[Decimal, Optional[str]]:
    """(账上此刻的结存, 数哪个仓的行)：没有分仓结存表的老账套看主档总结存、所有的行（实盘数记的也是总数）。"""
    from .dbf_stock import _location_balances

    found = _location_balances(account_dir, {(code, place)})
    if stock_location._file(account_dir, stock_location.TABLE) is not None:
        return found.get((code, place), Decimal(0)), place
    table = stock_location._open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        return next((_dec(rec["TOTBAL"]) for rec in stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", {code})
                     if stock_location._text(rec, "STKCOD") == code), Decimal(0)), None
    finally:
        table.close()


def _on_hand_before(account_dir, cards: stock_chain.Cards, card: Card, place: Optional[str], held: Decimal, method: str, digits: int) -> Decimal:
    """这一行之前这个仓有多少：账上此刻的结存 ``held``，减去它自己与排在它后面的各行（含调拨、含正在作废的）。"""
    code = str(card.raw.get("STKCOD") or "").strip()
    since = read_cards(account_dir, cards, (code, place), card.raw["DOCDAT"], method=method, digits=digits)
    return held - sum((_dec(one.raw.get("XTRNQTY")) * (1 if one.posopr in stock_location.SIGNED_POSOPR or one.posopr in stock_chain.RECEIPT_POSOPR else -1)
                       for one in since if one.move.head >= card.move.head), Decimal(0))


def _adds_up(account_dir, card: Card, before: Decimal, method: str) -> bool:
    """这张盘点「之前的结存 + 差数」是不是实盘数。后来才分仓计价的，仓链与结存不是一个数，Express 照仓链算（12-29 真机 S10）。"""
    counted = _dec(card.raw.get("PHYBAL"))
    return _near(before + card.move.qty, counted) or method == stock_chain.AVERAGE and stock_chain.applies(account_dir) \
        and _near(_dec(card.raw.get("MREMBAL")) + card.move.qty, counted)


def count_adds_up(account_dir, docnum: str, code: str, loccod: str, seqnum: str) -> bool:
    """这张盘点的这一行，差数与实盘数还对得上吗。前面的单让差数跟着变的一直对得上；有人在 Express 改过差数的对不上——Express 只改差数、实盘数不动
    （12-30 真机 F9：-12 改成 -10，实盘仍记 3，重算结存又变回 -12）。"""
    place, digits = loccod or account_rules.main_location(account_dir), price_digits.places(account_dir)
    method = stock_chain.methods(account_dir, {code})[code]
    held, place = _held(account_dir, code, place)
    cards = stock_chain.Cards(account_dir)
    day = min((day for day, posopr, _number in _moves_of(cards, code) if posopr in COUNTS), default=None)
    if day is None:
        return False
    for card in read_cards(account_dir, cards, (code, place), day, method=method, digits=digits):
        if card.docnum == docnum and str(card.raw.get("SEQNUM") or "").strip() == seqnum and card.posopr in COUNTS:
            return card.raw.get("PHYBAL") is not None and _adds_up(account_dir, card, _on_hand_before(account_dir, cards, card, place, held, method, digits), method)
    return False


def _moves_of(cards: stock_chain.Cards, code: str):
    cards.index_moves({code})
    return cards._moves[code]


def _new_difference(account_dir, cards, card: Card, place: str, owing: Decimal, method: str, digits: int) -> Optional[Decimal]:
    """这张盘点的差数该是几；老版本 CC 没记实盘数、认不出差数从哪来的回 None（不动它）。

    账上的差数本来就等于「实盘 − 排到它时的结存」的，照变动量改。不等于的（以前的 CC、Express 手工存，插单时都没让差数跟着变）：这一笔进来
    正好对上了就不用改（作废当初插进来的那张）；还对不上的不重算、提示（12-30 审查：原来只按变动量推，作废后仓里少 1 个）。"""
    was, counted = card.move.qty, card.raw.get("PHYBAL")
    if counted is None:
        return None
    counted = _dec(counted)
    held, place = _held(account_dir, str(card.raw.get("STKCOD") or "").strip(), place)
    before = _on_hand_before(account_dir, cards, card, place, held, method, digits)
    if _adds_up(account_dir, card, before, method):
        return was - owing
    if not counted and was > 0:
        return None
    if _near(before + owing + was, counted):
        return was
    raise Left(WHY_UNEXPLAINED, f"the count {card.docnum} does not add up to what was counted")


def _recounted(account_dir, cards: stock_chain.Cards, window: List[Card], moved: Iterable[Moved], method: str) -> List[Card]:
    """前面插进来（或作废拿掉）一张单，后面那张盘点的差数跟着变：盘点行记着实盘数（PHYBAL），差数 = 实盘 − 排到它时的结存，盘完仓里还是实盘那么多
    （12-30 真机 E1–E9：领用、赊销都一样，同一天、隔一天都一样，分不分仓计价都一样；不分仓时手工存那一刻不改，重算结存才改，照重算后的）。
    每个仓只有后面第一张盘点变，它把变动全吸收了，再往后的行不受影响。盘亏翻成盘盈的，按这个仓最近一次进货的单价（同盘点当天那样）；本来就是盘盈的
    照它自己的单价（可能是人填的），翻成盘亏又翻回来的认留在 LUNITPR 上的那个。"""
    from .dbf_stock import _lots

    main, digits = account_rules.main_location(account_dir), price_digits.places(account_dir)
    waiting, out, twice = sorted(moved), [], {(head[:8], place) for head, place, _qty, _price in moved if head[8:9] in COUNTS}
    counts = [(card.move.head[:8], str(card.raw.get("LOCCOD") or "").strip() or main) for card in window if card.posopr in COUNTS]
    owing: Dict[str, Decimal] = {}
    received: Dict[str, Tuple[str, Decimal]] = {}   # 仓 → 本单带来的最近一批进货 (批号, 单价)
    for card in sorted(window, key=lambda one: one.move.head):
        while waiting and waiting[0][0] < card.move.head:
            head, place, qty, price = waiting.pop(0)
            owing[place] = owing.get(place, Decimal(0)) + qty
            if qty > 0 and head[8:9] == PURCHASE:
                received[place] = (head, price)
        place = str(card.raw.get("LOCCOD") or "").strip() or main
        qty = None
        if card.posopr in COUNTS and owing.get(place):
            if (card.move.head[:8], place) in twice:   # 同一天同一仓盘了两次：盈排在亏前面，Express 重算后以哪张为准没有样本
                raise Left(WHY_KIND, f"another count of the same day before {card.docnum}")
            code = str(card.raw.get("STKCOD") or "").strip()
            qty = _new_difference(account_dir, cards, card, place, owing[place], method, digits)
        if qty is not None and qty == card.move.qty:
            owing.pop(place)
        elif qty is not None:
            if (qty >= 0) != (card.posopr == COUNT_GAIN) and counts.count((card.move.head[:8], place)) > 1:   # 翻了盈亏，两张的先后跟着换
                raise Left(WHY_KIND, f"another count of the same day as {card.docnum}")
            stocked = _dec(card.raw.get("MREMBAL")) + sum(owing.values()) > 0   # 排到这张盘点时，链上还有没有货
            owing.pop(place)
            posopr, value, price, source = COUNT_LOSS, Decimal(0), Decimal(0), ""
            own = card.move.price if card.move.qty > 0 else _dec(card.raw.get("LUNITPR")) if _dec(card.raw.get("LOTBAL")) > 0 else Decimal(0)
            if card.posopr == COUNT_GAIN and not card.move.qty:
                own = own or _dec(card.raw.get("XUNITPR"))
            if qty >= 0 and (own or card.move.qty > 0):
                posopr, price, source = COUNT_GAIN, own, str(card.raw.get("RDOCNUM") or "").rstrip()
                value = _q2(qty * price)
            elif qty >= 0:
                posopr, found = COUNT_GAIN, _lots(account_dir, {(code, place)}, card.raw["DOCDAT"]).get((code, place))
                if not found and method == stock_chain.AVERAGE and stocked:   # 没有进货行可挂：按均价，就是这一行原来的单价；货已取光的没有均价，按 0（写盘点时也这样）
                    price = _dec(card.raw.get("XUNITPR"))
                price, source = (found[0], f"{found[1]:<12}{found[2]}") if found else (price, source)
                if place in received and (not found or received[place][0][:8] >= f"{found[3]:%Y%m%d}"):
                    price, source = received[place][1], received[place][0][9:]
                price = price_digits.rounded(price, digits)
                value = _q2(qty * price)
            head = stock_chain.lot_id(card.raw["DOCDAT"], posopr, card.raw.get("DOCNUM") or "", card.raw.get("SEQNUM") or "")
            card = Card(card.number, card.raw, replace(card.move, head=head, qty=qty, value=value, price=price), source)
        out.append(card)
    return out


def _line_key(card: Card) -> Tuple[str, int]:
    return card.docnum, int(str(card.raw.get("SEQNUM") or "0").strip() or 0)


def _found(seen, values: Optional[Values]) -> None:
    if set(values or {}) - set(seen):
        raise Left(WHY_UNEXPLAINED, "the line the transfer came in on is not on the card")


def _revalued(window: List[Card], chain: stock_chain.Chain, lots: List[stock_chain.Lot], values: Optional[Values], method: str,
              digits: int) -> Tuple[List[Card], List[stock_chain.Lot]]:
    """窗口里被连带的调入行换成新货值；先进先出排在后面、还没轮到的那几批（从账上读来的旧货值）一起换。"""
    if not values:
        return window, lots
    out, moves = [], {}
    for card in window:
        key = _line_key(card)
        if card.posopr == TRANSFER_IN and key in values:
            value = _q2(values[key])
            card = Card(card.number, card.raw, replace(card.move, value=value, price=stock_chain.lot_price(value, card.move.qty, digits)))
            moves[key] = card.move
        out.append(card)
    _found(moves, values)
    fresh = {move.head: move for move in moves.values()}
    if method == stock_chain.FIFO and chain.head in fresh:   # 起点就在这一批上、已经出过几件：出过的那几件不在窗口里，跟不上
        raise Left(WHY_UNEXPLAINED, "the lot that came in was in use before the first row")
    return out, [lot._replace(value=fresh[lot.head].value, price=fresh[lot.head].price) if lot.head in fresh else lot for lot in lots]


def carry(first: Dict[tuple, Result], solvers: Dict[tuple, Callable], more: Callable, own: Iterable[Tuple[Any, str, str]] = ()) -> Dict[tuple, Result]:
    """跨仓连带，几个仓都行：一条链里调出行的成本变了，同一张单的调入行换成新货值、调入仓的链重走；那个仓后面又调出去的接着往下带，
    直到没有新的变化（12-26 真机 6c 两个仓、12-27 真机 W3 三个仓）→ 各条链最后的结果。

    ``first``：本单自己动的链各自重走的结果（同一件货）；``solvers``：链 → ``(连带来的新货值, 最早那张调拨的日期) → Result``，
    ``more(链)`` 给出本单没动的仓的；``own``：本单自己的调拨 (日期, 调出仓, 调入仓)。
    同一天里几张调拨绕成圈（01 → 02 又 02 → 01）时谁先谁后定不了（当天调入都排在调出前面），没有样本：抛 :class:`Left`。"""
    results, given = dict(first), {}
    solvers = dict(solvers)
    for _round in range(CARRY_ROUNDS):
        wanted: Dict[tuple, Tuple[Values, Any]] = {}
        hops = list(own)
        for slot, result in results.items():
            for card, _old, new in result.transfers:
                if card.posopr != TRANSFER_OUT:
                    continue
                target, day = str(card.raw.get("PEOPLE") or "").strip(), card.raw["DOCDAT"]
                values, since = wanted.get((slot[0], target), ({}, day))
                wanted[slot[0], target] = ({**values, _line_key(card): new}, min(since, day))
                hops.append((day, slot[1], target))
        _no_circle(hops)
        stale = [slot for slot in {**wanted, **given} if wanted.get(slot, ({}, None))[0] != given.get(slot, ({}, None))[0]]
        if not stale:
            return {slot: result for slot, result in results.items() if slot in first or slot in given}
        for slot in stale:
            values, since = wanted.get(slot, ({}, None))
            if slot not in solvers:
                solvers[slot] = more(slot)
            result = None
            if values or slot in first:
                result = solvers[slot](values, since)
            given[slot] = (values, since)
            if not values:
                del given[slot]
            if result is None:
                results.pop(slot, None)
            else:
                results[slot] = result
    raise Left(WHY_LONG, "transfers do not settle")


def _no_circle(hops: List[Tuple[Any, str, str]]) -> None:
    """同一天的调拨连起来不能回到出发的仓。"""
    days: Dict[Any, Dict[str, set]] = {}
    for day, source, target in hops:
        days.setdefault(day, {}).setdefault(source, set()).add(target)
    for ways in days.values():
        for start in ways:
            seen, ahead = set(), list(ways[start])
            while ahead:
                place = ahead.pop()
                if place == start:
                    raise Left(WHY_KIND, "transfers of one day go round in a circle")
                if place not in seen:
                    seen.add(place)
                    ahead += ways.get(place, ())


def _owed_from(account_dir, cards, slot, docdat, first_own: str, *, method: str, digits: int, lot: str = "",
               gone: Iterable[str] = ()) -> List[Card]:
    """先进先出：从此刻往回，连着欠货的那几张出库（最早的一张在前）。往回按月取，取到不欠货的一行为止。"""
    out: List[Card] = []
    upto = docdat + _dt.timedelta(days=1)   # 单据当天排在本单之前的也看
    for _round in range(24):
        since = (upto - _dt.timedelta(days=31)) if _round else docdat - _dt.timedelta(days=31)
        rows = [card for card in read_cards(account_dir, cards, slot, since, method=method, digits=digits, before=upto)
                if card.move.head < first_own]
        for card in reversed(rows):
            if not _short(card, lot, gone):
                return out
            out.insert(0, card)
            if len(out) > BACK_LIMIT:
                raise Left(WHY_LONG, "issues waiting for stock")
        code = slot[0]
        if not any(day < since for day, _posopr, _number in cards._moves[code]):
            return out
        upto = since
    raise Left(WHY_LONG, "issues waiting for stock")


def _diff(card: Card, seen: stock_replay.Seen, result: Result, digits: int, has_change: bool, by_source: str = "") -> None:
    """这一行重走后与账上不同的地方 → 记进结果；还不会改的行型抛 :class:`Left`。"""
    raw, posopr = card.raw, card.posopr
    swap: Dict[str, Tuple[Any, Any]] = {}

    def put(name: str, value) -> None:
        if name not in raw:
            return
        old = raw[name]
        if isinstance(value, str):
            if str(old or "").rstrip() != value.rstrip():
                swap[name] = (old, value)
        elif not _near(_dec(old), value):
            swap[name] = (old, float(value))

    if not _first_lot(seen, raw):
        put("MREMBAL", seen.before.bal)
        put("MREMVAL", seen.before.val)
        if not (seen.blank and seen.head and not str(raw.get("MLOTNUM") or "").strip()):   # 空着的不改成「-」：头一张欠货的就是空着的
            put("MLOTNUM", seen.head)
    loc = str(raw.get("LOCCOD") or "").strip()
    was = _dec(raw.get("XTRNQTY"))
    if posopr in COUNTS and seen.move.qty != was:   # 差数跟着变了（:func:`_recounted`）
        qty, gain = seen.move.qty, seen.move.qty >= 0
        value = seen.move.value if gain else -seen.cost
        # 盘盈补回负结存时差额并进对方科目那一行（12-26 真机 B23）：凭证与货值都按「货值 + 差额」走
        old_value = _dec(raw.get("XTRNVAL")) + (_dec(raw.get("VALCHG")) if has_change else Decimal(0))
        trade = qty * _dec(raw.get("TRNQTY")) / was if was else qty
        unit = seen.move.price if gain else price_digits.rounded(seen.cost / -qty, digits)
        put("POSOPR", COUNT_GAIN if gain else COUNT_LOSS)
        put("XTRNQTY", qty)
        put("TRNQTY", trade)
        put("XTRNVAL", value)
        put("TRNVAL", value)
        put("XUNITPR", unit)
        put("UNITPR", price_digits.rounded(unit * qty / trade, digits) if trade else unit)
        put("RDOCNUM", by_source)
        if gain:   # 盘盈行的 NETVAL 是货值；翻成盘亏时留着原数（12-30 真机 E9b、F5b、F5d）
            put("NETVAL", value)
        # 这一批自己记着数量的跟着改，翻成盘亏时留着原数。盘亏翻成盘盈的：先进先出记上这一批（12-30 真机 F5），平均成本不记（E9）
        if gain and (_dec(raw.get("LOTBAL")) > 0 or result.method == stock_chain.FIFO):
            put("LOTBAL", qty)
            put("LOTVAL", value)
            put("LUNITPR", unit)
        if seen.change and not has_change:
            raise Left(WHY_KIND, "a count that makes up a shortage changes")
        put("VALCHG", seen.change)
        new_value = value + seen.change
        result.costs.append((card, -old_value, -new_value))
        result.worth.append((raw["DOCDAT"], loc, new_value - old_value))
        result.shifts.append((raw["DOCDAT"], loc, qty - was))
    elif seen.move.qty < 0:
        old_cost = abs(_dec(raw.get("XTRNVAL")))
        if not _near(old_cost, seen.cost):
            supplier = posopr == SUPPLIER_RETURN and result.method == stock_chain.AVERAGE   # 先进先出的退供应商没有样本
            if posopr not in COST_SEQIT and posopr != TRANSFER_OUT and not supplier:
                raise Left(WHY_KIND, f"POSOPR {posopr}")
            qty, trade = -seen.move.qty, abs(_dec(raw.get("TRNQTY")))
            sign = -1 if min(_dec(raw.get("XTRNVAL")), _dec(raw.get("XTRNQTY"))) < 0 else 1   # 调减、盘亏在表里带负号（真机 JU0000001：-100 → -250）；货值成过 0 的看数量
            put("XTRNVAL", sign * seen.cost)
            put("XUNITPR", price_digits.rounded(seen.cost / qty, digits) if qty else Decimal(0))
            if supplier:   # UNITPR / TRNVAL 是退给供应商的价，不动；LOTVAL 记退的货值，LUNITPR 记与它的差额（真机 GRb：250 − 400 = -150）
                put("LUNITPR", seen.cost - _dec(raw.get("LOTVAL")))
                put("XSALVAL", Decimal(0))
            elif posopr != SALE:   # 领用、调减的 UNITPR / TRNVAL 就是成本（交易单位的单价）；销货的是售价，不动
                put("TRNVAL", sign * seen.cost)
                put("UNITPR", price_digits.rounded(seen.cost / trade, digits) if trade else Decimal(0))
            (result.transfers if posopr == TRANSFER_OUT else result.costs).append((card, old_cost, seen.cost))
            result.worth.append((raw["DOCDAT"], loc, old_cost - seen.cost))
    else:
        old_value = abs(_dec(raw.get("XTRNVAL")))
        if posopr == TRANSFER_IN and not _near(old_value, seen.move.value):
            # 调入行的货值跟着同一张单调出行的新成本走（``replay_changed``；12-26 真机 6c：调出 500 → 1,250，调入行同改）：成本、
            # 金额、单价与它这一批的货值一起改（调拨行的 UNITPR / TRNVAL / NETVAL 记的也是成本）
            trade = abs(_dec(raw.get("TRNQTY")))
            put("XTRNVAL", seen.move.value)
            put("XUNITPR", seen.move.price)
            put("TRNVAL", seen.move.value)
            put("NETVAL", seen.move.value)
            put("UNITPR", price_digits.rounded(seen.move.value / trade, digits) if trade else Decimal(0))
            put("LOTVAL", seen.move.value)
            put("LUNITPR", seen.move.price)
            result.transfers.append((card, old_value, seen.move.value))
            result.worth.append((raw["DOCDAT"], loc, seen.move.value - old_value))
        if posopr == RETURN and not _near(old_value, seen.move.value):
            # 客户退货退回的货值跟着原销货的新成本走（``_walk``）：这一行的成本、单价与它这一批的货值一起改；UNITPR / TRNVAL 是售价，不动
            put("XTRNVAL", seen.move.value)
            put("XUNITPR", seen.move.price)
            put("LOTVAL", seen.move.value)
            put("LUNITPR", seen.move.price)
            result.costs.append((card, old_value, seen.move.value))
            result.worth.append((raw["DOCDAT"], loc, seen.move.value - old_value))
        # 老表没有 VALCHG 这一栏（真账套都有）：原差额读不到，当 0；重走出差额来就是要改而改不了
        old_change = _dec(raw.get("VALCHG")) if has_change else Decimal(0)
        if not _near(old_change, seen.change):
            if posopr not in (PURCHASE, TRANSFER_IN) or not has_change:
                raise Left(WHY_KIND, f"POSOPR {posopr} cost change")
            put("VALCHG", seen.change)
            result.changes.append((card, old_change, seen.change))
            result.worth.append((raw["DOCDAT"], loc, seen.change - old_change))
    if swap:
        result.swaps.append((card.number, swap))


# ── 凭证 ──────────────────────────────────────────────────────────────────────


def _journal(account_dir, vouchers, view=None) -> Dict[str, List[Tuple[int, dict]]]:
    """这几张凭证的未删分录行：凭证号 → [(行号, 行)]。按 VOUCHER 索引只读这几行，用不了索引整表读。``view``：连同记录器里已记的改动一起看
    （``stock_settle.View``）。"""
    out: Dict[str, List[Tuple[int, dict]]] = {voucher: [] for voucher in vouchers}
    if view is not None:
        for number, row in view.rows("GLJNLIT", "VOUCHER", vouchers).items() if vouchers and view.has("GLJNLIT") else ():
            out[str(row["VOUCHER"] or "").strip()].append((number, row))
        return out
    path = stock_location._file(account_dir, "GLJNLIT")
    if path is None or not vouchers:
        return out
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        found = cdx_lookup.find_many(account_dir, "GLJNLIT", "VOUCHER", sorted(vouchers))
        rows = S.live_rows(table) if found is None else cdx_lookup.records(table, (n for numbers in found.values() for n in numbers))
        names = [name.upper() for name in table.field_names]
        for rec in rows:
            voucher = str(rec["VOUCHER"] or "").strip()
            if voucher in out:
                out[voucher].append((dbf.recno(rec) + 1, {name: rec[name] for name in names}))
    finally:
        table.close()
    return out


def _line(lines, seqit: str, side: str, account: str = "", text: str = "") -> Optional[Tuple[int, dict]]:
    """凭证里那一行：SEQIT 与借贷对得上的只有一行就是它；有几行时要科目也对得上。``text``：摘要要是这一句。"""
    hits = [(number, row) for number, row in lines
            if str(row.get("SEQIT") or "").strip() == seqit and str(row.get("TRNTYP") or "").strip() == side
            and (not text or str(row.get("DESCRP") or "").strip() == text)]
    if text:
        return hits[0] if len(hits) == 1 else None
    # 科目必须对得上：SEQIT 与借贷对得上的只有一行也不算（一张单有增有减时凭证按净额合并，那一行可能是另一个科目的，12-26 审查）
    hits = [(number, row) for number, row in hits if account and str(row.get("ACCNUM") or "").strip() == account]
    return hits[0] if len(hits) == 1 else None


def journal_plan(account_dir, results: Dict[tuple, Result], accounts: Dict[str, Tuple[str, str]], fallback: str,
                 view=None) -> List[Tuple[int, dict, Optional[Decimal]]]:
    """旧单凭证该怎么改 → [(行号, 行, 新金额；None = 打删除标记)]，不记。``accounts``：存货 → (存货科目, 成本科目)。
    找不到该改的行抛 :class:`Left`（带是哪张凭证；调用方把用到它的链去掉再算）。"""
    deltas: Dict[Tuple[str, str, str, str], Decimal] = {}   # (凭证, SEQIT, 借贷, 科目) → 金额加多少；同一行几件货的差额先合起来
    adjust: Dict[Tuple[str, str, str], Decimal] = {}        # (凭证, 存货科目, 成本科目) → 差额变了多少（新 − 旧）
    olds: Dict[Tuple[str, str, str, str], Decimal] = {}     # 同上的键 → 这几件货原来的成本合计（0 = 凭证里本来就没有这一行）
    cards: Dict[Tuple[str, str, str, str], Card] = {}
    stocks: set = set()                                     # deltas 里哪几个键是存货那一边
    net: Dict[Tuple[str, str, str], Decimal] = {}           # (凭证, SEQIT, 科目) → 这个科目的净额变多少（借正贷负）；见 NETTED
    netted: Dict[str, List[Tuple[Card, Decimal]]] = {}      # 同上：凭证 → 改到的各行与原来的成本
    supplier: Dict[Tuple[str, str, str], Decimal] = {}      # 退供应商：(凭证, 存货科目, 成本科目) → 成本变多少
    refills: Dict[str, Dict[str, Decimal]] = {}             # 调入补回负结存：调拨单 → {科目: 净额变多少（借正贷负）}
    before: Dict[str, Decimal] = {}                         # 同上：调拨单 → 原来记着多少差额（绝对值合计）
    rows: Dict[str, dict] = {}
    for slot, result in results.items():
        inventory, cost = accounts[slot[0]]
        for card, old, new in result.costs:
            if card.posopr == SUPPLIER_RETURN:
                supplier[(card.docnum, inventory, cost)] = supplier.get((card.docnum, inventory, cost), Decimal(0)) + new - old
                continue
            debit, credit = COST_SEQIT[card.posopr]
            expense = str(card.raw.get(_COUNTER[card.posopr]) or "").strip() if card.posopr in _COUNTER else cost
            if card.posopr in NETTED:
                # 一张单里可以有增有减、几件货同一个科目：凭证每个科目只有一行净额。按「凭证 + 科目」带符号合起来（借正贷负）再落一次
                if not expense or expense == inventory:
                    raise Left(WHY_VOUCHER, f"{card.docnum} has no other account", card.docnum)
                netted.setdefault(card.docnum, []).append((card, old))
                for account, signed in ((expense, new - old), (inventory, old - new)):
                    net[(card.docnum, debit, account)] = net.get((card.docnum, debit, account), Decimal(0)) + signed
                continue
            taken, given = (inventory, cost) if card.posopr == RETURN else (expense, inventory)   # 借方科目、贷方科目
            stocks.add((card.docnum, debit, S.TRNTYP_DEBIT, taken) if card.posopr == RETURN else (card.docnum, credit, S.TRNTYP_CREDIT, given))
            for key in ((card.docnum, debit, S.TRNTYP_DEBIT, taken), (card.docnum, credit, S.TRNTYP_CREDIT, given)):
                deltas[key] = deltas.get(key, Decimal(0)) + new - old
                olds[key] = olds.get(key, Decimal(0)) + old
                cards.setdefault(key, card)
        for card, old, new in result.changes:
            if card.posopr == TRANSFER_IN:
                accounts_of = refills.setdefault(card.docnum, {})
                for account, signed in ((inventory, new - old), (cost, old - new)):
                    accounts_of[account] = accounts_of.get(account, Decimal(0)) + signed
                before[card.docnum] = before.get(card.docnum, Decimal(0)) + abs(old)
                rows[card.docnum] = card.raw
                continue
            adjust[(card.docnum, inventory, cost)] = adjust.get((card.docnum, inventory, cost), Decimal(0)) + new - old
    from .dbf_stock import _perpetual

    kept_by_count = not (_perpetual(account_dir) if view is None else view.perpetual())   # 定期盘存的账套：出库不记成本凭证，没有该改的行就是对的
    books = _journal(account_dir, {key[0] for key in deltas} | {key[0] for key in adjust} | {key[0] for key in net}
                     | {key[0] for key in supplier} | set(refills), *((view,) if view is not None else ()))
    planned: List[Tuple[Any, dict, Optional[Decimal]]] = []
    missing: Dict[str, list] = {}
    # 几个键可能落到同一行（两件货科目不同、凭证里却合在一行）：先认出各是哪一行，按行把差额合起来，一行只改一次
    lines: Dict[int, Tuple[str, dict, Decimal]] = {}
    for key, delta in deltas.items():
        voucher, seqit, side, account = key
        if not delta:
            continue
        # 存货科目不能记账时写入的是默认存货科目（``fallback``）：这个科目也算对得上
        hit = _line(books[voucher], seqit, side, account) or (_line(books[voucher], seqit, side, fallback) if key in stocks else None)
        if hit is None and kept_by_count:
            continue
        if hit is None and delta > 0 and not olds[key] and account and not any(
                str(row.get("SEQIT") or "").strip() == seqit and str(row.get("TRNTYP") or "").strip() == side for _n, row in books[voucher]):
            # 原来成本是 0、凭证里本来就没有成本行：照 Express 补出来（下面按凭证凑齐借贷）
            missing.setdefault(voucher, []).append((seqit, side, account, delta, cards[key]))
            continue
        if hit is None or hit[1].get("AMOUNT") is None:   # 金额是空白的行（作废过的凭证）不改
            raise Left(WHY_VOUCHER, f"{voucher} {seqit}/{side}", voucher)
        lines[hit[0]] = (voucher, hit[1], lines.get(hit[0], (voucher, hit[1], Decimal(0)))[2] + delta)
    planned += _new_lines(account_dir, missing, books, view)
    planned += _supplier_lines(account_dir, supplier, books, fallback)
    for voucher, moved in refills.items():
        planned += _refill_lines(account_dir, voucher, rows[voucher], moved, books[voucher], before[voucher], view)
    amounts: Dict[str, Dict[int, Decimal]] = {}
    for number, (voucher, row, delta) in lines.items():
        amount = _q2(_dec(row.get("AMOUNT")) + delta)
        if amount < 0:   # 翻成负数的不改
            raise Left(WHY_VOUCHER, f"{voucher} line {number} would be {amount}", voucher)
        amounts.setdefault(voucher, {})[number] = amount
    counted = {voucher for voucher, found in netted.items() if all(card.posopr in COUNTS for card, _old in found)}
    revived = {}
    for voucher in netted:
        change = {account: delta for (one, _seqit, account), delta in net.items() if one == voucher}
        if not kept_by_count and not books[voucher] and not _has_head(account_dir, voucher, view) and _never_had(account_dir, voucher, change, view):
            revived[voucher] = change
    for voucher, change in revived.items():
        planned += _new_netted_voucher(account_dir, netted[voucher][0][0], change, view)
    turned: Dict[int, str] = {}   # 要换借贷方向的行
    for (voucher, seqit, account), delta in net.items():
        if not _q2(delta) or voucher in revived:
            continue
        hits = [(number, row) for number, row in books[voucher]
                if str(row.get("SEQIT") or "").strip() == seqit and str(row.get("ACCNUM") or "").strip() == account]
        if not hits and kept_by_count:
            continue
        if not hits and voucher in counted and books[voucher]:
            # 差数刚好变成 0 时这个科目的行删掉了、凭证里还有别的货的行：又有了就另补一行，不复用删掉的
            from . import dbf_writer
            like = books[voucher][0][1]
            planned.append(("GLJNLIT", dbf_writer._gl_line(voucher, seqit, like.get("VOUDAT"), account, str(like.get("DESCRP") or "").rstrip(),
                                                           S.TRNTYP_DEBIT if delta > 0 else S.TRNTYP_CREDIT, abs(_q2(delta)), str(like.get("DEPCOD") or "").strip(),
                                                           dbf_writer._department_accounts(account_dir)), None))
            continue
        if len(hits) != 1 or hits[0][1].get("AMOUNT") is None:   # 没有这个科目的行（净额原来刚好 0）、有几行、金额空白：不改
            raise Left(WHY_VOUCHER, f"{voucher} {seqit}/{account}", voucher)
        number, row = hits[0]
        was = _dec(row.get("AMOUNT")) * (1 if str(row.get("TRNTYP") or "").strip() == S.TRNTYP_DEBIT else -1)
        now = _q2(was + delta)
        if now and (now > 0) != (was > 0) and voucher in counted:   # 盘亏翻成盘盈：原来那两行借贷对调（12-29 真机 S10 乙、12-30 E9）
            turned[number] = S.TRNTYP_DEBIT if now > 0 else S.TRNTYP_CREDIT
        elif now and (now > 0) != (was > 0):   # 净额要从一边翻到另一边：Express 怎么写没有样本，不改
            raise Left(WHY_VOUCHER, f"{voucher} {account} would turn from {was} to {now}", voucher)
        amounts.setdefault(voucher, {})[number] = abs(now)
    issues = {key[0] for key, card in cards.items() if card.posopr == ISSUE} | set(netted)
    for voucher, found in amounts.items():
        live = {number for number, _row in books[voucher]}
        if voucher in issues and set(found) == live and not any(found.values()):
            # 领用、调减、盘亏的成本回到 0、整张凭证都成了 0：Express 把凭证单头与分录行打删除标记（12-26 真机 N3 q3；12-29 真机 S9 的
            # JU0000001、TK0000008，金额留着）
            head = _head_number(account_dir, voucher, view)
            if head is None:
                raise Left(WHY_VOUCHER, f"{voucher} has no voucher head", voucher)
            planned.append(("GLJNL!", {"number": head}, None))
            planned += [(number, row, None) for number, row in books[voucher]]
        else:   # 销货等：减到 0 的成本行打删除标记、金额留着，凭证别的行不动（12-26 真机 P/t2：SEQIT 8、9 两行）
            planned += [(number, {**row, SIDE: turned.get(number)}, found[number] or None) for number, row in books[voucher] if number in found]
    for (voucher, inventory, cost), delta in adjust.items():
        if not delta:
            continue
        # 存货那一条可能在贷方（差额比进货额还大的那一张，``purchase_lines.cost_change``）：借贷两边都找，带符号算完再定借贷
        stock = next((hit for side in (S.TRNTYP_DEBIT, S.TRNTYP_CREDIT) for account in (inventory, fallback)
                      for hit in [_line(books[voucher], S.SEQIT["purchase"], side, account)] if hit is not None), None)
        # 调整那一行平常在借方；卖超的那几个按标准成本出、比进价贵时差额反过来，记在贷方（12-26 真机 Q/u1 的 RR0000123：贷 300）
        change = next((hit for side in (S.TRNTYP_DEBIT, S.TRNTYP_CREDIT)
                       for hit in [_line(books[voucher], S.SEQIT["cost_change"], side, text=COST_CHANGE_TEXT)] if hit is not None), None)
        credit = change is not None and str(change[1].get("TRNTYP") or "").strip() == S.TRNTYP_CREDIT
        if stock is not None and stock[1].get("AMOUNT") is None:
            raise Left(WHY_VOUCHER, f"{voucher} cost change line", voucher)
        was = Decimal(0) if stock is None else \
            _dec(stock[1].get("AMOUNT")) * (1 if str(stock[1].get("TRNTYP") or "").strip() == S.TRNTYP_DEBIT else -1)
        debit = _q2(was + delta)
        less = _q2((_dec(change[1].get("AMOUNT")) * (-1 if credit else 1) if change else Decimal(0)) - delta)   # 带符号：借正贷负
        if change is not None and less and (less < 0) != credit:   # 活着的调整行要从一边翻到另一边：没有样本
            raise Left(WHY_VOUCHER, f"{voucher} cost change would be {debit}/{less}", voucher)
        if stock is not None:
            # 存货那一行减到 0：打删除标记、金额留着（12-26 真机 Q/u1、u3 的 RR0000124），不写 0.00
            planned.append((stock[0], stock[1], debit or None))
        elif debit:
            # 存货那一行当初金额是 0、没写出来（差额刚好等于进货额）：现在要有数了，照样补一行。要有这张凭证别的行才补得出日期与摘要
            if not books[voucher] or change is None:
                raise Left(WHY_VOUCHER, f"{voucher} has no stock line", voucher)
            from . import dbf_writer
            row = next(line for _n, line in books[voucher] if str(line.get("DESCRP") or "").strip() != COST_CHANGE_TEXT) \
                if any(str(line.get("DESCRP") or "").strip() != COST_CHANGE_TEXT for _n, line in books[voucher]) else change[1]
            # 摘要用调整那一句，不是原单的摘要（12-26 真机 Q/u2：追加一行 SEQIT 0、摘要「ปรับต้นทุนโดยโปรแกรม」）
            planned.append(("GLJNLIT", dbf_writer._gl_line(voucher, S.SEQIT["purchase"], row.get("VOUDAT"), inventory,
                                                           COST_CHANGE_TEXT,
                                                           S.TRNTYP_DEBIT if debit > 0 else S.TRNTYP_CREDIT, abs(debit),
                                                           str(row.get("DEPCOD") or "").strip(), dbf_writer._department_accounts(account_dir)), None))
        if change is not None:
            # 差额没了：调整行打删除标记、金额留着（真机 N2 p2 借方那行；Q/u2 贷方那行同样不再算数）
            planned.append((change[0], change[1], abs(less) or None))
        elif less:
            # 旧进货原来没有差额、重走后有了：补一行借成本科目（差额反过来时记贷方，真机 Q/u3：另追加一行新的，不复用删掉的），格式同我们写新进货时的那一行（真机 RR0000123：SEQIT 1、摘要是 Express
            # 自己那句）。Express 给旧进货补这一行时放在哪没有样本（缺样本单 N2）；按 SEQIT 与摘要认行，不靠位置
            from . import dbf_writer
            row = stock[1]
            planned.append(("GLJNLIT", dbf_writer._gl_line(voucher, S.SEQIT["cost_change"], row.get("VOUDAT"), cost, COST_CHANGE_TEXT,
                                                           S.TRNTYP_DEBIT if less > 0 else S.TRNTYP_CREDIT, abs(less),
                                                           str(row.get("DEPCOD") or "").strip(),
                                                           dbf_writer._department_accounts(account_dir)), None))
    return planned


def _supplier_lines(account_dir, supplier: Dict[Tuple[str, str, str], Decimal], books, fallback: str) -> list:
    """退供应商的凭证（见 :data:`SUPPLIER_RETURN`）：存货贷方改成新成本，与退的钱之差记在 SEQIT 2、摘要空着的那一行。"""
    from . import dbf_writer

    out: list = []
    for (voucher, inventory, cost), delta in supplier.items():
        if not _q2(delta):
            continue
        stock = _line(books[voucher], SUPPLIER_RETURN_SEQIT, S.TRNTYP_CREDIT, inventory) or \
            _line(books[voucher], SUPPLIER_RETURN_SEQIT, S.TRNTYP_CREDIT, fallback)
        amount = _q2(_dec(stock[1].get("AMOUNT")) + delta) if stock is not None and stock[1].get("AMOUNT") is not None else Decimal(-1)
        gap = [(number, row) for number, row in books[voucher] if str(row.get("SEQIT") or "").strip() == SUPPLIER_DIFFERENCE_SEQIT
               and str(row.get("ACCNUM") or "").strip() == cost and not str(row.get("DESCRP") or "").strip()]
        if amount <= 0 or len(gap) > 1 or gap and gap[0][1].get("AMOUNT") is None:
            raise Left(WHY_VOUCHER, f"{voucher} supplier return lines", voucher)
        was = _dec(gap[0][1].get("AMOUNT")) * (1 if str(gap[0][1].get("TRNTYP") or "").strip() == S.TRNTYP_DEBIT else -1) if gap else Decimal(0)
        now = _q2(was + delta)   # 借正贷负：成本比退的钱多出来的
        if was and now and (was > 0) != (now > 0):   # 从一边翻到另一边：没有样本
            raise Left(WHY_VOUCHER, f"{voucher} supplier return would turn from {was} to {now}", voucher)
        out.append((stock[0], stock[1], amount))
        if gap:
            out.append((gap[0][0], gap[0][1], abs(now) or None))
        elif now:
            out.append(("GLJNLIT", dbf_writer._gl_line(voucher, SUPPLIER_DIFFERENCE_SEQIT, stock[1].get("VOUDAT"), cost, "",
                                                       S.TRNTYP_DEBIT if now > 0 else S.TRNTYP_CREDIT, abs(now),
                                                       next((str(row.get("DEPCOD") or "").strip() for _n, row in books[voucher]
                                                             if str(row.get("DEPCOD") or "").strip()), ""),
                                                       dbf_writer._department_accounts(account_dir)), None))
    return out


def refill_voucher(account_dir, voucher: str, day, moved: Dict[str, Decimal], depcod: str = "") -> List[Tuple[str, dict]]:
    """平均成本的调入补回负结存：Express 给这张调拨新建的凭证——单头（日记账 00）与各科目一行（贷方在前，借正贷负）。直写与重算共用。
    分部门的科目带单上的部门（同进货的差额行）。"""
    from . import dbf_stock, dbf_writer

    lines = sorted(((account, _q2(signed)) for account, signed in moved.items() if _q2(signed)), key=lambda one: one[1])
    if not lines:
        return []
    today = _dt.date.today()
    departmental = dbf_writer._department_accounts(account_dir)
    return [("GLJNL", {"JNLTYP": dbf_stock.GENERAL_JOURNAL, "VOUDAT": day, "VOUCHER": voucher, "DESCRP": COST_CHANGE_TEXT, "TRNSTAT": "P",
                       "DOCSTAT": "N", "CREBY": S.PEARNLY_USERID, "CREDAT": today, "USERID": S.PEARNLY_USERID, "CHGDAT": today}),
            *(("GLJNLIT", dbf_writer._gl_line(voucher, TRANSFER_SEQIT, day, account, COST_CHANGE_TEXT,
                                              S.TRNTYP_DEBIT if signed > 0 else S.TRNTYP_CREDIT, abs(signed), depcod, departmental))
              for account, signed in lines)]


def _refill_lines(account_dir, voucher: str, raw: dict, moved: Dict[str, Decimal], lines, before: Decimal, view=None) -> list:
    """旧调拨的差额变了（12-27 真机 RLb）：没了——单头与各行都打删除标记、金额留着；又有了——另建一整张，不复用删掉的；
    变多变少改原行的金额（推的）。``raw``：调入那一行；``before``：原来记着多少差额。定期盘存的账套没有这张凭证。"""
    from .dbf_stock import _perpetual

    held: Dict[str, Tuple[int, dict, Decimal]] = {}
    for number, row in lines:
        account = str(row.get("ACCNUM") or "").strip()
        if str(row.get("SEQIT") or "").strip() != TRANSFER_SEQIT or account in held or row.get("AMOUNT") is None:
            raise Left(WHY_VOUCHER, f"{voucher} has other lines", voucher)
        held[account] = (number, row, _dec(row.get("AMOUNT")) * (1 if str(row.get("TRNTYP") or "").strip() == S.TRNTYP_DEBIT else -1))
    now = {account: _q2((held[account][2] if account in held else Decimal(0)) + moved.get(account, Decimal(0))) for account in {*held, *moved}}
    if not held:
        if not _perpetual(account_dir):
            return []
        if before or _has_head(account_dir, voucher, view):   # 记着差额却没有凭证（人删过）、有单头没有分录：不知道凭证该是什么样
            raise Left(WHY_VOUCHER, f"{voucher} has no voucher for its cost change", voucher)
        return [(table, row, None) for table, row in refill_voucher(account_dir, voucher, raw["DOCDAT"], now, str(raw.get("DEPCOD") or "").strip())]
    if not any(now.values()):
        head = _head_number(account_dir, voucher, view)
        if head is None:
            raise Left(WHY_VOUCHER, f"{voucher} has no voucher head", voucher)
        return [("GLJNL!", {"number": head}, None), *((number, row, None) for number, row, _was in held.values())]
    if set(now) != set(held) or any(not value or (value > 0) != (held[account][2] > 0) for account, value in now.items()):
        raise Left(WHY_VOUCHER, f"{voucher} would need other lines", voucher)
    return [(held[account][0], held[account][1], abs(value)) for account, value in now.items() if value != held[account][2]]


def _department(account_dir, docnum: str, view=None) -> Optional[str]:
    """库存单单头上的部门：凭证行跟它走（原生 100%；盘点的明细行上部门空着）。没有单头、没有这一栏：None。"""
    if stock_location._file(account_dir, "STTRN") is None:
        return None
    if view is not None:
        if "DEPCOD" not in view.fields("STTRN"):
            return None
        return next((str(row.get("DEPCOD") or "").strip() for row in view.rows("STTRN", "DOCNUM", {docnum}, ("DOCNUM", "DEPCOD")).values()), None)
    table = stock_location._open(account_dir, "STTRN", dbf.READ_ONLY)
    try:
        if "DEPCOD" not in {name.upper() for name in table.field_names}:
            return None
        return next((stock_location._text(rec, "DEPCOD") for rec in stock_location.rows_where(account_dir, table, "STTRN", "DOCNUM", {docnum})
                     if stock_location._text(rec, "DOCNUM") == docnum), None)
    finally:
        table.close()


def _new_netted_voucher(account_dir, card: Card, moved: Dict[str, Decimal], view=None) -> list:
    """成本回到 0 时整张凭证删掉的调整单、盘点单又有了成本（作废了排在它前面、把货取光的那张领用）：Express 另建一整张——单头与各科目一行，贷方在前，
    不复用删掉的（12-29 真机 S9 r3 / r6：日记账 00、日期照原单、SEQIT 1、摘要「ปรับปรุงสินค้า + 单号」，盘点单也是这一句）。"""
    from . import dbf_stock, dbf_writer

    voucher, day = card.docnum, card.raw["DOCDAT"]
    depcod = _department(account_dir, voucher, view)
    if depcod is None:
        depcod = str(card.raw.get("DEPCOD") or "").strip()
    text, today = f"{dbf_stock._DESCRIPTION[dbf_stock.ADJUST]} {voucher}", _dt.date.today()
    departmental = dbf_writer._department_accounts(account_dir)
    lines = sorted(((account, _q2(signed)) for account, signed in moved.items() if _q2(signed)), key=lambda one: one[1])
    if not lines:
        return []
    return [("GLJNL", {"JNLTYP": dbf_stock.GENERAL_JOURNAL, "VOUDAT": day, "VOUCHER": voucher, "DESCRP": text, "TRNSTAT": "P",
                       "DOCSTAT": "N", "CREBY": S.PEARNLY_USERID, "CREDAT": today, "USERID": S.PEARNLY_USERID, "CHGDAT": today}, None),
            *(("GLJNLIT", dbf_writer._gl_line(voucher, COST_SEQIT.get(card.posopr, ("1", "1"))[0], day, account, text,
                                              S.TRNTYP_DEBIT if signed > 0 else S.TRNTYP_CREDIT, abs(signed), depcod, departmental), None)
              for account, signed in lines)]


def _new_lines(account_dir, missing: Dict[str, list], books, view=None) -> list:
    """原来成本是 0 的旧单重走后有了成本：凭证里补出成本那一对分录 → ``[("GLJNL" / "GLJNLIT", 行, None)]``。

    领用（12-26 真机第 3 组补测 z0 → z1：结存 0 时出库没有凭证，补录进货后 Express 新建凭证单头与借贷两行，日记账 00、摘要
    「จ่ายสินค้าภายใน + 单号」、SEQIT 都是 1）照我们自己写领用凭证的格式补，两者相同。销货的凭证本来就在（收入那几行），只补成本
    的 8 / 9 两行，格式同我们写销货时的成本行；Express 手工存时怎么补销货的没有样本。别的行型、凑不齐借贷的不补（:class:`Left`）。"""
    from . import dbf_stock, dbf_writer

    out: list = []
    departmental = dbf_writer._department_accounts(account_dir) if missing else frozenset()
    for voucher, items in missing.items():
        card = items[0][-1]
        debit = sum((delta for _seq, side, _acc, delta, _card in items if side == S.TRNTYP_DEBIT), Decimal(0))
        credit = sum((delta for _seq, side, _acc, delta, _card in items if side == S.TRNTYP_CREDIT), Decimal(0))
        if debit != credit or card.posopr not in (ISSUE, SALE):
            raise Left(WHY_VOUCHER, f"{voucher} has no cost lines", voucher)
        if card.posopr == ISSUE:
            if books[voucher] or _has_head(account_dir, voucher, view):
                raise Left(WHY_VOUCHER, f"{voucher} has a voucher without cost lines", voucher)
            day, depcod = card.raw["DOCDAT"], str(card.raw.get("DEPCOD") or "").strip()
            text = f"{dbf_stock._DESCRIPTION[dbf_stock.ISSUE]} {voucher}"
            today = _dt.date.today()
            out.append(("GLJNL", {"JNLTYP": dbf_stock.GENERAL_JOURNAL, "VOUDAT": day, "VOUCHER": voucher, "DESCRP": text, "TRNSTAT": "P",
                                  "DOCSTAT": "N", "CREBY": S.PEARNLY_USERID, "CREDAT": today, "USERID": S.PEARNLY_USERID, "CHGDAT": today}, None))
        else:
            if not books[voucher]:
                raise Left(WHY_VOUCHER, f"{voucher} has no voucher", voucher)
            first = books[voucher][0][1]
            day, depcod, text = first.get("VOUDAT"), str(first.get("DEPCOD") or "").strip(), str(first.get("DESCRP") or "").rstrip()
        merged: Dict[Tuple[str, str, str], Decimal] = {}
        for seqit, side, account, delta, _card in items:
            merged[(seqit, side, account)] = merged.get((seqit, side, account), Decimal(0)) + delta
        for (seqit, side, account), amount in sorted(merged.items(), key=lambda item: item[0][1]):   # 借方在前
            out.append(("GLJNLIT", dbf_writer._gl_line(voucher, seqit, day, account, text, side, _q2(amount), depcod, departmental), None))
    return out


def _head_number(account_dir, voucher: str, view=None) -> Optional[int]:
    """这张凭证在 GLJNL 里的单头（未删）的行号；没有回 None。"""
    if view is not None:
        return next(iter(view.rows("GLJNL", "VOUCHER", {voucher}, ("VOUCHER",))), None)
    table = stock_location._open(account_dir, "GLJNL", dbf.READ_ONLY)
    if table is None:
        return None
    try:
        return next((dbf.recno(rec) + 1 for rec in stock_location.rows_where(account_dir, table, "GLJNL", "VOUCHER", {voucher})
                     if stock_location._text(rec, "VOUCHER") == voucher), None)
    finally:
        table.close()


def _net_of(account_dir, voucher: str, view=None) -> Optional[Dict[str, Decimal]]:
    """这张库存单各行加起来，每个科目的净额（借正贷负）。``view``：连本次已记的改动一起看，不给就看盘上的。科目组没配好的认不出来，回 None。"""
    from . import stock_sale

    names = ("STKCOD", "POSOPR", "XTRNVAL", "VALCHG", "ACCNUMDR", "ACCNUMCR")

    def read(table: str, by: str, values, only) -> List[dict]:
        if view is not None:
            return list(view.rows(table, by, values, only).values())
        opened = stock_location._open(account_dir, table, dbf.READ_ONLY)
        try:
            have = [name for name in only if name in {one.upper() for one in opened.field_names}]
            return [{name: rec[name] for name in have} for rec in stock_location.rows_where(account_dir, opened, table, by, set(values))
                    if stock_location._text(rec, by) in values]
        finally:
            opened.close()

    rows = read("STCRD", "DOCNUM", {voucher}, names)
    groups = {str(row["STKCOD"] or "").strip(): str(row["ACCCOD"] or "").strip()
              for row in read("STMAS", "STKCOD", {str(row["STKCOD"] or "").strip() for row in rows}, ("STKCOD", "ACCCOD"))}
    net: Dict[str, Decimal] = {}
    for row in rows:
        if not _dec(row["XTRNVAL"]) and not _dec(row.get("VALCHG")):
            continue
        try:
            inventory, cost = stock_sale.stock_accounts(account_dir, groups.get(str(row["STKCOD"] or "").strip(), ""))
        except stock_sale.StockItemNotFound:
            return None
        posopr = str(row["POSOPR"] or "").strip()
        counter = str(row.get(_COUNTER.get(posopr, "")) or "").strip() or cost
        sign, value, change = -1 if posopr == ISSUE else 1, _dec(row["XTRNVAL"]), _dec(row.get("VALCHG"))
        for account, signed in ((inventory, sign * value + change), (counter, -sign * value), (cost, -change)):
            net[account] = net.get(account, Decimal(0)) + signed
    return net


def _never_had(account_dir, voucher: str, moved: Dict[str, Decimal], view=None) -> bool:
    """现在没有凭证的这张库存单，是不是本来就不该有（成本 0、有增有减抵掉了、货值被补回负结存的差额吃掉了），不是人删的 → 可以照 ``moved`` 新建一张。
    逐个科目看：对方是别的科目、几件货的存货科目不同时，整张合计是 0 照样有凭证。

    ``moved``：这一步各科目的净额变多少。提交前整件重算时（给了 ``view``）前面的写路可能已经把它改成 0、凭证打了删除标记，要看的是那以后、这一步以前的样子。"""
    try:
        return _nothing_before(account_dir, voucher, moved, view)
    except Left:   # 有一行的数读不出来：认不出来，不新建
        return False


def _nothing_before(account_dir, voucher: str, moved: Dict[str, Decimal], view) -> bool:
    disk = _net_of(account_dir, voucher)
    empty = disk is not None and not any(_q2(value) for value in disk.values())
    if view is None:
        return empty
    if not empty and _head_number(account_dir, voucher) is None:   # 盘上记着成本却没有凭证：人删的
        return False
    now = _net_of(account_dir, voucher, view)
    return now is not None and not any(_q2(now.get(account, Decimal(0)) - moved.get(account, Decimal(0))) for account in {*now, *moved})


def _has_head(account_dir, voucher: str, view=None) -> bool:
    return _head_number(account_dir, voucher, view) is not None


def journal_record(account_dir, planned, *, rec) -> List[dict]:
    """:func:`journal_plan` 的结果记进记录器 → 改到的、补出的分录行（交 ``glbal_mark.ops`` 标待重算）。"""
    touched: List[dict] = []
    fields: Dict[str, Any] = {}
    for number, row, amount in planned:
        if not isinstance(number, str) and amount is not None and amount < 0:   # 带符号的存货那一条：负数 = 记贷方
            rec.swap("GLJNLIT", number, {"AMOUNT": (row.get("AMOUNT"), float(-amount)), "TRNTYP": (row.get("TRNTYP"), S.TRNTYP_CREDIT),
                                         "VOUCHER": (row.get("VOUCHER"), row.get("VOUCHER"))})
            touched.append({"ACCNUM": row.get("ACCNUM"), "DEPCOD": row.get("DEPCOD"), "VOUDAT": row.get("VOUDAT")})
            continue
        if number == "GLJNL!":   # 整张凭证都成了 0 的领用：单头打删除标记
            rec.delete("GLJNL", row["number"])
            continue
        if isinstance(number, str):   # 补出来的凭证单头 / 分录行
            if number not in fields:
                table = stock_location._open(account_dir, number, dbf.READ_ONLY)
                try:
                    fields[number] = ({name.upper() for name in table.field_names}, S.journal_stamp(table, {}) if number == "GLJNLIT" else {})
                finally:
                    table.close()
            names, stamp = fields[number]
            rec.append(number, {**{key: value for key, value in row.items() if key in names}, **stamp}, native=number == "GLJNLIT")
            if number == "GLJNLIT":
                touched.append({"ACCNUM": row.get("ACCNUM"), "DEPCOD": row.get("DEPCOD"), "VOUDAT": row.get("VOUDAT")})
            continue
        if amount is None:
            rec.delete("GLJNLIT", number)
        else:
            # 凭证号一并比对：读到之后这一行被换成别的单就撞上、整笔撤回
            rec.swap("GLJNLIT", number, {"AMOUNT": (row.get("AMOUNT"), float(amount)), "VOUCHER": (row.get("VOUCHER"), row.get("VOUCHER")),
                                         **({"TRNTYP": (row.get("TRNTYP"), row[SIDE])} if row.get(SIDE) else {}),
                                         **({"TRNTYP": (row.get("TRNTYP"), S.TRNTYP_DEBIT)} if SIDE not in row and str(row.get("SEQIT") or "").strip() == S.SEQIT["purchase"]
                                            and str(row.get("TRNTYP") or "").strip() == S.TRNTYP_CREDIT else {})})
        touched.append({"ACCNUM": row.get("ACCNUM"), "DEPCOD": row.get("DEPCOD"), "VOUDAT": row.get("VOUDAT")})
    return touched


def vouchers_of(result: Result) -> set:
    return {card.docnum for card, _old, _new in [*result.costs, *result.changes]}


def groups(account_dir, codes) -> Dict[str, str]:
    """各存货挂的科目组（STMAS.ACCCOD）。"""
    out: Dict[str, str] = {}
    table = stock_location._open(account_dir, "STMAS", dbf.READ_ONLY)
    if table is None:
        return out
    try:
        for rec in stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", set(codes)):
            out.setdefault(stock_location._text(rec, "STKCOD"), stock_location._text(rec, "ACCCOD"))
    finally:
        table.close()
    return out


def recount_after_transfer(account_dir, docdat, moved: Dict[str, List[Moved]], *, rec) -> Tuple[list, List[dict]]:
    """不分仓计价的账套写（或作废）调拨：调拨不走成本链，可两个仓的结存变了，后面那张盘点的差数照样跟着变（:func:`_recounted`）。
    ``moved``：存货 → 调出、调入各行（作废的数量反号）→ (各仓结存与当期货值的增减, 改到的旧凭证分录)。后面没有盘点的什么都不动。"""
    from . import fiscal_period, stock_costing, stock_sale

    cards, digits, results = stock_chain.Cards(account_dir), price_digits.places(account_dir), {}
    methods, masters = stock_chain.methods(account_dir, moved), stock_costing._read_masters(account_dir, moved)
    marked, accounts = set(), {}
    heads = stock_costing.lot_heads(account_dir, moved, marked)
    main, calendar = account_rules.main_location(account_dir), fiscal_period.load(account_dir)
    for code, rows in moved.items():
        slot, how, first = (code, None), {"method": methods[code], "digits": digits}, min(row[0] for row in rows)
        try:
            window = [card for card in read_cards(account_dir, cards, slot, docdat, **how) if card.move.head > first]
            after = _recounted(account_dir, cards, window, rows, methods[code])
            if all(new.move == old.move for new, old in zip(after, sorted(window, key=lambda one: one.move.head))):
                continue
            covered = _covered_by_a_count(window, after) if methods[code] == stock_chain.FIFO else set()
            if covered:
                window = [*_owed_from(account_dir, cards, slot, docdat, first, gone=covered, **how), *window]
                after = _recounted(account_dir, cards, window, rows, methods[code])
            master, standard = masters[code], masters[code]["standard"]
            now = stock_chain.Chain(heads.get(code, ""), master["mrembal"], master["mremval"], code in marked, held=master["totbal"])
            chain, lots = _explained(account_dir, cards, slot, window, now, standard=standard, **how)
            after, lots = _relotted(window, after, lots, chain)
            seen, end, left = _walk(after, [], chain, lots, standard=standard, **how)
            result = Result(end, left, {}, method=methods[code])
            by_number, has_change = {card.number: card for card in after}, all("VALCHG" in card.raw for card in window)
            for one in seen:
                _diff(by_number[one.move.ref], one, result, digits, has_change, by_number[one.move.ref].source)
            _no_return_after_a_change(after, result)
            if result.transfers or any(value and (calendar is None or calendar.locate(day) is None) for day, _loc, value in [*result.worth, *result.shifts]):
                raise Left(WHY_PERIOD, code)
            accounts[code] = stock_sale.stock_accounts(account_dir, groups(account_dir, {code}).get(code, ""))
            results[slot] = result
        except (Left, stock_sale.StockItemNotFound) as left:
            log.warning("count after a transfer of %s not changed from %s: %s", code, docdat, left)
            note_left(rec, code, docdat, getattr(left, "why", WHY_VOUCHER))
    planned: list = []
    while results:   # 几件货落在同一张盘点的凭证上：合起来算一次（12-30 审查：逐件算时后一件盖掉前一件）
        try:
            planned = journal_plan(account_dir, results, accounts, account_rules.default_account(account_dir, "ACCNUM04"))
            break
        except Left as left:
            for slot in [slot for slot, result in results.items() if not left.voucher or left.voucher in vouchers_of(result)] or list(results):
                log.warning("count after a transfer of %s not changed from %s: %s", slot[0], docdat, left)
                note_left(rec, slot[0], docdat, left.why)
                del results[slot]
    moves, entries = [], journal_record(account_dir, planned, rec=rec) if results else []
    for (code, _place), result in results.items():
        record_cards({(code, None): result}, rec=rec)
        moves += [stock_location.Move(code, loc or main, qty, value, day, stock_location.KIND_VOID)
                  for qty, value, day, loc in [*((Decimal(0), value, day, loc) for day, loc, value in result.worth if value),
                                               *((qty, Decimal(0), day, loc) for day, loc, qty in result.shifts if qty)]]
        stock_sale.move_stmas(account_dir, code, sum((qty for _day, _loc, qty in result.shifts), Decimal(0)),
                              sum((value for _day, _loc, value in result.worth), Decimal(0)), fields={"MLOTNUM": stock_chain.stored_head(result.end)},
                              lots=(result.end.bal, result.end.val), rec=rec)
    if results:
        note_done(rec, results)
    return moves, entries


def record_cards(results: Dict[tuple, Result], *, rec) -> None:
    """旧库存卡行的改动记进记录器（比对后改：读到之后被 Express 改过就撞上、整笔撤回重来）。"""
    for result in results.values():
        for number, swap in result.swaps:
            rec.swap("STCRD", number, swap)


def note_done(rec, results: Dict[tuple, Result]) -> None:
    """回执：这一笔改了哪些旧单的成本（单号、原成本 → 新成本；差额变了的进货也列）。清单最多 :data:`LISTED` 条，数量照实。"""
    docs: Dict[str, List[Decimal]] = {}
    for result in results.values():
        for card, old, new in [*result.costs, *(one for one in result.changes if one[0].posopr != TRANSFER_IN), *(one for one in result.transfers if one[0].posopr == TRANSFER_OUT)]:
            pair = docs.setdefault(card.docnum, [Decimal(0), Decimal(0)])
            pair[0] += abs(old)
            pair[1] += abs(new)
    if docs:
        listed = sorted(docs.items())[:LISTED]
        rec.notes[NOTE_DONE] = {"count": len(docs), "docs": [[doc, float(_q2(old)), float(_q2(new))] for doc, (old, new) in listed]}


def note_left(rec, code: str, day, why: str) -> None:
    """回执：这件存货从这一天起后面的旧单没有重算（由人在 Express 跑「重算结存」）。"""
    rec.notes.setdefault(NOTE_LEFT, []).append({"code": code, "from": f"{day:%Y-%m-%d}", "why": why})


__all__ = ["Left", "LIMIT", "NOTE_DONE", "NOTE_LEFT", "Result", "count_adds_up", "groups", "journal_plan", "journal_record", "note_done", "note_left", "record_cards", "recount_after_transfer", "replay", "replay_changed", "replay_without", "vouchers_of"]
