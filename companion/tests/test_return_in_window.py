# -*- coding: utf-8 -*-
"""客户退货落在重算窗口里（平均成本）：退回的货值跟着原销货的新成本走。照真机第 7 组的数直写——进 10 × 100（12-01）、销货 3
（12-05）、客户退回 1（12-06）、调减 1（12-07），再补录进 10 × 400（12-03）——样本 ``g7/r1``：销货 300 → 750，退回的那 1 个
100 → 250（凭证借存货 / 贷销货成本同改），调减 100 → 250，写前栏逐行与样本相同。

样本里还有一张退供应商（GR，12-08）：直写没有这种单，用例里不写它，所以只逐行比到 12-07，不整本比。"""
from __future__ import annotations

from decimal import Decimal

from account_rules_fixture import glacc, seed
from companion import stock_recost
from test_cost_recalc_samples import CODE, IN, SAMPLES, _do, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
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


def test_a_first_in_first_out_return_inside_the_window_has_no_sample_and_is_left_alone(book):   # noqa: F811
    sale, back, _less = _written(book, "F")
    before = _cost(book, back.docnum)
    res = _do(book, IN, "691130", 10, 4000)
    if stock_recost.NOTE_DONE in (res.notes or {}):
        assert back.docnum not in [doc[0] for doc in res.notes[stock_recost.NOTE_DONE]["docs"]]
    assert _cost(book, back.docnum)[:2] == before[:2]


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
    import pytest
    with pytest.raises(stock_recost.Left) as left:
        _walked(_two_rows(80.0), 20, 5000)
    assert left.value.why == stock_recost.WHY_KIND
    seen = _walked(_two_rows(100.0), 20, 5000)
    assert (seen[1].cost, seen[2].move.value) == (Decimal(750), Decimal("250.00"))
