"""代录开工前建主档（``express_operator.masters.prepare``，W5 插件，照写全路径通用回归）。

一份载荷两张单（只建主档、不写单据）：
- 进货 RR：新供应商 + 同名的新服务品两行（同一张单只建一次）+ 一件新库存品（账里有能用的存货科目组才带；判不出就不带）；
- 销货 IV：新客户 + 一件新收入服务品。
主档表新旧逐字节、索引 = 整表重建、强制读回失败撤回，由 ``express-shared-write-regression.py`` 统一核。
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

TABLES = ("APMAS", "ARMAS", "STMAS", "ISACC")
READBACK = ("product_master", "verify_created")

_TAG = "PEARNLY W5"


def _be(day: dt.date) -> str:
    return f"{(day.year + 543) % 100:02d}{day.month:02d}{day.day:02d}"


def _item(name, mode, amount="100.00"):
    return {"name": name, "qty": "1", "unit_price": amount, "amount": amount, "unit": "", "item_mode": mode}


def _party(name):
    return {"code": "", "name": name, "tax_id": "", "prename": "", "supplier_new": True, "customer_new": True}


def _doc(doctype, docdate, accounts, items, party):
    amount = sum(Decimal(item["amount"]) for item in items)
    vat = (amount * Decimal("0.07")).quantize(Decimal("0.01"))
    total = amount + vat
    base = {"doctype": doctype, "account_set": "DATAT", "docdate_be": docdate, "vat_period_be": docdate[:4] + "01",
            "ref_no": "OP-MASTERS-W5", "vat_rate": 7.0, "base_amount": f"{amount:.2f}", "vat_amount": f"{vat:.2f}",
            "total_amount": f"{total:.2f}", "items": items, "items_status": "ok", "entry_mode": "operator"}
    if doctype == "RR":
        # 服务品进项税口径：账套历史定不了时现场问过人（同直写那几类，purchase.py）
        base.update({"supplier": party, "srv_vattyp": "accrual", "items_account": accounts["fallback_acc"],
                     "lines": [{"acc": accounts["fallback_acc"], "side": "D", "amount": f"{amount:.2f}", "desc": "ซื้อ"},
                               {"acc": accounts["vat_input_acc"], "side": "D", "amount": f"{vat:.2f}", "desc": "ภาษีซื้อ"},
                               {"acc": accounts["ap_acc"], "side": "C", "amount": f"{total:.2f}", "desc": "เจ้าหนี้"}]})
    else:
        base.update({"direction": "sales", "customer": party, "items_account": accounts["revenue_acc"],
                     "lines": [{"acc": accounts["ar_acc"], "side": "D", "amount": f"{total:.2f}", "desc": "ลูกหนี้"},
                               {"acc": accounts["revenue_acc"], "side": "C", "amount": f"{amount:.2f}", "desc": "รายได้"},
                               {"acc": accounts["vat_output_acc"], "side": "C", "amount": f"{vat:.2f}", "desc": "ภาษีขาย"}]})
    return base


def new_item_unit(acct: Path) -> str:
    """随单新建的库存品票面没有可用单位时，现场由人选一次（12-22 起 CC 不再猜、不选就停在 ``UNIT_CHOICE``）。回归里替人选账套单位表的
    第一个；单位表是空的回空串（那本就该停）。新旧两写拿到同一个单位。"""
    from companion import unit_code

    return next(iter(unit_code.legal_codes(acct)), "")


def plan(acct: Path):
    from companion import account_probe, fiscal_period, product_master, stock_template

    calendar = fiscal_period.load(acct)
    if not calendar:
        return None, "no ISPRD"
    accounts = account_probe.probe_default_accounts(acct)
    need = ("ap_acc", "vat_input_acc", "fallback_acc", "ar_acc", "revenue_acc", "vat_output_acc")
    missing = [name for name in need if not accounts.get(name)]
    if missing:
        return None, f"default accounts missing: {missing}"
    first = calendar.periods[0]
    day = _be(first.beg + dt.timedelta(days=min(14, (first.end - first.beg).days)))
    items = [_item(f"ค่าบริการ {_TAG}", "non_stock_item"), _item(f"ค่าบริการ  {_TAG}", "non_stock_item", "50.00")]
    try:
        stock_template.pick(acct, product_master._STOCK_CLONE_FIELDS)
        items.append({**_item(f"สินค้า {_TAG}", "stock_item"), "unit": new_item_unit(acct)})
    except stock_template.InventoryAccountUnfit:
        pass   # 账里没有能用的存货科目组：同直写要人选，这本不带库存品
    return {"docs": [_doc("RR", day, accounts, items, _party(f"ผู้ขาย {_TAG}")),
                     _doc("IV", day, accounts, [_item(f"รายได้ {_TAG}", "non_stock_item")], _party(f"ลูกค้า {_TAG}"))]}, ""


def write(payload: dict, book: Path):
    from companion import consistency
    from companion.express_operator import masters

    settings = SimpleNamespace(account_dir=str(book), account_set="DATAT", account_company=consistency.read_company(book))
    made = []
    for doc in payload["docs"]:
        ready = masters.prepare(doc, settings)
        if not ready.ok:
            return SimpleNamespace(ok=False, docnum="MASTERS", error_code=ready.error_code, error=ready.error)
        made += [f"{c['kind']}:{c['code']}" for c in ready.created]
    return SimpleNamespace(ok=True, docnum="MASTERS", error_code="", error=",".join(made))
