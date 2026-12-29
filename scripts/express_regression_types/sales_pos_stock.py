"""收银日汇总带明细：一行有成本的存货 + 一行不扣库存的，扣库存、结成本（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("sales_pos")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    empty, why = _BASE.plan(acct)   # 收款科目、现金、日记账簿的条件同空明细那种
    if empty is None:
        return None, why
    if not _V.perpetual(acct):
        return None, "periodic stock book"
    items = _V.costed(acct, 1)
    if not items:
        return None, "no stock item with a cost and its accounts that can be sold"
    s = _BASE._S
    got, why = s.basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, customer = got
    body = s.payload(acct, "HS", day, accounts, cash, s.existing(customer),
                     [s.line(items[0]["name"], items[0]["code"], 1, "60.00", "stock_sale"),
                      s.line("ขายหน้าร้าน", "", 1, "40.00", "direct_account")], ref="B2610130011-9")
    if s.short(acct, body):
        return None, "this sale would be refused for negative stock"
    moved = sum((Decimal(one["amount"]) for one in empty["pos"]["transfers"]), Decimal(0))
    body["pos"] = {**empty["pos"], "first": "B2610130011", "last": "B2610130019", "cash": format(Decimal(body["total_amount"]) - moved, "f")}
    return body, ""
