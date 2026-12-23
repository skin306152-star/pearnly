# -*- coding: utf-8 -*-
"""代录按含税价录与直写同一条（12-14 H）。

现购油票 20 L × 33.55 含税 = 671.00（税前 627.10、税 43.90）：代录原来按不含税单价 31.36 录，20 × 31.36 = 627.20 ≠ 627.10，
Express 存档前核对拦下。Express 原生与直写：现购 HP / 现销 HS 有税的 FLGVAT 1、明细单价含税（`dbf_fields.amount_fields` /
`inclusive_items`）；赊购 RR / 赊销 IV FLGVAT 2、单价不含税。这里核：

- 草稿的价格类型与直写的 FLGVAT 同一条；
- 每行单价 × 数量 = 直写同一张单这一行记的含税额（``priced_line`` 的 TRNVAL），各行合计 = 票面含税合计；
- 赊购 / 无税的照旧（不含税单价、价格类型 2 / 0）；
- 没有明细只补一行的（``amount_only``）按同一条取含税合计。
"""
from decimal import Decimal

import pytest

from companion import dbf_fields
from companion.express_operator import draft as draft_mod
from companion.express_operator import masters


def _payload(doctype, items, base, vat, total, **extra):
    return {"doctype": doctype, "docdate_be": "691214", "supplier": {"code": "ท035"}, "customer": {"code": "ล016"},
            "items": items, "base_amount": base, "vat_amount": vat, "total_amount": total, "vat_rate": 7,
            "operator": {"batch": {"id": "b", "index": 1, "total": 1}, "vat_included": False}, **extra}


FUEL = _payload("HP", [{"code": "52-09", "qty": "20", "unit_price": "31.36", "amount": "627.10"}],
                "627.10", "43.90", "671.00")
FUEL_GIFT = _payload("HP", [{"code": "52-09", "qty": "30", "unit_price": "31.36", "amount": "940.65"},
                            {"code": "52-09", "qty": "1", "unit_price": "0", "amount": "0"}],
                     "940.65", "65.85", "1006.50")
MIXED = _payload("HS", [{"code": "A", "qty": "2", "unit_price": "50", "amount": "100.00"},
                        {"code": "B", "qty": "1", "unit_price": "50", "amount": "50.00", "vat_exempt": True}],
                 "150.00", "7.00", "157.00")
UNEVEN = _payload("HP", [{"code": "A", "qty": "3", "unit_price": "33.33", "amount": "100.00"}], "100.00", "7.00", "107.00")
CREDIT = _payload("RR", [{"code": "A", "qty": "20", "unit_price": "31.36", "amount": "627.20"}], "627.20", "43.90", "671.10")
NO_VAT = _payload("HP", [{"code": "A", "qty": "2", "unit_price": "10", "amount": "20.00"}], "20.00", "0", "20.00")


def _direct_lines(payload):
    """直写同一张单各行记的含税额（``inclusive_items`` → ``priced_line`` 的 TRNVAL），不含税的单回各行税前额。"""
    vat = Decimal(payload["vat_amount"])
    flgvat = dbf_fields.amount_fields(payload["doctype"] in ("HP", "HS"), vat > 0, payload["base_amount"],
                                      payload["vat_amount"], payload["total_amount"])[0]
    out = []
    for item in dbf_fields.inclusive_items(payload["items"], flgvat, payload["total_amount"]):
        row = dbf_fields.priced_line({"TRNQTY": float(item["qty"]), "TRNVAL": float(item["amount"])}, item, set(), 3)
        out.append(Decimal(str(row["TRNVAL"])).quantize(Decimal("0.01")))
    return flgvat, out


@pytest.mark.parametrize("payload", [FUEL, FUEL_GIFT, MIXED, UNEVEN, CREDIT, NO_VAT],
                         ids=["fuel", "fuel+gift", "mixed-exempt", "uneven", "credit", "no-vat"])
def test_the_operator_types_what_direct_write_records(payload):
    made = draft_mod.from_payload("D1", payload)
    flgvat, direct = _direct_lines(payload)
    assert made.vat_mode == flgvat
    assert made.vat_included is (flgvat == "1")
    typed = [line.amount for line in made.lines]
    assert typed == direct
    if flgvat == "1":
        assert sum(typed) == Decimal(payload["total_amount"])


def test_fuel_receipt_is_entered_at_the_printed_price_per_litre():
    made = draft_mod.from_payload("D1", FUEL)
    assert (made.vat_mode, made.lines[0].unit_price, str(made.lines[0].amount)) == ("1", "33.55", "671.00")
    totals = made.totals()
    assert (str(totals["net"]), str(totals["vat"]), str(totals["total"])) == ("627.10", "43.90", "671.00")
    # 存档前核对（`engine.check_totals`）含税价时「จำนวนเงิน」比含税额：671.00 = 20 × 33.55
    assert made.lines[0].amount == totals["total"]


def test_credit_and_untaxed_documents_keep_the_price_before_tax():
    assert draft_mod.from_payload("D1", CREDIT).lines[0].unit_price == "31.36"
    assert draft_mod.from_payload("D1", NO_VAT).vat_mode == "0"
    assert draft_mod.vat_included({"doctype": "IV", "vat_amount": "7"}) is False
    # 服务端明说按含税价录的照旧
    assert draft_mod.vat_included({"doctype": "RR", "vat_amount": "7", "operator": {"vat_included": True}}) is True
    # 混合税率（``vat_fields``）的现购照直写算有税
    assert draft_mod.vat_included({"doctype": "HP", "vat_amount": "0", "vat_fields": {"x": 1}}) is True


def test_the_single_amount_line_follows_the_same_rule():
    payload = {**FUEL, "items": [], "items_status": "missing", "items_account": "52-09-00-00"}
    assert masters.amount_only_line(payload)["unit_price"] == "671.00"
    assert masters.amount_only_line({**payload, "doctype": "RR"})["unit_price"] == "627.10"
