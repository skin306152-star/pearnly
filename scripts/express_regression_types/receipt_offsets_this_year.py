"""收款含抵减：发票与减项都在会计年度内（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("receipt_offsets")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    base, why = _V.load("receipt_this_year").plan(acct)
    if base is None:
        return None, why
    invoice = base["invoices"][0]
    taken = _V.every_number(acct)
    number = next(f"REGCY{n:04d}" for n in range(1, 10000) if f"REGCY{n:04d}" not in taken)   # 大账套上连写几张，每张自己垫一张减项
    made, why = _BASE._seed_offset(acct, invoice["docnum"], number)   # 减项照这张发票的单头垫，日期同在年度内
    if not made and "no runner" not in why:
        raise _V.Broken(why)
    if not made:
        return None, why
    amount = Decimal(invoice["amount"])
    take = min((amount / 2).quantize(Decimal("0.01")), Decimal("300.00"))
    return {**base, "ref_no": "REG-RE-OFFY", "offsets": [{"docnum": made, "rectyp": "5", "amount": format(take, "f")}],
            "cash": format(amount - take, "f")}, None
