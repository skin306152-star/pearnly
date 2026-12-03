"""作废调拨 RL（照写全路径 W4）：作废真账里最新一张未作废的调拨（单头 C、那一对明细打删除标记、两仓结存回滚）。"""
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


TABLES = ("STTRN", "STCRD", "STMAS", "STLOC", "ARTRNRM")
READBACK = ("dbf_void", "_verify")


def plan(acct: Path):
    return _common().void_plan(acct, transfer=True)


def write(payload: dict, book: Path):
    return _common().write_void(payload, book)
