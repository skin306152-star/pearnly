"""调拨：调入仓结存为负，调入补回、差额要过账（变体，D-261，见 ``_variants``）。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path

_spec = importlib.util.spec_from_file_location("regtype_variants", Path(__file__).resolve().parent / "_variants.py")
_V = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_V)
_BASE = _V.load("stock_transfer")
# 补负的差额记进这张调拨自己的凭证，普通调拨没有凭证：多比这两张表
TABLES, READBACK = (*_BASE.TABLES, "GLJNL", "GLJNLIT"), _BASE.READBACK


def plan(acct: Path):
    """用产品写法从头造，数都能手算：一件平均成本、没有明细的存货，甲仓调增 10 件（单价 10），乙仓领 2 件（领成 -2），第二天从甲调 5 件
    过去——补过了零，领走那 2 件原来没按 10 计的差额记进这张调拨自己的凭证。日期要晚一天：同一天的会先重算领用，走不到记差额。"""
    import datetime as dt

    from companion import dbf_transfer, stock_chain, stock_guard, stock_location, stock_recost, stock_sale

    c, sales = _V.load("_stock_common"), _V.load("sales")
    if not _V.perpetual(acct):
        return None, "periodic stock book"
    if not stock_chain.applies(acct):
        return None, "stock is not costed by location in this book"
    if dbf_transfer.book_row(acct) is None:
        return None, "no RL book in ISRUN"
    if not stock_guard.negative_allowed(acct):
        return None, "this book does not allow negative stock"
    places = sorted(stock_location.warehouses(acct))
    if len(places) < 2:
        return None, "fewer than two locations"
    source, target = places[:2]
    moved = {c.text(r.get("STKCOD")) for r in c.rows(acct, "STCRD")}
    fresh = [item for item in c.any_stock_items(acct, 100000) if item["code"] not in moved]
    average = stock_chain.methods(acct, {item["code"] for item in fresh})
    for item in fresh:
        if average[item["code"]] != stock_chain.AVERAGE:   # 先进先出没有这笔差额
            continue
        try:
            stock_sale.stock_accounts(acct, stock_recost.groups(acct, {item["code"]}).get(item["code"], ""))
        except stock_sale.StockItemNotFound:
            continue
        for doctype, qty, loccod, more in (("JU", "10", source, {"unit_cost": "10"}), ("OU", "2", target, {})):
            entry, why = c.entry(acct, doctype, [c.line(item, qty, loccod=loccod, **more)])
            if entry is None:
                return None, why
            _V.laid(c.seed(acct, c.write_entry, entry), doctype)
        return {"payload_version": 15, "direction": "stock", "doctype": "RL", "docdate_be": sales.be(c.doc_date(acct)[0] + dt.timedelta(days=1)),
                "ref_no": "REG-RL-REFILL", "remark": "", "loccod": source, "to_loccod": target, "items": [c.line(item, "5", loccod=source)]}, None
    return None, "no average cost stock item without movements whose accounts are set"


def write(payload: dict, book: Path):
    """写完核手算的数：甲仓 5 件 50、乙仓 3 件 30、总货值 80，差额在这张调拨自己的凭证里。不对就抛，不让它算写成。"""
    result = _BASE.write(payload, book)
    if not result.ok:
        return result
    c, item = _V.load("_stock_common"), payload["items"][0]["code"]
    worth = {c.text(r["LOCCOD"]): (c.dec(r["LOCBAL"]), round(c.dec(r["LOCVAL"]), 2)) for r in c.rows(book, "STLOC") if c.text(r["STKCOD"]) == item}
    total = next(round(c.dec(r["TOTVAL"]), 2) for r in c.rows(book, "STMAS") if c.text(r["STKCOD"]) == item)
    own = [r for r in c.rows(book, "GLJNLIT") if c.text(r["VOUCHER"]) == result.docnum]
    if (worth[payload["loccod"]], worth[payload["to_loccod"]], total) != ((5, 50), (3, 30), 80) or not own:
        raise _V.Broken(f"refilled transfer: locations {worth}, total {total}, {len(own)} voucher lines of its own")
    return result
