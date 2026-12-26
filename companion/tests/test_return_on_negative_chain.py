# -*- coding: utf-8 -*-
"""客户退货落在负结存上，库存卡这一行的写前结存与批号怎么记。依据是 12-26 第三批读客户账套副本（214 本）里 Express 自己写的
退货行，计价方法按每件货的存货科目组（``ISACC.METHOD``）分——写前负结存的全部是平均成本的货，先进先出一行都没有：

- 平均成本、链头是具体一批：批号带「-」、写前结存照记负数（副本 5 行，另有真机 B48/d）。
- 平均成本、链头是 B/F：批号记「B/F」不带负标记，写前结存照记负数（副本 nlt 的 SR002400001 两行：-193、-427，都是跨年退货）。
- 先进先出、链头是具体一批：没有实据，带「-」、照记负数是照进货推的。
- 先进先出、链头是 B/F：没有样本，照旧记 0、B/F。"""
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
    ("F", "-/F", (0.0, "B/F")),
    ("A", "-/F", (-3.0, "B/F")),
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


def _chain_at(book, head, bal):   # noqa: F811
    import dbf
    from companion import dbf_schema as S
    _hold(book, CODE, bal, 0.0)
    _chain(book, CODE, "01", MLOTNUM=head, MREMBAL=bal, MREMVAL=0.0, LOCBAL=bal)
    table = dbf.Table(str(book / "STMAS.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for rec in S.live_rows(table):
            if (rec.STKCOD or "").strip() == CODE:
                with rec as row:
                    row.MLOTNUM, row.MREMBAL, row.MREMVAL = head, bal, 0.0
    finally:
        table.close()


@pytest.mark.parametrize("method,head,want", [
    ("F", "-" + LOT[1:], (-3.0, "-" + LOT[1:])),
    ("A", "-" + LOT[1:], (-3.0, "-" + LOT[1:])),
    ("F", "-/F", (0.0, "B/F")),
    ("A", "-/F", (-3.0, "B/F")),
], ids=["先进先出-具体一批", "平均-具体一批", "先进先出-B/F", "平均-B/F"])
def test_a_cross_year_return_on_a_negative_chain_records_the_same(book, method, head, want):   # noqa: F811
    """同样四种，走跨年退货整条写入路（原单在上一年度账套、按此刻的平均成本回仓）：库存卡那一行的写前结存与批号。
    计价方法按这件货的存货科目组（``ISACC.METHOD``），不是账套总设置——62 套回放里账套总设置是先进先出的 nlt、NLTTEST，被退的
    那件货是平均成本、链头 B/F，走的就是「平均、B/F：负数、B/F」这一条。"""
    from account_rules_fixture import glacc, seed
    from test_dbf_refund import CASH, OUTPUT_VAT, REFUND_ACC, _refund
    from test_stock_location import _rows, _sell
    _open_book(book, method, False)
    glacc(book, (CASH, "เงินสด"), (REFUND_ACC, "รับคืน/ลดหนี้"), (OUTPUT_VAT, "ภาษีขาย"))
    seed(book, "ISRUN", [{"DOCTYP": "SR", "PREFIX": "SR", "DOCNUM": "0000000", "JNLTYP": "03"}])
    if not _rows(book, "ARMAS", CUSCOD="C001"):
        seed(book, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง", "BALANCE": 0.0}])
    _chain_at(book, head, -3.0)
    payload = _refund(against="HS681231-007", against_total="535.00", code=CODE, docdate_be="691210", vat_period_be="691201",
                      customer={"code": "C001", "name": "ร้านป้าแดง", "tax_id": "", "prename": "", "customer_new": False})
    payload["refund"]["cross_year"] = True
    res = _sell(book, payload)
    assert res.ok, res.error
    line = _rows(book, "STCRD", DOCNUM=res.docnum)[0]
    assert str(line["RDOCNUM"]).strip() == "AVGPR"
    assert (line["MREMBAL"], str(line["MLOTNUM"]).rstrip()) == want
