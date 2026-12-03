"""进货 RR（照写全路径通用回归，W1）：老供应商赊购一张单——一行老库存品入库 + 一行直接记科目的服务。

变体（同一套挑数据，各自一个插件文件）：``purchase_cash``（现购 HP，价含税）、``purchase_new``（新供应商带分店号 + 随单新建库存品 +
按台号码，走「本单待追加行可读」那条路）。

旧写法（``--old`` 源码的 ``write_purchase`` 没有 ``shared`` 参数）照旧直写；新写法传 ``shared=True``。
"""
from __future__ import annotations

import datetime as dt
import inspect
from decimal import Decimal
from pathlib import Path

TABLES = ("ISRUN", "APTRN", "ISVAT", "GLJNL", "GLJNLIT", "APBAL", "APMAS", "STCRD", "STMAS", "ISACC", "STLOC", "ARTRNRM",
          "GLBAL")
READBACK = ("dbf_writer", "_verify")


def _rows(acct: Path, table: str, fields):
    import dbf
    from companion import dbf_schema as S

    path = acct / f"{table}.DBF"
    if not path.is_file():
        return []
    t = dbf.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    t.open(dbf.READ_ONLY)
    try:
        names = {name.upper() for name in t.field_names}
        out = []
        for rec in S.live_rows(t):
            item = {}
            for field in fields:
                value = rec[field] if field in names else None
                item[field] = value.strip() if isinstance(value, str) else value
            out.append(item)
        return out
    finally:
        t.close()


def _be(day: dt.date) -> str:
    return f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def build(acct: Path, *, doctype: str = "RR", new: bool = False):
    """在副本里挑数据拼一张进货载荷 → (载荷 | None, 原因)。"""
    from companion import account_probe, fiscal_period

    calendar = fiscal_period.load(acct)
    if not calendar:
        return None, "no ISPRD"
    accounts = account_probe.probe_default_accounts(acct)
    if doctype == "HP":
        info = _rows(acct, "ISINFO", ("ACCNUM00",))
        accounts["ap_acc"] = str((info[0]["ACCNUM00"] if info else "") or "")
    need = ("ap_acc", "vat_input_acc", "fallback_acc")
    if any(not accounts.get(name) for name in need):
        return None, f"default accounts missing: {[n for n in need if not accounts.get(n)]}"
    stock = [row for row in _rows(acct, "STMAS", ("STKCOD", "STKDES", "STKTYP")) if str(row["STKTYP"]) == "0" and row["STKCOD"]]
    if not stock:
        return None, "no stock item"
    suppliers = [row["SUPCOD"] for row in _rows(acct, "APMAS", ("SUPCOD",)) if row["SUPCOD"]]
    if not suppliers and not new:
        return None, "no supplier"
    first = calendar.periods[0]
    day = first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days))
    pick = stock[0]
    lines = [(pick["STKDES"] or pick["STKCOD"], pick["STKCOD"], 5, Decimal("50.00"), "stock_item"),
             ("ค่าขนส่ง", "", 1, Decimal("30.00"), "direct_account")]
    if new:
        lines.append(("สินค้าทดสอบใหม่ W1", "", 3, Decimal("36.00"), "stock_item"))
    amount = sum((line[3] for line in lines), Decimal(0))
    vat = (amount * Decimal("0.07")).quantize(Decimal("0.01"))
    total = amount + vat
    items = [{"name": name[:50], "code": code, "qty": str(qty), "unit_price": str(value / qty), "amount": f"{value:.2f}",
              "unit": "", "item_mode": mode} for name, code, qty, value, mode in lines]
    if new:
        items[0]["remarks"] = ["W1-REG-0001"]
    supplier = ({"code": "", "name": "ร้านทดสอบใหม่ W1", "tax_id": "0999888777666", "prename": "ร้าน", "supplier_new": True,
                 "branch": "00002"} if new else
                {"code": suppliers[0], "name": "", "tax_id": "", "prename": "", "supplier_new": False})
    docdate = _be(day)
    return {"doctype": doctype, "srv_vattyp": "accrual", "account_set": "DATAT", "docdate_be": docdate,
            "vat_period_be": docdate[:4] + "01", "ref_no": f"W1-{doctype}", "vat_rate": 7.0,
            "base_amount": f"{amount:.2f}", "vat_amount": f"{vat:.2f}", "total_amount": f"{total:.2f}",
            "supplier": supplier, "items": items, "items_status": "ok", "items_account": accounts["fallback_acc"],
            "lines": [{"acc": accounts["fallback_acc"], "side": "D", "amount": f"{amount:.2f}", "desc": "ซื้อ"},
                      {"acc": accounts["vat_input_acc"], "side": "D", "amount": f"{vat:.2f}", "desc": "ภาษีซื้อ"},
                      {"acc": accounts["ap_acc"], "side": "C", "amount": f"{total:.2f}", "desc": "เจ้าหนี้"}]}, ""


def plan(acct: Path):
    return build(acct)


def write(payload: dict, book: Path):
    from companion import dbf_writer as W

    shared = {"shared": True} if "shared" in inspect.signature(W.write_purchase).parameters else {}
    return W.write_purchase(payload, book, allowed_sets=("DATAT",), selected_dir=str(book), make_backup=False, **shared)
