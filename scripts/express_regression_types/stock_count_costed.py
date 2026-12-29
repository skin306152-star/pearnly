"""盘点：盘盈、盘亏各一件有成本的存货，要过账（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_count")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    if not _V.perpetual(acct):
        return None, "periodic stock book: a count posts nothing"
    items = _V.costed(acct, 2)
    if len(items) < 2:
        return None, "fewer than two stock items with a cost and their accounts"
    c = _V.load("_stock_common")
    return c.entry(acct, "TK", [c.line(items[0], "1"), c.line(items[1], f"-{items[1]['take']}")])
