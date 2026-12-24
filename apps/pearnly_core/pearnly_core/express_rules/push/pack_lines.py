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
from fractions import Fraction
from typing import Any, Callable, Dict, Mapping, Optional, Tuple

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


def _default_unit(product, direction: str) -> Tuple[str, Decimal]:
    """Express 录单界面的单位框自动带出的单位和倍数：销售带销售单位，采购带采购单位（12-22 真机实录）；没有就是库存单位。"""
    role = "sale" if direction == "sales" else "purchase"
    for unit, factor, name in product["packs"]:
        if name == role and unit and unit != product["unit"] and factor > 0 and factor != 1:
            return unit, factor
    return product["unit"], Decimal(1)


def for_ledger(payload: Dict[str, Any], facts: Optional[Mapping[str, Any]], *, operator: bool = False) -> Tuple[Dict[str, Any], str]:
    """交给电脑前把数量换成 CC 桌面版写得对的单位 → ``(载荷, 停下原因)``；不用换的原样回。行金额不动。``facts``：`book_questions.facts_of`。

    1.12.49 及更早的写法（12-26 逐条真写核过），不论电脑新旧都这样交，新的收到换好的数也写得对：
    - **直写销售**：Express 没有这个包装时数量按 ``factor`` 换成库存单位、单价却照抄票面的（D-45）；**入库单**同样，成本照抄每包的（D-49）。
      这两种换成库存单位。Express 自己有的包装、采购、收银退货、出库、调拨本来就写对，不动。
    - **代录**：不看行上的单位和 ``factor``，单位框直接按确定，数量记成这件物料默认的销售 / 采购单位（D-11：3 个记成 3 包 = 21 个）。
      换成那个默认单位；换出来 Express 放不下的（3 个 ÷ 7）不写，回停下原因，由人改单位或数量。"""
    if not facts or not facts.get("has_products"):
        return payload, ""
    direction = str(payload.get("direction") or "")
    receipt = direction == "stock" and payload.get("doctype") == "JU"
    if not (operator or receipt or direction == "sales") or payload.get("refund"):
        return payload, ""
    items = list(payload.get("items") or [])
    changed = False
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not (receipt or item.get("item_mode") in (rules.STOCK_IN, rules.STOCK_OUT)):
            continue
        product, sure = rules._found(facts, item)
        given = rules._has_factor(item)
        if product is None:
            if sure or not given:
                continue  # 随单新建的：建档时四个单位都是这一个，前面已换好
            unit, rate = "", rules._dec(item["factor"])  # 码不在这份资料里（刚建的）：单位留空，电脑按物料的库存单位写
        else:
            code = str(item.get("unit_code") or "").strip() or rules.resolve_unit(facts, item.get("unit"))
            packed = next((factor for name, factor, _role in product["packs"] if code and name == code and factor > 0 and factor != 1), None)
            if code and code == product["unit"]:
                rate = Decimal(1)
            else:
                rate = packed or (rules._dec(item["factor"]) if given else Decimal(1))
            unit = product["unit"]
            if operator:
                unit, default = _default_unit(product, direction)
                if (code == unit and packed == default) or rate == default == 1:
                    continue  # 界面带出来的就是票面这个单位
                rate = rules.as_decimal(Fraction(rate) / Fraction(default)) if default != 1 else rate
            elif packed or rate == 1:
                continue
        converted = in_base({key: value for key, value in item.items() if key != "unit_code"}, unit, rate)
        if not rules.storable(rules._dec(converted["qty"])):
            shown = next((row["name"] or row["short"] for row in facts.get("units") or [] if row["code"] == unit), "") or unit
            return payload, rules.unfit_reason(rules.UNFIT, index + 1, item.get("qty"), item.get("unit"), converted["qty"], shown, item.get("name"))
        items[index], changed = converted, True
    return ({**payload, "items": items} if changed else payload), ""


__all__ = ["KEY", "TABLE", "for_ledger", "in_base", "of", "pack", "settle", "unit_text"]
