# -*- coding: utf-8 -*-
"""CC 写进货 / 销货的库存行与库存单同一套取价与批次栏（``stock_costing``，K 系列第一项 11-22）。

- 分仓计价（LOC_COST = Y）：进货成为这个仓链上新的一批、LOCVAL 增加；销货按这个仓的链取最早仍有剩余的批，明细记链写前结存与指针，
  LOCVAL 减少；出超的部分按 0、链停在 0（原生）。以前两边都只动主档那条链，STLOC 的链与 LOCVAL 不动（11-18 实测）。
- 平均成本：销货按主档批次链 MREMVAL / MREMBAL 取价（原生 4.2），以前按总结存均价。
- 混行单分几段写时同一个取价状态接着用。
"""

from __future__ import annotations

import datetime as dt

import pytest

from account_rules_fixture import cost_method, isinfo
from test_dbf_stock import _chain, _receipt
from test_stock_balance_native import _set
from test_stock_location import _buy, _item, _purchase, _rows, _sale, _sell, _stloc, acct  # noqa: F401

HEAD = "202601010RR0000009     1"  # 当前批
NEXT = "202601050RR0000010     1"  # 排在它后面的那一批


@pytest.fixture
def by_place(acct):
    """先进先出 + 分仓计价：ICE01 在 01 仓有 12 个 = 当前批 RR0000009 剩 2 个（单价 40）+ RR0000010 的 10 个（单价 45）。
    链三栏只记当前批的剩余（12-23，Express 自己写的 13 万行先进先出出库逐行重放）。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", LOC_COST="Y", NEGALLOW="Y")
    cost_method(acct, "F")
    _receipt(acct, "RR0000009", dt.date(2026, 1, 1), 10, 400)
    _receipt(acct, "RR0000010", dt.date(2026, 1, 5), 10, 450)
    _chain(acct, "ICE01", "01", MLOTNUM=HEAD, MREMBAL=2.0, MREMVAL=80.0, LOCVAL=530.0, LOCBAL=12.0)
    return acct


def test_a_purchase_in_a_book_costed_by_warehouse_becomes_a_lot_on_that_warehouse_chain(by_place):
    res = _buy(by_place, _purchase([_item("ICE01", 4, 200.0, "stock_item")]))
    assert res.ok, res.error
    line = _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]
    # 原生增加行：成为新的一批，明细记这个仓的链写前结存与当前批的指针
    assert (line["POSOPR"], line["MLOTNUM"].strip(), line["MREMBAL"], line["MREMVAL"]) == ("0", HEAD, 2.0, 80.0)
    assert (line["LOTBAL"], line["LOTVAL"], line["LUNITPR"]) == (4.0, 200.0, 50.0)
    # 先进先出：进货不动当前批，只加这个仓的货值；新的一批排在后面
    place = _stloc(by_place, "ICE01", "01")
    assert (place["MLOTNUM"].strip(), place["MREMBAL"], place["MREMVAL"], place["LOCVAL"]) == (HEAD, 2.0, 80.0, 730.0)
    master = _rows(by_place, "STMAS", STKCOD="ICE01")[0]
    assert (master["MLOTNUM"].strip(), master["MREMBAL"], master["MREMVAL"]) == (HEAD, 2.0, 80.0)


def test_a_sale_in_a_book_costed_by_warehouse_takes_that_warehouse_earliest_lot_and_moves_its_chain(by_place):
    res = _sell(by_place, _sale([_item("ICE01", 3, 300.0, "stock_sale")]))
    assert res.ok, res.error
    line = _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]
    # 出 3 = RR0000009 剩的 2 × 40 + 1 × 45（以前按总结存均价 10，主档 50 / 5）
    assert (line["XTRNVAL"], line["MLOTNUM"].strip(), line["MREMBAL"], line["MREMVAL"]) == (125.0, HEAD, 2.0, 80.0)
    place = _stloc(by_place, "ICE01", "01")
    assert (place["MLOTNUM"].strip(), place["MREMBAL"], place["MREMVAL"], place["LOCVAL"]) == (NEXT, 9.0, 405.0, 405.0)


def test_selling_more_than_the_warehouse_holds_costs_only_what_is_there_like_native(by_place):
    """原生 1-戊① / 11-19 允许负库存实录：结存为正但不够时只按现有货值计，多出的按 0；以前按均价 × 全部数量。"""
    res = _sell(by_place, _sale([_item("ICE01", 15, 1500.0, "stock_sale")]))
    assert res.ok, res.error
    line = _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]
    assert line["XTRNVAL"] == 530.0
    place = _stloc(by_place, "ICE01", "01")
    assert (place["MLOTNUM"].strip(), place["MREMBAL"], place["MREMVAL"], place["LOCVAL"]) == ("-" + NEXT[1:], 0.0, 0.0, 0.0)


def test_a_sale_and_a_purchase_on_an_average_cost_warehouse_without_a_lot_number_use_its_own_balance(acct):
    """D-263：仓里有结存却没批号、平均成本：销货按这个仓的结存货值取价（12-22 NLTTEST 原生销货：以前成本记 0，数是编的），进货并进来。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", LOC_COST="Y")
    cost_method(acct, "A")
    _chain(acct, "ICE01", "01", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCBAL=40.0, LOCVAL=510.0, BEGBAL=40.0, BEGVAL=510.0)
    _set(acct, "STMAS", "STKCOD", "ICE01", MREMBAL=0.0, MREMVAL=0.0, TOTBAL=255.0, TOTVAL=8448.23)
    sold = _sell(acct, _sale([_item("ICE01", 2, 300.0, "stock_sale")]))
    assert sold.ok, sold.error
    line = _rows(acct, "STCRD", DOCNUM=sold.docnum)[0]
    assert (line["XTRNVAL"], line["MLOTNUM"].strip(), line["MREMBAL"], line["MREMVAL"]) == (25.5, "B/F", 40.0, 510.0)
    place = _stloc(acct, "ICE01", "01")
    assert (place["MREMBAL"], round(place["MREMVAL"], 2), round(place["LOCVAL"], 2)) == (38.0, 484.5, 484.5)
    bought = _buy(acct, _purchase([_item("ICE01", 4, 200.0, "stock_item")]))
    assert bought.ok, bought.error
    place = _stloc(acct, "ICE01", "01")
    # 同一天进货排在销货前面：那张销货按并进来以后的均价重算成 32.27
    assert _rows(acct, "STCRD", DOCNUM=sold.docnum)[0]["XTRNVAL"] == 32.27
    assert (place["MLOTNUM"].strip()[8:9], place["MREMBAL"], round(place["MREMVAL"], 2), round(place["LOCVAL"], 2)) == ("0", 42.0, 677.73, 677.73)


def test_a_transfer_in_is_not_a_lot_of_its_own_when_the_book_is_not_costed_by_warehouse(acct):
    """不分仓、先进先出：调拨不动主档链，调入行没有金额。5 个 @10 调走 4，再进 5 个 @20，出 7 = 5 × 10 + 2 × 20（以前取到调入行的 0 元，记 50）。"""
    from test_dbf_transfer import _line as moved_line, _transfer, _write as transfer
    from account_rules_fixture import seed
    from test_dbf_stock import _set_master

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(acct, "F")
    seed(acct, "ISRUN", [{"DOCTYP": "RL", "PREFIX": "RL", "DOCNUM": "0000001", "JNLTYP": ""}])
    _receipt(acct, "RR0000009", dt.date(2026, 1, 1), 5, 50)
    _set_master(acct, MLOTNUM=HEAD, MREMBAL=5.0, MREMVAL=50.0, TOTBAL=5.0, TOTVAL=50.0)
    assert transfer(acct, _transfer([moved_line("ICE01", 4)], docdate_be="690301")).ok
    assert _buy(acct, _purchase([_item("ICE01", 5, 100.0, "stock_item")], docdate="690310")).ok
    sold = _sell(acct, _sale([_item("ICE01", 7, 700.0, "stock_sale")]))
    assert sold.ok, sold.error
    assert _rows(acct, "STCRD", DOCNUM=sold.docnum)[0]["XTRNVAL"] == 90.0


def test_a_sale_in_an_average_cost_book_takes_the_master_lot_chain_not_the_total_average(acct):
    """原生 4.2（平均成本账套）：出库取主档批次链 MREMVAL / MREMBAL；总结存均价与链不同时按链。"""
    from test_dbf_stock import _hold

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A")
    _hold(acct, "ICE01", 5.0, 60.0)  # 链与总结存都是 5 / 60（单价 12）
    import dbf
    from companion import dbf_schema

    table = dbf.Table(str(acct / "STMAS.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in dbf_schema.live_rows(table):
            if rec.STKCOD.strip() == "ICE01":
                with rec as row:
                    row["TOTBAL"], row["TOTVAL"] = 8.0, 80.0  # 总结存均价 10
    finally:
        table.close()
    res = _sell(acct, _sale([_item("ICE01", 2, 200.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(acct, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 24.0


def test_stock_lines_split_by_a_service_line_share_one_costing_state(by_place):
    """混行单（库存 / 非库存 / 库存）分三段写：后一段接着前一段已经扣过的批，不重读写前的链。"""
    items = [_item("ICE01", 2, 200.0, "stock_sale"), _item("SV01", 1, 50.0, "direct"), _item("ICE01", 2, 200.0, "stock_sale")]
    res = _sell(by_place, _sale(items))
    assert res.ok, res.error
    values = sorted(row["XTRNVAL"] for row in _rows(by_place, "STCRD", DOCNUM=res.docnum) if row["STKCOD"].strip() == "ICE01")
    assert values == [80.0, 90.0]  # 先 RR0000009 剩的 2 × 40，再 RR0000010 的 2 × 45
    place = _stloc(by_place, "ICE01", "01")
    assert (place["MREMBAL"], place["LOCVAL"]) == (8.0, 360.0)


def _cash_sale(items, **header):
    """现销：借现金，其余同赊销。"""
    from test_stock_location import AR_ACC

    sale = _sale(items, **{"doctype": "HS", "ref_no": "HS-1", **header})
    lines = [dict(line, acc="11-01-01-00") if line["acc"] == AR_ACC else line for line in sale["lines"]]
    return {**sale, "lines": lines}


@pytest.mark.parametrize("method", ["A", "F"])
@pytest.mark.parametrize("where", ["01", None])
def test_a_document_sorting_between_the_days_rows_records_the_state_at_its_place(acct, method, where):
    """12-24 D-55（69EXP\\TEST 原生：当天进货 24 → 赊销两张 → 再录现销）：Express 按「动作、单号」重排当天各张，现销 HS 排在赊销 IV 前面，
    明细记的是进货之后、赊销之前的 110 / 1,100.79，不是写的那一刻的 74；分仓、不分仓都一样。总结存照旧是此刻的减。"""
    from test_dbf_stock import _hold, _receipt as seed_receipt

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", **({"LOC_COST": "Y"} if where else {}))
    cost_method(acct, method)
    seed_receipt(acct, "RR0000009", dt.date(2026, 1, 1), 86, 860.79)
    _hold(acct, "ICE01", 86.0, 860.79)
    _master_chain(acct, MLOTNUM=HEAD)
    if where:
        _chain(acct, "ICE01", "01", MLOTNUM=HEAD, MREMBAL=86.0, MREMVAL=860.79, LOCVAL=860.79, LOCBAL=86.0)
    bought = _buy(acct, _purchase([_item("ICE01", 24, 240.0, "stock_item")], docdate="690320"))
    assert bought.ok, bought.error
    for ref, qty in (("IV-1", 20), ("IV-2", 16)):
        sold = _sell(acct, _sale([_item("ICE01", qty, 300.0, "stock_sale")], ref_no=ref))
        assert sold.ok, sold.error
    later = _rows(acct, "STCRD", DOCNUM=sold.docnum)[0]
    assert later["MREMBAL"] == (90.0 if method == "A" else 66.0)
    res = _sell(acct, _cash_sale([_item("ICE01", 2, 50.0, "stock_sale")]))
    assert res.ok, res.error
    assert res.docnum < sold.docnum  # HS 排在 IV 前面
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    lot = f"202603200{bought.docnum:<12}  1"
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].strip(), line["XTRNVAL"]) == \
        ((110.0, 1100.79, lot, 20.01) if method == "A" else (86.0, 860.79, HEAD, 20.02))
    master = _rows(acct, "STMAS", STKCOD="ICE01")[0]
    assert (master["TOTBAL"], master["MREMBAL"]) == (72.0, 72.0 if method == "A" else 48.0)
    if where:
        assert _stloc(acct, "ICE01", "01")["LOCBAL"] == 72.0
    # 再来一张现销，仍排在赊销前面：前面那张现销也算进去
    again = _sell(acct, _cash_sale([_item("ICE01", 3, 75.0, "stock_sale")], ref_no="HS-2"))
    assert again.ok, again.error
    assert _rows(acct, "STCRD", DOCNUM=again.docnum)[0]["MREMBAL"] == (108.0 if method == "A" else 84.0)


def _seed_day(acct, *rows):
    """当天已有的明细（别的程序 / Express 写的）：``(动作, 单号, 带符号数量, 货值, 记的批号, 记的结存, 记的货值, 其余栏)``。"""
    import dbf
    from companion import dbf_schema

    table = dbf.Table(str(acct / "STCRD.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for posopr, docnum, qty, value, head, bal, val, more in rows:
            dbf_schema.append_stcrd(table, {"STKCOD": "ICE01", "LOCCOD": "01", "DOCNUM": docnum, "SEQNUM": "1", "DOCDAT": dt.date(2026, 3, 20),
                                            "POSOPR": posopr, "TRNQTY": float(qty), "XTRNQTY": float(qty), "XTRNVAL": float(value),
                                            "MLOTNUM": head, "MREMBAL": float(bal), "MREMVAL": float(val), **more})
    finally:
        table.close()


def _book_of(acct, method, held, value, head=HEAD, *, docnum="JU0000009"):
    """不分仓、单价两位的账套上的一张单（只算、不落盘）。"""
    from companion import stock_costing
    from test_dbf_stock import _hold
    from test_stock_card_reads import _Rec

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y")
    cost_method(acct, method)
    _hold(acct, "ICE01", float(held), float(value))
    _master_chain(acct, MLOTNUM=head)
    return stock_costing.Book(acct, docnum, dt.date(2026, 3, 20), [("ICE01", "01")], rec=_Rec())


@pytest.fixture
def no_master(monkeypatch):
    monkeypatch.setattr("companion.stock_sale.move_stmas", lambda *a, **k: None)


PLACE = ("ICE01", "01")


def test_an_adjustment_that_adds_is_walked_as_an_addition(acct, no_master):
    """动作 8 的数量自带正负，真账里有增加的那一行写 8 的：不能当成减少。"""
    from decimal import Decimal as D

    _seed_day(acct, ("8", "JU0000001", 10, 100, HEAD, 100, 1000, {}), ("9", "IV0000001", 5, 50, HEAD, 110, 1100, {}))
    book = _book_of(acct, "A", 105, 1050, docnum="JU0000009")
    line = book.take("ICE01", PLACE, D(1), posopr="8", seq=1)
    assert (line.fields["MREMBAL"], line.fields["MREMVAL"]) == (110.0, 1100.0)


def test_lines_of_one_document_are_each_placed_where_they_sort(acct, no_master):
    """一张调整单里增加（1）排在当天领用（6）前面、减少（8）排在后面：各按自己的位置记。"""
    from decimal import Decimal as D

    _seed_day(acct, ("6", "OU0000001", 30, 300, HEAD, 100, 1000, {}))
    book = _book_of(acct, "A", 70, 700)
    added = book.add("ICE01", PLACE, D(10), D(100), posopr="1", seq=1)
    taken = book.take("ICE01", PLACE, D(5), posopr="8", seq=2)
    assert (added.fields["MREMBAL"], taken.fields["MREMBAL"]) == (100.0, 80.0)
    assert book.chains["ICE01", None].bal == D(75)


def test_whether_a_sale_has_goods_is_judged_at_its_place(acct):
    """当天进货 24 又被赊销卖完，再录现销：现销排在赊销前面，那时有货，照链结转成本（以前看写的那一刻结存 0，成本记 0）。"""
    from test_dbf_stock import _hold

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    cost_method(acct, "A")
    _hold(acct, "ICE01", 0.0, 0.0)
    assert _buy(acct, _purchase([_item("ICE01", 24, 240.0, "stock_item")], docdate="690320")).ok
    assert _sell(acct, _sale([_item("ICE01", 24, 480.0, "stock_sale")], ref_no="IV-1")).ok
    res = _sell(acct, _cash_sale([_item("ICE01", 2, 40.0, "stock_sale")]))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["MREMBAL"], line["XTRNVAL"]) == (24.0, 20.0)


def test_a_day_that_opens_without_a_lot_takes_only_the_lots_still_held(acct, no_master):
    """先进先出、当天第一行没记批号（旧版写的）：开日的批按结存从最近几批数，不从早已卖完的批取。"""
    from decimal import Decimal as D
    from test_dbf_stock import _receipt as seed_receipt

    seed_receipt(acct, "RR0000001", dt.date(2026, 1, 1), 100, 500)
    seed_receipt(acct, "RR0000002", dt.date(2026, 2, 1), 20, 200)
    _seed_day(acct, ("9", "IV0000001", 3, 30, "", 0, 0, {}))
    book = _book_of(acct, "F", 17, 170, head="", docnum="HS0000001")
    assert book.take("ICE01", PLACE, D(5), posopr="9", seq=1).value == D(50)


def test_a_day_that_opens_below_zero_keeps_the_shortage(acct, no_master):
    """平均成本、结存 -5 时进货 10，那一行记的写前是 0：之后排在中间的单要从 -5 算起，是 5 不是 10。"""
    from decimal import Decimal as D

    _seed_day(acct, ("0", "RR0000001", 10, 100, "B/F", 0, 0, {}), ("9", "IV0000001", 1, 10, HEAD, 5, 100, {}))
    book = _book_of(acct, "A", 4, 90, docnum="HS0000001")
    assert book.take("ICE01", PLACE, D(1), posopr="9", seq=1).fields["MREMBAL"] == 5.0


def test_the_price_on_the_card_is_the_price_of_that_days_lot(acct, no_master):
    from decimal import Decimal as D

    _seed_day(acct, ("0", "RR0000001", 3, 100, "", 0, 0, {"LOTBAL": 3.0, "LOTVAL": 100.0, "LUNITPR": 33.0}), ("9", "IV0000001", 1, 33, HEAD, 3, 100, {}))
    book = _book_of(acct, "F", 2, 67, docnum="HS0000001")
    assert book.take("ICE01", PLACE, D(2), posopr="9", seq=1).value == D(66)


def test_a_card_without_lot_columns_is_written_as_before(acct, monkeypatch):
    """老账套的库存卡没有批次栏：排不出当天的状态，照此刻的状态写，不许因此写不成。"""
    from companion import stock_chain

    _seed_day(acct, ("9", "IV0000001", 1, 10, HEAD, 5, 50, {}))
    cards = stock_chain.Cards(acct)
    real = stock_chain.S.Table

    class Old:
        """同一张表，但没有批次三栏。"""

        def __init__(self, *args, **kw):
            self.table = real(*args, **kw)

        def __getattr__(self, name):
            return getattr(self.table, name)

        def __iter__(self):
            return iter(self.table)

        @property
        def field_names(self):
            return [name for name in self.table.field_names if name not in ("MLOTNUM", "MREMBAL", "MREMVAL")]

    monkeypatch.setattr(cards, "_table", lambda: (lambda t: (t.open(__import__("dbf").READ_ONLY), t)[1])(Old(str(stock_chain._stcrd(acct)), codepage="cp874")))
    monkeypatch.setattr(stock_chain.stock_location, "rows_where", lambda _dir, table, *_a: [rec for rec in table.table])
    assert stock_chain.day_rows(acct, {("ICE01", None)}, dt.date(2026, 3, 20), cards=cards) == {}
    assert stock_chain.moved_that_day(acct, "ICE01", dt.date(2026, 3, 20), cards=cards)


def _master_chain(acct, **fields):
    import dbf
    from companion import dbf_schema

    table = dbf.Table(str(acct / "STMAS.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in dbf_schema.live_rows(table):
            if rec.STKCOD.strip() == "ICE01":
                with rec as row:
                    for name, value in fields.items():
                        row[name] = value
    finally:
        table.close()


TK_HEAD = "20261026:TK0000001     1"


def test_an_oversell_in_an_average_cost_book_writes_the_row_like_native_iv0000051(acct):
    """11-22 70EXP\\test 实录（物料 501780，链 25 / 1,200 卖 27）：原生只按链计 1,200、多出的按 0；明细记写前链 25 / 1,200 与当前批的指针；
    主档链 −2 / 0、批号首字符改「-」、LASUPD 改单据日。CC 以前记写后 −2 / 0、不带指针，财务原生存同日进货后被 Express 重算成 200（原生 1,260）。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    _master_chain(acct, TOTBAL=25.0, TOTVAL=1200.0, MREMBAL=25.0, MREMVAL=1200.0, MLOTNUM=TK_HEAD)
    res = _sell(acct, _sale([_item("ICE01", 27, 2700.0, "stock_sale")]))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["XTRNVAL"], line["XUNITPR"], line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].rstrip()) == \
        (1200.0, 44.444, 25.0, 1200.0, TK_HEAD)
    master = _rows(acct, "STMAS", STKCOD="ICE01")[0]
    assert (master["TOTBAL"], master["TOTVAL"], master["MREMBAL"], master["MREMVAL"]) == (-2.0, 0.0, -2.0, 0.0)
    assert master["MLOTNUM"].rstrip() == "-" + TK_HEAD[1:] and master["LASUPD"] == dt.date(2026, 3, 20)


def test_selling_the_whole_chain_in_a_fifo_book_without_warehouse_costing_takes_the_chain_value(acct):
    """11-22 实录（70EXP\\test 临时先进先出）：链整条卖完时原生按链货值 1,200，不按库存卡重建的批（CC 以前 1,170）。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    _receipt(acct, "RR0000009", dt.date(2026, 1, 1), 25, 1170)
    _master_chain(acct, TOTBAL=25.0, TOTVAL=1200.0, MREMBAL=25.0, MREMVAL=1200.0, MLOTNUM=TK_HEAD)
    res = _sell(acct, _sale([_item("ICE01", 27, 2700.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(acct, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 1200.0


def test_a_purchase_stamps_the_master_movement_date_like_native(acct):
    """11-22 实录：原生进货、销货都把主档 LASUPD 改成单据日。"""
    res = _buy(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item")]))
    assert res.ok, res.error
    assert _rows(acct, "STMAS", STKCOD="ICE01")[0]["LASUPD"] == dt.date(2026, 1, 15)


@pytest.mark.parametrize("kind", ["RR", "HP", "IV", "HS"])
def test_a_document_dated_before_the_last_movement_leaves_the_master_date_like_native(acct, kind):
    """原生补录较早日期的单不把主档最后变动日往回拨（12-23：手工录的 RR2400228、HP0000333）。"""
    late = dt.date(2026, 12, 31)
    _set(acct, "STMAS", "STKCOD", "ICE01", LASUPD=late)
    if kind in ("RR", "HP"):
        res = _buy(acct, _purchase([_item("ICE01", 2, 20.0, "stock_item")], doctype=kind))
    else:
        res = _sell(acct, _sale([_item("ICE01", 1, 20.0, "stock_sale")], doctype=kind))
    assert res.ok, res.error
    assert _rows(acct, "STCRD", DOCNUM=res.docnum)[0]["DOCDAT"] < late
    assert _rows(acct, "STMAS", STKCOD="ICE01")[0]["LASUPD"] == late


# —— 每件存货按自己的计价方法走链（12-23，D-18；依据：同一家公司两份真实账套副本里 Express 自己写的约 34 万行出库逐行重放，金额到分一致）——

def _set_stock(acct, **fields):
    _master_chain(acct, **fields)


def test_a_sale_takes_the_lot_express_points_at_not_the_newest_ones(by_place):
    """D-18（69EXP\\NLTTEST 的 38103140）：当前批 RX1800036 剩 24 个 / 16,196.10，之后又进了几批 15.893 的；卖 2 个 Express 是 1,349.68，
    直写以前当成整仓结存、从最新一批往回数，记成 31.79。"""
    head = "201808020RX1800036    20"
    _receipt(by_place, "RX1800036", dt.date(2018, 8, 2), 24, 16196.10, seq=" 20")
    _receipt(by_place, "RR2400001", dt.date(2026, 1, 10), 550, 8741.15)
    _chain(by_place, "ICE01", "01", MLOTNUM=head, MREMBAL=24.0, MREMVAL=16196.10, LOCBAL=574.0, LOCVAL=24937.25)
    res = _sell(by_place, _sale([_item("ICE01", 2, 300.0, "stock_sale")]))
    assert res.ok, res.error
    line = _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["XTRNVAL"], line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].strip()) == (1349.68, 24.0, 16196.10, head)
    place = _stloc(by_place, "ICE01", "01")
    assert (place["MLOTNUM"].strip(), place["MREMBAL"], round(place["MREMVAL"], 2)) == (head, 22.0, 14846.42)


def test_the_costing_method_is_the_one_of_the_item_group_not_of_the_book(by_place):
    """账套 COSMTD = F、存货挂在平均成本的科目组上（ISACC.METHOD = A）：按整条链的均价，进货并进链（原生 613093044105 等 1 万多次进货）。"""
    cost_method(by_place, "A")
    _chain(by_place, "ICE01", "01", MLOTNUM=NEXT, MREMBAL=12.0, MREMVAL=530.0)
    bought = _buy(by_place, _purchase([_item("ICE01", 4, 200.0, "stock_item")]))
    assert bought.ok, bought.error
    lot = f"202601150{bought.docnum:<12}  1"
    place = _stloc(by_place, "ICE01", "01")
    assert (place["MLOTNUM"].strip(), place["MREMBAL"], place["MREMVAL"]) == (lot, 16.0, 730.0)
    sold = _sell(by_place, _sale([_item("ICE01", 3, 300.0, "stock_sale")]))
    assert sold.ok, sold.error
    assert _rows(by_place, "STCRD", DOCNUM=sold.docnum)[0]["XTRNVAL"] == 136.88  # 45.625 × 3


def test_what_the_lots_do_not_cover_is_costed_at_the_standard_cost(by_place):
    """出超的部分按主档标准成本 STNPR（原生 613093044105 140.653、613903T87145 1,295）；没有标准成本就是 0。"""
    _set_stock(by_place, STNPR=30.0)
    res = _sell(by_place, _sale([_item("ICE01", 15, 1500.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 620.0  # 80 + 450 + 3 × 30


def test_a_warehouse_lot_still_costs_the_sale_when_the_total_balance_is_not_positive(by_place):
    """总结存 ≤ 0、这个仓的链上还有货（NLT 副本 26 件）：成本由链定，不当成没有成本。"""
    _set_stock(by_place, TOTBAL=-3.0, TOTVAL=0.0)
    res = _sell(by_place, _sale([_item("ICE01", 1, 100.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 40.0


@pytest.mark.parametrize("method, qty, bal, val, price, lots, standard, cost, after", [
    # 原生 613793T44115：4 个剩 1,728.55，出 8：1,728.55 + 4 × 432.138
    ("F", 8, 4, 1728.55, 432.138, [("202401050RR2400001     9", 91, 39324.60, 432.138)], 0, 3457.10, (87, 37596.05)),
    # 刚好出完：带走剩下的货值，指针不换（原生 643463U39105 出 18 / 2,081.96）
    ("F", 18, 18, 2081.96, 115.669, [("202407160RR2400160     7", 270, 31230.56, 115.669)], 0, 2081.96, (0, 0)),
    # 批单价乘数量，不是剩余货值 / 剩余数量（原生 15 个 464.99）
    ("F", 15, 1138, 35277.15, 30.999, [], 0, 464.99, (1123, 34812.16)),
    # 剩下的货值为负 / 为 0：只带走剩下的货值，不按单价算（12-23 测试账套 IV2300009、IV2300011）
    ("F", 2, 22, -28408.30, 1291.286, [], 0, -28408.30, (20, 0)),
    ("F", 1, 20, 0, 1291.286, [], 0, 0, (19, 0)),
    # 平均：单价先取 3 位小数（原生 HS002403932 100 个 3,099.90）
    ("A", 100, 1309, 40578.26, 0, [], 0, 3099.90, (1209, 37478.36)),
    # 平均出超：链上货值 + 超出的按标准成本（原生 HSP42400302），链记负数
    ("A", 738, 684, 94308.20, 0, [], 140.653, 101903.46, (-54, -7595.26)),
    # 平均、链已为负还剩货值：一起带走（原生 HS002400925）
    ("A", 2, -7, 137514.41, 0, [], 0, 137514.41, (-9, 0)),
])
def test_the_cost_of_native_rows(method, qty, bal, val, price, lots, standard, cost, after):
    from decimal import Decimal as D
    from companion import stock_chain

    def d(value):
        return D(str(value))

    chain = stock_chain.Chain("202311210RR2300246     8", d(bal), d(val), price=d(price))
    value, left, _lots = stock_chain.take(chain, d(qty), method=method, digits=3, standard=d(standard),
                                          lots=[stock_chain.Lot(head, d(n), d(v), d(p)) for head, n, v, p in lots])
    assert (value, left.bal, left.val) == (d(cost), d(after[0]), d(after[1]))


@pytest.mark.parametrize("left, value, costs", [(0.0, 0.0, 100.0), (1.0, 45.0, 95.0)])
def test_a_receipt_entered_late_with_an_earlier_date_still_costs_the_goods(by_place, left, value, costs):
    """当前批（1 月 5 日）出完或快出完，之后补录一张 1 月 3 日的进货：新的一批排在当前批前面，Express 指着的批不会回头，
    以前会当成没有成本；结存里有这些货，照这一批的单价出（12-23，107 本回放 T8GIZE 查出）。"""
    _receipt(by_place, "RR0000011", dt.date(2026, 1, 3), 4, 200)
    _chain(by_place, "ICE01", "01", MLOTNUM=NEXT, MREMBAL=left, MREMVAL=value, LOCBAL=left + 4, LOCVAL=value + 200)
    res = _sell(by_place, _sale([_item("ICE01", 2, 300.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == costs


def test_lots_already_used_up_are_not_counted_again(by_place):
    """结存与链对得上时，排在当前批前面的批都是出完的，不再算进来。"""
    _receipt(by_place, "RR0000011", dt.date(2026, 1, 3), 4, 200)
    _chain(by_place, "ICE01", "01", MLOTNUM=NEXT, MREMBAL=1.0, MREMVAL=45.0, LOCBAL=1.0, LOCVAL=45.0)
    res = _sell(by_place, _sale([_item("ICE01", 3, 300.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 45.0


def test_an_infinite_price_left_in_the_stock_card_does_not_stop_the_sale(by_place):
    """真实账套的库存卡里有 Express 自己留下的无穷大单价（一本 2 千多行，多在数量 0 的退货行）：1.12.49 遇到时整张写不成。"""
    import dbf
    from companion import dbf_schema

    table = dbf.Table(str(by_place / "STCRD.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        with table[-1] as row:
            row["XUNITPR"] = row["LUNITPR"] = float("inf")
    finally:
        table.close()
    res = _sell(by_place, _sale([_item("ICE01", 3, 300.0, "stock_sale")]))
    assert res.ok, res.error
    assert _rows(by_place, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 125.0


def _empty(acct):
    from test_dbf_stock import _hold

    _hold(acct, "ICE01", 0.0, 0.0)
    _chain(acct, "ICE01", "01", MLOTNUM="", MREMBAL=0.0, MREMVAL=0.0, LOCVAL=0.0, LOCBAL=0.0, BEGBAL=0.0, BEGVAL=0.0)


@pytest.mark.parametrize("method", ["A", "F"])
@pytest.mark.parametrize("where", ["01", None])
def test_a_sale_dated_before_later_days_is_costed_as_of_its_day(acct, method, where):
    """12-24 D-102：补录以前日期的单，Express 按那天的成本记，不看后来的进出；那天没有别的单、或排在那天最后都一样。
    以前按此刻的均价：副本里同一件货 1,174 对 134,939。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD=method, NEGALLOW="Y", **({"LOC_COST": "Y"} if where else {}))
    cost_method(acct, method)
    _empty(acct)
    for day, price in (("690120", 100.0), ("690320", 300.0)):
        assert _buy(acct, _purchase([_item("ICE01", 10, price * 10, "stock_item")], docdate=day, ref_no=day)).ok
    now = _rows(acct, "STMAS", STKCOD="ICE01")[0]

    def sell(day, qty):
        res = _sell(acct, _sale([_item("ICE01", qty, 999.0, "stock_sale")], docdate=day, ref_no=f"{day}-{qty}"))
        assert res.ok, res.error
        line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
        return line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].strip()[:8], line["XTRNVAL"]

    assert sell("690201", 2) == (10.0, 1000.0, "20260120", 200.0)   # 那天没有别的单：接在前一次之后
    assert sell("690120", 1) == (10.0, 1000.0, "20260120", 100.0)   # 排在那天进货后面、当天最后
    # 接着前面补录的两张：1 月 20 日那张补录后，2 月 1 日那张记的写前结存跟着改成 9（12-26 起后面的旧行跟着重算，同 Express）
    assert sell("690205", 3) == (7.0, 700.0, "20260120", 300.0)
    master = _rows(acct, "STMAS", STKCOD="ICE01")[0]
    assert (master["TOTBAL"], master["TOTVAL"]) == (now["TOTBAL"] - 6, now["TOTVAL"] - 600)
    if method == "A":
        assert (master["MREMBAL"], master["MREMVAL"], master["MLOTNUM"]) == (14.0, 3400.0, now["MLOTNUM"])
    assert sell("690321", 1)[3] == (242.86 if method == "A" else 100.0)   # 后面没有别的日子：照旧按此刻的链


def test_a_purchase_dated_before_later_days_leaves_the_pointer_on_the_latest_lot(acct):
    """平均成本：补录的进货记那天的写前结存，主档的指针仍指日期次序上最后那一批；作废后主档原样回去。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    cost_method(acct, "A")
    _empty(acct)
    for day in ("690120", "690320"):
        assert _buy(acct, _purchase([_item("ICE01", 10, 1000.0, "stock_item")], docdate=day, ref_no=day)).ok
    before = _rows(acct, "STMAS", STKCOD="ICE01")[0]
    res = _buy(acct, _purchase([_item("ICE01", 5, 250.0, "stock_item")], docdate="690201", ref_no="LATE"))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["MREMBAL"], line["MREMVAL"], line["MLOTNUM"].strip()[:8]) == (10.0, 1000.0, "20260120")
    after = _rows(acct, "STMAS", STKCOD="ICE01")[0]
    assert (after["MREMBAL"], after["MREMVAL"], after["MLOTNUM"]) == (25.0, 2250.0, before["MLOTNUM"])


def test_a_sale_dated_before_the_first_receipt_has_no_goods_that_day(acct):
    """那天还没进过货：没有那天的成本，不拿后来的均价顶。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A", NEGALLOW="Y")
    cost_method(acct, "A")
    _empty(acct)
    assert _buy(acct, _purchase([_item("ICE01", 10, 1000.0, "stock_item")], docdate="690320")).ok
    from companion import stock_costing
    book = stock_costing.Book(acct, "IV9999999", dt.date(2026, 2, 1), [PLACE])
    assert not book.covered("ICE01", PLACE, posopr="9", seq=1)
    later = stock_costing.Book(acct, "IV9999999", dt.date(2026, 3, 21), [PLACE])
    assert later.covered("ICE01", PLACE, posopr="9", seq=1)


@pytest.mark.parametrize("bal, val, posopr, after", [
    (-5, 0, "0", (5, 500)),        # 补回来了：剩下的都是这一批的货
    (-5, -300, "0", (5, 500)),
    (-10, -300, "0", (0, 0)),
    (-15, -300, "0", (-5, 700)),   # 还没补够：照旧相加
    (-15, -300, "2", (-5, -500)),  # 退货没补够也按单价
    (3, 90, "0", (13, 1090)),
])
def test_a_receipt_after_an_oversell_revalues_what_is_left_like_native(bal, val, posopr, after):
    """12-24：两本客户账套副本里写前为负、写后不为负的 598 行，Express 记的都是「写后结存 × 这批单价」。"""
    from decimal import Decimal as D
    from companion import stock_chain as K

    chain, _lots = K.put(K.Chain(HEAD, D(bal), D(val), bal < 0), D(10), D(1000), K.lot_id(dt.date(2026, 3, 20), posopr, "X1", 1),
                         method=K.AVERAGE, digits=2)
    assert (chain.bal, chain.val) == after
    free, _lots = K.put(K.Chain(HEAD, D(-15), D(0), True), D(10), D(0), K.lot_id(dt.date(2026, 3, 20), "2", "X1", 1), method=K.AVERAGE, digits=2)
    assert str(float(free.val)) == "0.0"   # 不写成 -0


def test_the_later_days_are_seen_the_same_with_and_without_the_index(acct, request):
    from companion import stock_chain as K

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="A")
    for number, day in enumerate((dt.date(2026, 1, 5), dt.date(2026, 2, 5), dt.date(2026, 3, 5)), start=1):
        _receipt(acct, f"RR000000{number}", day, number, 10)
    ask = lambda day: K.back_rows(acct, {("ICE01", None)}, day, {}, cards=K.Cards(acct))  # noqa: E731
    days = [dt.date(2026, 1, 1), dt.date(2026, 2, 10), dt.date(2026, 3, 5)]
    plain = [ask(day) for day in days]
    assert [found[("ICE01", None)].day if found else None for found in plain] == [dt.date(2026, 1, 5), dt.date(2026, 2, 5), None]
    request.getfixturevalue("indexed")
    assert [ask(day) for day in days] == plain


@pytest.fixture
def indexed(monkeypatch):
    from companion import cdx_lookup
    from test_stock_card_reads import move_keys

    monkeypatch.setattr(cdx_lookup, "find_keys", move_keys)


def test_a_fifo_sale_that_outruns_its_day_goes_on_with_later_lots(acct):
    """先进先出：那天的批不够扣时，Express 接着用单据日更晚、已经在账上的批（客户账套副本里不够扣的补录行）；写前仍记那天的结存。"""
    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="F", NEGALLOW="Y")
    cost_method(acct, "F")
    _empty(acct)
    for day, price in (("690120", 100.0), ("690320", 300.0)):
        assert _buy(acct, _purchase([_item("ICE01", 10, price * 10, "stock_item")], docdate=day, ref_no=day)).ok
    res = _sell(acct, _sale([_item("ICE01", 12, 999.0, "stock_sale")], docdate="690201", ref_no="LATE"))
    assert res.ok, res.error
    line = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (line["MREMBAL"], line["XTRNVAL"]) == (10.0, 1600.0)
    from decimal import Decimal
    from companion import stock_costing
    first = stock_costing.Book(acct, "IV9999999", dt.date(2026, 1, 1), [PLACE])
    assert first.covered("ICE01", PLACE, posopr="9", seq=1)   # 比第一次进货还早：用后来那批，不当成没有货
    assert first.price_out("ICE01", PLACE, Decimal(1), posopr="9", seq=1)[1] == 100


def test_an_old_cc_receipt_that_recorded_the_balance_after_it_is_read_back(acct):
    """11 月以前的 CC 进货行没记批号，记的是写后的结存：从它起算时先还原成写前。"""
    _seed_day(acct, ("0", "HP0000001", 125, 1250, "", 125, 1250, {}), ("0", "HP0000002", 3, 300, "", 128, 1550, {}),
              ("9", "HS0000001", 3, 36, "", 128, 1550, {}))
    from companion import stock_chain as K
    rows = K.day_rows(acct, {("ICE01", None)}, dt.date(2026, 3, 20))[("ICE01", None)]
    assert [(row.bal, row.val) for row in rows] == [(0, 0), (125, 1250), (128, 1550)]


def _rows_on(acct, *rows):
    """库存卡上各天的行：``(日期, 动作, 单号, 带符号数量, 货值, 批号, 写前结存, 写前货值)``。"""
    import dbf
    from companion import dbf_schema

    table = dbf.Table(str(acct / "STCRD.DBF"), codepage=dbf_schema.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for day, posopr, docnum, qty, value, head, bal, val in rows:
            dbf_schema.append_stcrd(table, {"STKCOD": "ICE01", "LOCCOD": "01", "DOCNUM": docnum, "SEQNUM": "1", "DOCDAT": dt.date(2026, *day),
                                            "POSOPR": posopr, "TRNQTY": float(qty), "XTRNQTY": float(qty), "XTRNVAL": float(value),
                                            "MLOTNUM": head, "MREMBAL": float(bal), "MREMVAL": float(val)})
    finally:
        table.close()


def test_the_receipts_of_the_day_it_starts_from_are_not_lost(acct, no_master):
    """先进先出：前一天先进货、再把旧批卖到剩 0，补录的单接着用那天进的那一批，不按没有货出。"""
    from decimal import Decimal as D

    old, new = "202601010RR0000001     1", "202601200RR0000002     1"
    _rows_on(acct, ((1, 1), "0", "RR0000001", 1, 90, "", 0, 0), ((1, 20), "0", "RR0000002", 10, 1000, old, 1, 90),
             ((1, 20), "9", "IV0000001", 1, 90, old, 1, 90), ((4, 20), "0", "RR0000003", 5, 1500, new, 10, 1000))
    book = _book_of(acct, "F", 15, 2500, head=new, docnum="IV0000002")
    assert book.take("ICE01", PLACE, D(5), posopr="9", seq=1).value == D(500)


def test_a_day_whose_lot_columns_are_empty_is_not_taken_for_no_goods(acct, no_master):
    """之前最后一行没有批次数据（没算过的、很老的单）：接不上，照旧按此刻的链，不当成没有货按 0 出。"""
    from decimal import Decimal as D

    _rows_on(acct, ((1, 20), "9", "IV0000001", 1, 100, "", 0, 0), ((4, 20), "9", "IV0000003", 1, 100, HEAD, 10, 1000))
    book = _book_of(acct, "A", 9, 900, docnum="IV0000002")
    assert book.take("ICE01", PLACE, D(2), posopr="9", seq=1).value == D(200)


def test_a_value_only_row_and_costs_given_by_people_are_carried_on(acct, no_master):
    from decimal import Decimal as D

    _rows_on(acct, ((1, 20), "7", "GR0000001", 0, 100, HEAD, 10, 1000), ((4, 20), "9", "IV0000003", 1, 100, HEAD, 10, 900))
    book = _book_of(acct, "A", 9, 800, docnum="IV0000002")
    first = book.take("ICE01", PLACE, D(1), posopr="9", seq=1, cost=D(50))   # 人填的成本
    assert (first.fields["MREMVAL"], first.value) == (900.0, D(50))
    assert book.take("ICE01", PLACE, D(1), posopr="9", seq=2).fields["MREMVAL"] == 850.0


def test_value_back_after_a_receipt_that_covered_an_oversell(acct):
    """平均成本：-5 / 0 进 10 个 1000 写成 5 / 500；作废回到 -5 / 0，不是 -5 / -500。"""
    from decimal import Decimal as D
    from companion import dbf_void
    from companion import stock_chain as K

    now, cards = K.Chain(HEAD, D(5), D(500)), K.Cards(acct)
    back = lambda first, told: dbf_void._value_back(acct, ("ICE01", None), now, first, D(10), D(1000), True, told, HEAD, cards)  # noqa: E731
    assert back({"MREMVAL": D(0)}, True) == 0
    assert back({"MREMVAL": D(0)}, False) == D(-500)   # 行上记的不是写前的：只能按差额


def test_voiding_a_late_fifo_sale_gives_the_current_lot_its_own_value_back(acct):
    """先进先出补录的销货：行上记那天的 200，当前批扣的是它自己的单价 600；作废加回 600。"""
    from decimal import Decimal as D
    from companion import dbf_void
    from companion import stock_chain as K

    isinfo(acct, MAINLOC="01", ISPERPETUA="Y", COSMTD="F")
    _rows_on(acct, ((3, 1), "0", "RR0000005", 10, 3000, "", 0, 0))
    lot = K.lot_id(dt.date(2026, 3, 1), "0", "RR0000005", 1)
    now = K.Chain(lot, D(8), D(2400))
    assert dbf_void._value_back(acct, ("ICE01", None), now, {"MREMVAL": D(1000)}, D(-2), D(-200), False, False, lot, K.Cards(acct), True) == D(3000)
