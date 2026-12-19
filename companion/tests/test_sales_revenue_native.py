# -*- coding: utf-8 -*-
"""销货单的收入照 Express 原生按物料科目组记（11-08，``dbf_sales.revenue_journal``；评估 docs/work/2026-11-07-cc-sales-revenue-native-评估.md）。

S 盘 95 本人录的赊销 / 现销：非库存品记物料科目组的收入科目 ISACC.ACCNUM03（IV 65,843 张、HS 2,317 张），同一科目合成一条、SEQIT 5；
库存品的科目组几乎没配 ACCNUM03，记账套默认收入 ACCNUM11（载荷本来就是它），配了的那 10 张记 ACCNUM03。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from account_rules_fixture import glacc, seed
from companion import dbf_sales as WS
from companion import dbf_schema as S
from test_stock_location import REVENUE_ACC, _append, _item, _rows, _sale, _sell, acct  # noqa: F401

SERVICE_REV, OTHER_REV, ICE_REV = "41-02-00-00", "41-03-00-00", "41-01-02-00"
DEPOSIT, ASSET, EXPENSE = "21-03-00-00", "14-01-09-00", "52-08-01-00"


@pytest.fixture
def book(acct):
    """服务品 SRV01「ค่าติดตั้ง」在科目组 SV01（收入 41-02-00-00）；库存品 ICE01 / ICE02 在 ST01（没配收入科目）。"""
    _append(acct / "STMAS.DBF", [{"STKCOD": "SRV01", "STKDES": "ค่าติดตั้ง", "STKTYP": "3", "ACCCOD": "SV01", "QUCOD": "ถง"}])
    seed(acct, "ISACC", [{"ACCTYP": "S", "ACCCOD": "SV01", "METHOD": "-", "ACCNUM01": SERVICE_REV, "ACCNUM03": SERVICE_REV}])
    glacc(acct, (REVENUE_ACC, "รายได้จากการขาย"), (SERVICE_REV, "รายได้ค่าบริการ"), (OTHER_REV, "รายได้อื่น"),
          (ICE_REV, "รายได้ขายน้ำแข็ง"))
    seed(acct, "GLACC", [{"ACCNUM": DEPOSIT, "ACCNAM": "เงินรับล่วงหน้า", "ACCTYP": "0", "GROUP": "2"},
                         {"ACCNUM": ASSET, "ACCNAM": "อุปกรณ์", "ACCTYP": "0", "GROUP": "1"},
                         {"ACCNUM": EXPENSE, "ACCNAM": "ค่าขนส่ง", "ACCTYP": "0", "GROUP": "5"}])
    return acct


def _credits(acct, docnum, seqit=S.SALES_SEQIT["revenue"]):
    return sorted((r["ACCNUM"].strip(), float(r["AMOUNT"])) for r in _rows(acct, "GLJNLIT", VOUCHER=docnum)
                  if r["TRNTYP"].strip() == "1" and r["SEQIT"].strip() == seqit)


def _balanced(acct, docnum):
    rows = _rows(acct, "GLJNLIT", VOUCHER=docnum)
    dr = sum(Decimal(str(r["AMOUNT"])) for r in rows if r["TRNTYP"].strip() == "0")
    cr = sum(Decimal(str(r["AMOUNT"])) for r in rows if r["TRNTYP"].strip() == "1")
    return dr == cr


def _service(amount=300.0):
    return {"name": "ค่าติดตั้ง", "qty": "1", "unit_price": str(amount), "amount": f"{amount:.2f}", "unit": "ครั้ง",
            "item_mode": "non_stock_item"}


def _set_group(acct, acccod, **fields):
    import dbf
    table = dbf.Table(str(acct / "ISACC.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for row in table:
            if row["ACCCOD"].strip() == acccod:
                with row as rec:
                    for name, value in fields.items():
                        rec[name] = value
    finally:
        table.close()


def test_an_existing_service_item_credits_its_groups_revenue_account(book):
    res = _sell(book, _sale([_service()]))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(SERVICE_REV, 300.0)]
    assert _balanced(book, res.docnum)


def test_a_mixed_sale_splits_revenue_by_group_and_keeps_the_rest_on_the_payload_account(book):
    payload = _sale([_item("ICE01", 2, 40.0, "stock_sale"), _service(), _item("ICE02", 1, 10.0, "stock_sale")],
                    payload_version=19)
    res = _sell(book, payload)
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(REVENUE_ACC, 50.0), (SERVICE_REV, 300.0)]
    assert _balanced(book, res.docnum)


def test_stock_items_whose_group_has_a_revenue_account_credit_it(book):
    _set_group(book, "ST01", ACCNUM03=ICE_REV)
    res = _sell(book, _sale([_item("ICE01", 2, 40.0, "stock_sale")]))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(ICE_REV, 40.0)]
    assert _balanced(book, res.docnum)


def test_a_stock_item_created_on_the_same_sale_credits_its_groups_revenue_account(book):
    # 照写记录期间新品还在记录器里没落盘：照样按它科目组的收入科目记（A层接手7 b62 回归 sales_new 4 本：记成了载荷科目）
    _set_group(book, "ST01", ACCNUM03=ICE_REV)
    new = {"name": "น้ำแข็งบดใหม่", "code": "", "qty": "1", "unit_price": "20", "amount": "20.00", "unit": "ถัง",
           "item_mode": "stock_sale", "acccod": "ST01"}
    res = _sell(book, _sale([new, _service()], payload_version=19))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(ICE_REV, 20.0), (SERVICE_REV, 300.0)]
    assert _balanced(book, res.docnum)


def test_stock_items_without_a_group_revenue_account_keep_the_payload_account(book):
    res = _sell(book, _sale([_item("ICE01", 2, 40.0, "stock_sale")]))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(REVENUE_ACC, 40.0)]


def test_a_group_revenue_account_that_cannot_be_posted_keeps_the_payload_account(book):
    _set_group(book, "SV01", ACCNUM03="49-99-99-99")  # 不在科目表里
    res = _sell(book, _sale([_service()]))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(REVENUE_ACC, 300.0)]


@pytest.mark.parametrize("account, credited", [
    (DEPOSIT, DEPOSIT),  # 负债类（预收定金）：照原生贷它（S 盘 5,184 行）
    (ASSET, ASSET),  # 资产类：照原生（1,528 行）
    (EXPENSE, REVENUE_ACC),  # 费用类：照载荷（原生只有 51 行；按品名配到采购侧建的费用品不能把收入贷进费用）
])
def test_the_group_account_class_decides(book, account, credited):
    _set_group(book, "SV01", ACCNUM03=account)
    res = _sell(book, _sale([_service()]))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(credited, 300.0)]
    assert _balanced(book, res.docnum)


def test_the_result_carries_the_revenue_actually_credited(book):
    res = _sell(book, _sale([_service(), _item("ICE01", 1, 20.0, "stock_sale")], payload_version=19))
    assert res.ok, res.error
    assert sorted(res.revenue, key=lambda r: r["acc"]) == [{"acc": REVENUE_ACC, "amount": "20.00"},
                                                           {"acc": SERVICE_REV, "amount": "300.00"}]


def test_a_direct_account_line_is_unchanged(book):
    items = [{"name": "ค่าขนส่ง", "qty": "1", "unit_price": "80", "amount": "80.00", "item_mode": "direct_account",
              "account": OTHER_REV}]
    payload = _sale(items, lines=[{"acc": "11-02-01-00", "side": "D", "role": "asset", "amount": "85.60"},
                                  {"acc": OTHER_REV, "side": "C", "role": "revenue", "amount": "80.00"},
                                  {"acc": "11-05-04-02", "side": "C", "role": "output_vat", "amount": "5.60"}])
    res = _sell(book, payload)
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(OTHER_REV, 80.0)]


def test_a_cash_sale_follows_the_same_rule(book):
    res = _sell(book, _sale([_service(), _item("ICE01", 1, 20.0, "stock_sale")], doctype="HS", payload_version=19))
    assert res.ok, res.error
    assert _credits(book, res.docnum) == [(REVENUE_ACC, 20.0), (SERVICE_REV, 300.0)]
    assert _balanced(book, res.docnum)


def test_lines_are_taken_out_of_the_revenue_row_of_their_own_account():
    """ERP 按行科目拆了几条收入：每行从科目 = 它 ``account`` 的那条里扣。"""
    rows = [("2", "11-02-01-00", "0", Decimal("535.00")), ("5", REVENUE_ACC, "1", Decimal("200.00")),
            ("5", OTHER_REV, "1", Decimal("300.00")), ("6", "11-05-04-02", "1", Decimal("35.00"))]
    items = [{"amount": "200.00", "account": REVENUE_ACC}, {"amount": "300.00", "account": OTHER_REV}]
    modes = [{"seq": 1, "stkcod": "ICE01"}, {"seq": 2, "stkcod": "SRV01"}]
    out = _journal(rows, items, modes, {"SRV01": SERVICE_REV})
    assert out == [rows[0], rows[1], ("5", SERVICE_REV, "1", Decimal("300.00")), rows[3]]


def test_lines_worth_more_than_their_revenue_row_leave_it_as_the_payload_says():
    """整单折扣等：行额合计超过那条收入 → 那条照载荷，不改、不报错。"""
    rows = [("2", "11-02-01-00", "0", Decimal("214.00")), ("5", REVENUE_ACC, "1", Decimal("200.00")),
            ("6", "11-05-04-02", "1", Decimal("14.00"))]
    out = _journal(rows, [{"amount": "250.00"}], [{"seq": 1, "stkcod": "SRV01"}], {"SRV01": SERVICE_REV})
    assert out == rows


def _journal(rows, items, modes, groups):
    from unittest import mock
    with mock.patch.object(WS.account_rules, "item_group_accounts", lambda *_a: groups), \
            mock.patch.object(WS.account_rules, "postable_account", lambda *_a: True), \
            mock.patch.object(WS.account_rules, "account_group", lambda *_a: "4"):
        return WS.revenue_journal("unused", rows, items, modes)


def test_a_service_line_the_person_did_not_choose_is_not_created(book):
    """12-18「非库存行对不上改出题」（载荷 26）：带了「同名那件」却已没有这件、或人选的码不在了 → 整单停 SERVICE_ITEM_NOT_FOUND，
    不按票面品名新建服务品、什么都不写；选了已有的按码写（非库存品照旧写票面品名，12-19）；选了新建照旧建。"""
    def stmas_count():
        return len(_rows(book, "STMAS"))

    before = stmas_count()
    for line in ({**_service(), "name": "ค่าติดตั้งระบบ", "item_choice": "name"},
                 {**_service(), "item_choice": "code", "code": "GONE"}):
        res = _sell(book, _sale([line], payload_version=26))
        assert not res.ok and res.error_code == "SERVICE_ITEM_NOT_FOUND", res.error
        assert stmas_count() == before
    res = _sell(book, _sale([{**_service(), "name": "ค่าติดตั้ง แอร์ 2 เครื่อง", "item_choice": "code", "code": "SRV01"}],
                            payload_version=26))
    assert res.ok, res.error
    assert [(r["STKCOD"].strip(), r["STKDES"].strip()) for r in _rows(book, "STCRD", DOCNUM=res.docnum)] == [("SRV01", "ค่าติดตั้ง แอร์ 2 เครื่อง")]
    assert stmas_count() == before
    res = _sell(book, _sale([{**_service(), "name": "ค่าบริการพิเศษ", "item_choice": "new"}], payload_version=26))
    assert res.ok, res.error
    assert stmas_count() == before + 1


def test_the_same_name_item_with_another_vat_code_is_made_as_before():
    """开了「按商品记增值税」：「同名那件」还在、只是税码与这一行不同 → 不停单，照旧 ``resolve_line`` 建一件对应税码的（服务端判同名不看税码）；
    同名的一件都没有才停 SERVICE_ITEM_NOT_FOUND。"""
    from unittest import mock

    from companion import dbf_detail, product_master

    line = {"item_choice": "name", "name": "ค่าขนส่ง"}

    def found(_dir, _name, *, exempt=None, rec=None):
        return "SRV01" if exempt is None else None

    with mock.patch.object(product_master, "find_item_code", found):
        assert dbf_detail.chosen_service_item("unused", line, "non_stock_item", "ค่าขนส่ง", exempt=True) is None
    with mock.patch.object(product_master, "find_item_code", lambda *_a, **_k: None):
        try:
            dbf_detail.chosen_service_item("unused", line, "non_stock_item", "ค่าขนส่ง", exempt=True)
        except product_master.ServiceItemMissing:
            pass
        else:
            raise AssertionError("expected ServiceItemMissing")
