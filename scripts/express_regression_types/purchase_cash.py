"""现购 HP（照写全路径通用回归，W1）：同 ``purchase``，记现金、价含税。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _base():
    spec = importlib.util.spec_from_file_location("regtype_purchase_base", Path(__file__).resolve().parent / "purchase.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


TABLES, READBACK = _base().TABLES, _base().READBACK


def plan(acct: Path):
    return _base().build(acct, doctype="HP")


def write(payload: dict, book: Path):
    return _base().write(payload, book)
