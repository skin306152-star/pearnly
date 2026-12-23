"""带换算的销售行跨边（D-45）：服务端给旧版桌面版换成个数（``express_rules.push.desktop_units``），桌面版写进同一本合成账套。

- 该换哪几行，服务端与桌面版同一结论：服务端记了记号 ⇔ ``stock_units.resolve`` 按来源换算率换成库存单位；
- 换过的写账件写出来，数量 × 单价 = 行金额（除不尽的只差舍入）；结存变动与不换时一样。
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

import pytest

from companion import express_masters, stock_units
from test_stock_location import _buy, _item, _no_runner, _purchase, _rows, _sale, _sell, acct  # noqa: F401
from test_stock_units import _packs

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "apps" / "pearnly_core"))
from pearnly_core.express_rules.push import book_questions, desktop_units  # noqa: E402

LINES = [("แพ็ค", "6", True), ("กล่อง", "25", False), ("ลัง", "100", False), ("ถุง", "6", False), ("ขวด", "6", True), ("", "6", True)]


def _facts(acct):
    data, _diag = express_masters.collect(acct)
    return book_questions.facts_of(data)


@pytest.mark.parametrize("unit,factor,converted", LINES)
def test_both_sides_agree_on_which_lines_are_turned_into_stock_units(acct, unit, factor, converted):
    _packs(acct)
    line = {**_item("ICE01", 2, 60.0, "stock_sale"), "unit": unit, "factor": factor}
    payload = desktop_units.mark(_sale([line]), _facts(acct))
    units = stock_units.resolve(acct, "ICE01", unit, "2", factor)
    assert (desktop_units.BASE_UNIT in payload["items"][0]) is converted
    assert (units.factor == 1 and units.qty == 2 * Decimal(factor)) is converted
    if converted:
        assert payload["items"][0][desktop_units.BASE_UNIT] == units.unit


@pytest.mark.parametrize("amount,gap", [(240.0, 0), (100.0, 0.05)])
@pytest.mark.parametrize("cash", [False, True])
def test_pieces_written_by_an_older_desktop_multiply_to_the_line_total(acct, amount, gap, cash):
    _packs(acct)
    assert _buy(acct, _purchase([{**_item("ICE01", 1, 200.0, "stock_item"), "unit": "ลัง"}])).ok
    before = _rows(acct, "STMAS", STKCOD="ICE01")[0]["TOTBAL"]
    line = {**_item("ICE01", 2, amount, "stock_sale"), "unit": "แพ็ค", "factor": "6"}
    payload = _sale([line])
    if cash:  # 无税现销：不走「按含税额重算单价」那一步，是写错的那一支
        payload.update(doctype="HS", vat_rate=0, vat_amount="0.00", total_amount=payload["base_amount"],
                       lines=[{**row, "amount": payload["base_amount"]} for row in payload["lines"][:2]])
        payload["lines"][0]["acc"] = "11-01-01-00"
    sent = desktop_units.for_desktop(desktop_units.mark(payload, _facts(acct)), 26)
    res = _sell(acct, sent)
    assert res.ok, res.error
    row = _rows(acct, "STCRD", DOCNUM=res.docnum)[0]
    assert (row["TRNQTY"], row["XTRNQTY"], row["TRNVAL"]) == (12.0, 12.0, amount)
    assert abs(row["TRNQTY"] * row["UNITPR"] - row["TRNVAL"]) <= gap
    assert _rows(acct, "STMAS", STKCOD="ICE01")[0]["TOTBAL"] == before - 12
