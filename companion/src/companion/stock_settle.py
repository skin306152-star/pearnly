# -*- coding: utf-8 -*-
"""提交前最后一步：这张单动到的每件货，照 Express「重算结存」整件算一遍（:mod:`stock_whole`），与记录器里将要写成的样子不同的栏并进同一笔。

所有写入与作废都经 ``shared_write.commit``，在那里调一次，不分单据类型、不分入口。看的是「盘上的表 + 记录器里已记的改动」（:class:`View`），
所以前面各写路怎么算不影响这里的结论：写完的整本 = Express 重算以后的整本。

- 库存卡：成本、单价、写前三栏、差额、盘点差数；
- 旧凭证：先按 ``stock_recost.journal_plan`` 的原生样子改；它没有样子的，按「凭证 + 科目」把净额改对（:func:`_net_lines`）；
- STLOC 的结存、货值、批次三栏、单价、各期数量与货值，STMAS 的总结存、总货值、单价、批次三栏。

不做的：没有会计日历、单据日期不在日历里、库存卡没有批次栏的老账套，照各写路原来记的写（回执的提示也照旧）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

import dbf

from . import account_lock, account_rules, cdx_lookup, fiscal_period, glbal_mark, price_digits, stock_chain, stock_location, stock_recost, stock_replay, stock_whole
from . import dbf_schema as S
from .logger import get_logger

log = get_logger(__name__)

ZERO, _NEAR, _FINE = Decimal(0), Decimal("0.005"), Decimal("0.0001")
CARD, PLACE, MASTER, LINES, HEADS = "STCRD", stock_location.TABLE, "STMAS", "GLJNLIT", "GLJNL"
_ADDED = {PLACE: ("LOCBAL", "LOCVAL"), MASTER: ("TOTBAL", "TOTVAL")}   # 按增量加的栏（各期的 QTY / VAL 也是）
_CARD_FIELDS = (*stock_recost._FIELDS, "FLAG", "TFACTOR", "TQUCOD", "BALCHG")


def _dec(value) -> Decimal:
    found = stock_location._dec(value)
    return found if found.is_finite() else ZERO


def _same(old, new) -> bool:
    if isinstance(new, Decimal):
        near = _NEAR if new == round(new, 4) else _FINE   # 不舍的单价（盘盈按主档进价取价）差在第三位以后也要写
        return old is not None and abs(_dec(old) - new) <= near and _dec(old).is_finite()
    return str(old or "").rstrip() == str(new or "").rstrip()


class View:
    """盘上的表叠上记录器里已记的改动。行号：盘上的是 1 起的行号，本单待追加的是 ``-(句柄 + 1)``。盘上的同一个值只读一次；
    知道要读哪些时先 :meth:`load` 一次查齐（几件货、几张凭证一起问索引，不一件一件起写入程序）。"""

    def __init__(self, account_dir, rec):
        self.dir, self.rec = account_dir, rec
        self.gone = {(op.table, op.recno) for op in rec.ops if type(op).__name__ == "Delete"}
        self.disk: Dict[Tuple[str, int], dict] = {}
        self.names: Dict[str, list] = {}
        self.found: Dict[Tuple[str, str, str], Tuple[set, List[int]]] = {}   # (表, 栏, 值) → (读过哪几栏, 行号)
        self.cells: set = set()   # 改过的 (表, 行号, 栏)
        self.there: Dict[str, bool] = {}
        self._perpetual: Optional[bool] = None

    def has(self, table: str) -> bool:
        """账套里有没有这张表；一次计算里只问一次盘（逐张凭证都来问，网络盘上几千次往返）。"""
        if table not in self.there:
            self.there[table] = stock_location._file(self.dir, table) is not None
        return self.there[table]

    def perpetual(self) -> bool:
        """是不是永续盘存的账套；同样只问一次盘。"""
        if self._perpetual is None:
            from .dbf_stock import _perpetual

            self._perpetual = _perpetual(self.dir)
        return self._perpetual

    def fields(self, table: str) -> list:
        if table not in self.names:
            opened = stock_location._open(self.dir, table, dbf.READ_ONLY)
            try:
                self.names[table] = [name.upper() for name in opened.field_names]
            finally:
                opened.close()
        return self.names[table]

    def load(self, table: str, by: str, values: Iterable[str], only: Optional[Iterable[str]] = None) -> None:
        """盘上 ``by`` 栏等于这些值的行读进来；读过的不再读。"""
        names = [name for name in self.fields(table) if only is None or name in only]
        wanted = {value for value in (str(value).strip() for value in values)
                  if value and not ((table, by, value) in self.found and set(names) <= self.found[table, by, value][0])}
        if not wanted:
            return
        numbers: Dict[str, List[int]] = {value: [] for value in wanted}
        opened = stock_location._open(self.dir, table, dbf.READ_ONLY)
        try:
            hits = cdx_lookup.find_long(self.dir, table, by, sorted(wanted))   # 几千张旧凭证也分几次问完；用不了索引照旧整表读
            with S.purpose("whole-item" if (table, by) == (CARD, "STKCOD") else ""):
                rows = stock_location.rows_where(self.dir, opened, table, by, wanted) if hits is None else \
                    cdx_lookup.records(opened, [number for found in hits.values() for number in found])
            for row in rows:
                value = str(row[by] or "").strip()
                if value in numbers:
                    number = dbf.recno(row) + 1
                    self.disk.setdefault((table, number), {}).update({name: row[name] for name in names})
                    numbers[value].append(number)
        finally:
            opened.close()
        self.found.update({(table, by, value): (set(names), found) for value, found in numbers.items()})

    def none(self, table: str, by: str, values: Iterable[str]) -> None:
        """这些值盘上没有行。"""
        self.found.update({(table, by, value): (set(self.fields(table)), []) for value in values})

    def rows(self, table: str, by: str, values: Iterable[str], only: Optional[Iterable[str]] = None) -> Dict[int, dict]:
        """``by`` 栏等于这些值的活行 → {行号: {栏: 此刻的值}}。"""
        wanted = {str(value).strip() for value in values}
        names = [name for name in self.fields(table) if only is None or name in only]
        self.load(table, by, wanted, only)
        out: Dict[int, dict] = {}
        for number in sorted(number for value in wanted if value for number in self.found[table, by, value][1]):
            if (table, number) not in self.gone:
                held = self.disk[table, number]
                out[number] = {name: self.rec.current(table, number, name, held[name]) for name in names}
        for handle, values_ in self.rec.pending_items(table):
            if str(values_.get(by) or "").strip() in wanted:
                out[-handle - 1] = {name: values_.get(name) for name in names}
        return out

    # 写：同记录器的几个动作，行号可以是待追加的
    def put(self, table: str, number: int, values: Dict[str, Any]) -> None:
        values = {name: float(value) if isinstance(value, Decimal) else value for name, value in values.items()}
        self.cells |= {(table, number, name) for name in values}
        if number < 0:
            self.rec.update(-number - 1, values)
            return
        held = self.disk[table, number]
        added = {name: value for name, value in values.items() if table in _ADDED and (name in _ADDED[table] or table == PLACE and name[:3] in ("QTY", "VAL"))}
        if added:
            now = {name: self.rec.current(table, number, name, held[name]) for name in added}
            self.rec.add(table, number, {name: _dec(value) - _dec(now[name]) for name, value in added.items()},
                         {name: (held[name], value) for name, value in added.items()})
        rest = {name: (held[name], value) for name, value in values.items() if name not in added}
        if rest:
            self.rec.swap(table, number, rest)

    def later(self, table: str, number: int, name: str, day) -> None:
        """日期栏往后推：同各写路的「取较晚」，不能与比对后改混在同一栏上。"""
        self.cells.add((table, number, name))
        if number < 0:
            self.rec.update(-number - 1, {name: day})
        else:
            self.rec.latest(table, number, {name: day})

    def back(self, table: str, number: int, name: str, day) -> None:
        """日期栏往回写。"""
        if number > 0:
            self.rec.unlatest(table, number, name)
        self.put(table, number, {name: day})

    def swap(self, table: str, number: int, changes: Dict[str, Tuple[Any, Any]]) -> None:
        if number < 0:
            self.rec.update(-number - 1, {name: new for name, (_old, new) in changes.items()})
        else:   # 给的旧值是叠过的；要比对的是盘上的
            held = self.disk.get((table, number), {})
            self.rec.swap(table, number, {name: (held.get(name, old), new) for name, (old, new) in changes.items()})

    def delete(self, table: str, number: int) -> None:
        if number < 0:
            self.rec.drop(-number - 1)
        elif (table, number) not in self.gone:
            self.gone.add((table, number))
            self.rec.delete(table, number)

    def append(self, table: str, values: dict, native: bool = True, verbatim=()) -> int:
        return self.rec.append(table, values, native, verbatim)


@dataclass
class Settled:
    """这一步改了什么：读回时要用。"""

    codes: set = field(default_factory=set)
    cells: set = field(default_factory=set)   # 改过的 (表, 行号, 栏)，见 :class:`View`
    own: set = field(default_factory=set)     # 自己的成本也变了的本单单号
    docs: Dict[str, List[Decimal]] = field(default_factory=dict)   # 单号 → [盘上原成本, 新成本]


def _codes(view: View) -> set:
    """这张单动到的存货（库存卡上追加、改、删的行）。"""
    rec, codes, numbers = view.rec, set(), set()
    for op in rec.ops:
        if op.table != CARD:
            continue
        if type(op).__name__ == "Append":
            codes.add(str(op.values.get("STKCOD") or "").strip())
        elif hasattr(op, "recno"):
            numbers.add(op.recno)
    if numbers:
        opened = stock_location._open(view.dir, CARD, dbf.READ_ONLY)
        try:
            codes |= {str(row["STKCOD"] or "").strip() for row in cdx_lookup.records(opened, numbers, live=False)}
        finally:
            opened.close()
    return codes - {""}


def settle(rec) -> Optional[Settled]:
    """见模块说明。没有库存卡改动的单什么都不读。表被 Express 占着、停在重算画面：抛 :class:`shared_write.Busy`，整单一个字节不写、稍后再写，
    不换一种算法先写下去。别的错（账本里有坏数这类）退回各写路原来记的，回执提示这几件货没重算，不拦单。"""
    from . import shared_write
    if not any(op.table == CARD for op in rec.ops):
        return None
    state = rec.state()
    try:
        return _settle(rec)
    except Exception as error:  # noqa: BLE001
        rec.back_to(state)
        if shared_write.blocked(error):
            # 真被独占的报真实的表名，一直等到放开；没有哪张被独占（权限、杀毒占着）的按「撞上别人」回，有次数上限，到了转人工
            held = account_lock.exclusive_tables(rec.account_dir, (CARD, MASTER, PLACE, LINES, HEADS, "STTRN", "ISACC", "ISINFO", "ISPRD"))
            if held:
                raise shared_write.Busy(held) from error
            raise shared_write.Conflict(f"a table could not be opened while the stock was calculated, nothing written: {error}") from error
        log.exception("not calculated as a whole, the document is written as recorded")
        _tell(rec, None)
        return None


def _tell(rec, code: Optional[str]) -> None:
    """回执：这件货（None = 这张单上的每一件）没有整件重算。"""
    first: Dict[str, Any] = {}
    for row in rec.pending(CARD):
        name, day = str(row.get("STKCOD") or "").strip(), row.get("DOCDAT")
        if name and day and code in (None, name):
            first[name] = min(day, first.get(name, day))
    told = {one["code"] for one in rec.notes.get(stock_recost.NOTE_LEFT, [])}
    for name, day in sorted(first.items()):
        if name not in told:
            stock_recost.note_left(rec, name, day, stock_recost.WHY_UNEXPLAINED)


def _settle(rec) -> Optional[Settled]:
    from . import shared_write, stock_sale

    seen = shared_write.row_count(rec.account_dir, CARD)   # 先数行再读：这之后别人新追加的，下面算的时候没看到
    view = View(rec.account_dir, rec)
    calendar = fiscal_period.load(rec.account_dir)
    if calendar is None or not {"MLOTNUM", "MREMBAL", "MREMVAL"} <= set(view.fields(CARD)):
        return None
    out = Settled()
    codes = _codes(view)
    masters = {}
    for number, row in view.rows(MASTER, "STKCOD", codes).items():
        masters.setdefault(str(row["STKCOD"] or "").strip(), (number, row))
    perpetual = view.perpetual()   # 定期盘存的账套：出库不记成本凭证
    how = dict(digits=price_digits.places(rec.account_dir), by_place=stock_chain.applies(rec.account_dir),
               main=account_rules.main_location(rec.account_dir) or "")
    groups = stock_chain.methods(rec.account_dir, codes, rec.pending(MASTER))
    results: Dict[tuple, stock_recost.Result] = {}
    accounts: Dict[str, Tuple[str, str]] = {}
    codes = {code for code in codes if code in masters and str(masters[code][1].get("STKTYP") or "").strip() in ("", "0")}
    try:   # 几件货一次问索引；其中一件读不出来，下面逐件再读，只落下那一件
        known = {code for code in codes if masters[code][0] > 0}
        for table, only in ((CARD, _CARD_FIELDS), (PLACE, None)):
            if view.has(table):
                view.load(table, "STKCOD", known, only)
                view.none(table, "STKCOD", codes - known)   # 随单新建的货：盘上还没有它的行，不去查
    except Exception as error:  # noqa: BLE001
        if shared_write.blocked(error):
            raise
        log.warning("stock cards not read in one go: %s", error)
    for code in sorted(codes):
        try:   # 先算齐再记：算不了的货一栏都不动，照各写路原来记的写，不拦单
            writes: list = []
            done = _one(view, calendar, code, masters[code], groups[code], how, out, writes)
            if done is not None and (done.costs or done.changes) and perpetual:
                accounts[code] = stock_sale.stock_accounts(rec.account_dir, str(masters[code][1].get("ACCCOD") or "").strip())
        except Exception as error:  # noqa: BLE001
            if shared_write.blocked(error):
                raise
            log.exception("%s not calculated as a whole, left as recorded", code)
            _tell(rec, code)
            continue
        if done is None:
            continue
        for act, *what in writes:
            act(*what)
        if seen is not None and masters[code][0] > 0:
            # Express 存单先追加库存卡、后改结存：正好停在中间时，结存还是原样，比对后改看不出来，这件货的成本就少算对方那一张（D-278）。
            # 落盘持锁时再核一次：读过以后有没有别人给这件货新追加了库存卡，有就一个字节不写、重新算。持着主档那一行的锁，之后来的都排在我们后面。
            # 没整件算的货不核：只按增量加数量，别人先存也加得对
            rec.unique(CARD, "STKCOD", code, seen, after=False)
        results[code, None] = done
        out.codes.add(code)
    if not results:
        return None
    kept = _vouchers(view, results, accounts) if perpetual else set()
    _notes(rec, results, out, kept)
    out.cells = view.cells
    out.own |= {card.docnum for result in results.values() for card, _old, _new in [*result.costs, *result.changes] if card.number < 0}
    return out


def _one(view: View, calendar, code: str, master, method: str, how: dict, out: Settled,
         writes: list) -> Optional[stock_recost.Result]:
    """这件货整件算一遍 → 成本变了的行；要记的改动放进 ``writes``（动作, 参数…），由调用方一起记。"""
    number, row = master
    since = calendar.window[0]
    raws = {at: raw for at, raw in view.rows(CARD, "STKCOD", {code}, _CARD_FIELDS).items() if str(raw.get("POSOPR") or "").strip() and raw.get("DOCDAT")}
    if any(calendar.locate(raw["DOCDAT"]) is None for raw in raws.values() if raw["DOCDAT"] >= since):
        return None
    if any(raw["DOCDAT"] < since for at, raw in raws.items() if at < 0) or any(
            (view.disk[key].get("DOCDAT") or since) < since for key in view.gone if key[0] == CARD and str(view.disk.get(key, {}).get("STKCOD") or "").strip() == code):
        return None   # 动的是往年的行：年初已经定了，从年初走看不到它
    if any(not stock_location._dec(raw.get(name)).is_finite() for raw in raws.values() for name in ("XTRNQTY", "XTRNVAL", "MREMBAL", "MREMVAL")):
        log.warning("%s has a row with a number that is not finite, left as recorded", code)
        return None
    if not _adds_up(view, code, number, since, how["main"]):
        log.warning("%s: this year's opening and its rows do not add up to what is on hand, left as recorded", code)
        return None
    places: Dict[str, Tuple[int, dict]] = {}
    if view.has(PLACE):
        for at, one in view.rows(PLACE, "STKCOD", {code}).items():
            places.setdefault(str(one["LOCCOD"] or "").strip(), (at, one))
        if how["by_place"] and not any(at > 0 for at, _one_ in places.values()) and (_dec(row.get("OPNBAL")) or any(at > 0 for at in raws)):
            return None   # 按仓计价、这件货在分仓结存表上从没有过行（很老的 CC 留下的）：年初分在哪个仓不知道
        openings = {place: (_dec(one.get("BEGBAL")), _dec(one.get("BEGVAL"))) for place, (_at, one) in places.items()}
        cards = [stock_whole.Row(at, raw) for at, raw in raws.items()]
    else:   # 没有分仓结存表的老账套：不分仓数
        openings = {how["main"]: (_dec(row.get("OPNBAL")), _dec(row.get("OPNVAL")))}
        cards = [stock_whole.Row(at, {**raw, "LOCCOD": how["main"]}) for at, raw in raws.items()]
    item = stock_whole.Item(method, how["digits"], how["by_place"], how["main"], since, cards, openings,
                            (_dec(row.get("OPNBAL")), _dec(row.get("OPNVAL"))), _dec(row.get("STNPR")), str(row.get("QUCOD") or "").strip(),
                            _dec(row.get("LPURPR")) / (_dec(row.get("LPURFAC")) or Decimal(1)),
                            _dec(row.get("LPURFAC")) or Decimal(1),
                            next((period.beg for period in calendar.periods if period.slot), None),
                            {card.number: cost for card in cards if card.number < 0 and (cost := view.rec.given_costs.get((card.text("DOCNUM"), card.text("SEQNUM"))))})
    try:
        whole = stock_whole.recalculate(item)
    except ValueError as error:
        log.warning("%s not calculated as a whole: %s", code, error)
        return None
    result = stock_recost.Result(stock_chain.Chain("", ZERO, ZERO), [], {}, method=method)
    names = set(view.fields(CARD))
    buckets: Dict[Tuple[str, str], Decimal] = {}
    for card in cards:
        if card.raw["DOCDAT"] < since:
            continue
        new = whole.rows.get(card.number)
        if new is None:
            if card.number < 0:
                out.own.add(card.text("DOCNUM"))   # 本单自己的行不写了：读回的行数、货值都不照写路先前算的
            _cost(result, card, {"XTRNQTY": ZERO, "XTRNVAL": ZERO, "VALCHG": ZERO, "POSOPR": card.text("POSOPR")}, names)
            writes.append((view.delete, CARD, card.number))
            continue
        _cost(result, card, new, names)
        changed = {name: value for name, value in new.items() if name in names and not _same(card.raw.get(name), value)}
        if changed:
            writes.append((view.put, CARD, card.number, changed))
            if card.number < 0 and {"XTRNVAL", "VALCHG"} & set(changed):
                out.own.add(card.text("DOCNUM"))
        period, place = calendar.locate(card.raw["DOCDAT"]).suffix, card.text("LOCCOD") or how["main"]
        kind = new["POSOPR"]
        qty = _dec(new.get("XTRNQTY", card.raw.get("XTRNQTY")))
        sign = 1 if kind in stock_whole.SIGNED or kind in stock_chain.RECEIPT_POSOPR else -1
        buckets[place, f"QTY{period}"] = buckets.get((place, f"QTY{period}"), ZERO) + sign * qty
        buckets[place, f"VAL{period}"] = buckets.get((place, f"VAL{period}"), ZERO) + whole.worths[card.number]
    touched = {str(one.raw.get("LOCCOD") or "").strip() or how["main"] for one in cards if one.raw["DOCDAT"] >= since}
    touched |= {str(view.disk[CARD, at].get("LOCCOD") or "").strip() or how["main"] for table, at in view.gone
                if table == CARD and str(view.disk.get((CARD, at), {}).get("STKCOD") or "").strip() == code}
    taken: Dict[str, Any] = {}   # 这次作废拿掉的行：仓 → 最晚的日期
    for table, at in view.gone:
        raw = view.disk.get((CARD, at), {}) if table == CARD else {}
        if str(raw.get("STKCOD") or "").strip() == code and raw.get("DOCDAT"):
            place = str(raw.get("LOCCOD") or "").strip() or how["main"]
            taken[place] = max(taken.get(place, raw["DOCDAT"]), raw["DOCDAT"])
    # 各仓的最后变动日：主档的取其中最晚的（分仓结存表上没有行的仓，看它今年的库存卡）
    moved_on: List[Any] = [raw["DOCDAT"] for raw in raws.values() if raw["DOCDAT"] >= since and (str(raw.get("LOCCOD") or "").strip() or how["main"]) not in places]
    for place, (at, one) in places.items():
        if place not in touched:
            moved_on.append(one.get("LMOVDAT"))
            continue
        held = whole.held.get(place, ZERO)
        want: Dict[str, Any] = {"LOCBAL": held}
        want.update({name: buckets.get((place, name), ZERO) for name in one if name[:3] in ("QTY", "VAL") and name[3:4].isdigit()})
        if how["by_place"]:
            chain, worth = whole.chains[place], whole.worth[place]
            want.update(LOCVAL=worth, UNITPR=stock_whole.average(held, worth, how["digits"]), MREMBAL=chain.bal, MREMVAL=chain.val,
                        MLOTNUM=stock_chain.stored_head(chain))
        want = {name: value for name, value in want.items() if name in one and not _same(one[name], value)}
        here = [raw for raw in raws.values() if (str(raw.get("LOCCOD") or "").strip() or how["main"]) == place]
        day = max((raw["DOCDAT"] for raw in here if raw["DOCDAT"] >= since), default=None)
        moved_on.append(day or one.get("LMOVDAT"))
        writes += _dated(view, PLACE, at, one, "LMOVDAT", day)
        counted = max((raw["DOCDAT"] for raw in here if raw["DOCDAT"] >= since and str(raw.get("POSOPR") or "").strip() in stock_recost.COUNTS), default=None)
        if "TAKDAT" in one and (counted or one["TAKDAT"] is not None and one["TAKDAT"] == taken.get(place)) and one["TAKDAT"] != counted:   # 最后一张盘点作废了：空着
            want["TAKDAT"] = counted
        if want:
            writes.append((view.put, PLACE, at, want))
    total, worth = sum(whole.held.values(), ZERO), sum(whole.worth.values(), ZERO)
    chain = whole.chains.get(whole.shown if how["by_place"] else None)
    want = {"TOTBAL": total, "TOTVAL": worth, "UNITPR": stock_whole.average(total, worth, how["digits"])}
    if chain is not None:
        want.update(MREMBAL=chain.bal, MREMVAL=chain.val, MLOTNUM=stock_chain.stored_head(chain))
    want = {name: value for name, value in want.items() if name in row and not _same(row[name], value)}
    writes += _dated(view, MASTER, number, row, "LASUPD", max((day for day in moved_on if day), default=None) or max((raw["DOCDAT"] for raw in raws.values() if raw["DOCDAT"] >= since), default=None))
    if want:
        writes.append((view.put, MASTER, number, want))
    for card in cards:   # 回执：盘上已有的旧单，成本从多少变成多少
        if card.number > 0 and card.raw["DOCDAT"] >= since and card.text("POSOPR") != stock_whole.IN:
            was = abs(_dec(view.disk[CARD, card.number].get("XTRNVAL")))
            now = abs(_dec(whole.rows[card.number].get("XTRNVAL", card.raw.get("XTRNVAL")))) if card.number in whole.rows else ZERO
            if abs(was - now) > _NEAR:
                pair = out.docs.setdefault(card.text("DOCNUM"), [ZERO, ZERO])
                pair[0], pair[1] = pair[0] + was, pair[1] + now
    return result


def _dated(view: View, table: str, number: int, row: dict, name: str, day) -> list:
    """最后变动日（STLOC.LMOVDAT = 这个仓今年最晚的一行，一行都没有的不动；STMAS.LASUPD = 各仓里最晚的，12-31 云端 6,000 多仓全合）。
    往后推的同各写路的「取较晚」，不混进比对后改：两种写法混在同一栏上，整单会当冲突退回。"""
    if name not in row or day is None or row[name] == day:
        return []
    return [(view.later, table, number, name, day)] if row[name] is None or row[name] < day else [(view.back, table, number, name, day)]


def _adds_up(view: View, code: str, master: int, since, main: str) -> bool:
    """动手以前盘上的账：年初 + 今年各行 = 此刻的结存（主档与各仓都要）。对不上的是缺了年初或缺了行的账，从头走会把结存改掉，不走。"""
    moved: Dict[str, Decimal] = {}
    for number in view.found[CARD, "STKCOD", code][1]:
        raw = view.disk[CARD, number]
        if not raw.get("DOCDAT") or raw["DOCDAT"] < since:
            continue
        kind, place = str(raw.get("POSOPR") or "").strip(), str(raw.get("LOCCOD") or "").strip() or main
        sign = 1 if kind in stock_whole.SIGNED or kind in stock_chain.RECEIPT_POSOPR else -1 if kind else 0
        moved[place] = moved.get(place, ZERO) + sign * _dec(raw.get("XTRNQTY"))
    if master > 0:
        row = view.disk[MASTER, master]
        if abs(_dec(row.get("TOTBAL")) - _dec(row.get("OPNBAL")) - sum(moved.values(), ZERO)) > _NEAR:
            return False
    if view.has(PLACE):
        view.load(PLACE, "STKCOD", {code})
        held = {str(raw.get("LOCCOD") or "").strip(): _dec(raw.get("LOCBAL")) - _dec(raw.get("BEGBAL"))
                for raw in (view.disk[PLACE, number] for number in view.found[PLACE, "STKCOD", code][1])}
        return all(abs(held.get(place, ZERO) - moved.get(place, ZERO)) <= _NEAR for place in {*held, *moved})
    return True


def _cost(result: stock_recost.Result, card: stock_whole.Row, new: Dict[str, Any], names: set) -> None:
    """这一行的成本变了 → 记进结果，凭证照它改。"""
    kind = card.text("POSOPR")
    old_value, value = _dec(card.raw.get("XTRNVAL")), _dec(new.get("XTRNVAL", card.raw.get("XTRNVAL")))
    # 先进先出的 VALCHG 是进货批被退掉多少的记号（``stock_whole``），不是货值的差额，不进凭证
    old_change, change = (_dec(card.raw.get("VALCHG")), _dec(new.get("VALCHG"))) if "VALCHG" in names and result.method != stock_chain.FIFO else (ZERO, ZERO)
    held = stock_recost.Card(card.number, card.raw, stock_replay.Move("", ZERO))
    if kind in stock_recost.COUNTS:
        if abs(old_value + old_change - value - change) > _NEAR:
            result.costs.append((held, -(old_value + old_change), -(value + change)))
        return
    if kind not in (stock_whole.IN, stock_whole.OUT) and abs(abs(old_value) - abs(value)) > _NEAR:
        result.costs.append((held, abs(old_value), abs(value)))
    if abs(old_change - change) > _NEAR:
        result.changes.append((held, old_change, change))


# ── 凭证 ──────────────────────────────────────────────────────────────────────

def _vouchers(view: View, results: Dict[tuple, stock_recost.Result], accounts: Dict[str, Tuple[str, str]]) -> set:
    """改旧凭证与本单凭证 → 有凭证改不了的存货。"""
    if not accounts:
        return set()
    fallback = account_rules.default_account(view.dir, "ACCNUM04")
    vouchers = {card.docnum for result in results.values() for card, _old, _new in [*result.costs, *result.changes]}
    for table, only in ((LINES, None), (HEADS, ("VOUCHER",))):   # 凭证也一次查齐，下面一张一张算
        if view.has(table):
            view.load(table, "VOUCHER", vouchers, only)
    bare = {voucher for voucher in vouchers if not view.rows(LINES, "VOUCHER", {voucher}, ("VOUCHER",))} if view.has(LINES) and view.has("STTRN") else set()
    if bare:   # 没有凭证的旧单可能要新建一张，部门从它的单头取
        view.load("STTRN", "DOCNUM", bare, ("DOCNUM", "DEPCOD"))
    entries: List[dict] = []
    kept: set = set()   # 有旧凭证改不了的货：提示留着
    for voucher in sorted(vouchers):   # 一张一张算：一张没有原生样子的不连累别的
        mine = {}
        for slot, result in results.items():
            part = stock_recost.Result(result.end, [], {}, method=result.method)
            part.costs = [one for one in result.costs if one[0].docnum == voucher]
            part.changes = [one for one in result.changes if one[0].docnum == voucher]
            if part.costs or part.changes:
                mine[slot] = part
        try:
            if any(card.posopr not in (stock_recost.PURCHASE, stock_recost.TRANSFER_IN) for part in mine.values() for card, _old, _new in part.changes):
                raise stock_recost.Left(stock_recost.WHY_KIND, voucher)
            planned = stock_recost.journal_plan(view.dir, mine, accounts, fallback, view=view)
        except stock_recost.Left as left:
            log.info("voucher %s: %s, changed by account", voucher, left)
            planned = _net_lines(view, voucher, mine, accounts, fallback)
            if planned is None:   # 凭证被人删了、没过账：不替人补，照旧提示
                for code in sorted({code for code, _none in mine}):
                    if any(one["code"] == code and one["why"] == stock_recost.WHY_VOUCHER for one in view.rec.notes.get(stock_recost.NOTE_LEFT, [])):
                        kept.add(code)
                        continue
                    stock_recost.note_left(view.rec, code, next(card for card, _o, _n in [*mine[code, None].costs, *mine[code, None].changes]).raw["DOCDAT"], stock_recost.WHY_VOUCHER)
                    kept.add(code)
                continue
        entries += stock_recost.journal_record(view.dir, planned, rec=view)
    _mark(view, entries)
    return kept


def _net_lines(view: View, voucher: str, mine: Dict[tuple, stock_recost.Result], accounts, fallback: str) -> Optional[list]:
    """按「凭证 + 科目」把净额改对（借正贷负）：有这个科目的行就改它，翻边换借贷，到 0 打删除标记，没有就补一行。整张都没有：原来就没有成本、
    也没有单头的（卖超时成本 0 的领用、逐个科目都抵成 0 的调整与盘点）新建一张；别的是人删的、没过账的，不知道该是多少，回 None。"""
    from . import dbf_writer

    moved: Dict[str, Decimal] = {}
    kinds: Dict[str, str] = {}
    first = next(card for part in mine.values() for card, _old, _new in [*part.costs, *part.changes])
    for (code, _none), part in mine.items():
        inventory, cost = accounts[code]
        for card, old, new in part.costs:
            grows = card.posopr in (stock_recost.RETURN,)
            counter = str(card.raw.get(stock_recost._COUNTER[card.posopr]) or "").strip() if card.posopr in stock_recost._COUNTER else ""
            delta, counter = (old - new, counter or cost) if not grows else (new - old, cost)   # 存货的净额变多少
            seqit = {stock_recost.RETURN: ("8", "9"), stock_recost.SALE: ("9", "8")}.get(card.posopr, ("1", "1"))
            for account, value, seq in ((inventory, delta, seqit[0]), (counter, -delta, seqit[1])):
                moved[account] = moved.get(account, ZERO) + value
                kinds.setdefault(account, seq)
        for _card, old, new in part.changes:
            for account, value in ((inventory, new - old), (cost, old - new)):
                moved[account] = moved.get(account, ZERO) + value
                kinds.setdefault(account, "1")
    lines = stock_recost._journal(view.dir, {voucher}, view)[voucher]
    planned: list = []
    departmental = dbf_writer._department_accounts(view.dir)
    like = lines[0][1] if lines else None
    if like is None:
        fresh = first.posopr in (stock_whole.MAKE, stock_recost.ISSUE, *stock_recost.NETTED) and stock_recost._head_number(view.dir, voucher, view) is None \
            and stock_recost._never_had(view.dir, voucher, moved, view)
        return stock_recost._new_netted_voucher(view.dir, first, moved, view) if fresh else None
    alive, inventories = len(lines), {accounts[code][0] for code, _none in mine}   # 存货科目不能记账时写入的是默认存货科目（``fallback``）
    for account, delta in moved.items():
        if abs(delta) <= _NEAR:
            continue
        hits = [(number, row) for number, row in lines if str(row.get("ACCNUM") or "").strip() == account and row.get("AMOUNT") is not None] or \
            [(number, row) for number, row in lines if account in inventories and str(row.get("ACCNUM") or "").strip() == fallback and row.get("AMOUNT") is not None]
        # 同一科目有几行：先挑行次对得上的，再挑够减的
        hits.sort(key=lambda one: (str(one[1].get("SEQIT") or "").strip() != kinds[account], -_dec(one[1].get("AMOUNT"))))
        if not hits:
            now = delta
            planned.append((LINES, dbf_writer._gl_line(voucher, kinds[account], like.get("VOUDAT"), account, str(like.get("DESCRP") or "").rstrip(),
                                                       S.TRNTYP_DEBIT if now > 0 else S.TRNTYP_CREDIT, stock_recost._q2(abs(now)),
                                                       str(like.get("DEPCOD") or "").strip(), departmental), None))
            alive += 1
            continue
        number, row = hits[0]
        debit = str(row.get("TRNTYP") or "").strip() == S.TRNTYP_DEBIT
        now = stock_recost._q2(_dec(row.get("AMOUNT")) * (1 if debit else -1) + delta)
        alive -= not now
        planned.append((number, {**row, stock_recost.SIDE: (S.TRNTYP_DEBIT if now > 0 else S.TRNTYP_CREDIT) if now else None}, abs(now) or None))
    if not alive:
        head = stock_recost._head_number(view.dir, voucher, view)
        if head is not None:
            planned.append(("GLJNL!", {"number": head}, None))
    return planned


def _mark(view: View, entries: List[dict]) -> None:
    """改到的旧凭证：科目余额对应格标待重算，并进前面已经标的。"""
    if not entries:
        return
    already = {(str(row.get("ACCNUM") or "").strip(), str(row.get("DEPCOD") or "").strip()) for row in view.rec.pending(glbal_mark.TABLE)}
    for op in glbal_mark.ops(view.dir, entries):
        if hasattr(op, "changes"):
            (old, new), = op.changes.values()
            now = str(view.rec.current(op.table, op.recno, glbal_mark.FIELD, old) or "").ljust(len(new))
            view.rec.swap(op.table, op.recno, {glbal_mark.FIELD: (old, "".join("0" if "0" in pair else pair[0] for pair in zip(now, new)))})
        elif hasattr(op, "values"):
            if (op.values["ACCNUM"], op.values["DEPCOD"]) not in already:
                view.rec.extend([op])
        elif (op.value, dict(op.more).get("DEPCOD", "")) not in already:
            view.rec.extend([op])


def _notes(rec, results, out: Settled, kept: set) -> None:
    """回执：整件算过的货不再提示「旧单成本未重算」；改了哪些旧单照实列。"""
    left = [one for one in rec.notes.get(stock_recost.NOTE_LEFT, []) if one["code"] not in out.codes or one["code"] in kept and one["why"] == stock_recost.WHY_VOUCHER]
    rec.notes.pop(stock_recost.NOTE_LEFT, None)
    if left:
        rec.notes[stock_recost.NOTE_LEFT] = left
    else:
        rec.notes.pop(stock_recost.NOTE_DONE, None)
    if out.docs:
        listed = sorted(out.docs.items())
        rec.notes[stock_recost.NOTE_DONE] = {"count": len(listed), "docs": [[doc, float(old), float(new)] for doc, (old, new) in listed[:stock_recost.LISTED]]}


__all__ = ["Settled", "View", "settle"]
