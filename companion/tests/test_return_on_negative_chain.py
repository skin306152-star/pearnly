# -*- coding: utf-8 -*-
"""客户退货落在负结存上，库存卡这一行的写前结存与批号怎么记（12-26 第三批读客户账套副本 214 本：Express 自己的退货行里写前负结存的
24 行全在先进先出账套）：

- 链头是具体一批：批号带「-」、写前结存照记负数（先进先出 10 行；平均成本是真机 B48/d）。
- 链头是 B/F、先进先出：批号记「B/F」不带负标记，写前结存照记负数（账套 nlt 的 4 行）。
- 链头是 B/F、平均成本：没有样本，照旧记 0、B/F。"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from companion import stock_chain, stock_costing
from test_cost_recalc_samples import CODE, _open_book, acct, book   # noqa: F401
from test_dbf_stock import _chain, _hold

LOT = "202612010RR0000121     1"


@pytest.mark.parametrize("method,head,want", [
    ("F", "-" + LOT[1:], (-3.0, "-" + LOT[1:])),
    ("A", "-" + LOT[1:], (-3.0, "-" + LOT[1:])),
    ("F", "-/F", (-3.0, "B/F")),
    ("A", "-/F", (0.0, "B/F")),
], ids=["先进先出-具体一批", "平均-具体一批", "先进先出-B/F", "平均-B/F"])
def test_the_line_of_a_return_on_a_negative_chain_records_what_express_records(book, method, head, want):   # noqa: F811
    _open_book(book, method, False)
    _hold(book, CODE, -3.0, 0.0)
    _chain(book, CODE, "01", MLOTNUM=head, MREMBAL=-3.0, MREMVAL=0.0, LOCBAL=-3.0)
    import dbf
    from companion import dbf_schema as S
    table = dbf.Table(str(book / "STMAS.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in S.live_rows(table):
            if (rec.STKCOD or "").strip() == CODE:
                with rec as row:
                    row.MLOTNUM, row.MREMBAL, row.MREMVAL = head, -3.0, 0.0
    finally:
        table.close()
    from companion import shared_write
    rec = shared_write.Recorder(book)
    stock = stock_costing.Book(book, "SR0000001", date(2026, 12, 10), rec=rec)
    place = (CODE, "01")
    stock.extend([place])
    out = stock.add(CODE, place, Decimal(1), Decimal("62.50"), posopr="2", seq=1, unit_cost=Decimal("62.50"))
    assert (out.fields["MREMBAL"], out.fields["MLOTNUM"].rstrip()) == want
    assert stock_chain.methods(book, {CODE}) == {CODE: method}
