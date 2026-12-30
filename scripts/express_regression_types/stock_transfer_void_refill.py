"""作废补回过负结存的调拨（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer_void")
# 补负的差额记进这张调拨自己的凭证，普通调拨没有凭证：多比这两张表
TABLES, READBACK = (*_BASE.TABLES, "GLJNL", "GLJNLIT"), _BASE.READBACK


def plan(acct: Path):
    transfer = _V.load("stock_transfer_refill")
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
    """作废后回到调拨前：甲仓 10 件 100、乙仓 -2 件、总货值 = 两仓相加，这张调拨的凭证金额清掉，领用那张与乙仓货值对得上。"""
    result = _BASE.write(payload, book)
    if not result.ok:
        return result
    c, line = _V.load("_stock_common"), payload["items"][0]
    worth = {c.text(r["LOCCOD"]): (c.dec(r["LOCBAL"]), round(c.dec(r["LOCVAL"]), 2)) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == line["code"]}
    total = next(round(c.dec(r["TOTVAL"]), 2) for r in c.rows(book, "STMAS") if c.text(r["STKCOD"]) == line["code"])
    left = sum((c.dec(r["AMOUNT"]) for r in c.rows(book, "GLJNLIT") if c.text(r["VOUCHER"]) == payload["docnum"]), Decimal(0))
    other = [pair for place, pair in worth.items() if place != line["loccod"] and pair[0]]
    issues = {c.text(r["DOCNUM"]) for r in c.rows(book, "STCRD") if c.text(r["STKCOD"]) == line["code"] and c.text(r["POSOPR"]) == "6"}
    issued = sum((c.dec(r["AMOUNT"]) for r in c.rows(book, "GLJNLIT") if c.text(r["VOUCHER"]) in issues and c.text(r["TRNTYP"]) == "0"), Decimal(0))
    # 乙仓只剩领走的那 2 件：货值就是负的领用成本，单独核——只核「总货值 = 两仓相加」的话，两边一起错看不出来
    if worth[line["loccod"]] != (10, 100) or other != [(-2, -round(issued, 2))] or total != 100 - round(issued, 2) or left:
        raise _V.Broken(f"voided refill: locations {worth}, total {total}, issue {issued}, {left} left on its voucher")
    return result
