# -*- coding: utf-8 -*-
"""单价、数量各留几位小数：照这本账套的设置 ``ISINFO.DSIMLPRI`` / ``DSIMLQTY``（12-23，``docs/work/2026-12-23-cc-direct-price-digits.md``）。

Express 所有单价栏都照它舍入（四舍五入）：明细单价、成本价、批单价、物料均价、分仓均价——108 本副本里没有一格超过设置的位数，设置有 2、3、4
三种。成本也受影响：Express 先把单价舍到这几位，再乘数量。以前直写各处写死 2、3 或 4 位，只碰巧对了设 3 位的账套。

凡是写单价、拿单价乘数量的地方都从这里取位数，别处不许再写死。金额栏（货值、税额）不归它管，一律两位。
数量不舍：票面数量的小数位多于账套设置时这张不写（:class:`QuantityTooFine`，与代录同一个判定），舍了结存就错。

读不到设置就不写这张单（:class:`Unknown`，记录阶段抛出、账套一个字节没动）：位数定不了，成本就定不了，不猜。108 本副本都有这一栏。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

FIELD = "DSIMLPRI"
QTY_FIELD = "DSIMLQTY"
ERR_QTY_DECIMALS = "QTY_DECIMALS"
MOST = 4  # 真表单价栏是 B(8,4)，设置最多 4 位


class Unknown(ValueError):
    """这本账套的小数位设置读不到。"""


class QuantityTooFine(ValueError):
    """有明细行的数量小数位多于账套设置：整张不写，由人改数量。"""

    code = ERR_QTY_DECIMALS


def places(account_dir, field: str = FIELD) -> int:
    """这本账套单价（``field`` = :data:`QTY_FIELD` 时数量）留几位小数；读不到抛 :class:`Unknown`。入口一次调用内只读一次（``S.reuse_file_value``）。"""
    from . import account_rules  # 用到时才引：代录的草稿只要 ``quantity_fits``，那边（契约测试、没装 dbf 的环境）不读表
    from . import dbf_schema as S

    path = Path(account_dir) / "ISINFO.DBF"
    raw = S.reuse_file_value(path, f"digits-{field}", lambda: str((account_rules._first(account_dir, "ISINFO") or {}).get(field, "")).strip())
    try:
        value = Decimal(raw)
    except ArithmeticError:
        raise Unknown(f"ISINFO.{field} is {raw!r}: the account set's decimals cannot be read") from None
    if value != value.to_integral_value() or not 0 <= value <= MOST:
        raise Unknown(f"ISINFO.{field} is {raw!r}: not a number of decimals from 0 to {MOST}")
    return int(value)


def rounded(price: Decimal, digits: int) -> Decimal:
    """单价舍到 ``digits`` 位（四舍五入，同 Express）。"""
    return Decimal(price).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def _number(value) -> Decimal | None:
    try:
        found = Decimal(str(value).replace(",", "").strip())
    except ArithmeticError:
        return None
    return found if found.is_finite() else None


def item_price(item, digits: int) -> Decimal:
    """载荷里一行的单价，照账套舍到 ``digits`` 位。服务端 ``unit_price`` 只有两位，两位放不下的另带 ``price_exact``（D-53，12-24）；旧服务端
    没有这一键，照 ``unit_price``。舍过的价乘数量差一点凑整就对不上行金额、而行金额 ÷ 数量舍出来的对得上时用后者（同代录 ``fit_lines``：
    票面只有数量单价、行金额由服务端算出来时会差半分）；差得多的是行上有折扣，照票面价。"""
    exact = _number(item.get("price_exact"))
    if exact is None:
        return rounded(_number(item.get("unit_price")) or Decimal(0), digits)
    price, amount, qty = rounded(exact, digits), _number(item.get("amount")), _number(item.get("qty"))
    if amount is not None and qty:
        near = rounded(amount / qty, digits)
        if rounded(price * qty, 2) != amount and rounded(near * qty, 2) == amount and abs(price - near) <= Decimal(1).scaleb(-digits):
            return near
    return price


def per_unit(amount: Decimal, qty: Decimal, digits: int) -> Decimal:
    """行金额 ÷ 数量 = 每一个的价，舍到 ``digits`` 位；没有数量的回行金额。明细单价凡是反推的都走这里：进货、价含税的单、退货、
    数量换成库存单位的销货行（D-45，12-23：以前销货照抄票面每打的价，数量却已换成个数）。"""
    amount, qty = Decimal(amount), Decimal(qty)
    return rounded(amount / qty if qty else amount, digits)


def quantity_fits(qty: Decimal, digits: int) -> bool:
    """这个数量录不录得进设了 ``digits`` 位的账套（代录开工前与直写写盘前同一个判定）。"""
    return qty == rounded(qty, digits)


def check_quantities(account_dir, rec) -> None:
    """记录器里本单的明细（所有单种同一处）：库存行录进数量格的数 ``TRNQTY``（按来源换算率换过的，就是换好的个数）小数位多于账套设置的，
    抛 :class:`QuantityTooFine`。在交 runner 之前调，一个字节没写。

    - 不动库存的行（服务、费用、直接记科目）不核：数量只是照抄票面，加油票的升数常比账套设置细（主会话派 D-50，12-23）；
    - 照主档包装记的行不核库存单位数量：那是 Express 自己拿系数乘出来的，真账套就有 1.408 这种比设置细的系数。"""
    from . import stock_units

    quantities = [(str(row.get("STKCOD") or "").strip(), Decimal(repr(round(float(row.get("TRNQTY") or 0), 8)))) for row in rec.pending("STCRD")]
    # 整数哪种设置都录得进；只有带小数的库存行才要读设置（服务、费用单不因为读不到它写不成）
    stock = [(code, qty) for code, qty in quantities if qty != qty.to_integral_value()
             and str((stock_units._master(account_dir, code) or {}).get("STKTYP") or "").strip() == "0"]
    if not stock:
        return
    digits = places(account_dir, QTY_FIELD)
    unfit = [f"{code} · {format(qty.normalize(), 'f')}" for code, qty in stock if not quantity_fits(qty, digits)]
    if unfit:
        raise QuantityTooFine(f"more than {digits} decimals in a quantity: {', '.join(dict.fromkeys(unfit))[:200]}")


__all__ = ["ERR_QTY_DECIMALS", "FIELD", "QTY_FIELD", "QuantityTooFine", "Unknown", "check_quantities", "item_price", "per_unit", "places",
           "quantity_fits", "rounded"]
