# -*- coding: utf-8 -*-
"""服务品销项税口径（ARTRN.SRV_VATTYP）：客户档读回带这家在本账套赊销单上的口径串（11-12 晚，引导式第 1 期要用；做法同供应商的 srv）。

只算 Express 人录的赊销单（RECTYP 3、价格类型 1 / 2、没作废、不是 CC 写的）；口径串 = 出现过的 1 / 2 并集，"0" = 没有历史。
62 套统计（S 盘副本 1045 套）：IV 为 '1' 251 万行 / 770 套、'2' 120 行 / 20 套，自定前缀的销项单 '2' 1.7 万行 / 117 套。"""

from __future__ import annotations

import dbf
import pytest

import _synth_account
from companion import catalog_probe, service_vat
from companion import dbf_schema as S


@pytest.fixture
def acct(tmp_path):
    service_vat._cache.clear()
    return _synth_account.build(tmp_path / "70EXP" / "test")


def _sales(acct, *rows):
    """ARTRN 里放几张人录的单：(客户, 口径[, RECTYP, FLGVAT, 录入人, 状态])。"""
    t = dbf.Table(str(acct / "ARTRN.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for index, row in enumerate(rows):
            cuscod, srv, rectyp, flgvat, userid, stat = (*row, "3", "2", "ACC", "N")[:6] if len(row) == 2 else row
            t.append({"RECTYP": rectyp, "DOCNUM": f"IV000{index:04d}", "CUSCOD": cuscod, "FLGVAT": flgvat,
                      "SRV_VATTYP": srv, "USERID": userid, "DOCSTAT": stat})
    finally:
        t.close()


def _customers(acct, *codes):
    t = dbf.Table(str(acct / "ARMAS.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for code in codes:
            t.append({"CUSCOD": code, "CUSNAM": f"ลูกค้า {code}"})
    finally:
        t.close()


def test_each_customer_carries_the_basis_its_credit_sales_used(acct):
    _sales(acct, ("C1", "2"), ("C1", "2"), ("C2", "1"), ("C3", "1"), ("C3", "2"),
           ("C4", "2", "1", "2", "ACC", "N"),  # 现销（RECTYP 1）不算
           ("C5", "2", "3", "2", "ACC", "C"),  # 作废的不算
           ("C6", "2", "3", "2", S.PEARNLY_USERID, "N"))  # CC 写的不算
    known, read = service_vat.customer_report(acct)
    assert read and known == {"C1": "2", "C2": "1", "C3": "12"}
    _customers(acct, "C1", "C2", "C7")
    probed = {row["code"]: row["srv"] for row in catalog_probe.probe_customers(acct)}
    assert probed == {"C1": "2", "C2": "1", "C7": service_vat.NO_HISTORY}


def test_purchases_and_sales_histories_do_not_mix(acct):
    _sales(acct, ("S001", "2"))
    assert service_vat.history(acct) == {}  # 进项历史只读 APTRN
    assert service_vat.customer_report(acct)[0] == {"S001": "2"}


def test_each_customer_carries_how_many_cash_sales_people_booked_on_it(acct):
    """12-28 D-199：散客记到哪个客户档，服务端按这本账套的现销单张数推荐。赊销、作废的、CC 写的不算；两处上报带同一个数。"""
    from companion import express_masters

    _customers(acct, "C1", "C2", "C7")
    _sales(acct, ("C1", "1", "1", "2", "ACC", "N"), ("C1", "-", "1", "0", "ACC", "N"), ("C2", "1"),
           ("C2", "1", "1", "2", "ACC", "C"), ("C2", "1", "1", "2", S.PEARNLY_USERID, "N"))
    assert service_vat.cash_sales(acct) == {"C1": 2, service_vat.CC_SOLD: 2}  # CC 写的一张、作废的一张
    assert {row["code"]: row["cash"] for row in catalog_probe.probe_customers(acct)} == {"C1": "2", "C2": "0", "C7": "0"}
    rows = express_masters._service_vat_customers([{"code": "C1"}, {"code": "C2"}], acct)
    assert [row["cash"] for row in rows] == ["2", "0"]
    _sales(acct, ("C7", "1", "1", "2", "ACC", "N"))  # 新录的只读新增那几行，张数接着加
    assert service_vat.cash_sales(acct) == {"C1": 2, "C7": 1, service_vat.CC_SOLD: 2}
    assert service_vat.customer_report(acct)[0] == {"C2": "1"}  # 口径串不受影响


def test_cash_sales_that_could_not_be_read_whole_are_not_reported_as_none(acct, monkeypatch):
    _customers(acct, "C1")
    _sales(acct, ("C1", "1", "1", "2", "ACC", "N"), ("C1", "1", "1", "2", "ACC", "N"))
    whole = service_vat.blocks
    monkeypatch.setattr(service_vat, "blocks", lambda f, start, count, hlen, rlen: whole(f, start, min(count, start + 1), hlen, rlen))
    assert service_vat.cash_sales(acct) is None  # 网络盘短读：少一截不报
    monkeypatch.undo()
    assert service_vat.cash_sales(acct) == {"C1": 2}  # 下次接着读，不重复数
    service_vat._cache.clear()
    (acct / "ARTRN.DBF").rename(acct / "ARTRN.OLD")
    assert service_vat.cash_sales(acct) is None


@pytest.mark.parametrize("sale", [("", "1", "1", "2", "ACC", "N"), ("GONE", "1", "1", "2", "ACC", "N"), ("C1", "1", "1", "2", S.PEARNLY_USERID, "N"), ("C1", "1", "1", "2", "ACC", "C")])
def test_cash_sales_that_belong_to_no_customer_or_were_written_by_cc_are_not_reported_as_none(acct, sale):
    """独立审查 12-28：客户码空着的、客户档删了的、只有 CC 写的、作废了的现销，原来各家都报 0，服务端当成从来没有现销、自动建「เงินสด」。"""
    _customers(acct, "C1", "C2")
    _sales(acct, sale)
    assert all("cash" not in row for row in catalog_probe.probe_customers(acct))
    _sales(acct, ("C2", "1", "1", "2", "ACC", "N"))  # 有一家对得上就照报：反正不会是全 0
    assert {row["code"]: row["cash"] for row in catalog_probe.probe_customers(acct)} == {"C1": "0", "C2": "1"}


def test_a_customer_without_a_code_does_not_count_as_matched(acct):
    _customers(acct, "C1")
    _sales(acct, ("", "1", "1", "2", "ACC", "N"))
    assert service_vat.cash_column(acct, ["", "C1"]) == {}
