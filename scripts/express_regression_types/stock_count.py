"""盘点调整 TK（照写全路径 W4）：一件盘盈 1、一件盘亏 1（原生 TK：盘盈挂最近一次进货的批）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path


def _common():
    path = Path(__file__).resolve().parent / "_stock_common.py"
    spec = importlib.util.spec_from_file_location("regtype_stock_common", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLES = ("STTRN", "STCRD", "STMAS", "GLJNL", "GLJNLIT", "ISRUN", "STLOC", "ARTRNRM", "GLBAL")
READBACK = ("dbf_stock", "_verify")


def plan(acct: Path):
    c = _common()
    from companion import account_rules

    items = c.stock_items(acct, Decimal(2), account_rules.main_location(acct))[:2]
    if not items:
        return None, "no stock item with balance >= 2 on the main location"
    lines = [{**items[0], "qty": "1"}]
    if len(items) > 1:
        lines.append({**items[1], "qty": "-1"})
    return c.entry(acct, "TK", lines)


def write(payload: dict, book: Path):
    return _common().write_entry(payload, book)
