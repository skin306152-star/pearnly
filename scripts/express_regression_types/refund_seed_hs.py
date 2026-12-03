"""退货回归的垫单（不是单独的回归类型）：账套里没有现销日汇总 HS 时（例：NLTTEST 全是赊销 IV），``refund.plan`` 用这个类型在 pristine
副本里先照新写法（真 runner，索引随写随更）写一张 HS，新旧两份退货副本都从这份开始。"""
from __future__ import annotations

from pathlib import Path

TABLES = ()
READBACK = ("dbf_sales", "_verify")


def plan(acct: Path):
    return None, "seed only"


def write(payload: dict, book: Path):
    from companion import dbf_sales as WS

    return WS.write_sale(payload, book, allowed_sets=(book.name,), selected_dir=str(book), make_backup=False)
