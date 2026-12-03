"""盘点调整 TK（照写全路径 W4）：一件盘盈 1、另一件能减的盘亏 1（原生 TK：盘盈挂最近一次进货的批）。"""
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
    more = c.any_stock_items(acct, 1)
    if not more:
        return None, "no stock item"
    lines = [c.line(more[0], "1")]
    less = [item for item in c.stock_items(acct, 2) if item["code"] != more[0]["code"]][:1]
    if less:
        lines.append(c.line(less[0], f"-{less[0]['take']}"))
    return c.entry(acct, "TK", lines)

def write(payload: dict, book: Path):
    return _common().write_entry(payload, book)
