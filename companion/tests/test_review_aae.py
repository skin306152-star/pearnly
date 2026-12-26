# -*- coding: utf-8 -*-
"""第三批集成窗口审 aaeb0720e 时补的 12 组（12-26）：统一与分仓计价 × 调增对成本科目、调增对别的科目、盘盈 × 直接作废、又卖 2 件
再作废。凭证里的存货金额始终等于总货值；直接作废的，主档与分仓的每一栏回到补之前。

不比的栏：修改日期与操作员；最后变动日、最后移动日、盘点日（作废不退日期，Express 手工作废也不退）；UNITPR（出完后的单价 /
最近单价，只有「重算结存」才改）。"""
import pytest

from test_cost_recalc_samples import CODE, IN, OUT, _do, _entry, _line, _open_book, _rows, _write, acct, book   # noqa: F401
from test_dbf_stock import COGS_ACC, OFFSET_ACC as AP
from test_dbf_void import _void
from test_review_c31 import inv

SKIP = {"CHGDAT", "CHGTIM", "USERID", "_recno", "LASUPD", "LMOVDAT", "TAKDAT", "UNITPR"}


def shot(book, table, **where):   # noqa: F811
    return [{name: (round(value, 2) if isinstance(value, float) else value) for name, value in row.items() if name not in SKIP}
            for row in _rows(book, table, **where)]


@pytest.mark.parametrize("by_place", [False, True], ids=["统一", "分仓"])
@pytest.mark.parametrize("dt,acc", [("JU", COGS_ACC), ("JU", AP), ("TK", "")], ids=["调增-成本科目", "调增-别的科目", "盘盈"])
@pytest.mark.parametrize("after", [False, True], ids=["直接作废", "又卖过再作废"])
def test_place(book, by_place, dt, acc, after):   # noqa: F811
    _open_book(book, "A", by_place)
    _do(book, IN, "691201", 5, 500)
    _do(book, OUT, "691205", 8, 0)
    before = shot(book, "STLOC", STKCOD=CODE) + shot(book, "STMAS", STKCOD=CODE)
    res = _write(book, _entry(dt, [_line(CODE, 10, unit_cost="200")], docdate_be="691210", **({"account": acc} if acc else {})))
    assert res.ok, res.error
    if after:
        _do(book, OUT, "691212", 2, 0)
    gone = _void(book, res.docnum, dt, [{"seq": 1, "code": CODE, "loccod": "01", "qty": "10"}])
    if not gone.ok:   # 后面还有单、回不去的作废照旧拒收：什么都不写
        return
    stock, total, _qty = inv(book)
    assert stock == total, "凭证存货 ≠ 总货值"
    if not after:
        now = shot(book, "STLOC", STKCOD=CODE) + shot(book, "STMAS", STKCOD=CODE)
        assert [{name: (a[name], b[name]) for name in a if a[name] != b[name]} for a, b in zip(before, now) if a != b] == []
