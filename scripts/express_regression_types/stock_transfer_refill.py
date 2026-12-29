"""调拨：调入仓结存为负，调入补回、差额要过账（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer")
TABLES, READBACK, write = _BASE.TABLES, _BASE.READBACK, _BASE.write


def _kept(acct: Path):
    """存货 → {仓: 结存}，只列记着批次链的仓：两个仓都记链，调拨才按仓走、补回负结存才算差额。"""
    c = _V.load("_stock_common")
    out = {}
    for r in c.rows(acct, "STLOC"):
        if c.text(r.get("MLOTNUM")):
            out.setdefault(c.text(r["STKCOD"]), {})[c.text(r["LOCCOD"])] = c.dec(r.get("LOCBAL"))
    return out


def _last_day(acct: Path, code: str):
    """这件货最后一笔明细那天（在会计年度内才用）：补录在它前面的调拨只提示重算、不当场算差额，走不到要测的那段。"""
    import datetime as dt

    c = _V.load("_stock_common")
    days = [r["DOCDAT"] for r in c.rows(acct, "STCRD") if c.text(r.get("STKCOD")) == code and isinstance(r.get("DOCDAT"), dt.date)]
    return max(days) if days and _V.in_calendar(acct, max(days)) else None


def plan(acct: Path):
    from companion import stock_chain, stock_location

    c = _V.load("_stock_common")
    if not _V.perpetual(acct):
        return None, "periodic stock book"
    if not stock_chain.applies(acct):
        return None, "stock is not costed by location in this book"
    base, why = c.transfer_payload(acct)
    if base is None:
        return None, why
    places = set(stock_location.warehouses(acct))
    masters = {c.text(r["STKCOD"]): r for r in c.rows(acct, "STMAS") if c.text(r.get("STKTYP")) in ("", "0") and c.dec(r.get("UNITPR")) > 0}
    for code, held in sorted(_kept(acct).items()):
        if code not in masters:
            continue
        source = next((place for place, qty in sorted(held.items()) if place in places and qty >= 1), "")
        target = next((place for place, qty in sorted(held.items()) if place in places and qty < 0), "")
        day = _last_day(acct, code) if source and target else None
        if day:
            item = {"code": code, "name": c.text(masters[code].get("STKDES")), "unit": c.text(masters[code].get("QUCOD"))}
            return {**base, "ref_no": "REG-RL-REFILL", "docdate_be": _V.load("sales").be(day), "loccod": source, "to_loccod": target,
                    "items": [c.line(item, "1", loccod=source)]}, None
    return None, "no stock item with one location to give from and another below zero, both keeping a lot chain"
