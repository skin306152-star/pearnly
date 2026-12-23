# -*- coding: utf-8 -*-
"""带换算的明细行怎么交给不同版本的 CC 桌面版（D-45，12-23）。纯函数：不依赖 Frappe、不读库、不做 IO。

票面「2 โหล、1 โหล = 12」的行，载荷里是票面数量、票面单位、票面单价加换算 ``factor``。Express 主档里没有这个包装时，报不到
:data:`~pearnly_core.express_rules.push.common.PACK_LINES_VERSION` 的桌面版把数量换成 24、单价却照抄票面的，赊销与无税的现销在账里
数量 × 单价对不上行金额；它的代录照数量输入、不看换算。所以交单时按领单那台电脑换：旧的给换好的个数，新的原样给票面的。

- 准备写账件时 :func:`mark` 在要换的行上记 ``base_unit``（这件物料的库存单位码，不知道给空），这时账套的物料单位在手上；
- 交单时 :func:`for_desktop` 照记号换出一份新的，存着的写账件不动：同一张换一台电脑领，按那台的新旧重新定。记号不交给电脑。
- 不换：Express 主档有这个包装的（旧版本来就写对）、单位就是库存单位的、随单新建的物料（按票面单位建档）、收银退货（按行金额算单价）、
  直写的采购（同上）。行金额不动，单价 = 行金额 ÷ 新数量。
"""
from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Dict, Mapping, Optional

from pearnly_core.express_rules.push import book_questions as rules
from pearnly_core.express_rules.push.common import PACK_LINES_VERSION, STOCK_ITEM_MODES

BASE_UNIT = "base_unit"
# 写不进的原因：与桌面版同一个码、同「[码] 原文」的写法（ERP 只认带方括号的，同 `mrerp.new_units.STOP`），两个产品都有这一句
_CENT = Decimal("0.01")


def _lines(payload: Mapping[str, Any]):
    return [line for line in payload.get("items") or [] if isinstance(line, dict)]


def _converted_by_factor(facts, product, line) -> bool:
    """桌面版会按 ``factor`` 把这一行换成库存单位（同 `companion/stock_units.resolve` 走到「来源换算率」那一支）。"""
    code = str(line.get("unit_code") or "").strip() or rules.resolve_unit(facts, line.get("unit"))
    if code and code == product["unit"]:
        return False
    return not any(code and unit == code and factor > 0 and factor != 1 for unit, factor, _role in product["packs"])


def mark(payload: Dict[str, Any], facts: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """在要给旧桌面版换的行上记 ``base_unit``（就地改并返回）。``facts``：`book_questions.facts_of`；没有这份资料不记。"""
    if not facts or not facts.get("has_products"):
        return payload
    for line in _lines(payload):
        if line.get("item_mode") not in STOCK_ITEM_MODES or not rules._has_factor(line):
            continue
        product, sure = rules._found(facts, line)
        if product is None:
            if not sure:
                line[BASE_UNIT] = ""  # 有码而这份资料里没有（刚建的）：证明不了是主档的包装，照换
            continue
        if _converted_by_factor(facts, product, line):
            line[BASE_UNIT] = product["unit"]
    return payload


def unfit(payload: Mapping[str, Any]) -> str:
    """有一行的换算率、或换好的个数，小数位多到 Express 存不下（`book_questions.STORED_DECIMALS`）：这张不写，由人改单位或数量。
    回停下原因（`book_questions.unfit_reason`：哪一行、哪个数、换成多少），都放得下回空串。
    只看 :func:`mark` 记过的行：Express 主档自己有的包装按它的系数写，用不到行上的换算率。"""
    for row, line in enumerate(payload.get("items") or [], start=1):
        if not isinstance(line, dict) or BASE_UNIT not in line:
            continue
        factor, qty = rules._dec(line.get("factor")), rules.times(line.get("qty"), line.get("factor"))
        if not (rules.storable(factor) and rules.storable(qty)):
            return rules.unfit_reason(rules.UNFIT, row, line.get("qty"), line.get("unit"), qty, line[BASE_UNIT], line.get("name"))
    return ""


def for_desktop(payload: Mapping[str, Any], reported: Optional[int]) -> Dict[str, Any]:
    """交给领单那台电脑的载荷。``reported``：它报的最高载荷版本，没报过按旧版。没有记号的载荷原样回（同一个对象）。"""
    if not any(BASE_UNIT in line for line in _lines(payload)):
        return payload
    old = int(reported or 0) < PACK_LINES_VERSION
    operator = payload.get("entry_mode") == "operator"
    convert = old and not payload.get("refund") and (operator or payload.get("direction") == "sales")
    items = []
    for line in payload.get("items") or []:
        if isinstance(line, dict) and BASE_UNIT in line:
            unit = line[BASE_UNIT]
            line = {key: value for key, value in line.items() if key != BASE_UNIT}
            if convert and rules._has_factor(line):
                line = _in_base_units(line, unit)
        items.append(line)
    return {**payload, "items": items}


def _in_base_units(line: Dict[str, Any], unit: str) -> Dict[str, Any]:
    qty = rules._dec(line.get("qty")) * rules._dec(line["factor"])
    if not qty:
        return line
    price = (rules._dec(line.get("amount")) / qty).quantize(_CENT, ROUND_HALF_UP)
    kept = {key: value for key, value in line.items() if key not in ("factor", "unit_code")}
    return {**kept, "qty": rules._num(qty), "unit": unit, "unit_price": f"{price:.2f}"}


__all__ = ["BASE_UNIT", "for_desktop", "mark", "unfit"]
