# -*- coding: utf-8 -*-
"""CC 写进 Express 的每一行库存增减共用的一套取价与批次栏（K 系列第一项，11-22）：库存四单（``dbf_stock``）、调拨调出（``dbf_transfer``）、
销货（``stock_sale``）、进货（``stock_purchase``）都走这里，不各写一套。

规则来源见 docs/work/2026-11-18-stock-express-parity.md（四、八、九、十一、十二节）与 2026-11-22-stock-purchase-sale-chain.md：

- 每件存货按自己的计价方法（存货科目组 ISACC.METHOD，不是 ISINFO.COSMTD）与链走，算法一处：``stock_chain`` 的 ``take`` / ``put``（12-23）。
- 减少行的明细批次栏一律照原生记写前链与当前批的指针（11-22 70EXP\\test 实录：记写后、不带指针时，财务原生存同日进货后
  Express 从这一行重算当天，把链当成空，CC 的销货被算成 200、原生 1,260；照原生记则逐栏收敛）。
- 分仓计价（LOC_COST = Y，这个仓记着链）：用这个仓的链，写后更新它、主档抄它。其余用主档的链。
- 排到当天已有某一行之前的，记排到那里时的状态、按那时的链取价（存单即重算当天，库存 C；12-24 D-55 起插在中间的、不分仓计价的也一样）。
- 增加：成为新的一批（LOT*），明细记写前结存（为负记 0）与当前批的指针；分仓计价的写后更新这个仓的链，主档抄它。

一张单建一个 ``Book``（同一张单前面的行已经动过的结存、批，后面的行接着用）；写完由调用方在 STLOC 结存记好后
``stock_chain.write(account_dir, *book.chain_writes())``。本模块不写明细行本身，只回这一行要记的栏，并改主档 STMAS。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
from . import dbf_schema as S
from . import price_digits
from . import stock_chain
from . import stock_location
from .logger import get_logger

log = get_logger(__name__)
_CENT = Decimal("0.01")
Slot = Tuple[str, Optional[str]]


def _q2(value) -> Decimal:
    return Decimal(str(value)).quantize(_CENT, rounding=ROUND_HALF_UP)


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else 0))
    except Exception:  # noqa: BLE001
        return Decimal(0)


def _open(account_dir, name: str, mode):
    path = stock_location._file(account_dir, name)
    if path is None:
        raise FileNotFoundError(name)
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(mode)
    return table


def _by_code(account_dir, table, name: str, codes):
    """已打开的 ``name`` 表里 STKCOD 是这些码的行：按 Express 的 STKCOD 索引只读这几行（``stock_location.rows_where``），
    用不了索引照旧整表读（标准答案）。调用方的过滤条件不变。"""
    return stock_location.rows_where(account_dir, table, name, "STKCOD", codes)


def is_fifo(account_dir) -> bool:
    """成本法先进先出（ISINFO.COSMTD = F）。"""
    return str((account_rules._first(account_dir, "ISINFO") or {}).get("COSMTD") or "").strip().upper() == "F"


def standard_cost(account_dir, stkcod: str) -> Decimal:
    table = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        for rec in _by_code(account_dir, table, "STMAS", [stkcod]):
            if (rec.STKCOD or "").strip() == stkcod:
                return _dec(rec.STNPR)
        return Decimal(0)
    finally:
        table.close()


def average_cost(account_dir, item: Dict[str, Any]) -> Decimal:
    """移动均价（总结存为正时，TOTVAL / TOTBAL，= Express 的 UNITPR）→ 标准成本 → 0。"""
    if _dec(item["totbal"]) > 0:
        return _dec(item["totval"]) / _dec(item["totbal"])
    return standard_cost(account_dir, item["stkcod"])


def lot_heads(account_dir, codes, marked=None) -> Dict[str, str]:
    """各存货主档上当前那一批（STMAS.MLOTNUM）：原生增加行的明细 MLOTNUM 指它。被标成负（首字符「-」）的还原成原样
    （「-/F」原样是「B/F」，日期打头的是「2」，11-18 实录），并记进 ``marked``。"""
    out: Dict[str, str] = {}
    if not codes:
        return out
    table = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        has = "MLOTNUM" in table.field_names
        for rec in (_by_code(account_dir, table, "STMAS", codes) if has else ()):
            code = (rec.STKCOD or "").strip()
            if code in codes and has:
                raw, was_marked = stock_chain.unmark(str(rec.MLOTNUM or ""))
                if was_marked and marked is not None:
                    marked.add(code)
                out[code] = raw
    finally:
        table.close()
    return out


# 平均成本把负结存补回来时记差额（VALCHG）的增加行：进货、调增 / 完工收货、盘盈、客户退货
STCRD_POSOPR_RETURN = "2"
COST_CHANGE_POSOPR = frozenset({S.STCRD_POSOPR_PURCHASE, S.STCRD_POSOPR_RECEIVE, S.STCRD_POSOPR_COUNT, STCRD_POSOPR_RETURN})
_FIRST_LOT_ITSELF = frozenset({S.STCRD_POSOPR_PURCHASE, "2"})  # 进货、退货：先进先出的第一批明细记自己
# 调增 / 完工收货（POSOPR 1）：链在主档上（不分仓计价）时同样记自己（D-146，12-27 真机 69EXP\TEST2 手录 JU0000001：10 × 400 记
# 自己这一批、10、4,000，「重算结存」前后一样；我们以前记 B/F、0、0，Express 一重算就改成它的写法）。链按仓走的账套照旧记写前
# 0、B/F（11-24 NLTTEST 原生 PI0000001 / JU2200001，先进先出、仓链：两行都是 B/F、0）。盘盈（POSOPR :）没有样本，照旧
_FIRST_LOT_ITSELF_ON_MASTER = frozenset({S.STCRD_POSOPR_RECEIVE})


def lot_number(docdat, posopr: str, docnum: str, seq: int) -> str:
    """一批的批号：日期 + 动作类别 + 单号（12 位）+ 行号（原生）。"""
    return stock_chain.lot_id(docdat, posopr, docnum, seq)


def _read_masters(account_dir, codes) -> Dict[str, Dict[str, Any]]:
    """各存货写前的主档快照（同 ``stock_lookup`` 的结存口径）；主档没有的按 0（本单随单新建的存货）。"""
    out = {code: {"stkcod": code, "totbal": Decimal(0), "totval": Decimal(0), "mrembal": Decimal(0), "mremval": Decimal(0),
                  "standard": Decimal(0)} for code in codes}
    if not codes:
        return out
    table = _open(account_dir, "STMAS", dbf.READ_ONLY)
    try:
        seen, names = set(), {name.upper() for name in table.field_names}
        for rec in _by_code(account_dir, table, "STMAS", out):
            code = (rec.STKCOD or "").strip()
            if code in out and code not in seen:
                seen.add(code)
                out[code].update({"totbal": _dec(rec.TOTBAL), "totval": _dec(rec.TOTVAL), "mrembal": _dec(rec.MREMBAL),
                                  "mremval": _dec(rec.MREMVAL), "standard": _dec(rec.STNPR),
                                  "lasupd": rec["LASUPD"] if "LASUPD" in names else None})
    finally:
        table.close()
    return out


@dataclass
class Line:
    """一行库存增减的结果：成本与这一行要记的批次栏（调用方写进明细）。"""

    unit_cost: Decimal  # 每个库存单位的成本
    value: Decimal  # 货值（正数）
    fields: Dict[str, Any] = field(default_factory=dict)  # MREMBAL / MREMVAL / MLOTNUM（+ 增加行的 LOTBAL / LOTVAL / LUNITPR）、XUNITPR
    change: Decimal = Decimal(0)  # 平均成本：这批进货把负结存补回来、剩下的按它的单价重定时的差额（库存卡 VALCHG，带符号）；没重定是 0


@dataclass
class Finish:
    """``Book.finish`` 的结果：旧行重算带来的、调用方要接着记的两样。"""

    moves: List[Any] = field(default_factory=list)      # 各仓当期货值的增减（``stock_location.Move``，并进本单的变动一起 ``apply``）
    entries: List[dict] = field(default_factory=list)   # 改到的旧凭证分录行（并进本单的分录一起交 ``glbal_mark.ops``）


class Book:
    """一张单的取价与批次状态。``places`` = 这张单要动的 (存货码, 仓)；``masters`` = 各存货写前的主档快照
    （``stock_lookup`` 的结存：stkcod、totbal / totval、mrembal / mremval）。"""

    def __init__(self, account_dir, docnum: str, docdat, places: Iterable[Tuple[str, str]] = (),
                 masters: Optional[Dict[str, Dict[str, Any]]] = None, *, master_fields: Optional[Dict[str, Any]] = None,
                 rec=None):
        self.account_dir = account_dir
        # 记录式写入（``shared_write.Recorder``，照写全路径）：主档增减记进它、不落盘；None = 旧写法照旧直写。本单的取价状态全在
        # 本对象内存里累计，写前读盘的那几道（主档快照、批号、先进先出的批、分仓链）不需要看它
        self.rec = rec
        self.docnum, self.docdat = docnum, docdat
        self.master_fields = dict(master_fields or {})  # 每一行都写进主档的栏（库存单：LASUPD）
        self.by_place = stock_chain.applies(account_dir)
        self.main = account_rules.main_location(account_dir)
        self.digits = price_digits.places(account_dir)  # 单价留几位小数
        self.masters: Dict[str, Dict[str, Any]] = {}
        self.methods: Dict[str, str] = {}
        self.standards: Dict[str, Decimal] = {}
        self.last_moved: Dict[str, Any] = {}  # 主档的最后变动日（STMAS.LASUPD）
        self.today: Dict[str, bool] = {}
        # 每条链此刻的状态与先进先出的后续批：(存货, 仓) = 这个仓的链，(存货, None) = 主档的链
        self.chains: Dict[Slot, stock_chain.Chain] = {}
        self.lots: Dict[Slot, List[stock_chain.Lot]] = {}
        self.day: Dict[Slot, List[stock_chain.DayRow]] = {}  # 单据当天各条链已有的明细，按原生重算的次序
        self.back: Dict[Slot, stock_chain.Back] = {}  # 单据日之后已有明细的链（补录以前日期）从哪一天起算
        self.mine: Dict[Slot, List[stock_chain.DayRow]] = {}  # 本单已经写了的行（同一张单里增加、减少可能排在当天别的行两边）
        # 先进先出的批要读这件存货的全部库存卡，增加的行多半用不着：只记下写前的链，真要取批时才读（``_load``）。
        # 值 = (写前的链, 读之前本单已经排到后面的批)
        self.cards = stock_chain.Cards(account_dir)
        self.unread: Dict[Slot, Tuple[stock_chain.Chain, List[Tuple[Decimal, Decimal, str]]]] = {}
        self.place_values: Dict[Tuple[str, str], Decimal] = {}
        self.totals: Dict[str, Tuple[Decimal, Decimal]] = {}
        # 交 ``finish`` 重算旧行用：各条链写这张单之前的样子、本单各行写前的链与记下的差额、主档的批次栏此刻抄的是哪条链
        self.opened: Dict[Slot, stock_chain.Chain] = {}
        self.befores: Dict[Slot, Dict[str, stock_chain.Chain]] = {}
        self.line_changes: Dict[str, Decimal] = {}
        self.master_slot: Dict[str, Slot] = {}
        self.declined: set = set()   # 单据日之后有明细、却接不上的链（``stock_chain.back_rows``）
        self.extend(places, masters)

    def foresee(self, lines: Iterable[Tuple[str, str]]) -> None:
        """整张单各行的 (存货, 仓)，逐行写之前先说一声：盘上的状态一次读齐，后面逐行的 :meth:`extend` 不再去读。码不在账套里的不管，由认存货那一步报。"""
        lines = {line for line in lines if line[0]}
        cdx_lookup.expect("STKCOD", {code for code, _loc in lines})
        self.extend(lines)
        late: Dict[str, Any] = {}
        for slot, back in self.back.items():
            if slot[1] is not None and not self.chains[slot].derived and self.chains[slot].held is not None:
                late[slot[0]] = min(back.day, late.get(slot[0], back.day))
        if late:   # 补录在旧单前面的：每一行都要看那件货后面动了多少（``stock_chain.place_of``）
            self.cards.later_rows(late)

    def extend(self, places: Iterable[Tuple[str, str]], masters: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        """补进这张单要动的 (存货, 仓)：只读还没读过的（它们还没被本单动过，表里就是写前的状态）。销货、进货逐行认出存货，逐行补；
        混行单分几段写时同一个 ``Book`` 接着用。``masters`` 没给的存货从主档读写前快照。"""
        places = {place for place in places if (place not in self.chains if self.by_place else place[0] not in self.masters)}
        if not places:
            return
        codes = {code for code, _loc in places} - set(self.masters)
        if codes:
            read = _read_masters(self.account_dir, codes)
            self.standards.update({code: row["standard"] for code, row in read.items()})
            self.last_moved.update({code: row.pop("lasupd", None) for code, row in read.items()})
            self.masters.update({**read, **{code: masters[code] for code in codes if code in (masters or {})}})
            pending = self.rec.pending("STMAS") if self.rec is not None else ()
            self.methods.update(stock_chain.methods(self.account_dir, codes, pending))
            marked: set = set()
            heads = lot_heads(self.account_dir, codes, marked)
            self.chains.update({(code, None): stock_chain.Chain(
                heads.get(code, ""), _dec(self.masters[code]["mrembal"]), _dec(self.masters[code]["mremval"]), code in marked,
                held=_dec(self.masters[code]["totbal"]))
                for code in codes})
        if self.by_place:
            self.chains.update(stock_chain.read(self.account_dir, places))
        # 分仓计价、链却还在主档上的老存货：当天哪些行动过主档链没有样本，照旧按写的那一刻记
        slots = {place for place in places if self.kept(place)} if self.by_place else {(place[0], None) for place in places}
        slots -= set(self.lots)
        self.day.update(stock_chain.day_rows(self.account_dir, slots, self.docdat, cards=self.cards))
        for slot in slots:   # 没批号的仓、当天已有它自己的行：接着当天的走，不从年初起
            if slot in self.day and slot[1] is not None:
                self.chains[slot] = stock_chain.joined(self.account_dir, slot, self.chains[slot], self.day[slot], self.docdat, method=self.methods[slot[0]],
                                                       digits=self.digits, standard=self.standards.get(slot[0], Decimal(0)), cards=self.cards)
        self.back.update(stock_chain.back_rows(self.account_dir, {slot for slot in slots if self._may_be_late(slot[0])}, self.docdat,
                                               self.day, cards=self.cards, declined=self.declined))
        fresh = {place if self.kept(place) else (place[0], None) for place in places} - set(self.lots)
        for slot in fresh:
            self.opened[slot] = self.chains[slot]
            self.lots[slot] = []
            if self.methods[slot[0]] == stock_chain.FIFO:
                self.unread[slot] = (self.chains[slot], [])

    def _may_be_late(self, stkcod: str) -> bool:
        """单据日之后可能已有明细，要去看：早于今天的单都看；今天或更晚的只在主档的最后变动日比它还晚时看，省一次读索引。"""
        moved = self.last_moved.get(stkcod)
        return self.docdat is not None and (self.docdat < _dt.date.today() or (moved is not None and moved > self.docdat))

    def _load(self, slot: Slot) -> None:
        """要从这条链取批了：读库存卡，补上当前批的单价与后续批（这张单同一条链只读一次）。"""
        if slot not in self.unread:
            return
        start, added = self.unread.pop(slot)
        # 这张单还没读的一次读齐；已经有增加行排在后面的链多半用不到各批，不带上
        self.cards.gather({slot: start, **{key: chain for key, (chain, behind) in self.unread.items() if not behind}})
        chain, lots = stock_chain.fifo_cards(self.account_dir, {slot: start}, cards=self.cards)[slot]
        if not start.head:  # 链上没记批号：仓链这时没有结存、从空链起；主档是老数据，总结存里链上没有的部分按最近几批
            held = _dec(self.masters[slot[0]]["totbal"]) - start.bal if slot[1] is None else Decimal(0)
            lots = stock_chain.held_lots(lots, held)
        for qty, value, head in added:
            chain, lots = stock_chain.put(chain, qty, value, head, method=stock_chain.FIFO, digits=self.digits, lots=lots)
        self.chains[slot], self.lots[slot] = chain, lots

    def _put(self, slot: Slot, qty: Decimal, value: Decimal, head: str, late: bool = False) -> Tuple[stock_chain.Chain, List[stock_chain.Lot]]:
        """这条链增加新的一批 → (写后的链, 后续批)。新的一批明摆着排在当前批后面时不必读库存卡，先记着。"""
        chain = self.chains[slot]
        if slot in self.unread and stock_chain.goes_behind(chain):
            self.unread[slot][1].append((qty, value, head))
            return chain, []
        self._load(slot)
        return stock_chain.put_behind(self.chains[slot], qty, value, head, late=late, method=self.methods[slot[0]], digits=self.digits,
                                      lots=self.lots.get(slot, []))

    # —— 读状态 ——
    def kept(self, place) -> bool:
        """这个仓记着链、按仓走（老账套有的存货链在主档上）。"""
        return self.by_place and self.chains[place].kept

    def now(self, stkcod: str) -> Dict[str, Any]:
        """这件存货此刻（本单前面的行动过之后）的主档快照。"""
        match = self.masters[stkcod]
        tot_bal, tot_val = self.totals.get(stkcod, (_dec(match["totbal"]), _dec(match["totval"])))
        return {**match, "totbal": tot_bal, "totval": tot_val}

    def total_balance(self, stkcod: str) -> Decimal:
        return self.now(stkcod)["totbal"]

    def _slot(self, place) -> Slot:
        return place if self.kept(place) else (place[0], None)

    def has_cost(self, place) -> bool:
        """这一行走的链上还有结存（或平均成本的链只剩货值）：成本由链定，不看总结存。"""
        chain = self.chains[self._slot(place)]
        return chain.bal > 0 or (self.methods[place[0]] == stock_chain.AVERAGE and chain.val > 0)

    def _place_of(self, slot: Slot, posopr: str, seq: int, adding: bool = False) -> Optional[Tuple[stock_chain.Chain, List[stock_chain.Lot]]]:
        """排到当天已有某一行之前、或单据日之后已有明细的行：它那个位置上的 (链, 后续批)（``stock_chain.place_of``）；接在最后的回 None，
        照此刻的链走。"""
        return stock_chain.place_of(self.account_dir, slot, self.chains[slot], self.day.get(slot), stock_chain.order_of(posopr, self.docnum, seq),
                                    self.docdat, self.back.get(slot), method=self.methods[slot[0]], digits=self.digits,
                                    standard=self.standards.get(slot[0], Decimal(0)), mine=self.mine.get(slot, ()), adding=adding, cards=self.cards)

    def covered(self, stkcod: str, place, *, posopr: str, seq: int) -> bool:
        """这一行减少有没有货可扣（有就由链定成本，没有才看标准成本 / 人填的）：按它排到的位置看，不看写的那一刻。"""
        slot = self._slot(place)
        then = self._place_of(slot, posopr, seq)
        if then is None:
            if self.total_balance(stkcod) > 0 or self.has_cost(place):
                return True
            # 先进先出、按仓走链：当前批刚好出完、后面还有批在等，也是有货。总结存把别的仓卖超的也算进来了，不能只看它（12-29，D-244）。
            # 这个仓自己的结存要是正的：旧行没重算成的，欠着的货早占掉了进来的批，那几批还挂在链上
            if slot[1] is None or self.methods[stkcod] != stock_chain.FIFO:
                return False
            here = (self.opened[slot].held or Decimal(0)) + sum((row.qty for row in self.mine.get(slot, ())), Decimal(0))
            return here > 0 and any(lot.qty > 0 for lot in self._chain(slot)[1])
        chain, order = then[0], stock_chain.order_of(posopr, self.docnum, seq)
        if chain.bal > 0 or then[1] or (self.methods[stkcod] == stock_chain.AVERAGE and chain.val > 0):
            return True
        later = self.cards.moved_after((stkcod, None), self.docdat) if slot in self.back else Decimal(0)  # 之后日子的进出（全部仓）
        if slot[1] is None:
            later += sum((row.qty for row in [*self.day.get(slot, ()), *self.mine.get(slot, ())] if row.order > order), Decimal(0))
        return self.total_balance(stkcod) - later > 0

    def _chain(self, slot: Slot) -> Tuple[stock_chain.Chain, List[stock_chain.Lot]]:
        """要取批时用：这条链此刻的 (链, 后续批)。"""
        self._load(slot)
        return self.chains[slot], self.lots.get(slot, [])

    def _moved_today(self, stkcod: str) -> bool:
        """这件存货在写这张单之前、单据当天已有明细（只在主档链调增遇到负结存或「负」标记时才查，查一次记住）。"""
        if stkcod not in self.today:
            self.today[stkcod] = stock_chain.moved_that_day(self.account_dir, stkcod, self.docdat, self.docnum, cards=self.cards)
        return self.today[stkcod]

    # —— 取价 ——
    def _take(self, stkcod: str, chain, lots, qty: Decimal):
        return stock_chain.take(chain, qty, method=self.methods[stkcod], digits=self.digits, lots=lots,
                                standard=self.standards.get(stkcod, Decimal(0)))

    def price_out(self, stkcod: str, place, qty: Decimal, *, posopr: str, seq: int) -> Tuple[Decimal, Decimal]:
        """只算一行减少 ``qty``（库存单位，正数）的 (单价, 货值)，不动状态（预估用；写行用 ``take``）。"""
        slot = self._slot(place)
        chain, lots = self._place_of(slot, posopr, seq) or self._chain(slot)
        value = self._take(stkcod, chain, lots, qty)[0]
        return (value / qty if qty else Decimal(0)), value

    # —— 写一行 ——
    def take(self, stkcod: str, place, qty: Decimal, *, posopr: str, seq: int, cost: Optional[Decimal] = None) -> Line:
        """减少 ``qty``（库存单位，正数）。``cost`` 给了就按它（每库存单位）计，不取链的价（销货链上没有结存时的标准成本 / 人填成本）。
        明细批次栏照原生记写前链与当前批的指针：按仓走的是这个仓的链（11-19 实录 OU2400001），否则是主档的链（11-22 实录 IV0000051）。"""
        slot = self._slot(place)
        then = self._place_of(slot, posopr, seq)
        before, lots = then or self._chain(slot)
        value, after, left = self._take(stkcod, before, lots, qty)
        if cost is not None:
            given = _q2(qty * cost) if cost > 0 else Decimal(0)
            if self.methods[stkcod] == stock_chain.AVERAGE:
                after = replace(after, val=before.val - given)
            value = given
        unit_cost = value / qty if qty and cost is None else (cost if value else Decimal(0))
        if then:
            now, later = self._chain(slot)
            _own, after, left = self._take(stkcod, now, later, qty)  # 当天整段重算后的当前批只看一共出了多少
            after = stock_chain.taken_there(now, after, value, method=self.methods[stkcod])
        return self._apply(stkcod, place, -qty, -value, unit_cost, value, before, after, left, posopr, seq)

    def add(self, stkcod: str, place, qty: Decimal, value: Decimal, *, posopr: str, seq: int,
            unit_cost: Optional[Decimal] = None) -> Line:
        """增加 ``qty``（库存单位，正数）、货值 ``value``：成为新的一批。``unit_cost``：每库存单位的单价（没给 = 货值 / 数量）。"""
        slot = self._slot(place)
        then = self._place_of(slot, posopr, seq, adding=True)
        before = then[0] if then else self.chains[slot]
        value = _q2(value)
        if unit_cost is None:
            unit_cost = value / qty if qty else Decimal(0)
        head = lot_number(self.docdat, posopr, self.docnum, seq)
        now = self.chains[slot]
        after, left = self._put(slot, qty, value, head, late=bool(then))
        owed = -(now.held if now.held is not None else Decimal(0)) if slot not in self.mine else Decimal(0)
        if self.methods[stkcod] == stock_chain.FIFO and owed > 0 and not then and after.head == head and after.bal == qty:
            # 先进先出、卖超后来货、这一批成了当前批：它先抵掉欠着的数量，能出的只剩「这批 − 欠的」，货值整批留在这一批上
            # （卖光时一起带走，数量 0 就不剩货值——回头补旧单做不成时的保底，12-26 审查；做得成时 ``finish`` 换成重走出来的链）
            after = replace(after, bal=max(qty - owed, Decimal(0)))
        # 平均成本卖超后进货：剩下的货按这批单价重定（``stock_chain.put``），差额是卖超那几个的成本，记在进货这一张（12-26 真机 RR0000123：
        # 卖超 3 个，进 10 × 200，VALCHG -600，总货值与分仓当月货值同减，凭证见 ``purchase_lines.cost_change``）。不记的话总货值比批次链多，
        # 卖光后永远剩着。补录的按它那天的位置算（那天不欠货就没有差额；后面的旧行交 ``finish`` 重算）。真表的货值栏是浮点，差额取到分。
        # 调增、完工收货、盘盈同样记这一笔差额（12-26 真机 B17 的 JU0000001、B23 的 PI0000001 / TK0000008，都是 VALCHG -600）；
        # 客户退货也记（B48 的 SR0000001：卖超 3 个后退回 8 个、成本 62.50，VALCHG -187.50；没补够时也记，12-27 真机 B48b：退回 2 个仍欠 1，VALCHG 同样 -187.50、货值 -62.50，下一张进货再记 -137.50，
        # 卖光归零；凭证见 ``dbf_refund``）；调入见 ``dbf_transfer``
        change = Decimal(0)
        if str(posopr) in COST_CHANGE_POSOPR and self.methods[stkcod] == stock_chain.AVERAGE:
            placed = stock_chain.put(before, qty, value, head, method=stock_chain.AVERAGE, digits=self.digits)[0] if then else after
            change = _q2(placed.val - _q2(before.val if then else now.val) - value)
            if then:
                # 此刻的链按「此刻欠不欠货」重定过，这一行的差额却是按它那天算的：链上货值照「原值 + 货值 + 这一行的差额」走，
                # 总货值与链才是一个数。后面的旧行重算成之后（``finish``）换成走完的链
                after = replace(after, val=_q2(now.val) + value + change)
        return self._apply(stkcod, place, qty, value, unit_cost, value, before, after, left, posopr, seq,
                           leads=not then[1] if then else after.head == head, change=change)  # 这一批成为当前批

    def _apply(self, stkcod, place, signed, signed_value, unit_cost, value, before, after, left, posopr, seq, leads=False, change=Decimal(0)) -> Line:
        from . import stock_sale  # 主档增减共用 ``stock_sale.move_stmas``（避免循环导入）

        here, slot, increase = self.kept(place), self._slot(place), signed > 0
        now = self.now(stkcod)
        moved = signed_value + change
        self.totals[stkcod] = (now["totbal"] + signed, _q2(now["totval"] + moved))
        bal, raw = before.bal, stock_chain.stored_head(before)
        if not here and increase and (bal < 0 or before.marked):
            # 主档链上的增加行遇到负结存或「负」标记：只有调增（JU / PI，POSOPR 1）且当天还没有别的明细时照记写前原值（11-25 70EXP\\test
            # 原生 JU 实录：000004 主档 -/F、-2（10-26 起）→ 行记 -2 / -/F，原生作废按行原样回写）；当天已有出库把链扣负时记 0、指针去
            # 标记（11-18 实录 JU0000001：原生记的是开日状态）
            # 进货照记负数与标记（12-26 真机 RR0000123：卖超 3 个后进货，行上 -3、批号带「-」）。当天排在它后面的出库不算在内：
            # 那种情形 ``before`` 已经是它排到的位置上的链（``place_of``）
            # 客户退货（依据按每件货的计价方法分，12-26 客户账套副本 214 本里 Express 自己写的退货行，写前负结存的全是平均成本的货）：
            # 链头是具体一批的照记负数与标记（平均成本：真机 B48 的 SR0000001 行上 -3、批号带「-」，副本 5 行同样；先进先出没有实据，
            # 是照进货推的）。链头是 B/F 的：平均成本记「B/F」不带负标记、写前结存照记负数（副本 nlt 的 SR002400001 两行：-193、
            # -427，都是跨年退货）；先进先出没有样本，照旧记 0、B/F
            if str(posopr) == S.STCRD_POSOPR_PURCHASE or (str(posopr) == STCRD_POSOPR_RETURN and before.head not in ("", stock_chain.EMPTY_HEAD)):
                pass
            elif str(posopr) == STCRD_POSOPR_RETURN and self.methods[stkcod] == stock_chain.AVERAGE:
                raw = before.head
            elif str(posopr) not in (S.STCRD_POSOPR_RECEIVE, S.STCRD_POSOPR_COUNT) or self._moved_today(stkcod):
                bal, raw = max(bal, Decimal(0)), before.head
        kept_bal, kept_val, kept_head = bal, before.val, stock_chain.row_head(raw, before.bal)
        if not increase and self.methods[stkcod] == stock_chain.FIFO and not raw and not before.bal:
            # 先进先出、链上从没有过批的减少行，不记 B/F：销货记「-」（12-26 真机 JY s1、s2），领用等记空（N3 q0、3/z0）
            kept_head = "-" if str(posopr) == S.STCRD_POSOPR else ""
        own = lot_number(self.docdat, posopr, self.docnum, seq)
        itself = str(posopr) in _FIRST_LOT_ITSELF or (str(posopr) in _FIRST_LOT_ITSELF_ON_MASTER and not here)
        if increase and itself and self.methods[stkcod] == stock_chain.FIFO and leads \
                and before.head in ("", stock_chain.EMPTY_HEAD) and before.bal == 0 and not before.marked:
            # 先进先出、还没有批时的第一批：原生明细记它自己这一批的数量与货值（语料进货 2,668 行、退货 313 行，12-23 真机 RR0000113 /
            # RR0000068；不分仓的调增 12-27 真机 JU0000001）。仓链上的调增、各种盘盈照旧记写前 0、B/F（11-24 NLTTEST 原生 JU 实录）；
            # 平均成本也是 0、B/F
            kept_bal, kept_val, kept_head = signed, value, own
        fields: Dict[str, Any] = {
            # 批次链结存记写前（减少行照记，11-22 实录 IV0000051），指针指当前那一批，带「负」标记时照带（11-25 70EXP\\test 原生 OU0000002 /
            # IV0000051；分仓链同样，12-23 客户账套副本 1 千多行）；链上还没有批时原生记 B/F（11-24 NLTTEST 原生 JU 实录）
            "MREMBAL": float(kept_bal),
            "MREMVAL": float(kept_val),
            "MLOTNUM": kept_head,
            "XUNITPR": float(price_digits.rounded(unit_cost, self.digits)) if unit_cost else 0.0,
        }
        if increase:
            fields.update({"LOTBAL": float(signed), "LOTVAL": float(value), "LUNITPR": float(stock_chain.lot_price(value, signed, self.digits))})
        self.chains[slot], self.lots[slot] = after, left
        self.befores.setdefault(slot, {})[own] = before
        self.line_changes[own] = change
        self.master_slot[stkcod] = slot
        self.mine.setdefault(slot, []).append(stock_chain.DayRow(
            stkcod, place[1], stock_chain.order_of(posopr, self.docnum, seq), "", Decimal(0), Decimal(0), signed, value,
            stock_chain.lot_price(value, signed, self.digits) if increase else Decimal(0)))
        if here:
            self.place_values[place] = self.place_values.get(place, Decimal(0)) + moved
        # 主档的批次栏 = 这一行走的链写后的样子（分仓计价抄这个仓的链）
        stock_sale.move_stmas(self.account_dir, stkcod, signed, moved, lots=(after.bal, after.val), rec=self.rec,
                              fields={**self.master_fields, "MLOTNUM": stock_chain.stored_head(after)})
        if change:
            fields["VALCHG"] = float(change)
        return Line(unit_cost, value, fields, change)

    def finish(self, located: bool = True) -> Finish:
        """这张单的行都记完之后调一次（在 ``stock_location.apply``、``chain_writes``、``glbal_mark.ops`` 之前）：同一条链上已有的旧行
        跟着重算（``stock_recost``：补录以前日期、排到当天已有行之前、先进先出卖超后进货），旧库存卡与旧凭证的改动记进同一个记录器，
        走完的链、总货值、分仓货值并进本单的。不需要重算的单什么都不读。重算不了的链照旧（回执记一条），不拦单。
        ``located``：调用方会把 ``moves`` 记进各仓结存（没带仓位的老载荷不记：旧行的货值变动没处落，这样的链不重算）。"""
        from . import stock_recost, stock_sale

        out = Finish()
        if self.rec is None or not self.mine:
            return out
        results: Dict[Slot, Any] = {}
        tied: set = set()   # 有跨仓连带的存货：它的几条链要么都改、要么都不改
        first: Dict[str, Dict[Slot, Any]] = {}   # 存货 → 本单自己动的各条链重走的结果
        solvers: Dict[Slot, Any] = {}
        for slot, rows in self.mine.items():
            code, method = slot[0], self.methods[slot[0]]
            if slot in self.declined:   # 后面有旧行，却连起点都接不上：不重算，照样说一声
                stock_recost.note_left(self.rec, code, self.docdat, stock_recost.WHY_UNEXPLAINED)
                continue
            heads = {lot_number(self.docdat, row.order[0], row.order[1], row.order[2]): row for row in rows}
            before = min(row.order for row in rows)
            back = slot in self.back or any(row.order > before for row in self.day.get(slot, ()))
            # 先进先出、此刻欠着货：来的这一批回头补足卖超的那几张。客户退货不算：退回的货值就取自卖超的那张销货，补了它又要改退货，
            # 两边互相依赖，没有样本
            opened = self.opened[slot]
            short = method == stock_chain.FIFO and (opened.marked or not opened.head and opened.bal <= 0 and (opened.held or 0) < 0)   # 批号空着的看结存
            owed = short and any(row.qty > 0 and row.order[0] != STCRD_POSOPR_RETURN for row in rows)
            if short and not owed and any(row.qty > 0 for row in rows):
                stock_recost.note_left(self.rec, code, self.docdat, stock_recost.WHY_KIND)
                continue
            solve = self._solver(slot, heads, back, owed)
            if not (back or owed):
                solvers[slot] = solve
                continue
            try:
                result = solve({}, None)
                self._placed(result, located)
            except stock_recost.Left as left:
                log.warning("cost chain of %s not replayed from %s: %s", code, self.docdat, left)
                stock_recost.note_left(self.rec, code, self.docdat, left.why)
                continue
            solvers[slot] = solve
            if result is not None:
                first.setdefault(code, {})[slot] = result

        def more(target: Slot):
            """连带到的仓：本单没动过它就从账上读；本单也在动、那条链却接不上的，不连带。"""
            if not target[1] or target in self.mine:
                raise stock_recost.Left(stock_recost.WHY_KIND, "transfer into a warehouse that cannot be replayed")
            self.extend([target])
            if not self.kept(target):
                raise stock_recost.Left(stock_recost.WHY_KIND, "transfer into a warehouse that keeps no chain")
            return lambda values, since: stock_recost.replay_changed(
                self.account_dir, self.cards, target, values, since, method=self.methods[target[0]], digits=self.digits,
                standard=self.standards.get(target[0], Decimal(0)), now=self.chains[target])

        for code, found in first.items():
            carried = found
            # 跨仓连带（12-26 真机 6c、12-27 真机 W3）：窗口里调拨的调出行成本变了，同一张单的调入行跟着改，调入仓那条链接着重走，
            # 再调出去的继续往下带。有一处接不上：这件货带着调拨的链都不重算
            try:
                if any(result.transfers for result in found.values()):
                    carried = stock_recost.carry(found, {slot: solve for slot, solve in solvers.items() if slot[0] == code}, more, self._hops(code))
                    for result in carried.values():
                        self._placed(result, located)
                    tied.add(code)
            except stock_recost.Left as left:
                log.warning("cost chain of %s not replayed from %s: %s", code, self.docdat, left)
                stock_recost.note_left(self.rec, code, self.docdat, left.why)
                carried = {slot: result for slot, result in found.items() if not result.transfers}
            results.update(carried)
        if not results:
            return out
        acccods = stock_recost.groups(self.account_dir, {slot[0] for slot in results})
        while results:   # 旧凭证找不到该改的行：用到那张凭证的链不重算，其余照算
            try:
                accounts = {code: stock_sale.stock_accounts(self.account_dir, acccods.get(code, "")) for code in {slot[0] for slot in results}}
                planned = stock_recost.journal_plan(self.account_dir, results, accounts,
                                                    account_rules.default_account(self.account_dir, "ACCNUM04"))
                break
            except (stock_recost.Left, stock_sale.StockItemNotFound) as left:
                voucher = getattr(left, "voucher", "")
                dropped = [slot for slot, result in results.items() if not voucher or voucher in stock_recost.vouchers_of(result)]
                dropped += [slot for slot in results if slot not in dropped and slot[0] in tied and slot[0] in {gone[0] for gone in dropped}]
                said = set()
                for slot in dropped:
                    log.warning("cost chain of %s not replayed from %s: %s", slot[0], self.docdat, left)
                    if not (slot[0] in tied and slot[0] in said):   # 连带的几条链是一件事，说一次
                        stock_recost.note_left(self.rec, slot[0], self.docdat, getattr(left, "why", stock_recost.WHY_VOUCHER))
                    said.add(slot[0])
                    del results[slot]
        if not results:
            return out
        out.entries = stock_recost.journal_record(self.account_dir, planned, rec=self.rec)
        stock_recost.record_cards(results, rec=self.rec)
        main = account_rules.main_location(self.account_dir)
        for slot, result in results.items():
            code = slot[0]
            self._own_rows(code, result)
            self.chains[slot] = replace(self.chains[slot], head=result.end.head or (stock_chain.EMPTY_HEAD if slot[1] is not None else ""), bal=result.end.bal, val=result.end.val,
                                        marked=result.end.marked, price=result.end.price)
            self.lots[slot] = list(result.lots)
            self.unread.pop(slot, None)
            moved = sum((value for _day, _loc, value in result.worth), Decimal(0))
            shifted = sum((qty for _day, _loc, qty in result.shifts), Decimal(0))
            now = self.now(code)
            self.totals[code] = (now["totbal"] + shifted, _q2(now["totval"] + moved))
            if slot[1] is not None:
                self.place_values[slot] = self.place_values.get(slot, Decimal(0)) + moved
            out.moves += [stock_location.Move(code, loc or main, Decimal(0), value, day, stock_location.KIND_VOID)
                          for day, loc, value in result.worth if value]
            out.moves += [stock_location.Move(code, loc or main, qty, Decimal(0), day, stock_location.KIND_VOID) for day, loc, qty in result.shifts if qty]
            shown = self.chains[self.master_slot.get(code, slot)]   # 主档的批次栏抄本单最后动的那条链
            stock_sale.move_stmas(self.account_dir, code, shifted, moved, lots=(shown.bal, shown.val), rec=self.rec,
                                  fields={"MLOTNUM": stock_chain.stored_head(shown)})
        stock_recost.note_done(self.rec, results)
        return out

    def _solver(self, slot: Slot, heads: Dict[str, Any], back: bool, owed: bool):
        """本单动的这条链怎么重走：``(别的仓连带来的调入行新货值, _) → 结果``。本单自己的行重走出来要与已经记的一样（凭证已经照它算了）。"""
        from . import stock_recost, stock_replay

        code = slot[0]
        mine = [(stock_replay.Move(head, row.qty, row.value if row.qty > 0 else Decimal(0), row.price), self.befores[slot][head])
                for head, row in heads.items()]

        def solve(values, _since):
            result = stock_recost.replay(self.account_dir, self.cards, slot, self.docdat, method=self.methods[code], digits=self.digits,
                                         standard=self.standards.get(code, Decimal(0)), mine=mine, back=back or bool(values), owed=owed,
                                         now=self.opened[slot], cascade=True, values=values,
                                         moved=[(head, row.loccod or self.main, row.qty, row.price) for head, row in heads.items()])
            for head, row in heads.items() if result is not None else ():
                seen = result.own[head]
                same = abs(seen.cost - row.value) <= _CENT / 2 if row.qty < 0 else abs(seen.change - self.line_changes.get(head, 0)) <= _CENT / 2
                if not same:
                    raise stock_recost.Left(stock_recost.WHY_OWN, head)
            return result
        return solve

    def _placed(self, result, located: bool) -> None:
        """旧行的货值变动要记进它自己那一期的各仓货值：记不了（日期不在会计日历里、这张单不记各仓结存）就不重算，不让总货值与各期
        货值对不上。"""
        from . import fiscal_period, stock_recost

        dated = [*result.worth, *result.shifts] if result is not None else []
        if not any(value for _day, _loc, value in dated) \
                or stock_location._file(self.account_dir, stock_location.TABLE) is None:
            return
        calendar = fiscal_period.load(self.account_dir) if located else None
        if calendar is None or any(value and calendar.locate(day) is None for day, _loc, value in dated):
            raise stock_recost.Left(stock_recost.WHY_PERIOD)

    def _hops(self, code: str) -> List[Tuple[Any, str, str]]:
        """本单自己是调拨时，它这件货的各行：(日期, 调出仓, 调入仓)。"""
        ends: Dict[int, Dict[str, str]] = {}
        for slot, rows in self.mine.items():
            for row in rows if slot[0] == code and slot[1] else ():
                ends.setdefault(row.order[2], {})[row.order[0]] = slot[1]
        return [(self.docdat, pair[S.STCRD_POSOPR_TRANSFER_OUT], pair[S.STCRD_POSOPR_TRANSFER_IN]) for pair in ends.values()
                if {S.STCRD_POSOPR_TRANSFER_OUT, S.STCRD_POSOPR_TRANSFER_IN} <= set(pair)]

    def _own_rows(self, code: str, result) -> None:
        """本单已记的明细行，批次三栏换成重走出来的（先进先出卖超后进货：这一批补完旧单之后自己还剩多少）。"""
        for handle, values in self.rec.pending_items("STCRD"):
            if str(values.get("DOCNUM") or "").strip() != self.docnum or str(values.get("STKCOD") or "").strip() != code:
                continue
            seen = result.own.get(lot_number(self.docdat, str(values.get("POSOPR") or ""), self.docnum, values.get("SEQNUM")))
            if seen is not None:
                fresh = {"MLOTNUM": seen.head, "MREMBAL": float(seen.before.bal), "MREMVAL": float(seen.before.val)}
                self.rec.update(handle, {name: value for name, value in fresh.items() if name in values})

    def chain_writes(self) -> Tuple[Dict[Tuple[str, str], stock_chain.Chain], Dict[Tuple[str, str], Decimal]]:
        """交 ``stock_chain.write``：写后各 (存货, 仓) 的链与本单货值。"""
        return {key: self.chains[key] for key in self.place_values}, dict(self.place_values)


__all__ = ["Book", "Line", "average_cost", "is_fifo", "lot_heads", "lot_number", "standard_cost"]
