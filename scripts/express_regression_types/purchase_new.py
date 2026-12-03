"""新供应商（照写全路径通用回归，W1）：赊购，供应商随单新建（分店 00002）、随单新建一件库存品、带按台号码——新写法读得到本单待追加的行。"""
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
    return _base().build(acct, new=True)


def write(payload: dict, book: Path):
    return _base().write(payload, book)
