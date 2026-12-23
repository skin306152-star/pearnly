"""销货 IV，票面单位要换算（D-45，12-23）：现有客户赊销两行库存品——
① 票面单位不是这件品在 Express 的单位、来源给了换算率 2 → 换成 2 个库存单位写，单价要跟着换成每个的；
② 这本账里有带销售包装的品时，再卖一个包装：照原生记包装单位、倍数、每包价，主档的最近售价倍数随之改。
挑得到哪行写哪行；都挑不到跳过。"""
from __future__ import annotations

import importlib.util
from pathlib import Path


def _base(name):
    spec = importlib.util.spec_from_file_location(f"regtype_{name}_base", Path(__file__).resolve().parent / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_S, _C = _base("sales"), _base("purchase_converted")
TABLES, READBACK, write = _S.TABLES, _S.READBACK, _S.write
FACTOR = "2"


def _packed(acct: Path):
    """有销售包装（系数不是 1、和库存单位不同码）、结存够卖一包、最近一次不是按这个倍数卖的品：(码, 名, 单位)。"""
    out = []
    for r in _S.rows(acct, "STMAS"):
        unit, factor = _S._text(r.get("SQUCOD")), float(r.get("SFACTOR") or 0)
        if str(r.get("STKTYP")) == "0" and unit and unit != _S._text(r.get("QUCOD")) and factor > 1 \
                and float(r.get("TOTBAL") or 0) >= factor and float(r.get("LSELLFAC") or 0) != factor:
            code = _S._text(r["STKCOD"])
            out.append((code, _S._text(r.get("STKDES")) or code, unit))
    return out


def plan(acct: Path):
    got, why = _S.basics(acct)
    if got is None:
        return None, why
    day, accounts, cash, customer = got

    def ready(items):
        body = _S.payload(acct, "IV", day, accounts, cash, _S.existing(customer), items, ref="REG-CONV")
        return None if _S.short(acct, body) else body

    items = []
    for code, name in _S.stock_items(acct)[:200]:
        unit = _C.foreign_unit(acct, code)
        line = _S.line(name, code, 1, "30.00", "stock_sale", unit=unit, factor=FACTOR)
        if unit and ready([line]):
            items.append(line)
            break
    for code, name, unit in _packed(acct):
        line = _S.line(name, code, 1, "70.00", "stock_sale", unit=unit)
        if code not in {item["code"] for item in items} and ready([*items, line]):
            items.append(line)
            break
    return (ready(items), "") if items else (None, "no stock item can be sold in another unit")
