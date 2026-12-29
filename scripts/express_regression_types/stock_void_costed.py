"""作废过了账的领用（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_void")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    payload, why = _V.load("stock_issue_costed").plan(acct)
    if payload is None:
        return None, why
    c = _V.load("_stock_common")
    made = _V.laid(c.seed(acct, c.write_entry, payload), "OU")
    found, why = c.void_plan(acct, False, docnum=made.docnum)
    if found is None:
        raise _V.Broken(f"the document just written cannot be voided: {why}")
    return found, None
