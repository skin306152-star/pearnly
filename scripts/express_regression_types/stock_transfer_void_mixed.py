"""作废一仓记链、一仓没记的调拨（D-262）（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer_void")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    transfer = _V.load("stock_transfer_mixed")
    payload, why = transfer.plan(acct)
    if payload is None:
        return None, why
    c = _V.load("_stock_common")
    made = c.seed(acct, transfer.write, payload)
    if not made.ok:
        return None, f"seed RL failed: {made.error_code} {str(made.error)[:120]}"
    return c.void_plan(acct, True, docnum=made.docnum)
