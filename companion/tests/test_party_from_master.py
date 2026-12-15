# -*- coding: utf-8 -*-
"""对方信息以主档为准（12-15 用户定：「能匹配上，就用主档里匹配上的」）：对方档定下之后，税表的称谓 / 名称 / 税号、凭证摘要里的
对方名都取这一档主档当下的值（``master_create.party_face``）；主档税号为空写票面的；现金客户照旧写票面；票面与那一档税号都有效
又不同时不按名称配（另一家）；称谓表按真账分布补齐。"""
from __future__ import annotations

import account_rules_fixture as F
import test_dbf_writer as P
import test_dbf_writer_sales as SL
from companion import dbf_sales as WS, dbf_writer as W, master_create as M

datat = P.datat

T_OLD = "0105550000015"       # 主档上的（有效）
T_OTHER = "0105559999996"     # 另一家（有效）
T_PRINTED = "0105551234567"   # 票面（有效）


def _sale(d, customer, **over):
    return WS.write_sale(SL._sale(customer=customer, **over), d, allowed_sets=("DATAT",), selected_dir=str(d),
                         make_backup=False)


def _one(d, table, **match):
    rows = SL._rows(d, table, **match)
    assert len(rows) == 1, (table, match, len(rows))
    return rows[0]


def _s(v):
    return (v or "").strip()


def test_a_sale_by_code_writes_the_master_not_the_printed_name(datat):
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "บริษัท", "CUSNAM": "ทดสอบเก่า\xa0คอร์ปอเรชั่น\xa0จำกัด",
                              "TAXID": T_OLD, "ORGNUM": 0}])
    res = _sale(datat, {"code": "C001", "name": "บริษัท ชื่อใหม่ทดสอบ (ไทยแลนด์) จำกัด", "tax_id": T_OLD,
                        "prename": "บริษัท", "customer_new": False})
    assert res.ok, res.error
    vat = _one(datat, "ISVAT", DOCNUM=res.docnum)
    assert (_s(vat.PRENAM), _s(vat.DESCRP), _s(vat.TAXID)) == ("บริษัท", "ทดสอบเก่า\xa0คอร์ปอเรชั่น\xa0จำกัด", T_OLD)
    assert _s(_one(datat, "GLJNL", VOUCHER=res.docnum).DESCRP) == "ขายเชื่อให้ บริษัท\xa0ทดสอบเก่า\xa0คอร์ปอเรชั่น\xa0จำกัด"[:50]
    assert res.verify["state"] == "ok", res.verify


def test_a_misread_name_does_not_reach_the_tax_record(datat):
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "บริษัท", "CUSNAM": "ช้าง ทดสอบ ทวี จำกัด", "TAXID": T_OLD}])
    res = _sale(datat, {"code": "C001", "name": "บริษัท ข้าง ทดสอบ ทวี จำกัด", "tax_id": T_OLD, "prename": "บริษัท"})
    assert res.ok, res.error
    vat = _one(datat, "ISVAT", DOCNUM=res.docnum)
    assert _s(vat.DESCRP) == "ช้าง ทดสอบ ทวี จำกัด"
    assert not _s(vat.DESCRP).startswith(_s(vat.PRENAM))  # 称谓不再既在 PRENAM 又在名称里


def test_a_master_without_a_tax_id_keeps_the_printed_one(datat):
    """有意与原生不同的一处：主档税号空时原生会把空带进税表，我们写票面的（税报告不缺税号）。"""
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "", "CUSNAM": "ร้านทดสอบ", "TAXID": ""}])
    res = _sale(datat, {"code": "C001", "name": "ร้านทดสอบ", "tax_id": T_PRINTED, "prename": ""})
    assert res.ok, res.error
    assert _s(_one(datat, "ISVAT", DOCNUM=res.docnum).TAXID) == T_PRINTED
    assert res.verify["state"] == "ok", res.verify


def test_a_master_with_another_tax_id_still_wins_once_the_code_is_settled(datat):
    """码已定（记住的 / 人选的）：税号也以主档为准，读回按同一个判定核，不报不符。"""
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "บริษัท", "CUSNAM": "ทดสอบ จำกัด", "TAXID": T_OLD}])
    res = _sale(datat, {"code": "C001", "name": "บริษัท ทดสอบ จำกัด", "tax_id": T_PRINTED, "prename": "บริษัท"})
    assert res.ok, res.error
    assert _s(_one(datat, "ISVAT", DOCNUM=res.docnum).TAXID) == T_OLD
    assert "vat_tax_id" not in res.verify["fields"]


def test_the_cash_customer_keeps_the_printed_buyer(datat):
    """现金客户：原生税表记这张票的买方本人，不是通用的现金档名。"""
    F.seed(datat, "ARMAS", [{"CUSCOD": "เงินสด", "PRENAM": "", "CUSNAM": "เงินสด", "TAXID": ""}])
    res = _sale(datat, {"code": "เงินสด", "name": "นาย ทดสอบ ใจดี", "tax_id": T_PRINTED, "prename": "นาย"})
    assert res.ok, res.error
    vat = _one(datat, "ISVAT", DOCNUM=res.docnum)
    assert (_s(vat.DESCRP), _s(vat.TAXID)) == ("นาย ทดสอบ ใจดี", T_PRINTED)


def test_a_customer_created_in_this_write_is_read_back_from_its_new_row(datat):
    # 服务端只认老的那份称谓表，「บมจ.」不给 prename；桌面版拆掉后自己填进 PRENAM（``_prename_for``，新旧版本并存不丢字）
    res = _sale(datat, {"code": "", "name": "บมจ.เอบีซี ฟู้ดส์", "tax_id": T_PRINTED, "prename": "",
                        "customer_new": True})
    assert res.ok, res.error
    master = _one(datat, "ARMAS", CUSCOD=res.party_code)
    assert (_s(master.PRENAM), _s(master.CUSNAM)) == ("บมจ.", "เอบีซี ฟู้ดส์")
    vat = _one(datat, "ISVAT", DOCNUM=res.docnum)
    assert (_s(vat.PRENAM), _s(vat.DESCRP), _s(vat.TAXID)) == ("บมจ.", "เอบีซี ฟู้ดส์", T_PRINTED)


def test_a_purchase_by_code_writes_the_supplier_master(datat):
    F.seed(datat, "APMAS", [{"SUPCOD": "S001", "PRENAM": "หจก.", "SUPNAM": "ปตท ทดสอบ", "TAXID": "0107544000108", "ORGNUM": 0}])
    res = W.write_purchase(P._payload(), datat, allowed_sets=("DATAT",), selected_dir=str(datat), make_backup=False)
    assert res.ok, res.error
    vat = _one(datat, "ISVAT", DOCNUM=res.docnum)
    assert (_s(vat.PRENAM), _s(vat.DESCRP), _s(vat.TAXID)) == ("หจก.", "ปตท ทดสอบ", "0107544000108")
    assert _s(_one(datat, "GLJNL", VOUCHER=res.docnum).DESCRP).endswith("หจก.\xa0ปตท ทดสอบ")
    assert res.verify["state"] == "ok", res.verify


def test_the_master_is_read_at_write_time(datat):
    """主档改名后写的单立刻用新名称；之前写的不变（同原生）。"""
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "บริษัท", "CUSNAM": "ชื่อเก่า จำกัด", "TAXID": T_OLD}])
    first = _sale(datat, {"code": "C001", "name": "x", "tax_id": T_OLD, "prename": ""}, ref_no="A-1")
    from test_write_verify import _set
    _set(datat, "ARMAS", "CUSNAM", "ชื่อใหม่ จำกัด", CUSCOD="C001")
    second = _sale(datat, {"code": "C001", "name": "x", "tax_id": T_OLD, "prename": ""}, ref_no="A-2")
    assert first.ok and second.ok
    assert _s(_one(datat, "ISVAT", DOCNUM=first.docnum).DESCRP) == "ชื่อเก่า จำกัด"
    assert _s(_one(datat, "ISVAT", DOCNUM=second.docnum).DESCRP) == "ชื่อใหม่ จำกัด"


# ── 配档收紧：票面与那一档税号都有效又不同时，不按名称配 ─────────────────────


def test_the_same_name_with_another_valid_tax_id_is_not_matched_by_name(datat):
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "บริษัท", "CUSNAM": "ทดสอบ จำกัด", "TAXID": T_OTHER}])
    assert M.find_customer_code(datat, T_PRINTED, "บริษัท ทดสอบ จำกัด") is None
    # 写单时落进现有的「疑似重复转人工」（不静默配上别家，也不静默建重复档）
    res = _sale(datat, {"code": "", "name": "บริษัท ทดสอบ จำกัด", "tax_id": T_PRINTED, "prename": "บริษัท",
                        "customer_new": True})
    assert not res.ok and res.error_code == WS.ERR_CUSTOMER_DUP


def test_the_same_name_is_still_matched_when_either_tax_id_is_missing_or_invalid(datat):
    F.seed(datat, "ARMAS", [{"CUSCOD": "C001", "PRENAM": "", "CUSNAM": "ทดสอบ จำกัด", "TAXID": ""},
                            {"CUSCOD": "C002", "PRENAM": "", "CUSNAM": "อีกราย จำกัด", "TAXID": T_OTHER}])
    assert M.find_customer_code(datat, T_PRINTED, "ทดสอบ จำกัด") == "C001"          # 主档没有税号
    assert M.find_customer_code(datat, "0105559999990", "อีกราย จำกัด") == "C002"   # 票面税号校验位不对


# ── 称谓 ──────────────────────────────────────────────────────────────


def test_prenames_follow_the_real_ledgers():
    assert M._strip_prename("บมจ.เอบีซี ซูเปอร์มาร์เก็ต") == "เอบีซี ซูเปอร์มาร์เก็ต"
    assert M._strip_prename("บจก. ทดสอบ") == "ทดสอบ"
    assert M._strip_prename("ห.จ.ก.ทดสอบ") == "ทดสอบ"
    assert M._strip_prename("นางสาว สมหญิง") == "สมหญิง"
    assert M._strip_prename("นาง สมศรี") == "สมศรี"
    assert M._strip_prename("คุณ สมชาย") == "สมชาย"
    # 个人称谓后面不跟空白的不拆（地名 / 人名本身）
    assert M._strip_prename("นางรองค้าไม้") == "นางรองค้าไม้"
    assert M._strip_prename("คุณากร") == "คุณากร"


def test_a_master_that_keeps_its_prename_in_the_name_is_still_matched_by_name(datat):
    """会计建的档常把称谓留在名称里（PRENAM 空、CUSNAM「คุณ …」）：称谓表补齐后两边都去掉称谓再比，以前配得上的照样配上（code review 12-15）。"""
    F.seed(datat, "ARMAS", [{"CUSCOD": "C009", "PRENAM": "", "CUSNAM": "คุณ สมชาย ทดสอบ", "TAXID": ""},
                            {"CUSCOD": "C010", "PRENAM": "", "CUSNAM": "บจก. ทดสอบหนึ่ง", "TAXID": ""}])
    assert M.find_customer_code(datat, "", "คุณ สมชาย ทดสอบ") == "C009"
    assert M.find_customer_code(datat, "", "บจก. ทดสอบหนึ่ง") == "C010"


def test_a_pos_day_summary_keeps_what_the_payload_says():
    """收银日汇总照旧用载荷（原生 POS 税表行没实录过，code review 12-15）：写入层在 ``entry.is_pos`` 时不取主档。"""
    import inspect
    source = inspect.getsource(WS._write_all)
    assert "face = None if entry.is_pos else master_create.party_face(" in source

