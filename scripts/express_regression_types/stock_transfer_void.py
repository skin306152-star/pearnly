"""作废调拨 RL（照写全路径 W4）：原始副本里先用新写法写一张调拨，新旧两份再作废它；账套没有 RL 簿或不到两个仓时作废现成的。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _common():
    path = Path(__file__).resolve().parent / "_stock_common.py"
    spec = importlib.util.spec_from_file_location("regtype_stock_common", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 作废调拨以后，它后面的旧单成本退回，凭证跟着变（同 ``stock_transfer``）
TABLES = ("STTRN", "STCRD", "STMAS", "STLOC", "ARTRNRM", "GLJNL", "GLJNLIT", "GLBAL")
READBACK = ("dbf_void", "_verify")


def plan(acct: Path):
    return _common().seeded_void(acct, transfer=True)

def write(payload: dict, book: Path):
    return _common().write_void(payload, book)
