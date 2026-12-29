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


def plan(acct: Path):
    from companion import dbf_transfer, stock_chain, stock_location

    if not _V.perpetual(acct):
        return None, "periodic stock book"
    if not stock_chain.applies(acct):
        return None, "stock is not costed by location in this book"
    if dbf_transfer.book_row(acct) is None:
        return None, "no RL book in ISRUN"
    return _seeded(acct, set(stock_location.warehouses(acct)))


def _seeded(acct: Path, places: set):
    """账套允许负库存时，用产品写法从头造（现成的负结存前后常有别的单，产品只提示重算，走不到记差额那一步）——一件科目组配齐、没有明细的存货，甲仓调增 10 件（单价 10），乙仓领 2 件
    （领成 -2），接着的调拨补回 1 件。数都能手算。"""
    from companion import stock_guard, stock_recost, stock_sale

    c = _V.load("_stock_common")
    if not stock_guard.negative_allowed(acct):
        return None, "this book does not allow negative stock"
    if len(places) < 2:
        return None, "fewer than two locations"
    source, target = sorted(places)[:2]
    moved = {c.text(r.get("STKCOD")) for r in c.rows(acct, "STCRD")}
    for item in c.any_stock_items(acct, 100000):
        if item["code"] in moved:
            continue
        try:
            stock_sale.stock_accounts(acct, stock_recost.groups(acct, {item["code"]}).get(item["code"], ""))
        except stock_sale.StockItemNotFound:
            continue
        for doctype, qty, loccod, more in (("JU", "10", source, {"unit_cost": "10"}), ("OU", "2", target, {})):
            entry, why = c.entry(acct, doctype, [c.line(item, qty, loccod=loccod, **more)])
            if entry is None:
                return None, why
            made = c.seed(acct, c.write_entry, entry)
            if not made.ok:
                return None, f"seed {doctype} failed: {made.error_code} {str(made.error)[:120]}"
        return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": entry["docdate_be"], "ref_no": "REG-RL-REFILL",
                "remark": "", "loccod": source, "to_loccod": target, "items": [c.line(item, "1", loccod=source)]}, None
    return None, "no stock item without movements whose accounts are set"
