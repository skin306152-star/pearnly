# -*- coding: utf-8 -*-
"""单价留几位小数：照这本账套的设置 ``ISINFO.DSIMLPRI``（12-23，``docs/work/2026-12-23-cc-direct-price-digits.md``）。

Express 所有单价栏都照它舍入（四舍五入）：明细单价、成本价、批单价、物料均价、分仓均价——108 本副本里没有一格超过设置的位数，设置有 2、3、4
三种。成本也受影响：Express 先把单价舍到这几位，再乘数量。以前直写各处写死 2、3 或 4 位，只碰巧对了设 3 位的账套。

凡是写单价、拿单价乘数量的地方都从这里取位数，别处不许再写死。金额栏（货值、税额）不归它管，一律两位。
读不到设置就不写这张单（:class:`Unknown`，记录阶段抛出、账套一个字节没动）：位数定不了，成本就定不了，不猜。108 本副本都有这一栏。
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from . import dbf_schema as S

FIELD = "DSIMLPRI"
MOST = 4  # 真表单价栏是 B(8,4)，设置最多 4 位


class Unknown(ValueError):
    """这本账套的单价小数位读不到。"""


def places(account_dir) -> int:
    """这本账套单价留几位小数；读不到抛 :class:`Unknown`。入口一次调用内只读一次（``S.reuse_file_value``）。"""
    from . import account_rules

    path = Path(account_dir) / "ISINFO.DBF"
    raw = S.reuse_file_value(path, "price-digits", lambda: str((account_rules._first(account_dir, "ISINFO") or {}).get(FIELD, "")).strip())
    try:
        value = Decimal(raw)
    except ArithmeticError:
        raise Unknown(f"ISINFO.{FIELD} is {raw!r}: the account set's price decimals cannot be read") from None
    if value != value.to_integral_value() or not 0 <= value <= MOST:
        raise Unknown(f"ISINFO.{FIELD} is {raw!r}: not a number of decimals from 0 to {MOST}")
    return int(value)


def rounded(price: Decimal, digits: int) -> Decimal:
    """单价舍到 ``digits`` 位（四舍五入，同 Express）。"""
    return Decimal(price).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)


def per_unit(amount: Decimal, qty: Decimal, digits: int) -> Decimal:
    """行金额 ÷ 数量 = 每一个的价，舍到 ``digits`` 位；没有数量的回行金额。明细单价凡是反推的都走这里：进货、价含税的单、退货、
    数量换成库存单位的销货行（D-45，12-23：以前销货照抄票面每打的价，数量却已换成个数）。"""
    amount, qty = Decimal(amount), Decimal(qty)
    return rounded(amount / qty if qty else amount, digits)


__all__ = ["FIELD", "Unknown", "per_unit", "places", "rounded"]
