# -*- coding: utf-8 -*-
"""客户退货落在重算窗口里：退回的货值跟着原销货的新成本走。照真机第 7 组的数直写——进 10 × 100（12-01）、销货 3
（12-05）、客户退回 1（12-06）、调减 1（12-07），再补录进 10 × 400（12-03）——样本 ``g7/r1``：销货 300 → 750，退回的那 1 个
100 → 250（凭证借存货 / 贷销货成本同改），调减 100 → 250，写前栏逐行与样本相同。

样本里还有一张退供应商（GR，12-08）：直写没有这种单，用例里不写它，所以只逐行比到 12-07，不整本比。"""
from __future__ import annotations

import os
import random
import shutil
from decimal import Decimal

import pytest

from account_rules_fixture import glacc, seed
from companion import stock_recost
from test_cost_recalc_samples import CODE, IN, OUT, SAMPLES, SELL, _do, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
from test_dbf_refund import CASH, OUTPUT_VAT, REFUND_ACC, _refund
from test_stock_location import COGS_ACC, INVENTORY_ACC, _item, _sale, _sell

WANT = {row["DOCNUM"][:2]: row for row in SAMPLES["g7/r1"]["items"]["A2EN1"]["card"]}   # IV 销货、SR 退货、JU 调减


def _written(book, method="A"):   # noqa: F811
    _open_book(book, method, False)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    _do(book, IN, "691201", 10, 1000)
    sale = _sell(book, _sale([_item(CODE, 3, 1500.0, "stock_sale")], docdate="691205", ref_no="HS691205", doctype="HS"))
    assert sale.ok, sale.error
    back = _sell(book, _refund("1", "535.00", "500.00", "35.00", against=sale.docnum, against_total="1605.00", code=CODE,
                               docdate_be="691206", vat_period_be="691201",
                               customer={"code": "C001", "name": "ร้านป้าแดง", "tax_id": "", "prename": "", "customer_new": False}))
    assert back.ok, back.error
    less = _write(book, _entry("JU", [_line(CODE, -1)], docdate_be="691207"))
    assert less.ok, less.error
    return sale, back, less


def _cost(book, docnum):   # noqa: F811
    row = _rows(book, "STCRD", DOCNUM=docnum)[0]
    return abs(row["XTRNVAL"]), row["XUNITPR"], row["MREMBAL"], row["MREMVAL"]


def _want(kind):
    row = WANT[kind]
    return abs(row["XTRNVAL"]), row["XUNITPR"], row["MREMBAL"], row["MREMVAL"]


def test_a_customer_return_inside_the_window_follows_the_new_cost_of_its_sale_like_the_sample(book):   # noqa: F811
    sale, back, less = _written(book)
    assert _cost(book, back.docnum)[:2] == (100.0, 100.0)
    res = _do(book, IN, "691203", 10, 4000)
    assert stock_recost.NOTE_LEFT not in (res.notes or {}), res.notes
    assert _cost(book, sale.docnum) == _want("IV") == (750.0, 250.0, 20.0, 5000.0)
    assert _cost(book, back.docnum) == _want("SR") == (250.0, 250.0, 17.0, 4250.0)
    assert _cost(book, less.docnum) == _want("JU") == (250.0, 250.0, 18.0, 4500.0)
    row = _rows(book, "STCRD", DOCNUM=back.docnum)[0]
    assert (row["LOTVAL"], row["TRNVAL"]) == (WANT["SR"]["LOTVAL"], 535.0)   # 这一批的货值跟着改；售价那一栏不动
    lines = sorted((str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
                   for r in _rows(book, "GLJNLIT", VOUCHER=back.docnum) if str(r["SEQIT"]).strip() in ("8", "9"))
    assert lines == [("8", INVENTORY_ACC, "0", 250.0), ("9", COGS_ACC, "1", 250.0)]
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (17.0, 4250.0)
    assert sorted(doc[0] for doc in res.notes[stock_recost.NOTE_DONE]["docs"]) == sorted([sale.docnum, back.docnum, less.docnum])


def _stock_lines(book, docnum):   # noqa: F811
    return sorted((str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
                  for r in _rows(book, "GLJNLIT", VOUCHER=docnum) if str(r["SEQIT"]).strip() in ("8", "9"))


def _sold(book, day, qty):   # noqa: F811
    res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale")], docdate=day, ref_no=f"HS{day}", doctype="HS"))
    assert res.ok, res.error
    return res


def _back(book, sale, day, sold, qty=1):   # noqa: F811
    res = _sell(book, _refund(str(qty), f"{535 * qty}.00", f"{500 * qty}.00", f"{35 * qty}.00", against=sale.docnum, against_total=f"{535 * sold}.00",
                              code=CODE, docdate_be=day, vat_period_be="691201",
                              customer={"code": "C001", "name": "ร้านป้าแดง", "tax_id": "", "prename": "", "customer_new": False}))
    assert res.ok, res.error
    return res


@pytest.mark.parametrize("by_place", [False, True], ids=["不分仓", "分仓"])
def test_a_first_in_first_out_return_follows_its_sale_as_express_recalculated_it(book, by_place):   # noqa: F811
    """先进先出：Express 重算过的测试账套里，销货 2 个从 500 变 305.50（155.50 + 150），退回的那 1 个从 250 变 152.75，退货凭证的成本两行同改。
    这里照它的批（150、155.50、150…）写：补录一张 2 个的销货，它取走 150 + 155.50，后面那张变 300，退回的变 150；作废前的数即样本的数。"""
    _open_book(book, "F", by_place)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    for day, qty, amount in (("691201", 1, 150), ("691202", 1, 155.5), ("691203", 5, 750)):
        _do(book, IN, day, qty, amount)
    _sold(book, "691204", 1)
    sale = _sold(book, "691208", 2)
    back = _back(book, sale, "691209", 2)
    assert (_cost(book, sale.docnum)[:2], _cost(book, back.docnum)[:2]) == ((305.5, 152.75), (152.75, 152.75))
    assert _stock_lines(book, back.docnum) == [("8", INVENTORY_ACC, "0", 152.75), ("9", COGS_ACC, "1", 152.75)]
    late = _sold(book, "691206", 2)
    assert stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert (_cost(book, late.docnum)[0], _cost(book, sale.docnum)[:2], _cost(book, back.docnum)[:2]) == (305.5, (300.0, 150.0), (150.0, 150.0))
    row = _rows(book, "STCRD", DOCNUM=back.docnum)[0]
    assert (row["LOTBAL"], row["LOTVAL"], row["LUNITPR"], row["TRNVAL"]) == (1.0, 150.0, 150.0, 535.0)
    assert _stock_lines(book, back.docnum) == [("8", INVENTORY_ACC, "0", 150.0), ("9", COGS_ACC, "1", 150.0)]
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (3.0, 450.0)   # 剩 2 个 150，加退回的 1 个 150


def test_a_first_in_first_out_return_that_was_sold_again_carries_its_new_cost_on(book):   # noqa: F811
    """退回的那一批后来又卖掉：它改了价，取它的那张也跟着改（从账上读来的后续批里它还是旧货值）。"""
    _open_book(book, "F", False)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    for day, qty, amount in (("691201", 2, 200), ("691202", 3, 900)):
        _do(book, IN, day, qty, amount)
    sale = _sold(book, "691205", 1)
    back = _back(book, sale, "691206", 1)
    last = _sold(book, "691210", 5)     # 100 + 3 × 300 + 退回的 100
    assert (_cost(book, back.docnum)[0], _cost(book, last.docnum)[0]) == (100.0, 1100.0)
    late = _write(book, _entry("OU", [_line(CODE, 1)], docdate_be="691203"))
    assert late.ok and stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    # 12-03 先出走一个 100：12-05 那张仍取剩下的 100，不变；最后一张少了一个 100
    assert (_cost(book, sale.docnum)[0], _cost(book, back.docnum)[0]) == (100.0, 100.0)
    again = _write(book, _entry("OU", [_line(CODE, 1)], docdate_be="691204"))
    assert again.ok and stock_recost.NOTE_LEFT not in (again.notes or {}), again.notes
    assert (_cost(book, sale.docnum)[0], _cost(book, back.docnum)[0], _cost(book, last.docnum)[0]) == (300.0, 300.0, 900.0)   # 只剩 2 个 300 加退回的 300


def test_a_return_goes_back_to_its_old_cost_when_its_sale_does(book):   # noqa: F811
    """前一轮别的退货还是旧货值时，第二张销货算出来变过、它的退货跟着改了；下一轮销货又回到原数，退货也要回去（12-29 独立审查查出：
    退货停在 150，按次序录是 100）。"""
    _open_book(book, "F", False)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    _do(book, IN, "691201", 1, 200)
    _do(book, IN, "691202", 2, 200)
    first = _sold(book, "691204", 1)
    _back(book, first, "691205", 1)
    second = _sold(book, "691206", 2)
    back = _back(book, second, "691207", 2)
    _do(book, IN, "691210", 4, 1200)
    late = _write(book, _entry("OU", [_line(CODE, 1)], docdate_be="691203"))
    assert late.ok and stock_recost.NOTE_LEFT not in (late.notes or {}), late.notes
    assert (_cost(book, second.docnum)[0], _cost(book, back.docnum)[0]) == (200.0, 100.0)
    assert _stock_lines(book, back.docnum) == [("8", INVENTORY_ACC, "0", 100.0), ("9", COGS_ACC, "1", 100.0)]
    assert round(_rows(book, "STMAS", STKCOD=CODE)[0]["TOTVAL"], 2) == 1300.0


def _random_documents(rng):
    """每天一张：进、销、退（退前面某张销货的一部分），都够卖；另挑几张销货、领用当补录。"""
    docs, held, sold = [("691101", IN, 6, 600), ("691102", IN, 7, 1085)], 13, []
    late = sorted(rng.sample(range(3, 27), 3))
    for day in range(1, 28):
        name = f"6912{day:02d}"
        if day in late:
            docs.append((name, rng.choice([SELL, OUT]), rng.randint(1, 2), "late"))
            continue
        kind = rng.choice([IN, SELL, SELL, "back"])
        if kind == IN:
            qty = rng.randint(1, 6)
            docs.append((name, IN, qty, qty * rng.choice([90, 100, 155.5, 210])))
            held += qty
        elif kind == SELL and held > 9:
            qty = rng.randint(1, 3)
            docs.append((name, SELL, qty, 0))
            held -= qty
            sold.append((name, qty))
        elif kind == "back" and sold:
            of, qty = sold.pop(rng.randrange(len(sold)))
            back = rng.randint(1, qty)
            docs.append((name, "back", back, (of, qty)))
            held += back
    return docs


def _keyed(book, docs):   # noqa: F811
    made, notes = {}, []
    for day, kind, qty, more in docs:
        if kind == "back":
            made[day] = _back(book, made[more[0]], day, more[1], qty)
        else:
            made[day] = _sold(book, day, qty) if kind == SELL else _do(book, kind, day, qty, more if kind == IN else 0)
        notes += (made[day].notes or {}).get(stock_recost.NOTE_LEFT, [])
    rows = {f"{r['DOCDAT']:%m%d}": (r["XTRNQTY"], round(abs(r["XTRNVAL"]), 2), r["MREMBAL"], round(r["MREMVAL"], 2), round(r["LOTVAL"] or 0, 2))
            for r in _rows(book, "STCRD", STKCOD=CODE)}
    stock = {day: round(sum(float(r["AMOUNT"]) * (1 if str(r["TRNTYP"]).strip() == "0" else -1) for r in _rows(book, "GLJNLIT", VOUCHER=one.docnum)
                            if str(r["ACCNUM"]).strip() == INVENTORY_ACC), 2) for day, one in made.items()}
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    return rows, stock, (master["TOTBAL"], round(master["TOTVAL"], 2), master["MREMBAL"], round(master["MREMVAL"], 2)), notes


@pytest.mark.parametrize("method", ["A", "F"], ids=["avg", "fifo"])
@pytest.mark.parametrize("seed_no", range(int(os.environ.get("CHAIN_SEEDS") or 4)))
def test_books_with_returns_and_late_documents_equal_books_keyed_in_order(book, method, seed_no, tmp_path):   # noqa: F811
    _open_book(book, method, seed_no % 2 == 1)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    fresh = tmp_path / "in-order" / book.name
    shutil.copytree(book, fresh)
    docs = _random_documents(random.Random(4100 + seed_no))
    rows, stock, master, notes = _keyed(book, [doc for doc in docs if doc[3] != "late"] + [doc for doc in docs if doc[3] == "late"])
    want_rows, want_stock, want_master, _none = _keyed(fresh, docs)
    if notes:   # 有提示的：单照写、旧单不动，不比（平均成本退货后的除不尽等）
        print("CASE left", method, [one["why"] for one in notes])
        return
    print("CASE same", method)
    differ = [(day, rows[day], want_rows[day]) for day in want_rows if any(abs(a - b) > 0.011 for a, b in zip(rows[day], want_rows[day]))]
    assert (differ, {day: value for day, value in stock.items() if abs(value - want_stock[day]) > 0.011}) == ([], {})
    assert all(abs(a - b) <= 0.03 for a, b in zip(master, want_master)), (master, want_master)


def test_voiding_the_late_increase_puts_the_return_back_at_its_old_cost(book):   # noqa: F811
    """写完再作废：补录一张调增（12-03，10 × 400，库存单可以作废）后三张旧单同样改成 750 / 250 / 250；作废它，销货、退货、调减的成本与
    退货凭证的成本两行都退回原数（Express 作废补录的单，后面旧单全部退回——真机 a3 / s2 / k4）。"""
    from test_dbf_stock import COGS_ACC as OTHER
    from test_dbf_void import _void
    sale, back, less = _written(book)
    late = _write(book, _entry("JU", [_line(CODE, 10, unit_cost="400")], docdate_be="691203", account=OTHER))
    assert late.ok, late.error
    assert (_cost(book, sale.docnum)[0], _cost(book, back.docnum)[0], _cost(book, less.docnum)[0]) == (750.0, 250.0, 250.0)
    gone = _void(book, late.docnum, "JU", [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    assert gone.ok, gone.error
    assert stock_recost.NOTE_LEFT not in (gone.notes or {}), gone.notes
    assert (_cost(book, sale.docnum)[0], _cost(book, back.docnum)[0], _cost(book, less.docnum)[0]) == (300.0, 100.0, 100.0)
    lines = sorted(float(r["AMOUNT"]) for r in _rows(book, "GLJNLIT", VOUCHER=back.docnum) if str(r["SEQIT"]).strip() in ("8", "9"))
    assert lines == [100.0, 100.0]
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (7.0, 700.0)


def _two_rows(returned):
    """窗口里一张销货（3 个，账上成本 300）和退它 1 个的退货（账上成本 ``returned``）。"""
    from companion import stock_replay
    sale = stock_recost.Card(1, {"POSOPR": "9", "DOCNUM": "IV0000045", "SEQNUM": "  1", "XTRNQTY": 3.0, "XTRNVAL": 300.0},
                             stock_replay.Move("202612059IV0000045     1", Decimal(-3), Decimal(0), Decimal(0), 1))
    back = stock_recost.Card(2, {"POSOPR": "2", "DOCNUM": "SR0000001", "SEQNUM": "  1", "RDOCNUM": "IV0000045     1", "XTRNVAL": returned},
                             stock_replay.Move("202612062SR0000001     1", Decimal(1), Decimal(str(returned)), Decimal(str(returned)), 2))
    return [sale, back]


def _walked(window, bal, val):
    from companion import stock_chain
    start = stock_chain.Chain("202612010RR0000121     1", Decimal(bal), Decimal(val))
    seen, _end, _left = stock_recost._walk(window, [], start, [], method="A", digits=2, standard=Decimal(0))
    return {one.move.ref: one for one in seen}


def test_a_return_is_left_as_it_is_when_the_cost_of_its_sale_does_not_change():
    """保险（第三批 12-26 审查）：原销货的成本没变（链 10 个 1,000，3 个仍是 300），退货就不动——哪怕账上的退货成本是人在 Express 里
    改过的 80，不是「原销货单价 100 × 1」。拿掉这道保险，退货会被改成 100。"""
    seen = _walked(_two_rows(80.0), 10, 1000)
    assert (seen[1].cost, seen[2].move.value) == (Decimal(300), Decimal("80.0"))


def test_a_return_whose_cost_was_changed_by_hand_stops_the_replay_when_its_sale_changes():
    """保险：账上的退货成本（人改成 80）本来就不等于「账上原销货单价 100 × 1」，原销货的成本又要变（链 20 个 5,000，3 个成了 750）：
    不知道退货该跟到哪个数，这条链不重走、照旧提示。没被改过的（100）照常跟到 250。"""
    with pytest.raises(stock_recost.Left) as left:
        _walked(_two_rows(80.0), 20, 5000)
    assert left.value.why == stock_recost.WHY_KIND
    seen = _walked(_two_rows(100.0), 20, 5000)
    assert (seen[1].cost, seen[2].move.value) == (Decimal(750), Decimal("250.00"))


def test_a_return_that_covered_its_own_oversold_sale_is_left_alone_even_when_its_value_does_not_change():
    """先进先出：销货 2 个只有 1 个货（100），另 1 个取的是它自己退回来的那一批（100），两边正好对得上、退货货值不变；同一条链上有别的出库成本要变。
    两边互相依赖、没有样本：照样不重算、提示（12-29 第二轮独立审查：原来只在退货货值变了才拦）。"""
    from companion import stock_chain, stock_replay

    def card(number, head, posopr, qty, cost, **raw):
        value = Decimal(cost) if qty > 0 else Decimal(0)
        return stock_recost.Card(number, {"POSOPR": posopr, "DOCNUM": head[9:21].strip(), "SEQNUM": head[21:], "XTRNVAL": float(cost), **raw},
                                 stock_replay.Move(head, Decimal(qty), value, value, number))
    window = [card(1, "202612059IV0000045     1", "9", -2, 200), card(2, "202612062SR0000001     1", "2", 1, 100, RDOCNUM="IV0000045     1"),
              card(3, "202612070RR0000009     1", "0", 1, 300)]
    start = stock_chain.Chain("202612010RR0000121     1", Decimal(1), Decimal(100), price=Decimal(100))

    def walked(*rows):
        return stock_recost._walk([*window, *rows], [], start, [], method="F", digits=2, standard=Decimal(0))
    walked(card(4, "202612086OU0000001     1", "6", -1, 300))         # 没有出库的成本变：不拦
    with pytest.raises(stock_recost.Left) as left:
        walked(card(4, "202612086OU0000001     1", "6", -1, 999))
    assert left.value.why == stock_recost.WHY_KIND
