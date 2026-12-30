# -*- coding: utf-8 -*-
"""库存行的单位与换算（验收 10-25：包装单位按 1 写进 Express，结存错 25 倍）。所有写库存的路径（进货、销货、库存单、日汇总）共用。

Express 原生记法（S 盘真账 6902ASC / 6907GIZ 只读核对）：商品主档 STMAS 有库存单位 ``QUCOD``，另有采购 / 销售 / 计数三个包装单位
（``PQUCOD`` / ``PFACTOR``、``SQUCOD`` / ``SFACTOR``、``CQUCOD`` / ``CFACTOR``）。用包装单位录的行：``TQUCOD`` = 包装单位码、``TFACTOR`` =
系数、``TRNQTY`` = 包装数量、``XTRNQTY`` = 数量 × 系数（库存单位）、``UNITPR`` = 每包的价、``XUNITPR`` = 每个库存单位的成本。
结存（STMAS / STLOC）一律按 ``XTRNQTY`` 动。

认法：行上的单位按这套账的单位表解析成码（`unit_code.resolve`），是这件商品三个包装单位之一且系数不是 1 → 照原生记法写；
不是这件商品的单位、但来源给了自己的换算率 →
  - 进货、销货、退货、收银日汇总、代录、入库、领用、调拨（``printed=True``）：也照原生记票面数量、票面单位、倍数、每包价（D-45，12-23；真机手工录「2 หล × 12」
    的赊购、赊销、现购、现销、退货都这样存，主档的单位不变，原样改存一字不动）。单位表里没有这个单位、或票面数量的小数位账套录不进时，
    照下一条；
    入库、领用、调拨 12-24 真机手工录「2 หล × 12」（JU0000078、OU0000085、RL0000004）也这样存；
  - 盘点：换成库存单位写（``TQUCOD`` = 库存单位、``TFACTOR`` = 1、数量 × 换算率），原生怎么记还没有样本；
都不是 → 按 1 写、单位码写这件商品的库存单位码并记日志（单位码只认商品自己的，固定映射表只在没有主档时兜底）。
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

import dbf

from . import dbf_schema as S
from . import price_digits
from . import unit_code
from .logger import get_logger

_PACKS = (("SQUCOD", "SFACTOR"), ("PQUCOD", "PFACTOR"), ("CQUCOD", "CFACTOR"))
log = get_logger(__name__)


@dataclass(frozen=True)
class Units:
    """一行要写的单位：``unit`` 是交给 ``localize_stcrd`` 的单位串（码或名），``factor`` 写进 TFACTOR，``qty`` 写进 TRNQTY，
    ``base_qty`` 写进 XTRNQTY 并用来动结存。"""

    unit: str
    factor: Decimal
    qty: Decimal
    base_qty: Decimal


def _dec(value) -> Decimal:
    try:
        number = Decimal(str(value if value not in (None, "") else 0))
    except (InvalidOperation, ValueError):
        return Decimal(0)
    return number if number.is_finite() else Decimal(0)


def _text(rec, name: str) -> str:
    try:
        return str(rec[name] or "").strip()
    except (KeyError, dbf.FieldMissingError):
        return ""


def _by_code(account_dir, table, stkcod: str):
    """STMAS 里这个码的行：按 Express 的 STKCOD 索引只读这几行，用不了索引照旧整表读（``stock_location.rows_where``）。"""
    from . import stock_location

    return stock_location.rows_where(account_dir, table, "STMAS", "STKCOD", [stkcod])


_MASTER_FIELDS = ("STKDES", "STKTYP", "QUCOD", *(field for pair in _PACKS for field in pair))


def _master(account_dir, stkcod: str) -> Optional[dict]:
    """这件存货主档上的品名（``STKDES``）、类型（``STKTYP``）、库存单位与包装单位 / 系数。记录式写入期间（``shared_write.recording``）盘上没有时看本单待追加的新品
    （旧写法新行已落盘，读得到）。"""
    from . import shared_write as W

    path = Path(account_dir) / "STMAS.DBF"
    if not stkcod or not path.is_file():
        return None
    # 一行明细要问好几次同一件货：盘上那份在写单入口里只读一次
    held = S.reuse_file_value(path, f"unit row {stkcod}", lambda: _on_disk(account_dir, path, stkcod))
    if held is not None:
        return dict(held)
    if W.current() is None:
        return None
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        names = {name.upper() for name in table.field_names}
        for row in W.pending("STMAS", table):
            if str(row["STKCOD"] or "").strip() == stkcod:
                return {name: (row[name] if name in names else None)
                        for name in _MASTER_FIELDS}
    finally:
        table.close()
    return None


def _on_disk(account_dir, path: Path, stkcod: str) -> Optional[dict]:
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        names = {name.upper() for name in table.field_names}
        for rec in _by_code(account_dir, table, stkcod):
            if _text(rec, "STKCOD") == stkcod:
                return {name: (rec[name] if name in names else None) for name in _MASTER_FIELDS}
    finally:
        table.close()
    return None


def is_own(master: Optional[dict], code: str) -> bool:
    """这个单位码是不是这件商品主档上的（库存单位或三个包装单位）。"""
    return bool(master) and code in {str(master.get(field) or "").strip() for field in ("QUCOD", *(unit for unit, _factor in _PACKS))}


def is_pack(master: Optional[dict], code: str, factor) -> bool:
    """主档自己的包装：单位码与倍数都对得上（有的主档填了包装单位、倍数却是 0 或 1，这种按来源的倍数记，不算主档的包装）。"""
    return bool(master) and any(str(master.get(unit) or "").strip() == code and _dec(master.get(field)) == _dec(factor)
                                for unit, field in _PACKS)


def _typable(account_dir, qty: Decimal) -> bool:
    """票面数量录不录得进这本账套的数量格；设置读不到当录得进（直写另有一道核，读不到就不写，``price_digits``）。"""
    try:
        return price_digits.quantity_fits(qty, price_digits.places(account_dir, price_digits.QTY_FIELD))
    except price_digits.Unknown:
        return True


def resolve(account_dir, stkcod: str, unit: str, qty, given_factor=None, *, printed: bool = False) -> Units:
    """这一行（存货 ``stkcod``、单位 ``unit``、数量 ``qty``）照 Express 怎么写。``given_factor``：来源自己的换算率（ERP 商品单位表）。

    单位码一律用这件商品自己在 STMAS 上的单位（库存单位 QUCOD 或三个包装单位）；行上的单位不是它的单位时写库存单位码、记日志
    （主会话 10-25：固定映射表只在没有主档时兜底）。``printed``：主档没有的单位照票面记，见模块说明；只有库存数量用得到时不必给。"""
    qty = _dec(qty)
    unit = str(unit or "").strip()
    master = _master(account_dir, stkcod)
    code = unit_code.resolve(account_dir, unit) if unit else ""
    given = _dec(given_factor)
    if master is None:
        # 没有主档（不该发生：库存行写之前都已找到或建好存货）：退回单位表 / 固定映射，照来源的换算率
        log.info("存货 %s 没有主档，单位 %r 按单位表写", stkcod, unit)
        if given > 0 and given != 1:
            return Units(code or unit, Decimal(1), qty * given, qty * given)
        return Units(code or unit, Decimal(1), qty, qty)
    stock_unit = str(master.get("QUCOD") or "").strip()
    if code and code == stock_unit:
        # 行上就是库存单位：按 1 写。有的主档把销售 / 采购单位填成与库存单位同一个码、系数却不是 1（101 本 T 账套里 9 本，
        # 例 T7BRTKCC 212-K7231341：QUCOD = SQUCOD、SFACTOR 30），码分不出是哪个单位，按库存单位写、记下来查
        clash = [field for field, factor in _PACKS if str(master.get(field) or "").strip() == code
                 and _dec(master.get(factor)) not in (0, 1)]
        if clash:
            log.warning("存货 %s 的包装单位 %s 与库存单位同码 %s 但系数不是 1，按库存单位写", stkcod, clash, code)
        return Units(code, Decimal(1), qty, qty)
    if code:
        for unit_field, factor_field in _PACKS:
            factor = _dec(master.get(factor_field))
            if str(master.get(unit_field) or "").strip() == code and factor > 0 and factor != 1:
                if given > 0 and given != factor:
                    # 主档不一致（例：ERP「箱 = 12」、Express「箱 = 10」）：照 Express 写，记下来查（验收 10-25）
                    log.warning("存货 %s 单位 %r：ERP 换算率 %s 与 Express 系数 %s 不一致，按 Express 写", stkcod, unit, given, factor)
                return Units(code, factor, qty, qty * factor)
    if given > 0 and given != 1:
        if printed and code and _typable(account_dir, qty):
            return Units(code, given, qty, qty * given)
        return Units(stock_unit or code or unit, Decimal(1), qty * given, qty * given)
    if unit and stock_unit:
        log.info("单位 %r 不是存货 %s 在 Express 的单位，按库存单位 %s 写（数量照原样）", unit, stkcod, stock_unit)
    return Units(stock_unit or code or unit, Decimal(1), qty, qty)


def in_stock_units(account_dir, stkcod: str, units: Units) -> Units:
    """盘点行一律按库存单位记（12-30 实测：盘点行记成包，Express 重算结存把差数当库存数、又乘一遍换算率）。"""
    if units.factor == 1:
        return units
    return Units(str((_master(account_dir, stkcod) or {}).get("QUCOD") or "").strip() or units.unit, Decimal(1), units.base_qty, units.base_qty)


def _master_lot(account_dir, stkcod: str) -> str:
    """这件品主档上记的最新一批（STMAS.MLOTNUM）；没有这一栏或空回 ''。"""
    path = Path(account_dir) / "STMAS.DBF"
    if not stkcod or not path.is_file():
        return ""
    table = S.Table(str(path), codepage=S.CODEPAGE, unicode_errors=S.UNICODE_ERRORS)
    table.open(dbf.READ_ONLY)
    try:
        if "MLOTNUM" not in {name.upper() for name in table.field_names}:
            return ""
        for rec in _by_code(account_dir, table, stkcod):
            if _text(rec, "STKCOD") == stkcod:
                return str(rec["MLOTNUM"] or "")
    finally:
        table.close()
    return ""


def sale_price(units: Units, qty, unit_price, amount, digits: int) -> float:
    """销货行按 ``units.qty`` 那个单位的单价：数量没换过的照票面单价；换成库存单位的（主档与单位表都没有的单位）= 行金额 ÷ 换过的
    数量，和进货同一写法（``price_digits.per_unit``）——以前照抄票面价，2 打 × 120 写成 24 个 × 120、行金额 240（D-45，12-23）。"""
    if units.qty == _dec(qty):
        return float(unit_price)
    return float(price_digits.per_unit(_dec(amount), units.qty, digits))


def stamp(row: dict, units: Units, base_cost=None) -> dict:
    """把 :func:`resolve` 的结果写进一条刚建好的 STCRD 行：TFACTOR、XTRNQTY（库存单位），给了 ``base_cost`` 再写 XUNITPR（每个库存单位的成本）。
    TRNQTY / UNITPR / TRNVAL 由行的建法按交易单位写（调用方传 ``units.qty`` 与每包的价）。"""
    row["TFACTOR"] = float(units.factor)
    row["XTRNQTY"] = float(units.base_qty)
    if base_cost is not None:
        row["XUNITPR"] = float(base_cost)
    return row


__all__ = ["Units", "in_stock_units", "is_own", "is_pack", "resolve", "sale_price", "stamp"]
