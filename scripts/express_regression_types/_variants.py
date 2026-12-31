"""发版矩阵的变体（D-261，12-29）：原来的插件按表顺序挑到什么写什么，挑到会计年度外的旧发票、没成本的货，常见的几段就没走到
（当年收款改 ARBAL / GLBAL、领用与盘点过账、调入补回负结存、收银日汇总带库存明细）。这里只换挑单，写法仍是产品自己的；挑不到就跳过、
写明原因，不拿别的情形顶。结果并进原来那一格，原样与变体都过才算过。"""
from __future__ import annotations

import datetime as dt
import importlib.util
from decimal import Decimal
from itertools import islice
from pathlib import Path


class Broken(Exception):
    """产品该写成的没写成、或写出来的数不对：抛出去判红，不当成「没有这种货」跳过。"""


def laid(made, what: str):
    """垫底单的回执：没写成就是产品的问题。"""
    if not made.ok:
        raise Broken(f"{what} written first failed: {made.error_code} {str(made.error)[:160]}")
    return made


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"regtype_variant_{name}", Path(__file__).resolve().parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def in_calendar(acct: Path, day) -> bool:
    """这一天在账套的本年度或下一年度里（余额表的月桶、重算标记只有这时才动，同 ``glbal_mark`` 的判法）。"""
    from companion import fiscal_period

    calendar = fiscal_period.load(acct)
    if isinstance(day, dt.datetime):
        day = day.date()
    return bool(calendar and isinstance(day, dt.date) and calendar.locate(day))


def every_number(acct: Path) -> set:
    """ARTRN 里用过的单号，连已删的行：垫单也按这个查重。"""
    import dbf
    from companion import dbf_schema as S

    t = S.Table(str(Path(acct) / "ARTRN.DBF"), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        return {str(r["DOCNUM"] or "").strip() for r in S.all_rows(t)}
    finally:
        t.close()


def perpetual(acct: Path) -> bool:
    from companion import dbf_stock

    return bool(dbf_stock._perpetual(acct))


def costed(acct: Path, count: int, skip=(), loccod: str = "", only=None):
    """能减 1、有单位成本、科目组的存货与成本科目配齐的库存品（写了会过账的那种）。``only``：只看这些存货。"""
    from companion import stock_recost, stock_sale

    c = load("_stock_common")
    priced = {c.text(r.get("STKCOD")) for r in c.rows(acct, "STMAS") if c.dec(r.get("UNITPR")) > 0 and c.dec(r.get("TOTBAL")) >= 2}
    out = []
    for item in islice(c.each_stock_item(acct, loccod, only), 400):   # 够了就停，不先把 400 件都核一遍
        if item["code"] not in priced or item["code"] in skip:
            continue
        try:
            stock_sale.stock_accounts(acct, stock_recost.groups(acct, {item["code"]}).get(item["code"], ""))
        except stock_sale.StockItemNotFound:
            continue
        out.append(item)
        if len(out) >= count:
            break
    return out


def costed_or_seed(acct: Path, count: int):
    """:func:`costed`；不够就用产品写法先给科目组配齐、没有明细的存货各调增 10 件（单价 10），数都能手算 → (存货, 原因)。"""
    from companion import stock_recost, stock_sale

    items = costed(acct, count)
    if len(items) >= count:
        return items, ""
    c = load("_stock_common")
    moved = {c.text(r.get("STKCOD")) for r in c.rows(acct, "STCRD")}
    fresh = []
    for item in c.any_stock_items(acct, 100000):
        if item["code"] in moved or item["code"] in {one["code"] for one in items}:
            continue
        try:
            stock_sale.stock_accounts(acct, stock_recost.groups(acct, {item["code"]}).get(item["code"], ""))
        except stock_sale.StockItemNotFound:
            continue
        fresh.append(item)
        if len(items) + len(fresh) >= count:
            break
    if len(items) + len(fresh) < count:
        return [], "not enough stock items with a cost, or without movements, whose accounts are set"
    entry, why = c.entry(acct, "JU", [c.line(item, "10", unit_cost="10") for item in fresh])
    if entry is None:
        return [], why
    laid(c.seed(acct, c.write_entry, entry), "JU")
    return [*items, *({**item, "take": "1"} for item in fresh)], ""


def open_invoice(acct: Path, customers=None):
    """会计年度内、没收清的赊销发票里最新的一张 → 单头；没有回 None。"""
    from companion import dbf_receipt as R

    c = load("_stock_common")
    known = {c.text(r["CUSCOD"]) for r in c.rows(acct, "ARMAS")}
    best = None
    for r in c.rows(acct, "ARTRN"):
        if c.text(r["RECTYP"]) == R.INVOICE_RECTYP and c.text(r.get("DOCSTAT")) != R.CANCELLED and c.text(r["CUSCOD"]) in known \
                and c.dec(r["REMAMT"]) >= 2 and c.text(r.get("SRV_VATTYP")) != R.CASH_BASIS_VAT and r["DOCDAT"] and in_calendar(acct, r["DOCDAT"]):
            if best is None or r["DOCDAT"] >= best["DOCDAT"]:
                best = r
    return best


def invoice_or_seed(acct: Path):
    """:func:`open_invoice`；一张都没有就用产品写法先写一张当年赊销 → (单头, 原因)。"""
    found = open_invoice(acct)
    if found is not None:
        return found, ""
    c, sales = load("_stock_common"), load("sales")
    payload, why = sales.plan(acct)
    if payload is None:
        return None, f"no open invoice in this fiscal year and none could be written ({why})"
    laid(c.seed(acct, sales.write, payload), "an invoice of this fiscal year")
    found = open_invoice(acct)
    if found is None:
        raise Broken("the invoice written first is not open")
    return found, ""
