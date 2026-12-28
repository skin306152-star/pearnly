# -*- coding: utf-8 -*-
"""收款单 RE（รับชำระหนี้）写进 Express（载荷 20，dbf_receipt；评估 docs/work/2026-11-11-collection-receipt-assessment.md）。合成账套。

逐字段对照 NLTTEST 原生 RE（1.0.1.94）：单头 ARTRN（RECTYP 9、DOCSTAT M、IVCAMT = NETAMT、CSHRCV、CHQRCV = CHQPAS、BILNUM ~、SRV_VATTYP -、
ORGNUM 同第一张发票）、ARRCPIT（RECTYP 3）、ARRCPCQ（前缀 + 单号截 12 字）、被收发票（RCVAMT / REMAMT / CMPLAPP / CMPLDAT）、凭证
（JNLTYP 02、摘要按单据簿 JNLEXP、SEQIT 2 借现金 / 各方式、SEQIT 6 贷应收）、ISRUN 下一个号、ARBAL RE 桶、ARMAS.BALANCE。覆盖：纯现金、单一转账、
现金 + 转账、带折扣（DC 行）、部分收款两张发票、余额不够整单不写（已被收清）、发票不在 / 别的客户、幂等重放回原号、类型无科目 / 冲突 / 不在、
现金科目缺失、借贷平、读回不符与中途失败都整单回滚、单号跳过已用的、载荷校验与旧版拒收、worker 按方向分流。
"""

from __future__ import annotations

import datetime as dt
import hashlib
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import dbf
import pytest

import _synth_account
from account_rules_fixture import isinfo, seed
from companion import dbf_receipt as R
from companion import dbf_schema as S
from companion import shared_write as SW
from companion import fiscal_period, payload_contract, payment_methods

CASH, BBL_SA, BBL_CA, DISCOUNT, AR, FEE = "1111-00", "1113-01", "1112-01", "4100-04", "1130-01", "5390-01"
CUSTOMER = "2100883"
DAY = dt.date(2026, 11, 10)
NLT_JNLEXP = "'รับชำระหนี้   ' + (ARMAS->PRENAM - '\xa0' - ARMAS->CUSNAM)"


def _rows(acct: Path, name: str, **match):
    table = dbf.Table(str(acct / f"{name}.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_ONLY)
    try:
        return [{field: row[field] for field in table.field_names} for row in S.live_rows(table)
                if all(str(row[k] or "").strip() == v for k, v in match.items())]
    finally:
        table.close()


def _state(folder: Path):
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in sorted(folder.iterdir())
            if path.is_file() and path.suffix.upper() == ".DBF"}


def _glacc(acct, *accounts):
    seed(acct, "GLACC", [{"ACCNUM": num, "ACCNAM": num, "ACCTYP": "0", "USEDEP": "Y"} for num in accounts])


@pytest.fixture
def acct(tmp_path):
    acct = _synth_account.build(tmp_path / "69EXP" / "NLTTEST")
    isinfo(acct, ACCNUM00=CASH, ACCNUM02=AR)
    _glacc(acct, CASH, BBL_SA, BBL_CA, DISCOUNT, AR, FEE)
    seed(acct, "ISRUN", [
        {"DOCTYP": "RE", "DOCCOD": "", "PREFIX": "RE", "DOCNUM": "2403080", "DEPCOD": "CPI", "JNLTYP": "02",
         "JNLEXP": NLT_JNLEXP, "POSDES": "รับชำระหนี้"},
        {"DOCTYP": "ZR", "DOCCOD": "02", "PREFIX": "CH", "ACCNUM01": CASH, "POSDES": "รับเงินสด"},
        {"DOCTYP": "ZR", "DOCCOD": "05", "PREFIX": "BB", "ACCNUM01": BBL_SA, "POSDES": "เงินโอนเข้าบัญชี BBL/ออมทรัพย์"},
        {"DOCTYP": "ZR", "DOCCOD": "12", "PREFIX": "TB", "SHORTNAM": "B1", "POSDES": "เงินโอนเข้าบัญชี BBL/กระแส"},
        {"DOCTYP": "ZR", "DOCCOD": "09", "PREFIX": "DC", "ACCNUM01": DISCOUNT, "POSDES": "ส่วนลดเงินสด"},
        {"DOCTYP": "ZR", "DOCCOD": "04", "PREFIX": "TF", "ACCNUM01": FEE, "POSDES": "ค่าธรรมเนียมการโอน"},
        {"DOCTYP": "ZR", "DOCCOD": "40", "PREFIX": "NA", "POSDES": "ไม่มีบัญชี"},              # 两处都没有科目
        {"DOCTYP": "ZR", "DOCCOD": "22", "PREFIX": "SA", "ACCNUM01": "2132-03", "POSDES": "หัก 3%"},
        {"DOCTYP": "ZR", "DOCCOD": "22", "PREFIX": "22", "ACCNUM01": "2136-02", "POSDES": "Credit Card"},  # DOCCOD 重复
        {"DOCTYP": "ZR", "DOCCOD": "41", "PREFIX": "XX", "ACCNUM01": "2136-02", "POSDES": "conflict 1"},
        {"DOCTYP": "ZR", "DOCCOD": "42", "PREFIX": "XX", "ACCNUM01": "2132-03", "POSDES": "conflict 2"},  # 同前缀科目不同
        {"DOCTYP": "ZR", "DOCCOD": "01", "PREFIX": "QR", "ACCNUM01": "1130-40", "POSDES": "เช็ครับ"},
        {"DOCTYP": "ZR", "DOCCOD": "01", "PREFIX": "QR", "ACCNUM01": "1130-40", "POSDES": "เช็ครับ"},  # 重复两行内容相同
        {"DOCTYP": "IV", "PREFIX": "IV", "DOCNUM": "0000100", "JNLTYP": "03"},
    ])
    seed(acct, "BKMAS", [{"BNKACC": "B1", "BNKNAM": "ธ.กรุงเทพ/กระแสรายวัน", "ACCNUM": BBL_CA}])
    seed(acct, "ARMAS", [
        {"CUSCOD": CUSTOMER, "PRENAM": "", "CUSNAM": "ร้านส.เจริญสินพานิช", "ACCNUM": AR, "BALANCE": 30000.0},
        {"CUSCOD": "C2", "PRENAM": "บริษัท", "CUSNAM": "ซี.พี.ฟู้ดสโตร์\xa0จำกัด", "ACCNUM": AR, "BALANCE": 500.0},
    ])
    seed(acct, "ARTRN", [
        _invoice("IVP42400239", 9972.0),
        _invoice("IVP42400240", 185347.0, received=155351.0),
        _invoice("IVP42400241", 1000.0, orgnum=0),
        _invoice("IVPB2400376", 10002.24),
        _invoice("IVC2000001", 500.0, customer="C2"),
        _invoice("IVPAID", 300.0, received=300.0),
    ])
    seed(acct, "ARBAL", [{"CUSCOD": CUSTOMER, "IV8": 100.0}])
    return acct


def _invoice(docnum, net, *, received=0.0, customer=CUSTOMER, orgnum=1):
    remaining = round(net - received, 2)
    return {"RECTYP": "3", "DOCNUM": docnum, "DOCDAT": dt.date(2026, 8, 22), "CUSCOD": customer, "SLMCOD": "NLTP4",
            "DEPCOD": "CPI", "NETAMT": net, "RCVAMT": received, "REMAMT": remaining, "DOCSTAT": "N", "ORGNUM": orgnum,
            "CMPLAPP": "Y" if remaining == 0 else "N", "CMPLDAT": dt.date(2026, 8, 30) if remaining == 0 else None}


def _payload(invoices=(("IVP42400239", "9972.00"),), cash="0.00", methods=(("BB", "9972.00"),), **over):
    payload = {"direction": "receipt", "payload_version": 20, "account_set": "NLTTEST", "ref_no": "ERC-0001",
               "company": {"tax_id": "0105555000001", "branch": "00000"}, "doc_date": DAY.isoformat(),
               "customer": CUSTOMER, "salesman": "", "department": "",
               "invoices": [{"docnum": d, "amount": a} for d, a in invoices], "cash": cash,
               "methods": [{"code": "", "prefix": p, "amount": a} for p, a in methods], "user": "somchai"}
    payload.update(over)
    return payload


def _write(acct, payload, **kw):
    return R.write_receipt(payload, acct, allowed_sets=("NLTTEST",), selected_dir=str(acct), **kw)


def _journal(acct, voucher):
    return [(row["SEQIT"], row["ACCNUM"].strip(), row["TRNTYP"].strip(), Decimal(str(row["AMOUNT"])), row["DEPCOD"].strip())
            for row in _rows(acct, "GLJNLIT", VOUCHER=voucher)]


def _head(acct, docnum):
    rows = _rows(acct, "ARTRN", DOCNUM=docnum, RECTYP="9")
    assert len(rows) == 1
    return rows[0]


def _inv(acct, docnum):
    return _rows(acct, "ARTRN", DOCNUM=docnum, RECTYP="3")[0]


def _re_bucket(acct, customer=CUSTOMER):
    field = fiscal_period.resolve_month_field(acct, DAY, "RE")[0]
    return _rows(acct, "ARBAL", CUSCOD=customer)[0][field]


def _balance(acct, customer=CUSTOMER):
    return _rows(acct, "ARMAS", CUSCOD=customer)[0]["BALANCE"]


# ── 五种原生场景 ──


def test_single_transfer_writes_like_native_re2403079(acct):
    res = _write(acct, _payload())
    assert res.ok, res.error
    assert res.docnum == "RE2403080" and not res.skipped
    head = _head(acct, "RE2403080")
    assert {k: (v.strip() if isinstance(v, str) else v) for k, v in head.items() if k in (
        "RECTYP", "DOCDAT", "DEPCOD", "SLMCOD", "CUSCOD", "YOUREF", "DUEDAT", "BILNUM", "CMPLAPP", "CMPLDAT", "DOCSTAT",
        "SRV_VATTYP", "ORGNUM", "USERID")} == {
        "RECTYP": "9", "DOCDAT": DAY, "DEPCOD": "CPI", "SLMCOD": "NLTP4", "CUSCOD": CUSTOMER, "YOUREF": "ERC-0001",
        "DUEDAT": DAY, "BILNUM": "~", "CMPLAPP": "Y", "CMPLDAT": DAY, "DOCSTAT": "M", "SRV_VATTYP": "-", "ORGNUM": 1,
        "USERID": "somchai"}
    assert (head["NETAMT"], head["IVCAMT"], head["CSHRCV"], head["CHQRCV"], head["CHQPAS"], head["INTRCV"]) == \
        (9972.0, 9972.0, 0.0, 9972.0, 9972.0, 0.0)
    assert [(r["DOCNUM"].strip(), r["RECTYP"], r["RCVAMT"], r["VATAMT"]) for r in _rows(acct, "ARRCPIT", RCPNUM="RE2403080")] \
        == [("IVP42400239", "3", 9972.0, 0.0)]
    assert [(r["CHQNUM"].strip(), r["RCVAMT"]) for r in _rows(acct, "ARRCPCQ", RCPNUM="RE2403080")] == [("BBRE2403080", 9972.0)]
    inv = _inv(acct, "IVP42400239")
    assert (inv["RCVAMT"], inv["REMAMT"], inv["CMPLAPP"], inv["CMPLDAT"]) == (9972.0, 0.0, "Y", DAY)
    assert _journal(acct, "RE2403080") == [(" 2", BBL_SA, "0", Decimal("9972.0"), "CPI"),
                                           (" 6", AR, "1", Decimal("9972.0"), "CPI")]
    gl = _rows(acct, "GLJNL", VOUCHER="RE2403080")
    assert [(r["JNLTYP"], r["DESCRP"].rstrip(), r["TRNSTAT"], r["DOCSTAT"]) for r in gl] == \
        [("02", "รับชำระหนี้   \xa0ร้านส.เจริญสินพานิช", "P", "N")]
    assert _rows(acct, "ISRUN", DOCTYP="RE")[0]["DOCNUM"].strip() == "2403081"
    assert _re_bucket(acct) == 9972.0
    assert _balance(acct) == 30000.0 - 9972.0
    assert res.receipt == {"docnum": "RE2403080", "invoices": [{"docnum": "IVP42400239", "remaining_after": "0.00"}]}


def test_pure_cash_goes_to_the_header_only_and_debits_the_book_cash_account(acct):
    res = _write(acct, _payload(cash="9972.00", methods=()))
    assert res.ok, res.error
    head = _head(acct, res.docnum)
    assert (head["CSHRCV"], head["CHQRCV"], head["CHQPAS"], head["IVCAMT"]) == (9972.0, 0.0, 0.0, 9972.0)
    assert _rows(acct, "ARRCPCQ", RCPNUM=res.docnum) == []
    assert _journal(acct, res.docnum) == [(" 2", CASH, "0", Decimal("9972.0"), "CPI"), (" 6", AR, "1", Decimal("9972.0"), "CPI")]


def test_cash_plus_transfer(acct):
    res = _write(acct, _payload(cash="972.00", methods=(("BB", "9000.00"),)))
    assert res.ok, res.error
    head = _head(acct, res.docnum)
    assert (head["CSHRCV"], head["CHQRCV"], head["CHQPAS"], head["IVCAMT"], head["NETAMT"]) == (972.0, 9000.0, 9000.0, 9972.0, 9972.0)
    assert _journal(acct, res.docnum) == [(" 2", CASH, "0", Decimal("972.0"), "CPI"), (" 2", BBL_SA, "0", Decimal("9000.0"), "CPI"),
                                          (" 6", AR, "1", Decimal("9972.0"), "CPI")]


def test_discount_is_a_dc_line_and_a_type_without_its_own_account_uses_the_bank(acct):
    """原生 RE2402778：TB 10002 + DC 0.24。TB 自己的科目栏空，经 SHORTNAM B1 → BKMAS → 1112-01；DISCAMT 不写。"""
    res = _write(acct, _payload(invoices=(("IVPB2400376", "10002.24"),), methods=(("TB", "10002.00"), ("DC", "0.24"))))
    assert res.ok, res.error
    head = _head(acct, res.docnum)
    assert (head["CHQRCV"], head["CHQPAS"], head["IVCAMT"], head["CSHRCV"]) == (10002.24, 10002.24, 10002.24, 0.0)
    assert [(r["CHQNUM"].strip(), r["RCVAMT"]) for r in _rows(acct, "ARRCPCQ", RCPNUM=res.docnum)] == \
        [("TBRE2403080", 10002.0), ("DCRE2403080", 0.24)]
    assert _journal(acct, res.docnum) == [(" 2", BBL_CA, "0", Decimal("10002.0"), "CPI"),
                                          (" 2", DISCOUNT, "0", Decimal("0.24"), "CPI"),
                                          (" 6", AR, "1", Decimal("10002.24"), "CPI")]
    assert _re_bucket(acct) == 10002.24 and _balance(acct) == pytest.approx(30000.0 - 10002.24)


def test_partial_payment_on_two_invoices(acct):
    """原生 RE2401367.1：部分收款发票 RCVAMT += 本次、REMAMT -= 本次、CMPLAPP 仍 N、CMPLDAT 空；另一张收清标完成。"""
    res = _write(acct, _payload(invoices=(("IVP42400240", "2001.00"), ("IVP42400241", "1000.00")), cash="3001.00",
                                methods=()))
    assert res.ok, res.error
    part = _inv(acct, "IVP42400240")
    assert (part["RCVAMT"], part["REMAMT"], part["CMPLAPP"], part["CMPLDAT"]) == (157352.0, 27995.0, "N", None)
    full = _inv(acct, "IVP42400241")
    assert (full["RCVAMT"], full["REMAMT"], full["CMPLAPP"], full["CMPLDAT"]) == (1000.0, 0.0, "Y", DAY)
    assert sorted((r["DOCNUM"].strip(), r["RCVAMT"]) for r in _rows(acct, "ARRCPIT", RCPNUM=res.docnum)) == \
        [("IVP42400240", 2001.0), ("IVP42400241", 1000.0)]
    assert _head(acct, res.docnum)["IVCAMT"] == 3001.0
    assert res.receipt["invoices"] == [{"docnum": "IVP42400240", "remaining_after": "27995.00"},
                                       {"docnum": "IVP42400241", "remaining_after": "0.00"}]


def test_journal_text_follows_the_book_expression_with_a_prename(acct):
    seed(acct, "ARTRN", [_invoice("IVC2000002", 100.0, customer="C2")])
    res = _write(acct, _payload(customer="C2", invoices=(("IVC2000002", "100.00"),), cash="100.00", methods=()))
    assert res.ok, res.error
    assert _rows(acct, "GLJNL", VOUCHER=res.docnum)[0]["DESCRP"].rstrip() == "รับชำระหนี้   บริษัท\xa0ซี.พี.ฟู้ดสโตร์\xa0จำกัด"


# ── 管钱底线：写前重读，不够整单不写 ──


def test_an_invoice_already_collected_stops_the_whole_receipt(acct):
    before = _state(acct)
    res = _write(acct, _payload(invoices=(("IVP42400239", "9972.00"), ("IVPAID", "300.00")), methods=(("BB", "10272.00"),)))
    assert not res.ok and res.error_code == R.ERR_ALREADY_COLLECTED
    assert res.evidence["kind"] == "receipt_invoices"
    assert res.evidence["invoices"] == [
        {"docnum": "IVP42400239", "amount": "9972.00", "remaining": "9972.00", "problem": ""},
        {"docnum": "IVPAID", "amount": "300.00", "remaining": "0.00", "problem": "short"}]
    assert _state(acct) == before  # 一行没写


def test_a_balance_made_smaller_since_the_snapshot_stops_it_and_never_shrinks_the_amount(acct):
    before = _state(acct)
    res = _write(acct, _payload(invoices=(("IVP42400240", "29997.00"),), methods=(("BB", "29997.00"),)))
    assert not res.ok and res.error_code == R.ERR_ALREADY_COLLECTED
    assert res.evidence["invoices"][0]["remaining"] == "29996.00"
    assert _state(acct) == before


@pytest.mark.parametrize("docnum,problem", [("NOPE", "not_found"), ("IVC2000001", "other_customer")])
def test_a_missing_or_other_customers_invoice_is_not_found(acct, docnum, problem):
    before = _state(acct)
    res = _write(acct, _payload(invoices=((docnum, "100.00"),), methods=(("BB", "100.00"),)))
    assert not res.ok and res.error_code == R.ERR_INVOICE_NOT_FOUND
    assert res.evidence["invoices"][0]["problem"] == problem
    assert _state(acct) == before


def test_a_cancelled_invoice_is_not_found(acct):
    seed(acct, "ARTRN", [{**_invoice("IVX", 50.0), "DOCSTAT": "C"}])
    res = _write(acct, _payload(invoices=(("IVX", "50.00"),), methods=(("BB", "50.00"),)))
    assert res.error_code == R.ERR_INVOICE_NOT_FOUND and res.evidence["invoices"][0]["problem"] == "cancelled"


def test_a_cash_basis_vat_invoice_stops_the_whole_receipt(acct):
    """服务品现金制增值税的发票（SRV_VATTYP 2，原生收款要另记税）本批不收（主会话 11-11）：整单不写、转人工，problem cash_basis_vat。"""
    seed(acct, "ARTRN", [{**_invoice("IVSRV", 107.0), "SRV_VATTYP": "2"}])
    before = _state(acct)
    res = _write(acct, _payload(invoices=(("IVP42400239", "9972.00"), ("IVSRV", "107.00")), methods=(("BB", "10079.00"),)))
    assert not res.ok and res.error_code == R.ERR_INVOICE_NOT_FOUND
    assert [row["problem"] for row in res.evidence["invoices"]] == ["", "cash_basis_vat"]
    assert res.evidence["invoices"][1]["remaining"] == "107.00"
    assert _state(acct) == before


def test_replaying_the_same_receipt_returns_the_first_number_and_writes_nothing(acct):
    first = _write(acct, _payload())
    assert first.ok and first.written
    before = _state(acct)
    again = _write(acct, _payload())
    assert again.ok and again.skipped and not again.written and again.docnum == first.docnum
    assert again.receipt == {"docnum": first.docnum, "invoices": [{"docnum": "IVP42400239", "remaining_after": "0.00"}]}
    assert _state(acct) == before


# ── 收款方式与科目 ──


@pytest.mark.parametrize("prefix,problem", [("NA", "missing"), ("XX", "conflict"), ("ZZ", "not_found")])
def test_a_type_without_a_usable_account_is_refused(acct, prefix, problem):
    before = _state(acct)
    res = _write(acct, _payload(methods=((prefix, "9972.00"),)))
    assert not res.ok and res.error_code == R.ERR_RECEIPT_TYPE
    assert res.evidence["problem"] == problem
    assert _state(acct) == before


def test_a_type_whose_account_cannot_be_posted_is_refused(acct):
    res = _write(acct, _payload(methods=(("SA", "9972.00"),)))  # 2132-03 不在科目表
    assert res.error_code == R.ERR_RECEIPT_TYPE and res.evidence["problem"] == "not_postable"


def test_cash_without_a_cash_account_is_refused(acct):
    isinfo(acct, ACCNUM00="", ACCNUM02=AR)
    before = _state(acct)
    res = _write(acct, _payload(cash="9972.00", methods=()))
    assert not res.ok and res.error_code == R.ERR_CASH_ACCOUNT
    assert _state(acct) == before


def test_the_types_are_listed_row_by_row_with_their_issues(acct):
    rows = payment_methods.types(acct)
    by_prefix = {}
    for row in rows:
        by_prefix.setdefault(row["prefix"], []).append(row)
    assert by_prefix["TB"] == [{"code": "12", "prefix": "TB", "name": "เงินโอนเข้าบัญชี BBL/กระแส", "name_en": "", "bank": "B1",
                                "account": BBL_CA, "account_issue": ""}]
    assert [r["account_issue"] for r in by_prefix["XX"]] == ["conflict", "conflict"]
    assert [r["account"] for r in by_prefix["QR"]] == ["1130-40", "1130-40"]  # 重复两行内容相同不算冲突
    assert by_prefix["NA"][0]["account_issue"] == "missing"
    assert [r["code"] for r in rows if r["code"] == "22"] == ["22", "22"]  # DOCCOD 重复照原样给
    assert payment_methods.line_number("CH", "RE2401367.1") == "CHRE2401367."


# ── 单号、借贷平、回滚 ──


def test_a_negative_method_line_is_a_credit_like_native_re2402899(acct):
    """原生 RE2402899：客户转 24087、发票 24086.45，多的 0.55 记「25 รายได้อื่นๆ」-0.55，凭证 SEQIT 2 贷 0.55。"""
    seed(acct, "ISRUN", [{"DOCTYP": "ZR", "DOCCOD": "25", "PREFIX": "25", "ACCNUM01": "4200-06", "POSDES": "รายได้อื่นๆ"}])
    _glacc(acct, "4200-06")
    res = _write(acct, _payload(invoices=(("IVPB2400376", "10002.24"),), methods=(("25", "-0.76"), ("TB", "10003.00"))))
    assert res.ok, res.error
    head = _head(acct, res.docnum)
    assert (head["CHQRCV"], head["CHQPAS"], head["IVCAMT"]) == (10002.24, 10002.24, 10002.24)
    assert [(r["CHQNUM"].strip(), r["RCVAMT"]) for r in _rows(acct, "ARRCPCQ", RCPNUM=res.docnum)] == \
        [("25RE2403080", -0.76), ("TBRE2403080", 10003.0)]
    assert _journal(acct, res.docnum) == [(" 2", BBL_CA, "0", Decimal("10003.0"), "CPI"),
                                          (" 2", "4200-06", "1", Decimal("0.76"), "CPI"),
                                          (" 6", AR, "1", Decimal("10002.24"), "CPI")]


def test_journal_lines_merge_by_account_and_sort_like_native(acct):
    """原生多方式的分录按科目升序（与方式行先后无关），同科目合并：现金框与 CH 行都是 1111-00 记一条。"""
    res = _write(acct, _payload(invoices=(("IVPB2400376", "10002.24"),), cash="2.24",
                                methods=(("TF", "5.00"), ("DC", "0.24"), ("CH", "10.00"), ("TB", "9984.76"))))
    assert res.ok, res.error
    assert _journal(acct, res.docnum) == [(" 2", CASH, "0", Decimal("12.24"), "CPI"),
                                          (" 2", BBL_CA, "0", Decimal("9984.76"), "CPI"),
                                          (" 2", DISCOUNT, "0", Decimal("0.24"), "CPI"),
                                          (" 2", FEE, "0", Decimal("5.0"), "CPI"),
                                          (" 6", AR, "1", Decimal("10002.24"), "CPI")]
    assert [r["CHQNUM"].strip() for r in _rows(acct, "ARRCPCQ", RCPNUM=res.docnum)] == \
        ["TFRE2403080", "DCRE2403080", "CHRE2403080", "TBRE2403080"]  # 方式行照载荷先后


def test_a_number_already_used_is_skipped(acct):
    seed(acct, "ARTRN", [{"RECTYP": "9", "DOCNUM": "RE2403080", "CUSCOD": "C2", "DOCSTAT": "M"}])
    res = _write(acct, _payload())
    assert res.ok and res.docnum == "RE2403081"
    assert _rows(acct, "ISRUN", DOCTYP="RE")[0]["DOCNUM"].strip() == "2403082"


def test_express_using_our_number_while_we_write_undoes_and_the_retry_takes_the_next(acct, monkeypatch):
    """12-04 撞号：取号之后 Express 存了同号的单（它的号存单前就定了）→ 整单撤回、等账套；重写时重新取号，不沿用。"""
    monkeypatch.setattr(SW, "UNIQUE_RECHECK_SECONDS", 0.0)
    real = SW.apply

    def express_saved_right_after(account_dir, ops):
        applied = real(account_dir, ops)
        seed(Path(account_dir), "ARTRN", [{"RECTYP": "9", "DOCNUM": "RE2403080", "CUSCOD": "C2", "DOCSTAT": "M"}])
        return applied

    monkeypatch.setattr(SW, "apply", express_saved_right_after)
    res = _write(acct, _payload())
    assert not res.ok and res.error_code == R.ERR_WAITING_LOCK
    assert [r["CUSCOD"].strip() for r in _rows(acct, "ARTRN", DOCNUM="RE2403080")] == ["C2"]   # 只剩 Express 那张
    monkeypatch.setattr(SW, "apply", real)
    res = _write(acct, _payload())
    assert res.ok and res.docnum == "RE2403081"


def test_the_journal_balances_for_every_combination(acct):
    res = _write(acct, _payload(invoices=(("IVP42400239", "9972.00"), ("IVP42400241", "1000.00")), cash="10.00",
                                methods=(("TB", "10950.00"), ("TF", "5.00"), ("DC", "7.00"))))
    assert res.ok, res.error
    rows = _journal(acct, res.docnum)
    debit = sum(r[3] for r in rows if r[2] == "0")
    credit = sum(r[3] for r in rows if r[2] == "1")
    assert debit == credit == Decimal("10972.00")


# ── 银行流水 BKTRN（方式经 SHORTNAM 指到户头，原生 NLTTEST 2247 / 2247；11-13）──


def _bank(acct, voucher):
    return _rows(acct, "BKTRN", VOUCHER=voucher)


def test_a_type_pointing_to_a_bank_account_also_writes_the_bank_line_like_native_re2400035(acct):
    """原生 RE2400035：TB 16124（SHORTNAM B1）→ BKTRN 一行 bR；DC 只有科目、不经户头 → 不记。"""
    res = _write(acct, _payload(invoices=(("IVPB2400376", "10002.24"),), methods=(("TB", "10002.00"), ("DC", "0.24"))))
    assert res.ok, res.error
    head = _head(acct, res.docnum)
    rows = _bank(acct, res.docnum)
    assert len(rows) == 1
    row = {k: (v.rstrip(" ") if isinstance(v, str) else v) for k, v in rows[0].items()}
    assert row == {
        "BKTRNTYP": "bR", "TRNDAT": DAY, "CHQNUM": "TBRE2403080", "CHQDAT": DAY, "BNKCOD": "", "BRANCH": "",
        "CUSCOD": CUSTOMER, "NAME": "ร้านส.เจริญสินพานิช", "DEPCOD": "CPI", "POSTGL": "", "GETDAT": DAY, "PAYINDAT": None,
        "AMOUNT": 10002.0, "CHARGE": 0.0, "VATAMT": 0.0, "NETAMT": 10002.0, "REMAMT": 0.0, "REMCUT": 0.0, "CMPLAPP": "",
        "CHQSTAT": "19", "BNKACC": "B1", "JNLTRNTYP": "0", "REMARK": "", "REFDOC": "~", "REFNUM": "", "VATDAT": None,
        "VATPRD": None, "VATLATE": "", "VATTYP": "", "VOUCHER": "RE2403080", "USERID": "somchai",
        "CHGDAT": head["CHGDAT"], "AUTHID": "", "APPROVE": None, "TAXID": "", "ORGNUM": None}
    assert row["CHQNUM"] == [r["CHQNUM"].strip() for r in _rows(acct, "ARRCPCQ", RCPNUM=res.docnum)][0]


def test_a_type_with_only_an_account_writes_no_bank_line(acct):
    """BB 自己填了科目 1113-01、没经 SHORTNAM：原生不记银行流水（科目号碰巧与某户头相同也一样）。"""
    seed(acct, "BKMAS", [{"BNKACC": "B1", "BNKNAM": "ธ.กรุงเทพ/กระแสรายวัน", "ACCNUM": BBL_CA},
                         {"BNKACC": "B2", "BNKNAM": "ธ.กรุงเทพ/ออมทรัพย์", "ACCNUM": BBL_SA}])
    res = _write(acct, _payload())
    assert res.ok, res.error
    assert _bank(acct, res.docnum) == []


def test_every_bank_type_gets_its_own_bank_line_and_the_name_joins_the_prename_with_a_no_break_space(acct):
    seed(acct, "ISRUN", [{"DOCTYP": "RE", "PREFIX": "RE", "DOCNUM": "2403080", "DEPCOD": "CPI", "JNLTYP": "02",
                          "JNLEXP": NLT_JNLEXP},
                         {"DOCTYP": "ZR", "DOCCOD": "12", "PREFIX": "TB", "SHORTNAM": "B1", "POSDES": "BBL/CA"},
                         {"DOCTYP": "ZR", "DOCCOD": "13", "PREFIX": "SC", "SHORTNAM": "S2", "POSDES": "SCB/CA"},
                         {"DOCTYP": "ZR", "DOCCOD": "14", "PREFIX": "GH", "SHORTNAM": "Z9", "ACCNUM01": BBL_SA,
                          "POSDES": "points to no bank"}])
    seed(acct, "BKMAS", [{"BNKACC": "B1", "BNKNAM": "BBL", "ACCNUM": BBL_CA}, {"BNKACC": "S2", "BNKNAM": "SCB", "ACCNUM": BBL_SA}])
    res = _write(acct, _payload(invoices=(("IVC2000001", "500.00"),), customer="C2",
                                methods=(("TB", "300.00"), ("SC", "150.00"), ("GH", "50.00"))))
    assert res.ok, res.error
    rows = sorted(_bank(acct, res.docnum), key=lambda r: r["CHQNUM"])
    assert [(r["BNKACC"], r["CHQNUM"].strip(), r["AMOUNT"], r["NETAMT"], r["CUSCOD"].strip()) for r in rows] == \
        [("S2", "SCRE2403080", 150.0, 150.0, "C2"), ("B1", "TBRE2403080", 300.0, 300.0, "C2")]
    assert {r["NAME"].rstrip(" ") for r in rows} == {"บริษัท\xa0ซี.พี.ฟู้ดสโตร์\xa0จำกัด"}


def test_the_bank_name_is_cut_to_fifty_bytes():
    from companion import pos_journal

    assert pos_journal.fit("ก" * 70, R.BANK_NAME_WIDTH) == "ก" * 50


def test_a_bank_type_on_a_book_without_bktrn_writes_nothing(acct):
    (acct / "BKTRN.DBF").unlink()
    before = _state(acct)
    res = _write(acct, _payload(invoices=(("IVPB2400376", "10002.24"),), methods=(("TB", "10002.00"), ("DC", "0.24"))))
    assert not res.ok and res.error_code == R.ERR_BOOK and "BKTRN" in res.error
    assert _state(acct) == before
    assert _write(acct, _payload()).ok  # 没有方式指到户头的照写


def _live(folder: Path):
    """各表还算数的行（软删行不算）：撤回之后应与写前相同（撤回留下的是带删除标记的行与用掉的单号，同 Express 作废）。"""
    out = {}
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.upper() == ".DBF":
            out[path.stem] = _rows(folder, path.stem)
    return out


def test_the_bank_table_is_probed_only_when_written(acct, monkeypatch):
    assert "BKTRN" in R.BACKUP_TABLES and "BKTRN" not in R.WRITE_TABLES   # 允许变化的表带上 BKTRN（只在真写时探）
    seen = []
    monkeypatch.setattr(R.account_lock, "exclusive_tables", lambda _dir, tables: seen.append(tuple(tables)) or [])
    assert _write(acct, _payload()).ok
    assert _write(acct, _payload(ref_no="ERC-0002", invoices=(("IVPB2400376", "10002.24"),),
                                 methods=(("TB", "10002.00"), ("DC", "0.24")))).ok
    assert "BKTRN" not in seen[0] and "BKTRN" in seen[1]
    assert {"ISRUN", "ARTRN", "ARRCPIT", "ARRCPCQ", "GLJNL", "GLJNLIT", "ARBAL", "ARMAS"} <= set(seen[0])


def test_a_bank_line_readback_mismatch_rolls_everything_back(acct):
    before = _live(acct)
    real = R.bank_row

    def wrong(**kw):
        row = real(**kw)
        row["AMOUNT"] = row["AMOUNT"] + 1
        return row

    with mock.patch.object(R, "bank_row", wrong):
        res = _write(acct, _payload(invoices=(("IVPB2400376", "10002.24"),), methods=(("TB", "10002.00"), ("DC", "0.24"))))
    assert not res.ok and res.error_code == "READBACK_VERIFY_FAILED" and "bank lines" in res.error
    assert _live(acct) == before


def test_a_readback_mismatch_rolls_everything_back_and_the_next_one_takes_the_next_number(acct):
    before = _live(acct)
    real = R._gl_line

    def broken(docnum, seqit, docdat, acc, descrp, side, amount, *rest):
        return real(docnum, seqit, docdat, acc, descrp, side, amount + 1, *rest)

    with mock.patch.object(R, "_gl_line", broken):
        res = _write(acct, _payload())
    assert not res.ok and res.error_code == "READBACK_VERIFY_FAILED"
    assert _live(acct) == before
    again = _write(acct, _payload())
    assert again.ok and again.docnum == "RE2403081"   # RE2403080 留在被撤回的那行（带删除标记），同 Express 作废后不复用


def test_a_failure_half_way_rolls_everything_back(acct):
    before = _live(acct)
    real = S.append_native

    def gone(table, row):
        if Path(table.filename).stem.upper() == "GLJNLIT":
            raise OSError("disk gone")
        return real(table, row)

    with mock.patch.object(S, "append_native", gone):
        res = _write(acct, _payload())
    assert not res.ok and res.error_code == "DBF_WRITE_FAILED" and "disk gone" in res.error
    assert _live(acct) == before


def test_express_holding_the_tables_exclusively_after_the_checks_leaves_everything_untouched(acct, monkeypatch):
    before = _state(acct)
    monkeypatch.setattr(R.account_lock, "exclusive_tables", lambda _dir, tables: ["ARTRN"])
    res = _write(acct, _payload())
    assert not res.ok and res.error_code == "ACCOUNT_BUSY_LOCKED" and "ARTRN" in res.error
    assert _state(acct) == before


def test_a_number_taken_meanwhile_writes_nothing_and_waits(acct, monkeypatch):
    before = _live(acct)
    real = R._run_swap

    def taken(account_dir, following):
        op = real(account_dir, following)
        rec = op.changes["DOCNUM"]
        return op.__class__(op.table, op.recno, {"DOCNUM": ("9999999", rec[1])})   # 读到之后 Express 刚取过号

    monkeypatch.setattr(R, "_run_swap", taken)
    res = _write(acct, _payload())
    assert not res.ok and res.error_code == "ACCOUNT_BUSY_LOCKED" and "changed while writing" in res.error
    assert _live(acct) == before


def test_an_unfinished_undo_goes_to_a_person(acct, monkeypatch):
    from companion import shared_write as W

    def failed(account_dir, ops):
        raise W.ApplyError("network gone", undone=False)

    monkeypatch.setattr(W, "apply", failed)
    res = _write(acct, _payload())
    assert not res.ok and res.error_code == "WRITE_UNDO_INCOMPLETE"


def test_a_package_without_the_runner_refuses(acct, monkeypatch):
    from companion import cdx_reindex

    monkeypatch.delenv(cdx_reindex.DBF_FALLBACK_ENV)
    before = _state(acct)
    res = _write(acct, _payload())
    assert not res.ok and res.error_code == "REINDEX_UNAVAILABLE"
    assert _state(acct) == before


def test_a_slow_write_is_logged(acct, monkeypatch, caplog):
    import logging

    calls = []
    real = R.time.monotonic

    def monotonic():   # 探占用那一刻读一次，写完再读一次：中间算成 7.5 秒
        calls.append(1)
        return real() + (7.5 if len(calls) > 1 else 0.0)

    monkeypatch.setattr(R, "time", SimpleNamespace(monotonic=monotonic))
    caplog.set_level(logging.WARNING)
    assert _write(acct, _payload()).ok
    assert "[shared-write] slow" in caplog.text


def test_a_book_without_a_receipt_row_or_tables_is_refused(acct):
    (acct / "ARRCPCQ.DBF").unlink()
    res = _write(acct, _payload())
    assert res.error_code == R.ERR_BOOK and "ARRCPCQ" in res.error


def test_the_payload_department_and_salesman_win_and_user_is_cut_to_eight_bytes(acct):
    res = _write(acct, _payload(department="NLT3", salesman="NLTP7", user="somchai.k@example.com"))
    assert res.ok, res.error
    head = _head(acct, res.docnum)
    assert (head["DEPCOD"].strip(), head["SLMCOD"].strip(), head["USERID"].strip()) == ("NLT3", "NLTP7", "somchai.")
    assert {row[4] for row in _journal(acct, res.docnum)} == {"NLT3"}


def test_a_locked_period_is_refused_for_erp(acct):
    _synth_account.seed_fiscal_year(acct, 2026, locked_cy=(11,))
    res = _write(acct, _payload(respect_period_lock=True))
    assert res.error_code == fiscal_period.ERR_PERIOD_LOCKED


# ── 载荷 ──


@pytest.mark.parametrize("over", [
    {"cash": "1.00"},                                                     # 合计对不上
    {"invoices": [{"docnum": "IVP42400239", "amount": "1.001"}]},         # 三位小数
    {"invoices": [{"docnum": "A", "amount": "1.00"}, {"docnum": "A", "amount": "1.00"}]},
    {"methods": [{"prefix": "BB", "amount": "4986.00"}, {"prefix": "BB", "amount": "4986.00"}]},
    {"methods": [{"prefix": "BB", "amount": "0.00"}]}, {"cash": "-1.00"},
    {"ref_no": ""}, {"ref_no": "x" * 31}, {"customer": ""}, {"doc_date": "10/11/2026"},
    {"account_set": "OTHER"}, {"invoices": []},
])
def test_bad_payloads_write_nothing(acct, over):
    before = _state(acct)
    res = _write(acct, _payload(**over))
    assert not res.ok and res.error_code == "PAYLOAD_INVALID"
    assert _state(acct) == before


def test_payload_20_is_supported_and_newer_is_refused():
    assert payload_contract.RECEIPT_PAYLOAD_VERSION == 20 and 20 in payload_contract.SUPPORTED_PAYLOAD_VERSIONS
    assert payload_contract.check_payload_version({"payload_version": 20}) is None
    assert payload_contract.check_payload_version({"payload_version": 32}) == payload_contract.ERR_PAYLOAD_VERSION


# ── worker 分流与回执 ──


class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append(("success", extracted_invoice_no, meta))
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append(("failed", error_code, outcome, meta))
        return True


def _run_task(monkeypatch, acct, payload, task_id="T-RE-1"):
    from companion import task_journal, worker, writer_id

    found = SimpleNamespace(account_dir=str(acct), account_set="NLTTEST", account_company="", has_selection=lambda: True)
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, p: found)
    monkeypatch.setattr(writer_id, "resolve", lambda path: "PEARNLY")
    monkeypatch.setattr(task_journal, "written", lambda key, **_: None)
    monkeypatch.setattr(task_journal, "remember", lambda key, value: None)
    queue = _Queue()
    outcome = worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue,
                                      SimpleNamespace(id=task_id, payload=payload, invoice_no="X"))
    return outcome, queue.acks


def test_the_worker_routes_receipts_and_acks_the_number_and_balances(monkeypatch, acct):
    outcome, acks = _run_task(monkeypatch, acct, _payload())
    assert outcome is None
    kind, docnum, meta = acks[0]
    assert (kind, docnum) == ("success", "RE2403080")
    assert meta["doc_type"] == "receipt" and meta["written"] is True
    assert meta["receipt"] == {"docnum": "RE2403080", "invoices": [{"docnum": "IVP42400239", "remaining_after": "0.00"}]}
    assert _rows(acct, "APTRN") == []  # 没被当进项写


def test_the_worker_sends_a_refusal_to_a_person_with_the_balances(monkeypatch, acct):
    outcome, acks = _run_task(monkeypatch, acct, _payload(invoices=(("IVPAID", "300.00"),), methods=(("BB", "300.00"),)))
    assert outcome == "needs_review"
    kind, code, outcome_, meta = acks[0]
    assert (kind, code, outcome_) == ("failed", "already_collected", "needs_review")
    assert meta["evidence"]["invoices"][0]["remaining"] == "0.00"


def test_an_older_cc_refuses_payload_20(monkeypatch, acct):
    older = frozenset(range(1, 20))
    with mock.patch.object(payload_contract, "SUPPORTED_PAYLOAD_VERSIONS", older):
        outcome, acks = _run_task(monkeypatch, acct, _payload())
    assert outcome == "failed" and acks[0][1] == payload_contract.ERR_PAYLOAD_VERSION
    assert _rows(acct, "ARTRN", RECTYP="9") == []


def test_an_operator_flag_never_sends_a_receipt_to_the_operator(monkeypatch, acct):
    outcome, acks = _run_task(monkeypatch, acct, _payload(entry_mode="operator"))
    assert outcome is None and acks[0][1] == "RE2403080"


def test_the_receipt_journal_carries_who_and_when_like_a_native_voucher(acct):
    """收款凭证稽核栏照原生（11-16 取样：原生 RE2403079 单头 BIT9 / 当天、明细当天 + 1940；我们这几栏全空）：单头 CREDAT / CHGDAT
    当天、USERID 同收款单头的录入人；明细 CHGDAT 当天、CHGTIM = HHMM；CREBY 仍是机器标记。"""
    import datetime as dt

    res = _write(acct, _payload())
    assert res.ok, res.error
    today = dt.date.today()
    gl, = _rows(acct, "GLJNL", VOUCHER="RE2403080")
    assert (gl["CREBY"].strip(), gl["USERID"].strip(), gl["CREDAT"], gl["CHGDAT"]) == \
        (S.PEARNLY_USERID, _head(acct, "RE2403080")["USERID"].strip(), today, today)
    lines = _rows(acct, "GLJNLIT", VOUCHER="RE2403080")
    assert lines and all(r["CHGDAT"] == today and len(r["CHGTIM"].strip()) == 4 for r in lines)


# ---------------- 照写（12-03）：写入时段内 Express 新存的凭证借贷不平 → 回执 notes ----------------


def _foreign_voucher(acct, voucher, lines):
    """替 Express 存一张凭证：GLJNL 追加凭证头（账套有这张表时，同 Express 先存头）、GLJNLIT 追加分录 [(科目, TRNTYP, 金额)]。"""
    if (acct / "GLJNL.DBF").is_file():
        head = dbf.Table(str(acct / "GLJNL.DBF"), codepage=S.CODEPAGE)
        head.open(dbf.READ_WRITE)
        try:
            head.append({"VOUCHER": voucher})
        finally:
            head.close()
    table = dbf.Table(str(acct / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
    table.open(dbf.READ_WRITE)
    try:
        for seq, (acc, side, amount) in enumerate(lines, 1):
            table.append({"VOUCHER": voucher, "SEQIT": S.seqnum_text(seq), "ACCNUM": acc, "TRNTYP": side, "AMOUNT": float(amount)})
    finally:
        table.close()


@pytest.mark.parametrize("lines, flagged", [
    ([("11-04-02-00", "0", "40.00"), ("11-05-04-01", "0", "2.80")], ["RR0000999: Dr 42.80 Cr 0.00"]),   # 少存一行（11-12 实验现象）
    ([("11-04-02-00", "0", "40.00"), ("11-05-04-01", "0", "2.80"), ("21-02-01-00", "1", "42.80")], []),
])
def test_a_voucher_express_saved_during_the_write_is_checked(acct, monkeypatch, lines, flagged):
    real = SW.apply

    def express_saves_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _foreign_voucher(acct, "RR0000999", lines)
        return applied

    monkeypatch.setattr(SW, "apply", express_saves_meanwhile)
    monkeypatch.setattr(R.time, "sleep", lambda s: None)
    res = _write(acct, _payload())
    assert res.ok, res.error
    assert (res.notes or {}).get(R.NOTE_EXPRESS_UNBALANCED, []) == flagged
    assert sum(1 for side in _journal(acct, res.docnum)) >= 2   # 我们自己的凭证照常（不算进别人的）


def test_a_voucher_caught_half_saved_is_not_flagged_once_express_finishes(acct, monkeypatch):
    real = SW.apply

    def express_saves_meanwhile(account_dir, ops):
        applied = real(account_dir, ops)
        _foreign_voucher(acct, "RR0000998", [("11-04-02-00", "0", "40.00")])
        return applied

    monkeypatch.setattr(SW, "apply", express_saves_meanwhile)
    waited = []

    def express_finishes(seconds):
        waited.append(seconds)
        table = dbf.Table(str(acct / "GLJNLIT.DBF"), codepage=S.CODEPAGE)
        table.open(dbf.READ_WRITE)
        try:
            table.append({"VOUCHER": "RR0000998", "SEQIT": S.seqnum_text(2), "ACCNUM": "21-02-01-00", "TRNTYP": "1", "AMOUNT": 40.0})
        finally:
            table.close()

    monkeypatch.setattr(R.time, "sleep", express_finishes)
    res = _write(acct, _payload())
    assert res.ok and waited == [R._RECHECK_SECONDS]
    assert not (res.notes or {}).get(R.NOTE_EXPRESS_UNBALANCED)


def test_a_receipt_that_collided_and_was_undone_still_schedules_a_repair(acct, monkeypatch):
    """A层接手6（同 shared_write.commit）：收款写路撞上 / 读回撞号、已撤干净，也按写前起点排一轮 Express 丢行补齐。"""
    from companion import express_repair

    calls = []
    monkeypatch.setattr(express_repair, "window", lambda account_dir: {"GLJNLIT": 7})
    monkeypatch.setattr(express_repair, "schedule", lambda *a, **k: calls.append(a))

    def collide(account_dir, ops):
        raise SW.Conflict("ARTRN:3:REMAMT")

    monkeypatch.setattr(SW, "apply", collide)
    res = _write(acct, _payload())
    assert not res.ok and res.error_code == R.ERR_WAITING_LOCK
    assert calls == [(acct, {"GLJNLIT": 7}, {})]


@pytest.mark.parametrize("closes_after, right, ok", [(5, True, True), (5, False, False), (10 ** 6, True, None)],
                         ids=["lets go", "lets go but wrong", "never lets go"])
def test_a_receipt_express_holds_right_after_the_write_is_never_half_undone(acct, monkeypatch, closes_after, right, ok):
    """刚写完人就按了重算（12-28 真机，采购那条路）：等 Express 放开再读回；真不对才撤干净；一直不放就整张留着、转人工。拿掉就红。"""
    from companion import express_busy, shared_write as W

    before, titles, waited, looks = _live(acct), [], [0], []
    monkeypatch.setattr(express_busy, "PROBE", lambda: list(titles))
    monkeypatch.setattr(W.time, "sleep", lambda seconds: (waited.__setitem__(0, waited[0] + seconds), titles.clear() if waited[0] >= closes_after else None))
    monkeypatch.setattr(W.time, "monotonic", lambda: float(waited[0]))
    real = R._verify

    def verify(*args, **kw):
        looks.append(waited[0])
        if len(looks) == 1:
            titles.append("Express Accounting - คำนวณยอดสะสม")
        if titles or not right:
            raise R._WriteError("the receipt cannot be found by its index", "READBACK_VERIFY_FAILED")
        return real(*args, **kw)

    monkeypatch.setattr(R, "_verify", verify)
    res = _write(acct, _payload())
    if ok:
        assert res.ok and looks == [0, 5]
    elif ok is False:
        assert res.error_code == "READBACK_VERIFY_FAILED" and _live(acct) == before
    else:
        assert not res.ok and res.error_code == "WRITE_UNDO_INCOMPLETE" and looks == [0]
        monkeypatch.setattr(R, "_verify", real)
        whole = _live(acct)
        assert whole != before and all(len(whole[name]) >= len(before[name]) for name in before)
