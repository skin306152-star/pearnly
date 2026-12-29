"""调拨：同一件货一个仓记着批次链、另一个没记（老账套常混着，D-262 / D-263）（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def plan(acct: Path):
    from companion import dbf_transfer, stock_chain, stock_location

    c = _V.load("_stock_common")
    if not _V.perpetual(acct):
        return None, "periodic stock book"
    if not stock_chain.applies(acct):
        return None, "stock is not costed by location in this book"
    if dbf_transfer.book_row(acct) is None:
        return None, "no RL book in ISRUN"
    when, places = c.doc_date(acct), set(stock_location.warehouses(acct))
    if when is None:
        return None, "no ISPRD"
    held = {}
    for r in c.rows(acct, "STLOC"):
        if c.text(r["LOCCOD"]) in places:
            held.setdefault(c.text(r["STKCOD"]), []).append((c.text(r["LOCCOD"]), c.dec(r.get("LOCBAL")), bool(c.text(r.get("MLOTNUM")))))
    mixed = {code: rows for code, rows in held.items() if len({kept for _loc, _qty, kept in rows}) > 1}
    chains = stock_chain.read(acct, {(code, loc) for code, rows in mixed.items() for loc, _qty, _kept in rows})
    # 记没记链照产品自己的判法（没批号但结存是 0 的仓算记着，不是混着记）
    held = {code: [(loc, qty, bool(chains[code, loc].kept)) for loc, qty, _kept in rows] for code, rows in mixed.items()}
    ready = {item["code"]: item for item in _V.costed(acct, 100000)}
    # 没记链的那个仓调出优先：D-262 就是这一种；没有才挑记链的调出、没记链的调入
    for giving in (False, True):
        for code, rows in sorted(held.items()):
            source = next((loc for loc, qty, kept in sorted(rows) if kept is giving and qty >= 1), "")
            target = next((loc for loc, _qty, kept in sorted(rows) if kept is not giving), "")
            if code in ready and source and target:
                return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": when[1], "ref_no": "REG-RL-MIXED", "remark": "",
                        "loccod": source, "to_loccod": target, "items": [c.line(ready[code], "1", loccod=source)]}, None
    return None, "no stock item with a cost that keeps its lots in one location and not in another"
