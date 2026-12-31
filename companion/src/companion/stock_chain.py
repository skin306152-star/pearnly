# -*- coding: utf-8 -*-
"""分仓计价账套（ISINFO.LOC_COST = Y）的批次链：按仓记在 STLOC 上（11-19 实录，69EXP 先进先出 + 分仓计价测试账套）。

- 这类账套每件存货 × 每个仓一条批次链：STLOC 的 ``MLOTNUM``（当前那一批的批号）、``MREMBAL`` / ``MREMVAL``（链上的结存与货值），
  ``LOCVAL`` 也随单增减（不分仓计价的账套这几栏几乎恒 0，``stock_location`` 不碰）。
- 原生在某个仓出 / 进：取价、明细的批次指针与结存都看**这个仓**的链；写后更新这个仓的链，再把这条链原样抄到主档 STMAS
  （``MLOTNUM`` / ``MREMBAL`` / ``MREMVAL``）。实录：613023026101 的 01 仓链 2418 / 80549.5（指 RR2400191），主档上是陈旧的
  0（指 35 仓那一批）；原生 OU 出 1 后 01 仓链与主档都是 2417 / 80516.2。
- CC 原先只读写主档那条陈旧的链：增加行指错批、明细结存记成负数，财务之后在 Express 存同日进货时 Express 照这些值重算，
  出库从 33.33 变成 29.73（11-18 先进先出一轮的已知差异）。

- 只读统计（11-19，服务器 15 本先进先出 + 分仓计价账套）：有数据的 7 本 STLOC 都记着链；其中 1 本大部分存货 STLOC 有结存却没批号、链在主档上。
  没批号的仓以前照旧用主档的链；12-29（D-263）起照原生从这个仓的年初结存与货值起链（:func:`read`）。

- 链上三栏怎么走由这件存货的计价方法定（12-23，同一家公司两份真实账套副本里 Express 自己写的约 34 万行出库逐行重放）：方法记在存货科目组
  ``ISACC.METHOD``（``STMAS.ACCCOD`` 指它），不是账套的 ISINFO.COSMTD——很多账套 COSMTD 是 F、存货却全挂在平均成本的科目组上。
  - 平均（A）：三栏是**整条链**：进货并进来（结存、货值相加，批号换成新的一批），出库按货值 / 结存取价；出超后结存为负。
  - 先进先出（F）：三栏是**当前这一批还剩多少**：进货不动它；出库先出这一批，按它进货时的单价（LUNITPR），出完时带走剩下的货值，
    再接着出批号排在它后面的那一批；全部出完后停在 0 / 0。
  - 两种方法出超（或链上没有）的部分都按主档标准成本 ``STNPR``，没有标准成本就是 0。
  以前把先进先出的「当前批剩余」当成整仓结存，从最新一批往回数，取到了错的批（D-18：31.79，Express 1,349.68）。

本模块只读写 STLOC 的这几栏与取价要用的库存卡，不动任何已有的单据行。
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Dict, Iterable, List, NamedTuple, Optional, Tuple

import dbf

from . import account_rules
from . import cdx_lookup
from . import dbf_schema as S
from . import price_digits
from . import stock_location

# 链上还没有批时原生明细与链记的批号（11-24 NLTTEST 原生 JU 实录：空链的仓写入行记 B/F、作废后仓链回到 B/F）
EMPTY_HEAD = "B/F"

# 先进先出的批：进货、调增 / 完工收货、盘盈、调入、退货回仓
RECEIPT_POSOPR = ("0", "1", ":", "3", "2")
# Express 自带、只含进货类行的库存卡索引：键与筛选条件（去掉空格与括号）
RECEIPT_KEY = ("STKCOD", "LOCCOD", "DTOS(DOCDAT)", "POSOPR", "DOCNUM", "SEQNUM")
RECEIPT_WHERE = ".NOT.DELETED.AND.POSOPR<'4'.OR.POSOPR=':'"
TRANSFER_POSOPR = ("3", "4")  # 调入、调出
COUNT_LOT = ":"  # 盘点
# 同上，不分动作类别的那一条（100 本客户账套副本都有）：只看键就知道这件存货哪些天有明细
MOVE_KEY = ("STKCOD", "DTOS(DOCDAT)", "POSOPR", "DOCNUM", "SEQNUM")
MOVE_WHERE = ".NOT.DELETED.AND.POSOPR<>''"

Key = Tuple[str, str]  # (存货码, 仓库码)

FIFO = "F"      # 先进先出：链三栏 = 当前这一批还剩多少
AVERAGE = "A"   # 平均：链三栏 = 整条链

_CENT = Decimal("0.01")


class Lot(NamedTuple):
    """库存卡上的一批（进货类的一行）。"""

    head: str  # 批号
    qty: Decimal
    value: Decimal
    price: Decimal = Decimal(0)  # 进货时每库存单位的单价（LUNITPR，照账套设置的小数位）；0 = 没记，按货值 / 数量


def lot_price(value: Decimal, qty: Decimal, digits: int) -> Decimal:
    """一批的单价：货值 / 数量，舍到账套设置的 ``digits`` 位（``price_digits``；原生 LUNITPR）。"""
    return price_digits.rounded(value / qty, digits) if qty else Decimal(0)


@dataclass(frozen=True)
class Chain:
    head: str          # 当前那一批的批号（原样；被标成负的已还原，见 ``marked``）
    bal: Decimal       # 链上结存
    val: Decimal       # 链上货值
    marked: bool = False  # 原表上的批号首字符是「-」（链已为负）
    price: Decimal = Decimal(0)  # 先进先出：当前批进货时的单价（``fifo_cards`` 读进来）；0 = 库存卡上没有这一批，按链上货值 / 结存
    held: Optional[Decimal] = None  # 写前的结存（这个仓的 LOCBAL / 主档的 TOTBAL）；None = 不知道（开日状态）
    kept: bool = True     # 这个仓记着链。只有 STLOC 一行都没有、主档却有结存的（10-22 前的 CC 留下的，链在主档上）为 False
    derived: bool = False  # 没有批号、又不是空仓：链是照年初结存现起的（:func:`read`），表上还没有批次栏


def applies(account_dir) -> bool:
    """这套账按仓计价（ISINFO.LOC_COST = Y）且有 STLOC。"""
    info = account_rules._first(account_dir, "ISINFO") or {}
    return str(info.get("LOC_COST") or "").strip().upper() == "Y" and \
        stock_location._file(account_dir, stock_location.TABLE) is not None


def _dec(value) -> Decimal:
    return stock_location._dec(value)


def unmark(raw: str) -> Tuple[str, bool]:
    """批号首字符「-」= 链已为负（原生）；还原成原样：「-/F」→「B/F」，日期打头的 →「2」（11-18 实录），没有日期的批（8 个空格打头）→ 空格。"""
    raw = (raw or "").rstrip()
    if raw.startswith("-"):
        return ("B" if raw[1:3] == "/F" else " " if raw[1:2] == " " else "2") + raw[1:], True
    return raw, False


def row_head(head: str, bal) -> str:
    """明细上记的写前批号：链是空的（没有批号、写前结存 0）时记 ``B/F``（原生）；有结存却没批号的老数据照旧记空。"""
    return head or (EMPTY_HEAD if _dec(bal) == 0 else "")


def mark(head: str) -> str:
    return "-" + head[1:] if head else head


def read(account_dir, keys: Iterable[Key]) -> Dict[Key, Chain]:
    """各 (存货, 仓) 写前的链；STLOC 没有这一行的从空链起（随单新建这一行）。"""
    keys = set(keys)
    out: Dict[Key, Chain] = {key: Chain("", Decimal(0), Decimal(0)) for key in keys}  # 这个仓还没有行：新链
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    if table is None:
        return out
    try:
        seen = set()
        stocked = set()
        opened: Dict[Key, Tuple[Decimal, Decimal]] = {}  # 没有批号、又不是空仓的：各自的年初结存与货值
        for rec in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0] for key in keys}):
            key = (stock_location._text(rec, "STKCOD"), stock_location._text(rec, "LOCCOD"))
            stocked.add(key[0])
            if key not in keys or key in seen:
                continue
            seen.add(key)
            head, marked = unmark(str(stock_location._value(rec, "MLOTNUM") or ""))
            held, start = _dec(stock_location._value(rec, "LOCBAL")), _dec(stock_location._value(rec, "BEGBAL"))
            out[key] = Chain(head, _dec(stock_location._value(rec, "MREMBAL")), _dec(stock_location._value(rec, "MREMVAL")), marked, held=held)
            if not head and (held or start):
                opened[key] = start, _dec(stock_location._value(rec, "BEGVAL"))
    finally:
        table.close()
    # 没有批号的仓：这一年还没有单动过它的链。Express 从年初结存与货值起一条 B/F（brought forward）链，不看今年已经记下的进出（D-263）：
    # - 12-22 NLTTEST 原生销货：01 仓年初 40 / 510.00，销 2 成本 25.50，行上记 B/F、40（数是编的）、510.00；
    # - 12-29 真机 S8（TEST2，后来才勾分仓计价）：01 仓年初 0、现有 15、主档 1,875，领 1、调 1 成本都是 0，行上记 B/F、0、0，仓链随后 -1、「-/F」，
    #   LOCVAL 照旧 0，不补；先进先出的从今年最早那一批起（S8 ④，:func:`fifo_cards`）。
    # 真账副本里没批号的仓（nlt、NLTTEST 共 733 个）年初就是此刻的结存；不相等的是后来才改分仓计价的，或 1.12.79 及以前的 CC 写过、没动仓链的
    of = methods(account_dir, {key[0] for key in opened}) if opened else {}
    for key, (bal, val) in opened.items():
        if bal < 0 and of.get(key[0]) == FIFO:   # 先进先出出超以后当前批停在 0 / 0，不记负数（原生）
            bal = val = Decimal(0)
            out[key] = Chain(EMPTY_HEAD, bal, val, True, held=out[key].held, derived=True)
        else:
            out[key] = Chain(EMPTY_HEAD, bal, val, bal < 0, held=out[key].held, derived=True)
    # STLOC 一行都没有、主档却有结存的存货（10-22 前 CC 留下的）：链在主档上，照主档走；写单时补行（stock_location._heal）。
    # 本单新建的存货（主档结存 0）照旧从这个仓的新链起
    legacy = {key[0] for key in keys - seen if key[0] not in stocked}
    if legacy:
        held = _master_held(account_dir, legacy)
        for key in keys - seen:
            if key[0] in held:
                out[key] = Chain("", Decimal(0), Decimal(0), kept=False)
    return out


def _master_held(account_dir, codes: set) -> set:
    table = stock_location._open(account_dir, "STMAS", dbf.READ_ONLY)
    if table is None:
        return set()
    try:
        return {stock_location._text(rec, "STKCOD") for rec in stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", codes)
                if stock_location._text(rec, "STKCOD") in codes and abs(_dec(stock_location._value(rec, "TOTBAL"))) > Decimal("0.00001")}
    finally:
        table.close()


def methods(account_dir, codes: Iterable[str], pending: Iterable[dict] = ()) -> Dict[str, str]:
    """各存货的计价方法（``FIFO`` / ``AVERAGE``）：存货科目组 ``ISACC.METHOD``；主档没挂科目组、科目组没记方法的按账套 ISINFO.COSMTD。
    ``pending``：本单随单新建、还没落盘的主档行。"""
    codes = set(codes)
    if not codes:
        return {}
    info = account_rules._first(account_dir, "ISINFO") or {}
    default = _method(info.get("COSMTD")) or AVERAGE
    groups = S.reuse_file_value(Path(account_dir) / "ISACC.DBF", "isacc-methods", lambda: _group_methods(account_dir))
    of = {str(row.get("STKCOD") or "").strip(): str(row.get("ACCCOD") or "").strip() for row in pending}
    master = stock_location._open(account_dir, "STMAS", dbf.READ_ONLY)
    if master is not None:
        try:
            for rec in stock_location.rows_where(account_dir, master, "STMAS", "STKCOD", codes):
                of.setdefault(stock_location._text(rec, "STKCOD"), stock_location._text(rec, "ACCCOD"))
        finally:
            master.close()
    return {code: groups.get(of.get(code, ""), "") or default for code in codes}


def _group_methods(account_dir) -> Dict[str, str]:
    """各存货科目组的计价方法（ISACC.METHOD）。"""
    groups: Dict[str, str] = {}
    table = stock_location._open(account_dir, "ISACC", dbf.READ_ONLY)
    if table is not None:
        try:
            if "METHOD" in {name.upper() for name in table.field_names}:
                for rec in S.live_rows(table):
                    if str(rec["ACCTYP"] or "").strip().upper() == "S":
                        groups.setdefault(str(rec["ACCCOD"] or "").strip(), _method(rec["METHOD"]))
        finally:
            table.close()
    return groups


def _method(raw) -> str:
    raw = str(raw or "").strip().upper()
    return raw if raw in (FIFO, AVERAGE) else ""


def lot_id(docdat, posopr: str, docnum: str, seqnum) -> str:
    """一批的批号：日期 + 动作类别 + 单号（12 位）+ 行号（3 位）（原生）。行号照库存卡那一栏原样：多数右对齐，客户账套里也有靠左写的调整单
    （行号「10 」），后面各行的 MLOTNUM 记的就是靠左的那种（12-30 逐行对照）。从表里读来的是整 3 位；自己写的、只有数字的右对齐。"""
    seq = str(seqnum)
    return f"{docdat:%Y%m%d}{str(posopr).strip()}{str(docnum).strip():<12}{seq if len(seq) == 3 else seq.strip().rjust(3)}".rstrip()  # 批次栏读出来也不带尾部空格


def same_lot(head: str) -> str:
    """批号换成行号右对齐的写法，只用来比是不是同一批（索引键里的行号不带空格，分不出靠左靠右）。"""
    return head[:21] + head[21:].strip().rjust(3) if len(head) > 21 else head


def lot_id_text(day: str, posopr: str, docnum: str, seqnum: str) -> str:
    """同 :func:`lot_id`，日期已是 ``YYYYMMDD``（索引键里的写法）。"""
    return f"{day}{posopr.strip()}{docnum.strip():<12}{seqnum.strip():>3}"


class Receipt(NamedTuple):
    """库存卡上进货类的一行（``fifo_cards`` 要用的几栏）。"""

    number: int  # 行号
    loccod: str
    day: object
    head: str  # 这一行自己那一批的批号
    qty: Decimal
    value: Decimal
    price: Decimal


class DayRow(NamedTuple):
    """库存卡上某一天的一行（``day_rows`` / ``moved_that_day`` 要用的几栏）。"""

    code: str
    loccod: str
    order: Tuple[str, str, int]  # 原生当天重算的排序键（``order_of``）
    head: str
    bal: Decimal
    val: Decimal
    qty: Decimal = Decimal(0)    # 这一行动了多少库存单位（带正负）
    value: Decimal = Decimal(0)  # 这一行的货值（正数）
    price: Decimal = Decimal(0)  # 进货类：这一批的单价
    cost: Optional[Decimal] = None  # 这一行自己的金额（XTRNVAL，正数）：平均成本的链按它走，不按批次栏的货值（真账里 60 多行两者不同）；None = 同 ``value``
    lot: str = ""  # 这一行自己的批号（表里读来的照原样，:func:`lot_id`）


class Back(NamedTuple):
    """补录以前日期时从哪一天的行起算（:func:`back_rows`）。"""

    day: object          # 那几行的单据日：单据当天；当天没有就是之前最近的一天；之前也没有就是之后最早的一天
    rows: List[DayRow]   # 那一天的各行，按原生当天重算的次序；之前的日子只要最后一行


class LotKey(NamedTuple):
    """索引键里就有的一批（不读表）。"""

    number: int
    loccod: str
    day: str   # YYYYMMDD
    head: str


class Cards:
    """一张单要看的库存卡：同一天、同一件存货只读一次，取价各处共用（12-23，热门存货的行散在全表，读一遍就接近整张 STCRD）。

    - 某一天的行按 Express 的日期索引只读那一天（一天几百行），不为看当天而读这件存货的全部历史；
    - 一件存货的进货类各行要从它的全部行里挑，只有真要取批时才读（``stock_costing.Book`` 只在减少、或链上没有批可接时要）；
      有进货类索引时先看键，只读当前批与它之后的几行（:meth:`gather`，12-24）。
    只读写前的账本：本单的行还在记录器里，不会变。用不了索引时照旧整表读，结论相同。"""

    def __init__(self, account_dir):
        self.account_dir = account_dir
        self._days: Dict[object, Dict[str, List[DayRow]]] = {}  # 整天都读到了的
        self._parts: Dict[tuple, List[DayRow]] = {}  # (日期, 存货)：没有日期索引，按存货读的
        self._receipts: Dict[str, List[Receipt]] = {}
        self._index: Dict[str, List[LotKey]] = {}
        self._read: Dict[int, Optional[Receipt]] = {}   # 按行号读过的；None = 不算一批（数量不为正等）
        self._moves: Dict[str, List[Tuple[object, str, int]]] = {}  # 存货 → 各行的 (单据日, 动作类别, 行号)，按日期
        self._rows: Dict[int, DayRow] = {}  # 按行号读过的明细
        self.chained = True  # 库存卡有批次栏（老账套可能没有：没有就排不出当天的状态，``day_rows`` 回空）

    @property
    def digits(self) -> int:
        """这本账套单价留几位小数（``price_digits``）。"""
        return price_digits.places(self.account_dir)

    def _table(self):
        table = S.Table(str(_stcrd(self.account_dir)), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
        table.open(dbf.READ_ONLY)
        return table

    def on(self, docdat, codes: Iterable[str]) -> Dict[str, List[DayRow]]:
        """这几件存货在 ``docdat`` 这一天的明细（未删除，按行号）。"""
        codes = set(codes)
        if docdat not in self._days:
            missing = {code for code in codes if (docdat, code) not in self._parts}
            if missing:
                self._read_day(docdat, missing)
        if docdat in self._days:
            return {code: self._days[docdat].get(code, []) for code in codes}
        return {code: self._parts[docdat, code] for code in codes}

    def _read_day(self, docdat, codes: set) -> None:
        numbers = cdx_lookup.find_key(self.account_dir, "STCRD", [("DTOS(DOCDAT)", f"{docdat:%Y%m%d}")])
        found: Dict[str, List[DayRow]] = {}
        digits = self.digits
        table = self._table()
        try:
            names = {name.upper() for name in table.field_names}
            self.chained = {"MLOTNUM", "MREMBAL", "MREMVAL"} <= names
            records = cdx_lookup.records(table, numbers) if numbers is not None else \
                stock_location.rows_where(self.account_dir, table, "STCRD", "STKCOD", codes)
            for rec in records:
                if rec.DOCDAT != docdat:
                    continue
                row = _day_row(rec, names, digits, self.chained)
                found.setdefault(row.code, []).append(row)
        finally:
            table.close()
        if numbers is not None:
            self._days[docdat] = found
        else:
            self._parts.update({(docdat, code): found.get(code, []) for code in codes})

    def index_moves(self, codes: Iterable[str]) -> None:
        """备好这几件存货「哪些天有明细」：看索引键；没有那条索引就把它们的行一次读齐（结论相同）。"""
        missing = set(codes) - set(self._moves)
        if not missing:
            return
        found = cdx_lookup.find_keys(self.account_dir, "STCRD", MOVE_KEY, missing, MOVE_WHERE)
        if found is not None:
            self._moves.update({code: sorted((_dt.datetime.strptime(day, "%Y%m%d").date(), posopr, number)
                                             for number, (_code, day, posopr, _doc, _seq) in rows if day) for code, rows in found.items()})
            return
        moves: Dict[str, List[Tuple[object, str, int]]] = {code: [] for code in missing}
        digits, table = self.digits, self._table()
        try:
            names = {name.upper() for name in table.field_names}
            self.chained = {"MLOTNUM", "MREMBAL", "MREMVAL"} <= names
            for rec in stock_location.rows_where(self.account_dir, table, "STCRD", "STKCOD", missing):
                code, posopr = (rec.STKCOD or "").strip(), (rec.POSOPR or "").strip()
                if code in moves and posopr and rec.DOCDAT:
                    number = dbf.recno(rec) + 1
                    moves[code].append((rec.DOCDAT, posopr, number))
                    self._rows[number] = _day_row(rec, names, digits, self.chained)
        finally:
            table.close()
        self._moves.update({code: sorted(rows) for code, rows in moves.items()})

    def _at(self, numbers: Iterable[int]) -> List[DayRow]:
        """这几个行号的明细。"""
        numbers = list(numbers)
        missing = [number for number in numbers if number not in self._rows]
        if missing:
            digits, table = self.digits, self._table()
            try:
                names = {name.upper() for name in table.field_names}
                self.chained = {"MLOTNUM", "MREMBAL", "MREMVAL"} <= names
                for rec in cdx_lookup.records(table, missing):
                    self._rows[dbf.recno(rec) + 1] = _day_row(rec, names, digits, self.chained)
            finally:
                table.close()
        return [self._rows[number] for number in numbers if number in self._rows]

    def days_of(self, key: Key, *, before=None, after=None, first: int = 8):
        """这条链有明细的各天，一天一天给出 (日期, 各行)：``before`` 由近到远往回，``after`` 由近到远往后。"""
        code, place = key
        main = account_rules.main_location(self.account_dir)
        days: Dict[object, List[int]] = {}
        for day, posopr, number in self._moves[code]:
            if (day < before if before is not None else day > after) and not (place is None and posopr in TRANSFER_POSOPR):
                days.setdefault(day, []).append(number)
        ordered, ready, step = sorted(days, reverse=before is not None), 0, first
        for at, day in enumerate(ordered):
            if at >= ready:  # 一次多读几天（``first`` 起翻倍）：共享盘上开一次表就是几次往返。只要最近一天的传 1
                self._at([number for near in ordered[at:at + step] for number in days[near]])
                ready, step = at + step, step * 2
            rows = [row for row in self._at(days[day]) if row.code == code and _here(row, place, main)]
            if rows:
                yield day, sorted(rows, key=lambda row: row.order)

    def moved_after(self, key: Key, day) -> Decimal:
        """这条链在 ``day`` 之后一共动了多少（带正负）。"""
        self._at([number for on, _posopr, number in self._moves[key[0]] if on > day])  # 反正都要，一次读齐
        return sum((row.qty for _day, rows in self.days_of(key, after=day) for row in rows), Decimal(0))

    def receipts(self, codes: Iterable[str]) -> Dict[str, List[Receipt]]:
        """这几件存货进货类的各行（未删除，按行号）；还没读过的一次读齐。"""
        codes = set(codes)
        missing = codes - set(self._receipts)
        if missing:
            found: Dict[str, List[Receipt]] = {code: [] for code in missing}
            digits = self.digits  # 循环外取一次：每取一次都要问一遍文件信息，共享盘上就是一次网络往返
            table = self._table()
            try:
                names = {name.upper() for name in table.field_names}
                for rec in stock_location.rows_where(self.account_dir, table, "STCRD", "STKCOD", missing):
                    code = (rec.STKCOD or "").strip()
                    receipt = _receipt(rec, names, digits) if code in found else None
                    if receipt is not None:
                        found[code].append(receipt)
            finally:
                table.close()
            self._receipts.update(found)
        return {code: self._receipts[code] for code in codes}

    def gather(self, chains: Dict[tuple, Chain], before=None) -> Dict[str, List[Receipt]]:
        """这几条链取批用得到的进货类各行（按行号）：当前批那一行、批号在它后面的、以及写在它那一行之后的（``fifo_cards`` 只看这些；
        ``before`` 之后的不要）。没记当前批的链要全部。热门存货的行散在全表：先看索引键，只读这几行；没有索引照旧全读，结论相同。"""
        main = account_rules.main_location(self.account_dir)
        self.keys_of({key[0] for key in chains})
        self.receipts({key[0] for key in chains} - set(self._index))   # 用不了索引的：读行
        limit = f"{before:%Y%m%d}" if before is not None else None
        wanted: Dict[str, set] = {}
        for key, chain in chains.items():
            if key[0] in self._receipts:
                continue
            numbers = wanted.setdefault(key[0], set())
            rows = [row for row in self._index[key[0]] if _here(row, key[1], main) and row.day]
            head = same_lot(chain.head)
            current = [row.number for row in rows if row.head == head]
            whole = chain.head in ("", EMPTY_HEAD)
            after = max(current, default=-1)
            numbers.update(current)
            numbers.update(row.number for row in rows if (whole or row.head > head) and (limit is None or row.day < limit))
            if chain.held is not None:   # 当前批定下之后才补录的早日期进货
                numbers.update(row.number for row in rows if row.number > after)
        self._read_lots(wanted)
        for key, chain in chains.items():
            if key[0] not in self._receipts and chain.held is not None:
                current = [row.number for row in self._index[key[0]] if _here(row, key[1], main) and row.head == same_lot(chain.head)]
                if current and self._read[max(current)] is None:
                    self.receipts({key[0]})   # 当前批那一行不算一批（数量不为正）：定不了「之后」从哪里起，照旧全读
        return {code: self._receipts[code] if code in self._receipts else
                sorted((self._read[row.number] for row in self._index[code] if self._read.get(row.number)), key=lambda r: r.number)
                for code in {key[0] for key in chains}}

    def lots_before(self, key: Key, head: str, asked: str) -> Tuple[bool, bool]:
        """(这个仓有没有排在 ``head`` 之前的进货, ``asked`` 这一批是不是别的仓的)。先看索引键；盘点行（``:``，12-23 以前的盘亏也记它）
        要看数量才知道算不算一批，只读那几行。"""
        code, main = key[0], account_rules.main_location(self.account_dir)
        head, asked = same_lot(head), same_lot(asked)
        if code not in self._receipts and code not in self._index:
            self.keys_of({code})
        if code not in self._receipts and code in self._index:
            rows = [row for row in self._index[code] if row.day]
            before = [row for row in rows if _here(row, key[1], main) and row.head < head]
            if any(row.head[8:9] != COUNT_LOT for row in before):
                return True, False
            self._read_lots({code: {row.number for row in before}})
            if code not in self._receipts:
                return any(self._read.get(row.number) for row in before), any(row.head == asked and not _here(row, key[1], main) for row in rows)
        lots = self.receipts({code})[code]
        return any(_here(row, key[1], main) and same_lot(row.head) < head for row in lots), any(same_lot(row.head) == asked and not _here(row, key[1], main) for row in lots)

    def began_this_year(self, key: Key) -> bool:
        """这个仓的链是不是今年从年初结存起的（有一行记着 ``B/F``、还有剩）。"""
        code, main = key[0], account_rules.main_location(self.account_dir)
        self.index_moves({code})
        return any(row.bal > 0 and unmark(row.head)[0] == EMPTY_HEAD and _here(row, key[1], main) for row in self._at([number for _day, _posopr, number in self._moves[code]]))

    def has_lot(self, key: Key, head: str) -> bool:
        """``head`` 这一批是不是这个仓自己的，而且在库存卡上查得到。"""
        code, main = key[0], account_rules.main_location(self.account_dir)
        if code not in self._receipts and code not in self._index:
            self.keys_of({code})
        if code not in self._receipts and code in self._index:   # 仓、日期、单号都在索引键里：不必读行
            rows = [row for row in self._index[code] if row.day and same_lot(row.head) == same_lot(head) and _here(row, key[1], main)]
            self._read_lots({code: {row.number for row in rows}})
            if code not in self._receipts:
                return any(self._read.get(row.number) for row in rows)
        return any(_here(row, key[1], main) and same_lot(row.head) == same_lot(head) for row in self.receipts({code})[code])

    def keys_of(self, codes: Iterable[str]) -> None:
        """这几件货进货类各行的索引键，一次问齐；用不了索引的不记，照旧读行。"""
        asked = set(codes) - set(self._receipts) - set(self._index)
        found = cdx_lookup.find_keys(self.account_dir, "STCRD", RECEIPT_KEY, asked, RECEIPT_WHERE) if asked else None
        if found is not None:
            self._index.update({code: [LotKey(number, loc, day, lot_id_text(day, posopr, docnum, seqnum))
                                       for number, (_code, loc, day, posopr, docnum, seqnum) in rows] for code, rows in found.items()})

    def later_rows(self, days: Dict[str, object]) -> None:
        """这几件货各自从哪一天起的行都要：整张单一次读齐，后面逐行判断时不再一件一件去读。"""
        self.index_moves(days)
        self._at([number for code, since in days.items() for day, _posopr, number in self._moves[code] if day >= since])

    def _read_lots(self, wanted: Dict[str, set]) -> None:
        """读索引挑出来的这几行。读到的存货或批号与索引键对不上（索引没跟上表）的那件存货，照旧全读。"""
        keys = {row.number: (code, row.head) for code, numbers in wanted.items() for row in self._index[code] if row.number in numbers}
        missing = {number for number in keys if number not in self._read}
        if not missing:
            return
        same = set()
        digits, table = self.digits, self._table()
        try:
            names = {name.upper() for name in table.field_names}
            self._read.update({number: None for number in missing})
            for rec in cdx_lookup.records(table, missing):
                number = dbf.recno(rec) + 1
                if ((rec.STKCOD or "").strip(), same_lot(lot_id(rec.DOCDAT, rec.POSOPR, rec.DOCNUM, rec.SEQNUM)) if rec.DOCDAT else "") == keys[number]:
                    same.add(number)
                    self._read[number] = _receipt(rec, names, digits)
        finally:
            table.close()
        stale = {keys[number][0] for number in missing - same}
        if stale:
            self.receipts(stale)


def _day_row(rec, names: set, digits: int, chained: bool) -> DayRow:
    head, bal, val = "", Decimal(0), Decimal(0)
    if chained:
        head, bal, val = (rec.MLOTNUM or "").rstrip(), _dec(rec.MREMBAL), _dec(rec.MREMVAL)
    cost, (qty, value, price) = _dec(rec.XTRNVAL), _movement(rec, names, digits)
    own = lot_id(rec.DOCDAT, rec.POSOPR, rec.DOCNUM, rec.SEQNUM) if rec.DOCDAT else ""
    if head and head == own and bal == qty:
        # 先进先出的第一批记的是它自己、一个没动：写前这条链是空的。记着自己却不足整批的（12-26 真机 RR0000124：这一批先补了前面卖超的
        # 3 个，行上记的是补完还剩 7 个）照原样留着——它已经是当前批，:func:`upto` 走到这一行时不再加一遍
        head, bal, val = "", Decimal(0), Decimal(0)
    if chained and not head and qty > 0 and bal >= qty:  # 11 月以前的 CC 进货行没记批号，记的是写后的结存：还原成写前
        bal, val = bal - qty, val - (abs(cost) if cost.is_finite() else value)
    return DayRow((rec.STKCOD or "").strip(), (rec.LOCCOD or "").strip(), order_of(rec.POSOPR, rec.DOCNUM, rec.SEQNUM),
                  head, bal, val, qty, value, price, abs(cost) if cost.is_finite() else None, own)


def _movement(rec, names: set, digits: int) -> Tuple[Decimal, Decimal, Decimal]:
    """库存卡的一行动了多少：(带正负的库存数量, 货值, 进货类那一批的单价)。"""
    lot = _receipt(rec, names, digits)
    if lot is not None:
        return lot.qty, lot.value, lot.price
    posopr, qty, value = (rec.POSOPR or "").strip(), _dec(rec.XTRNQTY), _dec(rec.XTRNVAL)
    qty, value = qty if qty.is_finite() else Decimal(0), abs(value) if value.is_finite() else Decimal(0)
    if posopr in stock_location.SIGNED_POSOPR:  # 盘点、调整：数量自带正负（真账里有增加的那一行写 8 的）
        return qty, value, Decimal(0)
    return (qty if posopr in RECEIPT_POSOPR else -qty), value, Decimal(0)


def _here(row, place: Optional[str], main: str) -> bool:
    """这一行算不算这条链的：主档链（``place`` 空）不分仓；没写仓的算主仓。"""
    return place is None or (row.loccod or main) == place


def lot_here(row, place: Optional[str], main: str, by_place: bool, head: str = "") -> bool:
    """这一批算不算这条链的：同 :func:`_here`，不分仓计价（``by_place`` 假）的主档链另外不算调入行——不分仓时调拨不动链、调入行没有金额，算进来先进先出会取到一批
    0 元的货（12-29：5 个 @10，调走 4，进 5 个 @20，出 7 记成 50，应是 90）。``head``：当前批，它自己照旧认。"""
    return _here(row, place, main) and (by_place or place is not None or row.head[8:9] != TRANSFER_POSOPR[0] or same_lot(row.head) == same_lot(head))


def _receipt(rec, names: set, digits: int) -> Optional[Receipt]:
    if (rec.POSOPR or "").strip() not in RECEIPT_POSOPR or not rec.DOCDAT:
        return None
    # 老版本 CC 的退货、进货行没记 LOT*：按这一行的库存数量与货值
    qty, value = (_dec(rec["LOTBAL"]), _dec(rec["LOTVAL"])) if {"LOTBAL", "LOTVAL"} <= names else (Decimal(0), Decimal(0))
    if not qty.is_finite() or qty <= 0:
        qty, value = _dec(rec.XTRNQTY), _dec(rec.XTRNVAL)
    if not (qty.is_finite() and value.is_finite()) or qty <= 0:
        return None
    price = _dec(rec["LUNITPR"]) if "LUNITPR" in names else Decimal(0)
    if not price or not price.is_finite():  # 真账里有 Express 自己留下的无穷大（数量 0 的退货等），1.12.49 遇到整张写不成
        price = lot_price(value, qty, digits)
    return Receipt(dbf.recno(rec), (rec.LOCCOD or "").strip(), rec.DOCDAT,
                   lot_id(rec.DOCDAT, rec.POSOPR, rec.DOCNUM, rec.SEQNUM), qty, value, price)


def _off_this_chain(account_dir, key: Key, now: Chain, first: DayRow, rows: List[DayRow], back: Optional[Back], cards: Optional[Cards],
                    method: str, docdat) -> bool:
    """仓链：要从它起算的那一行，是不是根本不在这条链上。1.12.79 及以前的 CC 往没批号的仓写单、后来才改分仓计价的账套以前写的单，行上记的是主档
    那条链（多半是 0），照它起算成本又是 0。

    - 链是现起的（:func:`read`）：已有的行一行都不在链上；
    - 平均成本：在链上的行，写前结存 = 链此刻的减去从它起动过的（写前是 0、其实欠着的进货行另有办法，:func:`upto`）；
    - 先进先出：链只是当前这一批，平常本来就少于结存。当前批还是 ``B/F`` 的，写前结存 = 此刻剩的加上从它起出掉的；已经换到后面的批的，只看
      那一行之前库存卡上没有这个仓进货行的——那时仓里只有年初那一笔。记着还有剩的一批，要确实是别的仓的才算（卖超的那张记的是后来补上它的那一批；
      卡上找不到的是往年的批）。"""
    if now.derived:   # 当天已有行、又接得上的，``joined`` 已经换成真的链了
        return True
    if now.held is None or (back is not None and cards is None):
        return False
    near, cards = Decimal("0.0001"), cards or Cards(account_dir)
    since = [*rows, *(row for _day, later in cards.days_of(key, after=back.day) for row in later)] if back else rows
    then = now.held - sum((row.qty for row in since), Decimal(0))
    if method == AVERAGE:
        if first.bal == 0 and first.qty > 0 and then < 0:
            return False
        if abs(first.bal - then) <= near or abs(first.bal - (then - now.held + now.bal)) <= near:
            return False
        # 数对不上还不够：账上有 Express 没算过、没回算的行时，链与仓结存本来就不是一个数（真账一本 30 条链、14 万行这样），那时照样从那天的行起。
        # 要真有旧版行的样子：行上记的是空链，或记着一批这个仓查不到的货、而这个仓的链是今年从年初结存起的
        head = unmark(first.head)[0]
        if first.bal == 0 and head in ("", EMPTY_HEAD):
            return True
        return first.bal > 0 and head[:1].isdigit() and not cards.has_lot(key, head) and cards.began_this_year(key)
    if abs(max(first.bal, Decimal(0)) - max(then, Decimal(0))) <= near:
        return False
    if now.head == EMPTY_HEAD and now.bal > 0:
        return abs(first.bal - now.bal + sum((row.qty for row in since if row.qty < 0), Decimal(0))) > near
    if first.qty > 0 and first.bal == 0 and not first.head:   # 它就是第一批（:func:`_day_row`）：链从它起，前面没有别的
        return False
    head, before = unmark(first.head)[0], first.lot or lot_id(back.day if back else docdat, *first.order)
    placed, elsewhere = cards.lots_before(key, before, head)
    return not placed and (first.bal <= 0 or not head[:1].isdigit() or elsewhere)


def joined(account_dir, key: Key, now: Chain, rows: Optional[List[DayRow]], docdat, *, method: str, digits: int, standard: Decimal,
           cards: Cards) -> Chain:
    """没有批号的仓（:func:`read` 现起的链），单据当天已经有这个仓的行：Express 不从年初起，从当天排在最前那一行记着的写前值起，把它之后的各行走一遍
    （12-29 真机 S10 乙：年初 10 / 1,000，当天的盘点行记着 13 / 1,625，领 1 成本 125；隔一天的 S10 甲照旧从年初起，成本 100）。

    只认记着这个仓自己的批、还有剩的行，这一批要在库存卡上查得到就在这个仓：主档那条链抄的可能是别的仓往年的批，卡上查不到（12-30 审查，
    两本真账 632 个没批号的仓里 92 个这样）。记成 0 的（1.12.79 及以前的 CC 往这种仓写单，行上抄的是主档那条空链）仍从年初起。"""
    from . import stock_replay

    if not now.derived or not rows:
        return now
    first = rows[0]
    head, marked = unmark(first.head)
    if first.bal <= 0 or not head[:1].isdigit() or not cards.has_lot(key, head):
        return now
    cards.index_moves({key[0]})
    since = [*rows, *(row for _day, later in cards.days_of(key, after=docdat) for row in later)]
    chain, lots = Chain(head, first.bal, first.val, marked), []
    if method == FIFO:
        chain, lots = fifo_cards(account_dir, {key: chain}, cards=cards)[key]
    moves = [stock_replay.Move(row.lot, row.qty, row.value if row.cost is None else row.cost, row.price if method == FIFO else Decimal(0))
             for row in since if row.qty or row.order[0] not in RECEIPT_POSOPR]
    _seen, end, _left = stock_replay.walk(moves, chain, lots, method=method, digits=digits, standard=standard)
    return replace(end, held=now.held)


def fifo_cards(account_dir, chains: Dict[tuple, Chain], before=None, *, cards: Optional[Cards] = None) -> Dict[tuple, Tuple[Chain, List[Lot]]]:
    """先进先出：各条链（补上当前批进货时的单价）与当前批之后还有哪些批（由早到晚；批号大于当前批的才算，
    12-23 逐行重放）。键 (存货, 仓) 只看这个仓的批，(存货, None) 是主档链、不分仓。``before``：只看这一天之前的批（当天开日的批，见 ``day_rows``）。
    ``cards``：同一张单共用的库存卡（:class:`Cards`）。"""
    if not chains:
        return {}
    main = account_rules.main_location(account_dir)
    by_place = applies(account_dir)
    receipts = (cards or Cards(account_dir)).gather(chains, before)
    out = {}
    for key, chain in chains.items():
        found: List[Lot] = []
        passed: List[Tuple[int, Lot]] = []  # 批号排在当前批前面的
        at, price = -1, Decimal(0)  # 当前批那一行的行号、进货时的单价
        current = same_lot(chain.head)
        for row in receipts[key[0]]:
            if not lot_here(row, key[1], main, by_place, chain.head):
                continue
            lot = Lot(row.head, row.qty, row.value, row.price)
            if same_lot(row.head) == current:
                price, at = row.price, row.number
            elif (chain.head in ("", EMPTY_HEAD) or same_lot(row.head) > current) and (before is None or row.day < before):
                found.append(lot)
            elif same_lot(row.head) < current:
                passed.append((row.number, lot))
        found.sort()
        if chain.held is not None:
            # 当前批定下之后才补录的、单据日更早的进货（行写在当前批那一行之后）：Express 的当前批不会回头去出它，而结存里有它。
            # 链上能出的比结存少时，少的这些从这几批补在最后，不当成没有成本
            late = sorted(lot for number, lot in passed if number > at)
            found += held_lots(late, chain.held - max(chain.bal, Decimal(0)) - sum((lot.qty for lot in found), Decimal(0)))
        if chain.derived and not chain.bal and not chain.marked and found:
            # 没有批号、年初也没有结存的仓：Express 从这个仓今年最早那一批整批起，不管它早已出完，行上记的就是这一批（12-29 真机 S8 ④：
            # RR0000121 那 10 个 998 早出完了、现有的是 RR0000122，领 1 成本 99.80，行上记 RR0000121、10、998，仓链随后 9 / 898.20）
            lot = found.pop(0)
            chain, price = replace(chain, head=lot.head, bal=lot.qty, val=lot.value), lot.price
        out[key] = (replace(chain, price=price), found)
    return out


def held_lots(lots: List[Lot], held: Decimal) -> List[Lot]:
    """没记着当前批的老数据（主档 / 仓里有结存、链上没有批号）：从最新一批往回数到结存 ``held`` 为止，最早那一批只剩差额。"""
    out: List[Lot] = []
    for lot in reversed(lots):
        if held <= 0:
            break
        take = min(lot.qty, held)
        out.append(lot if take == lot.qty else lot._replace(qty=take, value=_q2(lot.value * take / lot.qty)))
        held -= take
    return out[::-1]


def _q2(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def take(chain: Chain, qty: Decimal, *, method: str, digits: int, lots: Iterable[Lot] = (),
         standard: Decimal = Decimal(0)) -> Tuple[Decimal, Chain, List[Lot]]:
    """从链上减少 ``qty`` → (货值, 写后的链, 还剩的后续批)。算法见模块说明；``lots``：当前批之后的批（只先进先出用）。
    不分仓的先进先出账套没有原生明细样本，按同一套走。"""
    lots = list(lots)
    if not chain.head and qty > max(chain.bal, Decimal(0)) and not lots:  # 从来没有过批的存货出超：平均记「-/F」、先进先出记「-」（原生）
        chain = replace(chain, head=EMPTY_HEAD if method == AVERAGE else unmark("-")[0])
    head, bal, val, price = chain.head, chain.bal, _q2(chain.val), chain.price  # Express 的货值栏带浮点尾巴，先取到分
    cost, need = Decimal(0), qty
    if method == FIFO:
        while need > 0:
            if bal > 0 and need < bal:
                # 剩下的货值不够这么多（为 0、为负都算）时只带走剩下的货值（12-23 测试账套 Express 存的 IV2300009 / 11–17：
                # 22 个剩 -28,408.30，出 2 个记 -28,408.30，之后这一批都是 0）
                part = min(_q2(need * (price or lot_price(val, bal, digits))), val)
                cost, bal, val, need = cost + part, bal - need, val - part, Decimal(0)
                break
            if bal > 0:
                cost, need = cost + val, need - bal
            bal = val = Decimal(0)
            if need <= 0 or not lots:
                break
            head, bal, val, price = lots.pop(0)
        cost = _q2(cost + need * standard)
        after = replace(chain, head=head, bal=bal, val=val, price=price,
                        marked=need > 0 or (chain.marked and bal <= 0))
        return cost, after, lots
    if bal > 0 and qty <= bal:
        cost = val if qty == bal else _q2(qty * lot_price(val, bal, digits))  # 单价先舍到账套设置的位数再乘（原生），出完时带走全部货值
    else:  # 出超：链上的货值全带走，超出的部分按标准成本；链已经 ≤ 0 而还剩货值的，这一行一起带走
        cost = _q2(max(val, Decimal(0)) + (qty - max(bal, Decimal(0))) * standard)
    return cost, replace(chain, bal=bal - qty, val=val - cost, marked=bal - qty < 0), lots


def taken_there(now: Chain, after: Chain, value: Decimal, *, method: str) -> Chain:
    """排在前面位置上的减少行，成本 ``value`` 是按那个位置算的；此刻的链按同一个数减，链与仓里的货值才是一个数。平均成本都这样；先进先出的
    当前批有进货单价的两边本来就相同，只有结转来的 ``B/F``（没有单价，按剩下的货值摊）要这样。``after``：此刻的链减去这么多个以后。"""
    if method == AVERAGE or (after.bal > 0 and after.head == now.head and not now.price):
        return replace(after, val=now.val - value)
    return after


def goes_behind(chain: Chain) -> bool:
    """先进先出：不用看后面还有没有批，就知道新的一批排在当前批后面、链不动。"""
    return (chain.head not in ("", EMPTY_HEAD) and not chain.marked) or chain.bal > 0


def put(chain: Chain, qty: Decimal, value: Decimal, new_head: str, *, method: str, digits: int, lots: Iterable[Lot] = (),
        price: Decimal = Decimal(0)) -> Tuple[Chain, List[Lot]]:
    """链上增加新的一批 → (写后的链, 后续批)。平均：并进整条链、批号换成新的一批；先进先出：当前批不动，新的一批排到后面；
    链还是空的、或出超过（没有批可出了）时新的一批成为当前批（原生）。``price``：库存卡上记着的单价，没给按货值 / 数量。"""
    lots = list(lots)
    if method == FIFO:
        lot = Lot(new_head, qty, value, price or lot_price(value, qty, digits))
        if goes_behind(chain) or lots:
            return chain, [*lots, lot] if lots and lots[-1].head < new_head else sorted([*lots, lot])
        return replace(chain, head=new_head, bal=qty, val=value, price=lot.price, marked=False), lots
    bal, val = chain.bal + qty, chain.val + value
    # 出超过、这一批把结存补回来了：剩下的都是这一批的货，按它的单价重定，不带出超时的货值（12-24，两本客户账套副本 598 行全是）；
    # 退货（2）还没补够时也这样（48 行里 46 行），进货、调入没补够时照旧相加（197 行）
    if chain.bal < 0 and (bal >= 0 or new_head[8:9] == "2"):
        # Express 舍的是差额（VALCHG）、不是剩下的货值：半分钱时两种差 1 分（12-30：真账 690 行里 三十多行只有这样对得上）
        val += _q2(bal * (price or lot_price(value, qty, digits)) - val)
        val = val or Decimal(0)  # 单价 0 时不写成「-0」
    return replace(chain, head=new_head, bal=bal, val=val, marked=False), lots


def put_behind(chain: Chain, qty: Decimal, value: Decimal, new_head: str, *, late: bool, method: str, **how) -> Tuple[Chain, List[Lot]]:
    """记进此刻的链（:func:`put`）。``late``：这一批不是日期次序上最后写的（插在当天中间，或补录以前日期）。平均成本的指针指次序上最后那一批，
    此刻指着的那一批排在它后面时不换（12-24：客户账套副本里两种说法分得开的 2 件都这样）。"""
    after, lots = put(chain, qty, value, new_head, method=method, **how)
    if late and method == AVERAGE and chain.head[:1].isdigit() and chain.head > new_head:
        after = replace(after, head=chain.head)
    return after, lots


# 原生存单即重算当天（11-20 69EXP 先进先出 + 分仓计价逐张实录 P0–P5）：每存一张单，Express 把这件存货在这个仓当天的全部明细
# 按「动作类别 → 单号 → 行号」重排（进货 / 调增 1、调入 3 在前，调出 4、出库 6、调减 8 在后），从排在最前那一行记的写前结存与批次指针
# （MREMBAL / MREMVAL / MLOTNUM）起整段重算，已存单的明细与凭证金额一起改。所以 CC 后写的行排到当天已有行前面或中间时，这一行要记
# 排到它那里时的状态（从排最前那一行记的值起，把排在它前面的走一遍，:func:`upto`），金额也按那时的批算；之后原生存单或「计算」就与全程原生一致。
# 不分仓计价的账套同一条规则、走主档链（12-24：本机测试账套副本里次序有别的 57 天，47 天只有这样排接得上，按写入先后只有 1 天）。


def order_of(posopr: str, docnum: str, seqnum) -> Tuple[str, str, int]:
    """原生当天重算的排序键。"""
    try:
        seq = int(str(seqnum).strip() or 0)
    except ValueError:
        seq = 0
    return (str(posopr or "").strip(), str(docnum or "").strip(), seq)


def day_rows(account_dir, keys: Iterable[Key], docdat, *, cards: Optional[Cards] = None) -> Dict[Key, List[DayRow]]:
    """各条链这一天已有的明细，按原生当天重算的次序（没有就不在结果里）。键 (存货, 仓) 只看这个仓的行；(存货, None) 是主档链，不分仓：
    调拨的两行一出一进、不动主档链，不算在内。"""
    keys = set(keys)
    out: Dict[Key, List[DayRow]] = {}
    if not keys or docdat is None:
        return out
    main, cards = account_rules.main_location(account_dir), cards or Cards(account_dir)
    days = cards.on(docdat, {key[0] for key in keys})
    if not cards.chained:
        return out
    for key in keys:
        code, place = key
        rows = [row for row in days[code] if (row.order[0] not in TRANSFER_POSOPR if place is None else (row.loccod or main) == place)]
        if rows:
            out[key] = sorted(rows, key=lambda row: row.order)
    return out


def moved_that_day(account_dir, code: str, docdat, docnum: str = "", *, cards: Optional[Cards] = None) -> bool:
    """这件存货这一天已有别的单的明细（任何仓、未删除；``docnum`` 本单自己的行不算）。"""
    if docdat is None:
        return False
    return any(row.order[1] != docnum for row in (cards or Cards(account_dir)).on(docdat, {code})[code])


def ahead(rows: Optional[List[DayRow]], order: Tuple[str, str, int]) -> bool:
    """这一行排在当天已有的某一行之前（排在最后的照旧从链此刻的状态起）。"""
    return bool(rows) and order < rows[-1].order


def upto(account_dir, key: tuple, now: Chain, rows: List[DayRow], order: Tuple[str, str, int], docdat, *, method: str, digits: int,
         standard: Decimal = Decimal(0), mine: Iterable[DayRow] = (), adding: bool = False, cards: Optional[Cards] = None,
         back: Optional[Back] = None) -> Tuple[Chain, List[Lot]]:
    """这一行（排序键 ``order``）写前的 (链, 后续批)：从当天开日的链起，把当天排在它之前的各行走一遍（原生存单即重算当天）。

    - ``now``：这条链写这张单之前的样子；``rows``：当天已有的各行（:func:`day_rows`）；``mine``：本单已经写了的行。
    - 开日的链 = 排最前那一行记的写前值。它没记批号的：先进先出按开日的结存（此刻的减去当天动的）从最近几批数回来，不把早已卖完的批
      当成还在；平均成本、结存为负时进货的那一行记的是 0（``stock_costing``），开日的负数从结存倒推。
    - ``adding``：这一行是增加。先进先出、前面又只有增加时当前批不动，不必读这件存货的全部历史，后续批回空。
    - ``back``：之后的日子已有明细（补录以前日期，:func:`back_rows`）：从它那一天的行起算。之前那天的行已经定了，货值照它记的，不重算。
    12-24 D-55：以前只管排在当天最前的那种，插在中间的记成了写的那一刻的结存（当天先进货、赊销，再录现销：Express 现销排在赊销前面）。"""
    day = back.day if back else docdat
    rows, own = (back.rows if back else rows), list(mine)
    first = rows[0]
    head, marked = unmark(first.head)
    if not head and key[1] is not None and first.bal and (method == AVERAGE or now.head in ("", EMPTY_HEAD)):
        head = now.head or EMPTY_HEAD   # 以前的 CC 写的行没记批号：指针照此刻的；这个仓还没有批号的照结存起，记 B/F（同 :func:`read`）
    chain, lots = Chain(head, first.bal, first.val, marked), []
    if day == docdat:
        earlier = [(docdat, row) for row in sorted((row for row in [*rows, *own] if row.order < order), key=lambda row: row.order)]
    else:  # 之前那一天的行在前面；之后那一天的行一行都不在前面，只要它记的写前值（= 期初）
        earlier = [*((day, row) for row in rows if day < docdat),
                   *((docdat, row) for row in sorted((row for row in own if row.order < order), key=lambda row: row.order))]

    def opening() -> Optional[Decimal]:
        """``day`` 开日的结存：此刻的减去那天起动的。"""
        if now.held is None:
            return None
        return now.held - sum((row.qty for row in rows), Decimal(0)) - (cards.moved_after(key, day) if back else Decimal(0))
    if method == FIFO:
        if adding and goes_behind(chain) and all(row.qty >= 0 for _day, row in earlier):
            return chain, []
        today, walked = f"{docdat:%Y%m%d}", {row.lot or lot_id(on, *row.order) for on, row in earlier}
        later_too = back is not None and not adding
        chain, found = fifo_cards(account_dir, {key: chain}, None if later_too else docdat, cards=cards)[key]
        lots = [lot for lot in found if lot.head[:8] < today and lot.head not in walked]  # 前一天排在最后那行之前的进货也在这里
        # 那天的批不够扣，接着用单据日更晚、已经在账上的批（12-24：客户账套副本里先进先出不够扣的补录行，差的都在这里）
        behind = [lot for lot in found if lot.head[:8] > today] if later_too else []
        if head in ("", EMPTY_HEAD):
            held = opening()
            lots = held_lots(lots, max(held if held is not None else Decimal(0), Decimal(0)) - max(chain.bal, Decimal(0)))
        lots += behind
    elif first.bal == 0 and first.qty > 0 and (opening() or Decimal(0)) < 0:
        chain = replace(chain, bal=opening())
    if back and not chain.head and chain.bal:  # 那一行没记批号（老版本 CC 写的）：指针照此刻的
        chain = replace(chain, head=now.head, marked=chain.bal < 0)
    for on, row in earlier:
        cost = row.value if row.cost is None else row.cost
        if row.qty > 0 and method == AVERAGE:
            chain, lots = put(chain, row.qty, cost, row.lot or lot_id(on, *row.order), method=method, digits=digits, lots=lots)
        elif row.qty > 0 and chain.head[:1].isdigit() and chain.head >= (row.lot or lot_id(on, *row.order)):
            # 起点那一行记的就是它自己这一批还剩多少（补过前面的卖超）：链已经是它，不再加一遍。记的当前批比它还晚的，是它早被
            # 前面欠着的出库取空了，同样不加回来（12-26 审查）
            continue
        elif row.qty > 0:
            mark = row.lot or lot_id(on, *row.order)
            waiting = lots if not goes_behind(chain) and lots and lots[0].head > mark else []  # 链还空着，后面等着的只有更晚的批：这一批先成为当前批
            chain, lots = put(chain, row.qty, row.value, mark, method=method, digits=digits, lots=[] if waiting else lots, price=row.price)
            lots = [*lots, *waiting]
        elif row.qty < 0:
            before = chain
            _value, chain, lots = take(chain, -row.qty, method=method, digits=digits, lots=lots, standard=standard)
            if method == AVERAGE and (on < docdat or row in own):  # 之前的日子、本单自己的行：照记下的（人填的成本也在里面）
                chain = replace(chain, val=before.val - cost)
        elif cost and method == AVERAGE and row.order[0] not in RECEIPT_POSOPR:
            chain = replace(chain, val=chain.val - cost)  # 数量 0、只减金额的行（12-24：副本里 3 行都这样）
    return chain, lots


def _stcrd(account_dir):
    path = stock_location._file(account_dir, "STCRD")
    if path is None:
        raise FileNotFoundError("STCRD")
    return path


def back_rows(account_dir, keys: Iterable[Key], docdat, day: Dict[Key, List[DayRow]], *, cards: Cards,
              declined: Optional[set] = None) -> Dict[Key, Back]:
    """补录以前日期（12-24 D-102）：单据日之后已有明细的那几条链，从哪一天的行起算；单据日就是最后一天的不在结果里。``day`` = 当天已有的行
    （:func:`day_rows`）。

    Express 按「那天」记，不看后来的进出：本机账套副本里 Express 存的补录减少行，写前结存全部接在那天之前最后一行之后。"""
    keys = set(keys)
    out: Dict[Key, Back] = {}
    if not keys or docdat is None:
        return out
    cards.index_moves({key[0] for key in keys})
    for key in keys:
        later = next(cards.days_of(key, after=docdat, first=1), None)
        if later is None or not cards.chained:
            continue
        before = None if day.get(key) else next(cards.days_of(key, before=docdat, first=1), None)
        # 之前的日子不重算：只从最后那一行接着走，照它已经记下的数
        found = Back(docdat, day[key]) if day.get(key) else Back(before[0], before[1][-1:]) if before else Back(*later)
        start = found.rows[0]
        if start.qty < 0 and not start.head and not start.bal and not start.val:
            if declined is not None:
                declined.add(key)   # 后面明明有行、却接不上：调用方要让人知道这条链没重算
            continue  # 那一行的批次栏全空（没算过的、很老的 CC 单）：接不上，照旧按此刻的链
        out[key] = found
    return out


def place_of(account_dir, key: Key, now: Chain, rows: Optional[List[DayRow]], order: Tuple[str, str, int], docdat,
             back: Optional[Back] = None, **how) -> Optional[Tuple[Chain, List[Lot]]]:
    """这一行不接在此刻的链后面时，它那个位置上的 (链, 后续批)（:func:`upto`）：排到当天已有某一行之前的（D-55），或单据日之后已有明细的
    （D-102）。其余回 None，照此刻的链走。"""
    if back is None and not ahead(rows, order):
        return None
    from_rows = back.rows if back else rows
    if key[1] is not None and _off_this_chain(account_dir, key, now, from_rows[0], from_rows, back, how.get("cards"), how["method"], docdat):
        return None
    return upto(account_dir, key, now, rows or [], order, docdat, back=back, **how)


def moved(chain: Chain, qty: Decimal, value: Decimal, new_head: str = "") -> Chain:
    """12-23 以前的 CC 写法（只给作废认旧单用，见 ``dbf_void._rechain``；写单走 ``take`` / ``put``）：
    链上增减 ``qty`` / ``value``（带正负）；增加成新一批时 ``new_head`` 是它的批号。
    减少超过链上结存时链停在 0（原生：允许负库存的账套出超后这个仓的链是 0 / 0，不记负数，11-19 实录 OU2400001），
    批号标成负（首字符「-」，11-20 逐张实录 P1）；之后增加成新一批时批号指新批、不再标负（实录 P3）。"""
    bal, val = chain.bal + qty, chain.val + value
    marked = chain.marked
    if qty < 0 and bal <= 0:
        marked = marked or bal < 0
        bal, val = Decimal(0), Decimal(0)
    if new_head:
        marked = False
    return replace(chain, bal=bal, val=val, head=new_head or chain.head, marked=marked)


def stored_head(chain: Chain) -> str:
    """写回表里的批号：出超过（没有后来的进货）时首字符改「-」（原生）；进货之后仍为负的不带「-」（12-23 逐行重放）。"""
    return mark(chain.head) if chain.marked else chain.head


def master_place(source: Chain, target: Chain) -> Chain:
    """分仓计价的调拨写完（或作废完），主档的批次三栏抄哪个仓的链：调出仓的链刚好出完才抄调入仓，还有剩、出超了都抄调出仓。

    原生 RL2300611 调出仓还剩 1 个，主档留调出仓，作废后也回到调出仓；RL2300610 把调出仓调空，主档改成调入仓。语料里最后一张是调拨、
    主档又等于其中一个仓的 12 件全合。调出仓出超的：12-29 真机 S8 ② 调出仓剩 -1、调入仓 1，主档是 -1、「-/F」；S5 先进先出的停在 0、
    「-」，主档也是它。先进先出的当前批刚好出完、仓里还有别的批：没有原生样本，照旧抄调入仓。"""
    return source if source.bal or source.marked else target


def write(account_dir, after: Dict[Key, Chain], value_moves: Dict[Key, Decimal], *, rec) -> Dict[Key, dict]:
    """把写后的链记进 STLOC 这几行（行已由 ``stock_location.apply`` 记好结存），``LOCVAL`` 加上本单货值 → 读回要核的值。

    记进记录器 ``rec``（照写全路径，12-04）、不落盘：真表上的行 LOCVAL 按增量加，批次链栏与 UNITPR 记成比对后改（读本单已记的结存，
    同一行与 ``stock_location.apply`` 记的那条合并），本单新建、还待追加的行改那条追加的值。"""
    from . import shared_write as W

    if not after:
        return {}
    expected: Dict[Key, dict] = {}
    digits = price_digits.places(account_dir)
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    if table is None:
        return expected
    try:
        fields = {name.upper() for name in table.field_names}

        def chained(key, current, moved: Decimal) -> dict:
            chain = after[key]
            locval = _dec(stock_location._value(current, "LOCVAL")) + moved
            values = {"MLOTNUM": stored_head(chain) or (EMPTY_HEAD if chain.bal else ""), "MREMBAL": float(chain.bal), "MREMVAL": float(chain.val),
                      "LOCVAL": float(locval)}
            locbal = _dec(stock_location._value(current, "LOCBAL"))
            if locbal > 0 and locval >= 0:  # 原生：写后这个仓结存为正时 UNITPR = 货值 / 结存，≤ 0 不动（11-20 实录 P0 / P2 / P5）；货值为负也不动（12-29 真机 S8 ④）
                values["UNITPR"] = float(price_digits.rounded(_q2(locval) / locbal, digits))
            return {name: value for name, value in values.items() if name in fields}

        seen = set()
        for row in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0] for key in after}):
            key = (stock_location._text(row, "STKCOD"), stock_location._text(row, "LOCCOD"))
            if key not in after or key in seen:
                continue
            seen.add(key)
            moved = value_moves.get(key, Decimal(0))
            values = chained(key, stock_location._Current(row, rec), moved)
            # LOCVAL 是纯累加栏：按增量加（带读到的旧值与算好的新值，无并发时字节同以前）；批次链与 UNITPR 次序相关 / 派生，照旧比对后改
            if "LOCVAL" in values:
                rec.add(stock_location.TABLE, W.recno(row), {"LOCVAL": moved},
                        {"LOCVAL": (stock_location._value(row, "LOCVAL"), values["LOCVAL"])})
            stock_location.set_fields(rec, row, {name: value for name, value in values.items() if name != "LOCVAL"})
            expected[key] = values
        for key, handle in stock_location.pending_rows(rec, set(after) - seen).items():
            values = chained(key, _pending_values(rec, handle), value_moves.get(key, Decimal(0)))
            rec.update(handle, values)
            expected[key] = values
    finally:
        table.close()
    return expected


def _pending_values(rec, handle) -> dict:
    """记录器里一条待追加行的值（按句柄）。"""
    for at, values in rec.pending_items(stock_location.TABLE):
        if at == handle:
            return values
    return {}


def verify(account_dir, expected: Dict[Key, dict]) -> List[str]:
    """读回 STLOC 的链栏，回不符的说明（空 = 一致）。"""
    if not expected:
        return []
    problems: List[str] = []
    table = stock_location._open(account_dir, stock_location.TABLE, dbf.READ_ONLY)
    try:
        found, rows = {}, {}
        for rec in stock_location.rows_where(account_dir, table, stock_location.TABLE, "STKCOD", {key[0] for key in expected}):
            key = (stock_location._text(rec, "STKCOD"), stock_location._text(rec, "LOCCOD"))
            if key in expected and key not in found:
                found[key] = {name: stock_location._value(rec, name) for name in expected[key]}
                rows[key] = dbf.recno(rec) + 1
    finally:
        table.close()
    from . import shared_write as W

    for key, values in expected.items():
        got = found.get(key)
        if got is None:
            problems.append(f"STLOC {key} missing")
            continue
        for name, value in values.items():
            value = W.reported(stock_location.TABLE, rows.get(key), name, value)   # 按增量加的 LOCVAL：期望值取 runner 锁内写下的值
            have = got.get(name)
            if isinstance(value, float):
                moved = abs(_dec(have) - _dec(value)) > Decimal("0.000001")
            else:
                moved = str(have or "").rstrip() != str(value or "").rstrip()
            # 照写：本单比对后改写进去、之后又变了 = Express 放锁后又存了同一件品，不判失败（同 stock_location.verify）
            if moved and W.moved_after_us(stock_location.TABLE, rows.get(key), name, value) \
                    and stock_location.explained_by_others(account_dir, key, name, value, have):
                continue
            if moved and W.express_took_over():   # 我们写完后 Express 重算过：以它算的为准（同 stock_location.verify）
                continue
            if isinstance(value, float):
                if abs(_dec(have) - _dec(value)) > Decimal("0.000001"):
                    problems.append(f"STLOC {key} {name} {have!r} != {value!r}")
            elif str(have or "").rstrip() != str(value or "").rstrip():
                problems.append(f"STLOC {key} {name} {have!r} != {value!r}")
    return problems


__all__ = ["AVERAGE", "Cards", "Chain", "DayRow", "EMPTY_HEAD", "FIFO", "Lot", "RECEIPT_POSOPR", "row_head", "ahead", "applies", "day_rows", "fifo_cards", "goes_behind", "held_lots", "joined", "lot_id", "lot_price", "master_place", "methods", "moved_that_day", "order_of", "mark", "moved", "put", "read", "same_lot", "stored_head", "take", "unmark", "upto", "verify", "write"]
