# -*- coding: utf-8 -*-
"""客户退货把负结存补回来（平均成本）：照真机 B48/d 的次序直写——进 5 × 100、赊销 8、客户退回 8——之后这件存货的库存卡、主档、
各期货值、凭证里的存货金额都与 Express 那一步的整本快照相同（``tests/data/express-recalc-samples.json`` 的 ``b48/d``）。

样本：SR0000001 退回的 8 个按原销货成本 62.50 记 500，写前 -3 / 0、批号带负标记，VALCHG -187.50（卖超的 3 个 × 62.50）；
凭证成本两行都是 312.50（差额并进去，不另加行）；结存 5、货值 312.50。"""
from __future__ import annotations

from decimal import Decimal

import pytest

from account_rules_fixture import glacc, seed
from test_cost_recalc_samples import CODE, IN, SAMPLES, _compare, _do, _open_book, _rows, acct, book   # noqa: F401
from test_dbf_refund import CASH, OUTPUT_VAT, REFUND_ACC, _refund
from test_stock_location import COGS_ACC, INVENTORY_ACC, _item, _sale, _sell


def _sold(book, day, qty):   # noqa: F811
    """现销（直写的客户退货只对现销单退；样本的底子是赊销，成本那一侧记法相同）。"""
    res = _sell(book, _sale([_item(CODE, qty, 500.0 * qty, "stock_sale")], docdate=day, ref_no=f"HS{day}", doctype="HS"))
    assert res.ok, res.error
    return res


def _returned(book, qty=8, between=(), day="691210", method="A"):   # noqa: F811
    """底子同样本：进 5 × 100（12-01）、现销 8（12-05，卖超 3），再退回 ``qty`` 个（12-10）。"""
    _open_book(book, method, False)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    _do(book, IN, "691201", 5, 500)
    sale = _sold(book, "691205", 8)
    for when, count, amount in between:
        _do(book, IN, when, count, amount)
    base = Decimal(500) * qty
    vat = (base * Decimal("0.07")).quantize(Decimal("0.01"))
    assert sale.docnum.startswith("HS"), sale.docnum
    payload = _refund(str(qty), f"{base + vat:.2f}", f"{base:.2f}", f"{vat:.2f}", against=sale.docnum, against_total="4280.00", code=CODE,
                      docdate_be=day, vat_period_be="691201",
                      customer={"code": "C001", "name": "ร้านป้าแดง", "tax_id": "", "prename": "", "customer_new": False})
    res = _sell(book, payload)
    assert res.ok, res.error
    return res


def test_a_customer_return_that_covers_an_oversell_leaves_the_books_as_express_left_them(book):   # noqa: F811
    res = _returned(book)
    wrong = _compare(book, SAMPLES["b48/d"]["items"]["A2EN2"])
    assert not wrong, f"{wrong} notes={res.notes}"
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["XTRNVAL"], row["MREMBAL"], row["MREMVAL"], row["VALCHG"], str(row["MLOTNUM"])[:1]) == (500.0, -3.0, 0.0, -187.5, "-")
    cost = sorted((str(r["ACCNUM"]).strip(), str(r["SEQIT"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
                  for r in _rows(book, "GLJNLIT", VOUCHER=res.docnum) if str(r["SEQIT"]).strip() in ("8", "9"))
    assert cost == [(INVENTORY_ACC, "8", "0", 312.5), (COGS_ACC, "9", "1", 312.5)]


def test_the_goods_returned_and_sold_again_leave_no_value_behind(book):   # noqa: F811
    """拿掉就红：以前不记差额，总货值 500；5 个再卖光之后还剩 187.50 永远挂在账上。"""
    _returned(book)
    _sold(book, "691220", 5)
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    assert (master["TOTBAL"], round(master["TOTVAL"], 2)) == (0.0, 0.0)


def test_a_return_that_does_not_cover_the_oversell_ends_as_express_left_it_at_every_step(book):   # noqa: F811
    """还没补够（12-27 真机 B48b）：退 2 个、仍欠 1，也记差额 -187.50，货值 -62.50，凭证成本两行换边（贷存货 / 借销货成本 62.50）；
    再进 5 × 200 记 -137.50，剩 4 个 800；卖光后货值 0。每一步都与 Express 那一步的整本快照相同。拿掉就红：以前这一行不记差额，
    卖光后永远剩 187.50。"""
    res = _returned(book, qty=2, day="691208")
    assert _compare(book, SAMPLES["b48b/s1"]["items"]["A2EN1"]) == [], res.notes
    cost = sorted((str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
                  for r in _rows(book, "GLJNLIT", VOUCHER=res.docnum) if str(r["SEQIT"]).strip() in ("8", "9"))
    assert cost == [("8", INVENTORY_ACC, "1", 62.5), ("9", COGS_ACC, "0", 62.5)]
    _do(book, IN, "691210", 5, 1000)
    assert _compare(book, SAMPLES["b48b/s2"]["items"]["A2EN1"]) == []
    _sold(book, "691212", 4)
    assert _compare(book, SAMPLES["b48b/s3"]["items"]["A2EN1"]) == []


def test_a_difference_larger_than_the_cost_returned_turns_the_two_cost_lines_round(book):   # noqa: F811
    """换边同真机 B48b；先补过一部分的这种走法是推的（第三批 12-26 审查要的保险）：卖超 3，先进 2 × 200（还欠 1，货值 400 照加），再退回 2 个（成本 125）。
    剩 1 个按退回单价 62.50，差额 -462.50 比退回的成本还大：成本两行换边——贷存货、借销货成本 337.50——借贷平、金额是正数、
    没有 0.00 行，凭证里的存货金额等于总货值。"""
    res = _returned(book, qty=2, between=[("691208", 2, 400)])
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["XTRNVAL"], row["VALCHG"]) == (125.0, -462.5)
    lines = [(str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), str(r["TRNTYP"]).strip(), float(r["AMOUNT"]))
             for r in _rows(book, "GLJNLIT", VOUCHER=res.docnum)]
    assert sorted(line for line in lines if line[0] in ("8", "9")) == [("8", INVENTORY_ACC, "1", 337.5), ("9", COGS_ACC, "0", 337.5)]
    assert all(amount > 0 for *_rest, amount in lines)
    assert round(sum(amount if side == "0" else -amount for _s, _a, side, amount in lines), 2) == 0
    master = _rows(book, "STMAS", STKCOD=CODE)[0]
    stock = round(sum(float(r["AMOUNT"]) * (1 if str(r["TRNTYP"]).strip() == "0" else -1)
                      for r in _rows(book, "GLJNLIT") if str(r["ACCNUM"]).strip() == INVENTORY_ACC), 2)
    assert (master["TOTBAL"], round(master["TOTVAL"], 2), stock) == (1.0, 62.5, 62.5)


@pytest.mark.usefixtures("as_recorded")
def test_a_first_in_first_out_return_does_not_reach_back_to_the_sale_it_came_from(book):   # noqa: F811
    """先进先出：退回的货值取自卖超的那张销货，回头补它又要改退货，两边互相依赖、没有样本——销货不动、提示。"""
    from companion import stock_recost
    res = _returned(book, method="F")
    assert [one["why"] for one in res.notes[stock_recost.NOTE_LEFT]] == [stock_recost.WHY_KIND]
    sold = [float(r["XTRNVAL"]) for r in _rows(book, "STCRD", STKCOD=CODE) if str(r["POSOPR"]).strip() == "9"]
    assert sold == [500.0] and _rows(book, "STCRD", DOCNUM=res.docnum)[0]["XTRNVAL"] == 500.0


@pytest.mark.usefixtures("as_recorded")
def test_a_return_of_goods_sold_at_no_cost_still_books_its_cost_change_on_the_items_accounts(book):   # noqa: F811
    """原销货那一行成本是 0（当时没货、也没有标准成本），之后这件货有了标准成本又卖超、链上货值是负的，再把那一行退回来：
    退货成本 0，但差额不是 0。差额记在这件货的存货 / 销货成本科目上——以前只在成本不是 0 时才取科目，这种行会把两行分录
    记到空科目号上（12-27 审查，读回拦不住）。"""
    from test_dbf_stock import _set_row

    _open_book(book, "A", False)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    first = _sold(book, "691205", 3)                                   # 没货、没标准成本：成本 0
    assert _rows(book, "STCRD", DOCNUM=first.docnum)[0]["XTRNVAL"] == 0.0
    _set_row(book, "STMAS", "STKCOD", CODE, STNPR=50.0)
    _sold(book, "691206", 2)                                           # 按标准成本出：链上 -5 / -100
    payload = _refund("3", "1605.00", "1500.00", "105.00", against=first.docnum, against_total="1605.00", code=CODE,
                      docdate_be="691210", vat_period_be="691201",
                      customer={"code": "C001", "name": "ร้านป้าแดง", "tax_id": "", "prename": "", "customer_new": False})
    res = _sell(book, payload)
    assert res.ok, res.error
    row = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert row["XTRNVAL"] == 0.0 and row["VALCHG"] != 0.0
    lines = [(str(r["SEQIT"]).strip(), str(r["ACCNUM"]).strip(), float(r["AMOUNT"])) for r in _rows(book, "GLJNLIT", VOUCHER=res.docnum)]
    assert all(account for _seq, account, _amount in lines), lines
    cost = sorted((seq, account, amount) for seq, account, amount in lines if seq in ("8", "9"))
    assert cost == [("8", INVENTORY_ACC, abs(row["VALCHG"])), ("9", COGS_ACC, abs(row["VALCHG"]))]
