"""销货 HS（照写全路径通用回归插件，W2）：现销给一位随单新建的客户（带分店号），一件随单新建的库存品卖两行（同单只建一次、待追加行
上改结存）+ 一行服务。账套不许负库存时（与写单同一个核法）新品卖不出去，只留服务行。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _sales():
    spec = importlib.util.spec_from_file_location("regtype_sales_base", Path(__file__).resolve().parent / "sales.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_S = _sales()
TABLES = _S.TABLES
READBACK = _S.READBACK
write = _S.write


def plan(acct: Path):
    got, why = _S.basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, _customer = got
    service = _S.line("ค่าบริการทดสอบ W2", "", 1, "50.00", "direct_account")
    items = [_S.line("น้ำแข็งทดสอบ W2 ใหม่", "", 2, "40.00", "stock_sale"),
             _S.line("น้ำแข็งทดสอบ W2 ใหม่", "", 1, "20.00", "stock_sale"), service]
    customer = {"code": "", "name": "ร้านทดสอบ W2 ใหม่", "tax_id": "0105599000019", "prename": "ร้าน",
                "customer_new": True, "branch": "00002"}
    out = _S.payload(acct, "HS", day, accounts, cash, customer, items, ref="REG-W2N")
    if _S.short(acct, out):   # 新品结存 0：不许负库存的账套（含要批准、按仓核）卖不出去，只留服务行
        out = _S.payload(acct, "HS", day, accounts, cash, customer, [service], ref="REG-W2N")
    return out, ""
