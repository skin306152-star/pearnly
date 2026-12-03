"""领用 OU（照写全路径 W4）：按账套负库存规则挑两件能领的存货，各领 1（结存不到 1 领现有结存）。"""
from __future__ import annotations

import importlib.util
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
    items = c.stock_items(acct, 2)
    if not items:
        return None, "no stock item can be issued under this book's stock rules"
    return c.entry(acct, "OU", [c.line(item, item["take"]) for item in items])

def write(payload: dict, book: Path):
    return _common().write_entry(payload, book)
