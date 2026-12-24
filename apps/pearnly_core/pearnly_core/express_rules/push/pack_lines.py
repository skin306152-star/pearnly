# -*- coding: utf-8 -*-
"""来源（ERP）定好包装换算、账套里还没有的物料，随单新建时按基本单位交（12-23 D-61）。纯函数：不依赖框架、不读库、不做 IO。

CC 桌面版新建物料只认行上的单位：四个单位列同一个码、系数 1，行上的换算率用不上。「2 กล่อง、1 กล่อง = 12 อัน」原样交过去，账里就建成
以กล่อง为库存单位、结存 2。所以这种行交之前换好：单位是物料的基本单位，数量 × 换算率，行金额不变。

- 来源在行上带 :data:`KEY` ``{"unit": 基本单位, "factor": 换算率原数}``（只给没有存货码的物料）；只在服务端用，不交给电脑；
- 新物料的单位题问的是基本单位（:func:`unit_text`），不是票面的包装；
- 对到账套已有物料的行不换：照原来带换算率交，由电脑按那件物料自己的单位写。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable, Dict, Mapping

from pearnly_core.express_rules.push import book_questions as rules

KEY = "stock_pack"
TABLE = "unit_table"  # 行上带的物料单位表 ``[[单位, 几个基本单位], …]``：只给账本是 MR.ERP 的（换算由 MR.ERP 规则那边做），写 Express 不用
_PRICE = Decimal("0.0001")
_COST = Decimal("0.0000000001")  # 10 位：每箱 100、一箱 12 个，乘回来仍是 100


def pack(unit, factor) -> Dict[str, Any]:
    """行上带的键值；没有换算（换算率 0 / 1）或不知道基本单位的回空，不带。"""
    unit, factor = str(unit or "").strip(), rules._dec(factor)
    return {KEY: {"unit": unit, "factor": format(factor, "f")}} if unit and factor > 0 and factor != 1 else {}


def of(row: Mapping[str, Any]) -> Dict[str, Any]:
    """行上带着的 ``{"unit", "factor"}``；没有回空。"""
    found = row.get(KEY)
    return found if isinstance(found, dict) and found.get("unit") else {}


def unit_text(row: Mapping[str, Any]) -> str:
    """随单新建时这一行说的是哪个单位：带包装换算的是基本单位，其余是票面单位。"""
    return str(of(row).get("unit") or row.get("unit") or row.get("uom") or "").strip()


def in_base(item: Mapping[str, Any], unit: str, factor) -> Dict[str, Any]:
    """一行换成基本单位（回新的一份）：数量 × 换算率，单价按行金额反推，单位成本 ÷ 换算率；去掉换算率与票面单位的原价
    （``price_exact``，桌面版优先用它，留着会把每箱的价写成每个的价）。行金额不动。"""
    factor = rules._dec(factor)
    qty = rules.times(item.get("qty"), factor)
    out = {key: value for key, value in item.items() if key not in ("factor", "price_exact", KEY)}
    out.update(qty=rules._num(qty), unit=unit)
    if qty and item.get("amount") not in (None, ""):
        out["unit_price"] = format((rules._dec(item["amount"]) / qty).quantize(_PRICE, ROUND_HALF_UP), "f")
    if item.get("unit_cost") not in (None, ""):
        out["unit_cost"] = rules._num((rules._dec(item["unit_cost"]) / factor).quantize(_COST, ROUND_HALF_UP))
    return out


def settle(payload: Dict[str, Any], is_new: Callable[[Mapping[str, Any]], bool]) -> Dict[str, Any]:
    """载荷里带 :data:`KEY` 的行：随单新建的（``is_new``）换成基本单位；其余只去掉这一键（就地改并返回）。"""
    items = payload.get("items") or []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or KEY not in item:
            continue
        found = of(item)
        if found and is_new(item):
            items[index] = in_base(item, str(found["unit"])[:10], found["factor"])
        else:
            item.pop(KEY)
    return payload


__all__ = ["KEY", "TABLE", "in_base", "of", "pack", "settle", "unit_text"]
