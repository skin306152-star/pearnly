"""销货 IV（照写全路径通用回归插件，W2）：现有客户赊销，同一件有货库存品两行（第二行在第一行扣过之后算、同一行主档两次改合成一条）
+ 一行直接记科目的服务。``sales_new`` / ``sales_pos`` 两个插件复用这里的取数。

新源码的 ``write_sale`` 只有记录式写入；旧源码是整表备份 + 直写，同一个调用口。"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path

TABLES = ("ISRUN", "ARTRN", "ISVAT", "GLJNL", "GLJNLIT", "ARBAL", "ARMAS", "STCRD", "STMAS", "ISACC", "STLOC", "ARTRNRM",
          "GLBAL")
READBACK = ("dbf_sales", "_verify")


def _text(value) -> str:
    return str(value or "").strip()


def rows(acct: Path, table: str):
    import dbf
    from companion import dbf_schema as S

    path = Path(acct) / f"{table}.DBF"
    if not path.is_file():
        return []
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        names = [name.upper() for name in t.field_names]
        out = []
        for record in S.live_rows(t):
            row = {}
            for name in names:
                try:
                    row[name] = record[name]
                except Exception:  # noqa: BLE001 — 真账里读不了的坏日期按空
                    row[name] = None
            out.append(row)
        return out
    finally:
        t.close()


def be(day: dt.date) -> str:
    return f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def basics(acct: Path):
    """(单据日, 默认科目, 现金科目, 第一个客户码) 或 (None, 原因)。"""
    from companion import account_probe, account_rules, fiscal_period

    calendar = fiscal_period.load(acct)
    if not calendar:
        return None, "no ISPRD"
    accounts = account_probe.probe_default_accounts(acct)
    need = ("ar_acc", "revenue_acc", "vat_output_acc")
    if any(not accounts.get(name) for name in need):
        return None, f"default accounts missing: {[n for n in need if not accounts.get(n)]}"
    customers = [_text(r["CUSCOD"]) for r in rows(acct, "ARMAS") if _text(r.get("CUSCOD"))]
    if not customers:
        return None, "no customer"
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days))
    cash = account_rules.default_account(acct, "ACCNUM00")
    return (day, accounts, cash if account_rules.postable_account(acct, cash) else "", customers[0]), ""


def stock_items(acct: Path, at_least: Decimal = Decimal(2)):
    """总结存够卖 ``at_least`` 的库存品（STKTYP 0）→ [(码, 名)]，按表顺序。"""
    out = []
    for r in rows(acct, "STMAS"):
        if str(r.get("STKTYP")) == "0" and _text(r.get("STKCOD")) and Decimal(repr(float(r.get("TOTBAL") or 0))) >= at_least:
            out.append((_text(r["STKCOD"]), _text(r.get("STKDES")) or _text(r["STKCOD"])))
    return out


def stock_item(acct: Path, at_least: Decimal = Decimal(2)):
    """第一件总结存够卖的库存品 → (码, 名)；没有回 None。"""
    found = stock_items(acct, at_least)
    return found[0] if found else None


def short(acct: Path, payload: dict) -> bool:
    """这张单写的时候会不会因负库存整单被拒（与 ``write_sale`` 同一个核法：账套 / 商品级 NEGALLOW、NEGAUTH、按仓 CHKNEGLEV）。"""
    from companion import stock_guard, stock_location

    items = payload.get("items") or []
    return bool(stock_guard.shortages(acct, items, stock_location.plan(acct, payload), new_rows=bool(items)))


def negative_allowed(acct: Path) -> bool:
    """账套能不能把库存写成负数（同 ``stock_guard.negative_allowed``：NEGALLOW = N 或设了 NEGAUTH 都不能）。"""
    from companion import stock_guard

    return stock_guard.negative_allowed(acct)


def line(name, code, qty, amount, mode, **extra):
    return {"name": name[:50], "code": code, "qty": str(qty), "unit_price": str(Decimal(amount) / qty),
            "amount": f"{Decimal(amount):.2f}", "unit": "", "item_mode": mode, **extra}


def payload(acct: Path, doctype, day, accounts, cash, customer, items, *, ref="REG-W2"):
    """``account_set`` = 账套目录名（``write`` 的白名单也是它，同进货插件）。"""
    amount = sum((Decimal(item["amount"]) for item in items), Decimal(0))
    vat = (amount * Decimal("0.07")).quantize(Decimal("0.01"))
    total = amount + vat
    party = accounts["ar_acc"] if doctype == "IV" else (cash or accounts["ar_acc"])
    return {"payload_version": 21, "direction": "sales", "doctype": doctype, "account_set": Path(acct).name,
            "docdate_be": be(day),
            "vat_period_be": be(day)[:4] + "01", "ref_no": ref, "customer": customer, "vat_rate": 7.0,
            "base_amount": f"{amount:.2f}", "vat_amount": f"{vat:.2f}", "total_amount": f"{total:.2f}",
            "lines": [{"acc": party, "side": "D", "amount": f"{total:.2f}", "desc": "ลูกหนี้"},
                      {"acc": accounts["revenue_acc"], "side": "C", "amount": f"{amount:.2f}", "desc": "รายได้"},
                      {"acc": accounts["vat_output_acc"], "side": "C", "amount": f"{vat:.2f}", "desc": "ภาษีขาย"}],
            "items": items, "items_status": "ok" if items else "none", "items_account": accounts["revenue_acc"]}


def existing(code):
    return {"code": code, "name": "", "tax_id": "", "prename": "", "customer_new": False}


def plan(acct: Path):
    """有货品两行 + 服务；不许负库存的账套挑第一件写得出去的品（按仓核、商品级设置都算），一件都没有只留服务行。"""
    got, why = basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, customer = got
    service = line("ค่าบริการทดสอบ W2", "", 1, "50.00", "direct_account")
    for code, name in stock_items(acct)[:200]:
        items = [line(name, code, 1, "30.00", "stock_sale"), line(name, code, 1, "30.00", "stock_sale"), service]
        candidate = payload(acct, "IV", day, accounts, cash, existing(customer), items)
        if not short(acct, candidate):
            return candidate, ""
    return payload(acct, "IV", day, accounts, cash, existing(customer), [service]), ""


def write(payload: dict, book: Path):
    from companion import dbf_sales as WS

    return WS.write_sale(payload, book, allowed_sets=(book.name,), selected_dir=str(book))
