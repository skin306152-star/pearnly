# -*- coding: utf-8 -*-
"""一张单读库存卡（STCRD）的次数（12-23，1.12.61 矩阵退货两格超预算）：热门存货的行散在全表，按存货读一遍就接近整张表。

- 看「当天已有哪些行」只按日期读那一天；
- 增加的行（进货、退货、调增）接在当前批后面时用不到各批，不读这件存货的历史；
- 真要取批时一件存货一张单只读一次；
- 只是读得少：成本、批次栏、写后的链与一开始就把各批读齐完全一样。"""

from __future__ import annotations

import dataclasses
import datetime as dt
import random
from decimal import Decimal

import dbf
import pytest

from companion import cdx_lookup, dbf_schema as S, stock_chain, stock_costing, stock_location
from test_dbf_stock import _chain, _receipt
from test_stock_location import _buy, _item, _purchase, _sale, _sell, acct  # noqa: F401
from test_stock_trade_chain import by_place  # noqa: F401

DAY = dt.date(2026, 3, 20)  # 测试单的单据日
PLACE = ("ICE01", "01")


@pytest.fixture
def item_reads(monkeypatch):
    """按存货读 STCRD 的每一次（读了哪几件）。"""
    seen = []
    real = stock_location.rows_where

    def rows_where(account_dir, table, name, field, values, **kw):
        if name == "STCRD" and field == "STKCOD":
            seen.append(set(values))
        return real(account_dir, table, name, field, values, **kw)

    monkeypatch.setattr(stock_location, "rows_where", rows_where)
    return seen


def move_keys(account_dir, table, parts, values, where):
    """Express 的「物料 + 日期」索引（看后面的日子有没有明细，12-24 D-102）：键里就有，不读行；别的标签当没有。"""
    if tuple(parts) != stock_chain.MOVE_KEY:
        return None
    assert (table, where) == ("STCRD", ".NOT.DELETED.AND.POSOPR<>''")
    t = dbf.Table(str(account_dir / "STCRD.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_ONLY)
    try:
        return {value: [(dbf.recno(r) + 1, (value, f"{r.DOCDAT:%Y%m%d}", r.POSOPR.strip(), r.DOCNUM.strip(), r.SEQNUM.strip()))
                        for r in t if not dbf.is_deleted(r) and r.DOCDAT and r.STKCOD.strip() == value] for value in values}
    finally:
        t.close()


@pytest.fixture
def day_index(monkeypatch):
    """Express 的日期索引（DTOS(DOCDAT)）：记下问了哪些键，照表回行号。"""
    asked = []

    def find_key(account_dir, table, parts):
        if table != "STCRD":
            return None
        asked.append(parts)
        (name, day), = parts
        assert name == "DTOS(DOCDAT)"
        t = dbf.Table(str(account_dir / "STCRD.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_ONLY)
        try:
            return [dbf.recno(r) + 1 for r in t if not dbf.is_deleted(r) and r.DOCDAT and f"{r.DOCDAT:%Y%m%d}" == day]
        finally:
            t.close()

    monkeypatch.setattr(cdx_lookup, "find_key", find_key)
    monkeypatch.setattr(cdx_lookup, "find_keys", move_keys)
    return asked


@pytest.mark.usefixtures("as_recorded")
def test_a_purchase_behind_the_current_lot_reads_only_that_day(by_place, item_reads, day_index):
    res = _buy(by_place, _purchase([_item("ICE01", 4, 200.0, "stock_item"), _item("ICE01", 1, 60.0, "stock_item")]))
    assert res.ok, res.error
    assert item_reads == []
    assert day_index == [[("DTOS(DOCDAT)", "20260115")]]


@pytest.mark.usefixtures("as_recorded")
def test_a_purchase_between_the_days_rows_still_reads_only_that_day(by_place, item_reads, day_index):
    """当天前面有别的进货、后面有赊销：进货排在赊销前面，赊销那一行要跟着重算（12-26），为此看一次这件存货排在当前批后面的批。
    真账套按进货类索引只读那几行；这里的合成账套没有那条索引，记成按存货读了一次。"""
    assert _buy(by_place, _purchase([_item("ICE01", 4, 200.0, "stock_item")])).ok
    assert _sell(by_place, _sale([_item("ICE01", 1, 100.0, "stock_sale")], docdate="690115")).ok
    item_reads.clear()
    res = _buy(by_place, _purchase([_item("ICE01", 2, 110.0, "stock_item")], ref_no="PO-2"))
    assert res.ok, res.error
    assert item_reads == [{"ICE01"}]


@pytest.mark.usefixtures("as_recorded")
def test_a_sale_reads_the_card_of_an_item_once(by_place, item_reads, day_index):
    res = _sell(by_place, _sale([_item("ICE01", 1, 100.0, "stock_sale"), _item("ICE01", 2, 200.0, "stock_sale")]))
    assert res.ok, res.error
    assert item_reads == [{"ICE01"}]
    assert len(day_index) == 1


def test_an_oversold_item_does_not_pull_in_the_cards_of_items_only_added(by_place, item_reads, monkeypatch):
    monkeypatch.setattr("companion.stock_sale.move_stmas", lambda *a, **k: None)
    _receipt(by_place, "RR0000013", dt.date(2026, 1, 6), 2, 40, code="ICE02")
    book = stock_costing.Book(by_place, "XX0000001", DAY, [PLACE])
    book.add("ICE01", PLACE, Decimal(1), Decimal(47), posopr="2", seq=1)
    item_reads.clear()  # 没有日期索引时，看当天的行也按存货读
    other = ("ICE02", "01")
    book.extend([other])
    book._load(other)
    assert all("ICE01" not in codes for codes in item_reads)
    book.take("ICE01", PLACE, Decimal(1), posopr="6", seq=2)
    assert item_reads[-1] == {"ICE01"}


def test_the_day_is_read_the_same_with_and_without_the_date_index(by_place, monkeypatch, request):
    _receipt(by_place, "RR0000011", DAY, 3, 150)
    _receipt(by_place, "HP0000001", DAY, 2, 90, loc="")
    _receipt(by_place, "RR0000012", DAY, 1, 50, code="ICE02")
    whole = stock_chain.day_rows(by_place, {PLACE, ("ICE02", "01")}, DAY)
    assert [row.order for row in whole[PLACE]] == [("0", "HP0000001", 1), ("0", "RR0000011", 1)]  # 没写仓的行算主仓
    request.getfixturevalue("day_index")
    assert stock_chain.day_rows(by_place, {PLACE, ("ICE02", "01")}, DAY) == whole
    assert stock_chain.moved_that_day(by_place, "ICE02", DAY)
    assert not stock_chain.moved_that_day(by_place, "ICE02", DAY, "RR0000012")


class _Eager(stock_costing.Book):
    """一开始就把各批读齐的写法（12-23 之前），当标准答案。"""

    def extend(self, places, masters=None):
        super().extend(places, masters)
        for slot in list(self.unread):
            self._load(slot)

    def _place_of(self, slot, posopr, seq, adding=False):
        then = super()._place_of(slot, posopr, seq)  # 不走「增加不必取批」那条近路
        return (then[0], []) if adding and then and stock_chain.goes_behind(then[0]) else then


class _Rec:
    """只收下主档增减，不落盘。"""

    def __init__(self):
        self.moves = []

    def pending(self, _table):
        return ()


def _run(book_class, account_dir, steps, monkeypatch):
    rec = _Rec()
    monkeypatch.setattr("companion.stock_sale.move_stmas",
                        lambda _dir, code, qty, value, lots=None, rec=None, fields=None: rec.moves.append((code, qty, value, lots, fields)))
    book = book_class(account_dir, "XX0000001", DAY, [PLACE], rec=rec)
    lines = []
    for seq, (kind, qty) in enumerate(steps, start=1):
        if kind == "add":
            lines.append(book.add("ICE01", PLACE, Decimal(qty), Decimal(qty) * 47, posopr="2", seq=seq))
        else:
            lines.append((book.price_out("ICE01", PLACE, Decimal(qty), posopr="6", seq=seq),
                          book.take("ICE01", PLACE, Decimal(qty), posopr="6", seq=seq)))
    chains, values = book.chain_writes()
    return lines, [(key, stock_chain.stored_head(c), c.bal, c.val) for key, c in chains.items()], values, rec.moves


STARTS = {
    "current lot with some left": {},
    "current lot used up": {"MREMBAL": 0.0, "MREMVAL": 0.0},
    "sold past the lots": {"MLOTNUM": "-02601010RR0000009     1", "MREMBAL": 0.0, "MREMVAL": 0.0, "LOCBAL": -3.0},
    "no lot recorded": {"MLOTNUM": "", "MREMBAL": 0.0, "MREMVAL": 0.0, "LOCBAL": 0.0},
    "opening balance": {"MLOTNUM": "B/F", "MREMBAL": 1.0, "MREMVAL": 30.0, "LOCBAL": 21.0},
    "more held than the lots cover": {"LOCBAL": 15.0},
}


@pytest.mark.parametrize("same_day", (False, True))
@pytest.mark.parametrize("start", sorted(STARTS))
def test_reading_lots_only_when_needed_gives_the_same_cost(by_place, monkeypatch, start, same_day):
    if STARTS[start]:
        _chain(by_place, "ICE01", "01", **STARTS[start])
    if start == "more held than the lots cover":
        _receipt(by_place, "RR0000012", dt.date(2025, 12, 1), 5, 300)  # 单据日比当前批早、后来才补录的进货
    if same_day:  # 当天已有排在后面的行：本单走开日的链
        _receipt(by_place, "ZZ0000009", DAY, 6, 330)
        table = dbf.Table(str(by_place / "STCRD.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            with table[-1] as row:
                row["POSOPR"], row["MLOTNUM"], row["MREMBAL"], row["MREMVAL"] = "8", "202601010RR0000009     1", 2.0, 80.0
        finally:
            table.close()
    rng = random.Random(f"{start}{same_day}")
    for _ in range(25):
        steps = [(rng.choice(("add", "take")), rng.randint(1, 9)) for _ in range(rng.randint(1, 6))]
        assert _run(stock_costing.Book, by_place, steps, monkeypatch) == _run(_Eager, by_place, steps, monkeypatch), steps


@pytest.fixture
def receipt_index(monkeypatch):
    """Express 只含进货类行的索引：照表回 (行号, 键的各栏)；记下之后真从表里读了哪几行。"""
    read = []

    def find_keys(account_dir, table, parts, values, where):
        assert (table, tuple(parts), where) == ("STCRD", stock_chain.RECEIPT_KEY, stock_chain.RECEIPT_WHERE)
        t = dbf.Table(str(account_dir / "STCRD.DBF"), codepage=S.CODEPAGE)
        t.open(dbf.READ_ONLY)
        try:
            out = {value: [] for value in values}
            for r in t:
                code, op = (r.STKCOD or "").strip(), (r.POSOPR or " ")[0]
                if not dbf.is_deleted(r) and code in out and (op < "4" or op == ":"):
                    out[code].append((dbf.recno(r) + 1, (code, (r.LOCCOD or "").strip(), f"{r.DOCDAT:%Y%m%d}" if r.DOCDAT else "",
                                                         op.strip(), (r.DOCNUM or "").strip(), str(r.SEQNUM or "").strip())))
            return out
        finally:
            t.close()

    real = cdx_lookup.records

    def records(table, numbers, **kw):
        numbers = list(numbers)
        read.extend(numbers)
        return real(table, numbers, **kw)

    monkeypatch.setattr(cdx_lookup, "find_keys", find_keys)
    monkeypatch.setattr(cdx_lookup, "records", records)
    return read


def test_only_the_current_lot_and_what_follows_it_are_read(by_place, item_reads, receipt_index):
    for n in range(8):
        _receipt(by_place, f"RR00000{20 + n}", dt.date(2026, 1, 2 + n), 5, 100 + n)
    cards = stock_chain.Cards(by_place)
    head = stock_chain.lot_id(dt.date(2026, 1, 7), "0", "RR0000025", 1)
    chain = stock_chain.Chain(head, Decimal(3), Decimal(60), False)
    got = stock_chain.fifo_cards(by_place, {PLACE: chain}, cards=cards)[PLACE]
    assert [lot.head[9:18] for lot in got[1]] == ["RR0000026", "RR0000027"] and got[0].price == Decimal("21")
    assert len(set(receipt_index)) == 3 and item_reads == []
    # 再问同一条链不再读表
    receipt_index.clear()
    assert stock_chain.fifo_cards(by_place, {PLACE: chain}, cards=cards)[PLACE] == got and receipt_index == []


def test_reading_by_the_receipt_index_gives_the_same_lots_as_reading_everything(by_place, monkeypatch, request):
    """随机的批、补录的早日期、数量不为正的行、没写仓的行：各种当前批、``before``、有没有结存可补，两种读法逐批相同。"""
    rng = random.Random(1224)
    heads = ["", stock_chain.EMPTY_HEAD, "20991231" + "0" + "RR9999999".ljust(12) + "  1"]
    for n in range(40):
        day = dt.date(2026, 1, 1) + dt.timedelta(days=rng.randrange(60))
        _receipt(by_place, f"RR00001{n:02}", day, rng.choice([0, 1, 4, 9]), rng.randrange(1, 90), loc=rng.choice(["01", "01", "", "02"]))
        heads.append(stock_chain.lot_id(day, "0", f"RR00001{n:02}", 1))
    asks = []
    for head in heads:
        for slot in (PLACE, ("ICE01", "02"), ("ICE01", None)):
            chain = stock_chain.Chain(head, Decimal(1), Decimal(10), False)
            for held in (None, Decimal(0), Decimal(25), Decimal(500)):
                asks.append((slot, dataclasses.replace(chain, held=held), rng.choice([None, dt.date(2026, 2, 1)])))
    def answers():
        return [stock_chain.fifo_cards(by_place, {slot: chain}, before) for slot, chain, before in asks]
    whole = answers()
    request.getfixturevalue("receipt_index")
    assert answers() == whole


def test_an_index_that_does_not_match_the_table_falls_back_to_the_old_reading(by_place, item_reads, receipt_index, monkeypatch):
    """索引没跟上表（键指到的行现在是别的存货）：不拿别家的进货当成本，照旧全读。"""
    _receipt(by_place, "RR0000031", dt.date(2026, 1, 5), 5, 100)
    _receipt(by_place, "RR0000032", dt.date(2026, 1, 6), 5, 900, code="ICE02")
    chain = stock_chain.Chain("", Decimal(0), Decimal(0), False)
    want = stock_chain.fifo_cards(by_place, {PLACE: chain})[PLACE]
    real = cdx_lookup.find_keys

    def stale(*args):
        found = real(*args)
        other = real(by_place, "STCRD", stock_chain.RECEIPT_KEY, ["ICE02"], stock_chain.RECEIPT_WHERE)["ICE02"]
        return {code: [(other[-1][0], key) if key[4] == "RR0000031" else (number, key) for number, key in rows]
                for code, rows in found.items()}

    monkeypatch.setattr(cdx_lookup, "find_keys", stale)
    item_reads.clear()
    assert stock_chain.fifo_cards(by_place, {PLACE: chain})[PLACE] == want
    assert item_reads == [{"ICE01"}]


def test_the_rows_after_a_backdated_document_are_read_once_for_all_its_items(tmp_path, monkeypatch):
    """一张补录在旧单前面的单，几件货各要看后面动了多少：整张单一次读齐，逐行再问时不去读表（12-31：12 行热门货的销货单反复读了 2 GB）。"""
    from companion import cdx_lookup, stock_costing

    asked = []
    book = stock_costing.Book.__new__(stock_costing.Book)
    chain = stock_chain.Chain("X", Decimal(1), Decimal(1), held=Decimal(1))
    day = dt.date(2026, 5, 1)
    book.chains = {("A", "01"): chain, ("A", "02"): chain, ("B", "01"): chain, ("C", "01"): stock_chain.replace(chain, derived=True), ("D", None): chain}
    book.back = {("A", "01"): stock_chain.Back(day, []), ("A", "02"): stock_chain.Back(day - dt.timedelta(days=2), []), ("B", "01"): stock_chain.Back(day, []),
                 ("C", "01"): stock_chain.Back(day, []), ("D", None): stock_chain.Back(day, [])}
    book.cards = type("Cards", (), {"later_rows": lambda _self, days: asked.append(days)})()
    monkeypatch.setattr(stock_costing.Book, "extend", lambda _self, _lines: None)
    monkeypatch.setattr(cdx_lookup, "expect", lambda *_a: None)
    book.foresee([("A", "01"), ("B", "01")])
    assert asked == [{"A": day - dt.timedelta(days=2), "B": day}]
