"""销货 IV，一张卖这本账套里动得最多的 12 件库存品（12-24）：热门存货的行散在整张库存卡，取批时读得最多的就是这种单。
写出来的内容照旧要与 1.12.49 相同；读取量看单张计量（STCRD ≤ 16 MB）。够卖的不到 2 件跳过。"""
from __future__ import annotations

import collections
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_sales_base", Path(__file__).resolve().parent / "sales.py")
_S = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_S)
TABLES, READBACK, write = _S.TABLES, _S.READBACK, _S.write
ITEMS = 12


def plan(acct: Path):
    got, why = _S.basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, customer = got
    moves = collections.Counter(_S._text(r.get("STKCOD")) for r in _S.rows(acct, "STCRD"))

    def body(items):
        return _S.payload(acct, "IV", day, accounts, cash, _S.existing(customer), items, ref="REG-HOT")

    items = []
    for code, name in sorted(_S.stock_items(acct), key=lambda item: (-moves[item[0]], item[0])):
        line = _S.line(name, code, 1, "30.00", "stock_sale")
        if not _S.short(acct, body([*items, line])):
            items.append(line)
        if len(items) == ITEMS:
            break
    return (body(items), "") if len(items) > 1 else (None, "fewer than two stock items can be sold")
