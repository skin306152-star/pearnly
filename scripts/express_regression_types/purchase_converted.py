"""进货 RR，票面单位要换算（D-45，12-23）：老供应商赊购一行老库存品，票面 2 单位、来源给了换算率 12，单位不是这件品在 Express 的
库存单位或包装 → 换成 24 个库存单位写。逐栏比对核数量 × 单价 = 行金额。"""
from __future__ import annotations

import importlib.util
from decimal import Decimal
from pathlib import Path


def _base(name):
    spec = importlib.util.spec_from_file_location(f"regtype_{name}_base", Path(__file__).resolve().parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_P = _base("purchase")
TABLES, READBACK, write = _P.TABLES, _P.READBACK, _P.write
FACTOR = "12"


def foreign_unit(acct: Path, code: str) -> str:
    """单位表里有、但这件品没有的一个单位码；没有回空串。"""
    from companion import stock_units, unit_code

    master = stock_units._master(acct, code) or {}
    own = {str(master.get(name) or "").strip() for name in ("QUCOD", "SQUCOD", "PQUCOD", "CQUCOD")}
    return next((unit for unit in unit_code.legal_codes(acct) if unit not in own), "")


def plan(acct: Path):
    payload, why = _P.build(acct)
    if payload is None:
        return None, why
    stock, service = payload["items"]
    unit = foreign_unit(acct, stock["code"])
    if not unit:
        return None, "every unit in ISTAB is already on the item"
    amount = Decimal(stock["amount"])
    # 单头金额照基础插件算好的，只换这一行的单位与数量（50.00 ÷ 24 除不尽，差在单价末位以内）
    stock.update(qty="2", unit=unit, factor=FACTOR, unit_price=str(amount / 2))
    payload.update(payload_version=21, ref_no="W1-RR-CONV", items=[stock, service])
    return payload, ""
