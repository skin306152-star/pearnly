"""仓间调拨 RL（照写全路径 W4）：从结存够的仓调 1 到另一个仓（要 ISRUN 有 RL 簿、ISTAB 有两个仓、有 STLOC）。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _common():
    path = Path(__file__).resolve().parent / "_stock_common.py"
    spec = importlib.util.spec_from_file_location("regtype_stock_common", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# 调拨自己没有凭证；它后面的旧单整件重算（1.12.81）以后成本变了，凭证跟着变，科目余额标待重算
TABLES = ("STTRN", "STCRD", "STMAS", "ISRUN", "STLOC", "ARTRNRM", "GLJNL", "GLJNLIT", "GLBAL")
READBACK = ("dbf_transfer", "_verify")


def plan(acct: Path):
    return _common().transfer_payload(acct)

def write(payload: dict, book: Path):
    from companion import dbf_transfer

    return dbf_transfer.write_transfer(payload, book, selected_dir=str(book))
