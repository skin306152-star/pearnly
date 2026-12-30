"""作废一仓记链、一仓没记的调拨（D-262）（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer_void")
TABLES, READBACK = _BASE.TABLES, _BASE.READBACK


def plan(acct: Path):
    transfer = _V.load("stock_transfer_mixed")
    payload, why = transfer.plan(acct)
    if payload is None:
        return None, why
    c = _V.load("_stock_common")
    made = _V.laid(c.seed(acct, transfer.write, payload), "RL")
    found, why = c.void_plan(acct, True, docnum=made.docnum)
    if found is None:
        raise _V.Broken(f"the document just written cannot be voided: {why}")
    return found, None


def write(payload: dict, book: Path):
    """作废后逐仓核：这张调拨行上记的货值，从调入仓退出来、还给调出仓，一分不差；后面还有进出的（那些行跟着重算），核数量，以及每个仓的货值与它的行仍对得上。"""
    c, mixed = _V.load("_stock_common"), _V.load("stock_transfer_mixed")
    code = payload["items"][0]["code"]
    rows = {c.text(r["LOCCOD"]): c.dec(r["XTRNVAL"]) for r in c.rows(book, "STCRD") if c.text(r["DOCNUM"]) == payload["docnum"] and c.text(r["STKCOD"]) == code}
    before, busy, qty = mixed.places(book, code), mixed.after_it(book, code, payload["docnum"]), c.dec(payload["items"][0]["qty"])
    gap = mixed.gaps(book, code)
    result = _BASE.write(payload, book)
    if not result.ok:
        return result
    after, source = mixed.places(book, code), payload["items"][0]["loccod"]
    sign = {place: 1 if place == source else -1 for place in rows}
    wrong = {place: (before[place], after[place]) for place, value in rows.items()
             if after[place][0] - before[place][0] != sign[place] * qty or not busy and abs(after[place][1] - before[place][1] - (abs(value) if place == source else -abs(value))) > Decimal("0.011")}
    wrong_value = mixed.unsettled(gap, mixed.gaps(book, code))
    if len(rows) != 2 or wrong or wrong_value:
        raise _V.Broken(f"voided mixed transfer: value {rows}, not put back {wrong}, value differs from the rows {wrong_value}")
    return result
