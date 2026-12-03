"""作废库存单（照写全路径 W4）：原始副本里先用新写法写一张领用 OU（领不了写调增 JU），新旧两份再作废它；写不成才作废真账里现成的。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _common():
    path = Path(__file__).resolve().parent / "_stock_common.py"
    spec = importlib.util.spec_from_file_location("regtype_stock_common", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLES = ("STTRN", "STCRD", "STMAS", "GLJNL", "GLJNLIT", "STLOC", "ARTRNRM", "GLBAL")
READBACK = ("dbf_void", "_verify")


def plan(acct: Path):
    return _common().seeded_void(acct, transfer=False)

def write(payload: dict, book: Path):
    return _common().write_void(payload, book)
