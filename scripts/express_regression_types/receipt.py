"""收款 RE（样板插件，照写全路径通用回归）：挑一张没收清的赊销发票、现金收一部分。"""
from __future__ import annotations

import importlib.util
from pathlib import Path

TABLES = ("ISRUN", "ARTRN", "ARRCPIT", "ARRCPCQ", "GLJNL", "GLJNLIT", "ARBAL", "ARMAS", "GLBAL", "BKTRN")
READBACK = ("dbf_receipt", "_verify")


def _receipt_regression():
    path = Path(__file__).resolve().parent.parent / "express-receipt-shared-regression.py"
    spec = importlib.util.spec_from_file_location("receipt_regression_plan", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import dbf
    from companion import dbf_schema as S

    module.dbf, module.S = dbf, S
    return module


def plan(acct: Path):
    return _receipt_regression().plan(acct)


def write(payload: dict, book: Path):
    from companion import dbf_receipt as R

    return R.write_receipt(payload, book, allowed_sets=(book.name,), selected_dir=str(book))
