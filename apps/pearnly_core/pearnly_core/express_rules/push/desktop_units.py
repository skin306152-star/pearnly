# -*- coding: utf-8 -*-
"""带换算的明细行怎么交给不同版本的 CC 桌面版（D-45，12-23）。纯函数：不依赖 Frappe、不读库、不做 IO。

票面「2 โหล、1 โหล = 12」的行，载荷里是票面数量、票面单位、票面单价加换算 ``factor``。Express 主档里没有这个包装时，报不到
:data:`~pearnly_core.express_rules.push.common.PACK_LINES_VERSION` 的桌面版把数量换成 24、单价却照抄票面的，赊销与无税的现销在账里
数量 × 单价对不上行金额。所以交单时按领单那台电脑换：旧的给换好的个数，新的原样给票面的。

- 准备写账件时 :func:`mark` 在要换的行上记 ``base_unit``（这件物料的库存单位码，不知道给空），这时账套的物料单位在手上；
- 交单时 :func:`for_desktop` 照记号换出一份新的，存着的写账件不动：同一张换一台电脑领，按那台的新旧重新定。记号不交给电脑。
- 不换：Express 主档有这个包装的（旧版本来就写对）、单位就是库存单位的、随单新建的物料（按票面单位建档）、收银退货（按行金额算单价）、
  直写的采购（同上）。行金额不动，单价 = 行金额 ÷ 新数量（四位，`pack_lines.in_base`）。
- 代录钉死在一台电脑上，排队前就知道它的新旧：旧版的由 :func:`for_operator` 换成 Express 单位框带出来的单位，不是库存单位。
- ERP 入库单（D-49）：旧版把数量换成 24、单位成本却照抄每打的，存货价值多记 12 倍。:func:`mark_receipt` 记号，交单时成本也除以换算率。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, Mapping, Optional, Tuple

from pearnly_core.express_rules.push import book_questions as rules, pack_lines
from pearnly_core.express_rules.push.common import FINE_QTY_PAYLOAD_VERSION, PACK_LINES_VERSION, STOCK_ITEM_MODES

BASE_UNIT = rules.BASE_UNIT
# 写不进的原因：与桌面版同一个码、同「[码] 原文」的写法（ERP 只认带方括号的，同 `mrerp.new_units.STOP`），两个产品都有这一句
FINE_QTY = "[INVALID_QUANTITY] a quantity has more decimals than Express can hold"  # 票面数量自己就放不下；换算后放不下的是 `book_questions.UNFIT`
_CENT = Decimal("0.01")
RECEIPT = "JU"  # 库存单里带单位成本、旧版写错的那一种；出库、调拨不带成本，盘点已是库存单位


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
    return _mark(payload, facts, lambda line: line.get("item_mode") in STOCK_ITEM_MODES)


def mark_receipt(payload: Dict[str, Any], facts: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """同 :func:`mark`，给 ERP 入库单（库存单的行没有 ``item_mode``）；出库、调拨、盘点、随单新建的行不记。"""
    if payload.get("direction") != "stock" or payload.get("doctype") != RECEIPT:
        return payload
    return _mark(payload, facts, lambda line: not line.get("new_ok"))


def _mark(payload, facts, wanted):
    if not facts or not facts.get("has_products"):
        return payload
    for line in _lines(payload):
        if not wanted(line) or not rules._has_factor(line):
            continue
        product, sure = rules._found(facts, line)
        if product is None:
            if not sure:
                line[BASE_UNIT] = ""  # 有码而这份资料里没有（刚建的）：证明不了是主档的包装，照换
            continue
        if _converted_by_factor(facts, product, line):
            line[BASE_UNIT] = product["unit"]
    return payload


def _stock_lines(payload: Mapping[str, Any]):
    """``(行号, 行, 票面数量, 换好的个数)``：只有库存行；没被 :func:`mark` 记过的行没有个数（None）。"""
    for row, line in enumerate(payload.get("items") or [], start=1):
        if isinstance(line, dict) and line.get("item_mode") in STOCK_ITEM_MODES:
            yield row, line, rules._dec(line.get("qty")), rules.times(line.get("qty"), line.get("factor")) if BASE_UNIT in line else None


def unfit(payload: Mapping[str, Any]) -> str:
    """有一行的数量、换算率、或换好的个数，小数位多到 Express 存不下（`book_questions.STORED_DECIMALS`）：这张不写，由人改单位或数量。
    回停下原因（换算后放不下的说哪一行、哪个数、换成多少，`book_questions.unfit_reason`），都放得下回空串。
    换算率只看 :func:`mark` 记过的行：Express 主档自己有的包装按它的系数写，用不到行上的换算率。"""
    for row, line, qty, pieces in _stock_lines(payload):
        if not rules.storable(qty):
            return FINE_QTY
        if pieces is not None and not (rules.storable(rules._dec(line.get("factor"))) and rules.storable(pieces)):
            return rules.unfit_reason(rules.UNFIT, row, qty, line.get("unit"), pieces, line[BASE_UNIT], line.get("name"))
    return ""


def settle(payload: Dict[str, Any]) -> Dict[str, Any]:
    """库存行的数小数超过两位：盖 `common.FINE_QTY_PAYLOAD_VERSION`（就地改并返回），只交给会按账套位数设置核的桌面版（D-50）。"""
    numbers = [value for _row, _line, qty, pieces in _stock_lines(payload) for value in (qty, pieces) if value is not None]
    if any(value != value.quantize(_CENT) for value in numbers):
        payload["payload_version"] = max(FINE_QTY_PAYLOAD_VERSION, int(payload.get("payload_version") or 1))
    return payload


def for_desktop(payload: Mapping[str, Any], reported: Optional[int]) -> Dict[str, Any]:
    """交给领单那台电脑的载荷。``reported``：它报的最高载荷版本，没报过按旧版。没有记号的载荷原样回（同一个对象）。"""
    if not any(BASE_UNIT in line for line in _lines(payload)):
        return payload
    old = int(reported or 0) < PACK_LINES_VERSION
    receipt = payload.get("direction") == "stock"
    convert = old and not payload.get("refund") and payload.get("entry_mode") != "operator" \
        and (receipt or payload.get("direction") == "sales")  # 代录的排队前已按那台电脑换好（:func:`for_operator`）
    items = []
    for line in payload.get("items") or []:
        if isinstance(line, dict) and BASE_UNIT in line:
            unit = line[BASE_UNIT]
            line = {key: value for key, value in line.items() if key != BASE_UNIT}
            if convert and rules._has_factor(line):
                line = _in_base_units(line, unit)
        items.append(line)
    return {**payload, "items": items}


def for_operator(payload: Dict[str, Any], facts: Optional[Mapping[str, Any]], reported: Optional[int]) -> Tuple[Dict[str, Any], str]:
    """代录的单钉好电脑、排队之前（两个产品同一处判）→ ``(载荷, 停下原因)``。``reported``：那台电脑报的最高载荷版本，没报过按旧版。
    新版自己会在单位框里选，原样交；旧版的代录只认单位框带出来的单位，先换成那个单位，换不尽的不录（`pack_lines.for_ledger`）。
    换好的行没有换算率了，:func:`for_desktop` 不会再换一次；排着时那台升级了，换好的数新版照样写得对。"""
    if int(reported or 0) >= PACK_LINES_VERSION:
        return payload, ""
    return pack_lines.for_ledger(payload, facts)


def _in_base_units(line: Dict[str, Any], unit: str) -> Dict[str, Any]:
    if not rules.times(line.get("qty"), line["factor"]):
        return line
    return pack_lines.in_base({key: value for key, value in line.items() if key != "unit_code"}, unit, line["factor"])


__all__ = ["BASE_UNIT", "FINE_QTY", "for_desktop", "for_operator", "mark", "mark_receipt", "settle", "unfit"]
