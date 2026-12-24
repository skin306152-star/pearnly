# -*- coding: utf-8 -*-
"""不是付现金的现购 / 现销用账套里的哪种付款 / 收款方式（载荷 30，``pay_method``；12-24 D-56）。合成账套，过真写盘器。

照 12-24 手工录的原生单：HP0000093（转账、挂户头）、HS0000015（转账、没挂户头）；现销挂了户头的没有原生样本，照收款单。"""

from __future__ import annotations

import datetime as dt

import pytest

from account_rules_fixture import glacc, isinfo, seed
from companion import guided_keys, payload_contract, payment_methods, shared_write
from companion import pay_method as P
from companion.purchase_adapter import validate_purchase_payload
from companion.sales_adapter import validate_sales_payload
from test_stock_location import _buy, _item, _purchase, _rows, _sale, _sell, _state, acct  # noqa: F401

CASH, BANK, OTHER = "11-01-01-00", "11-01-03-01", "11-01-03-02"
BUY_DAY, SELL_DAY = dt.date(2026, 1, 15), dt.date(2026, 3, 20)


@pytest.fixture
def book(acct):  # noqa: F811
    isinfo(acct, MAINLOC="01", ACCNUM00=CASH)
    glacc(acct, (CASH, "เงินสด"), (BANK, "ธ.กรุงเทพ"), (OTHER, "ธ.กสิกร"))
    seed(acct, "BKMAS", [{"BNKACC": "BB", "BNKNAM": "ธ.กรุงเทพ", "ACCNUM": BANK}])
    seed(acct, "APMAS", [{"SUPCOD": "S001", "PRENAM": "บริษัท", "SUPNAM": "โรงน้ำแข็ง จำกัด"}])
    seed(acct, "ARMAS", [{"CUSCOD": "C001", "CUSNAM": "ร้านป้าแดง"}])
    seed(acct, "ISRUN", [{"DOCTYP": kind, "DOCCOD": code, "PREFIX": prefix, "SHORTNAM": bank, "ACCNUM01": account, "POSDES": prefix}
                         for kind, code, prefix, bank, account in (("ZP", "03", "TN", "BB", ""), ("ZP", "04", "TA", "", OTHER), ("ZR", "03", "TR", "BB", ""), ("ZR", "04", "CQ", "", OTHER))])
    return acct


def _way(prefix, account):
    return {"payload_version": 30, "pay_method": {"prefix": prefix, "account": account, "otherwise": 12}}


def _bought(**more):
    return _purchase([_item("ICE01", 1, 100.0, "stock_item")], doctype="HP", **more)


def _sold(**more):
    return _sale([_item("ICE01", 1, 100.0, "stock_sale")], doctype="HS", **more)


def _journal(book, docnum, account):  # noqa: F811
    return [(row["SEQIT"].strip(), row["TRNTYP"].strip(), row["AMOUNT"]) for row in _rows(book, "GLJNLIT", VOUCHER=docnum) if row["ACCNUM"].strip() == account]


def _bank(book, docnum):  # noqa: F811
    return [{key: value.strip() if isinstance(value, str) else value for key, value in row.items() if value not in (None, "", 0.0) and str(value).strip()}
            for row in _rows(book, "BKTRN", VOUCHER=docnum)]


def test_a_purchase_paid_by_transfer_is_recorded_like_native(book):  # noqa: F811
    res = _buy(book, _bought(**_way("TN", BANK)))
    assert res.ok, res.error
    head, = _rows(book, "APTRN", DOCNUM=res.docnum)
    assert [head[name] for name in ("CSHPAY", "CHQPAY", "CHQPAS", "RCVAMT", "PAYAMT", "REMAMT")] == [0.0, 107.0, 107.0, 107.0, 107.0, 0.0]
    assert (head["CMPLAPP"].strip(), head["CMPLDAT"]) == ("Y", BUY_DAY)
    number = f"TN{res.docnum[-10:]}"
    assert [(row["CHQNUM"].strip(), row["PAYAMT"]) for row in _rows(book, "APRCPCQ", RCPNUM=res.docnum)] == [(number, 107.0)]
    assert _journal(book, res.docnum, BANK) == [("5", "1", 107.0)] and not _journal(book, res.docnum, CASH)
    assert _bank(book, res.docnum) == [{
        "BKTRNTYP": "bP", "TRNDAT": BUY_DAY, "CHQNUM": number, "CHQDAT": BUY_DAY, "CUSCOD": "S001", "NAME": "บริษัท\xa0โรงน้ำแข็ง จำกัด", "GETDAT": BUY_DAY,
        "AMOUNT": 107.0, "NETAMT": 107.0, "CHQSTAT": "19", "BNKACC": "BB", "JNLTRNTYP": "1", "REFDOC": "~", "VOUCHER": res.docnum,
        "USERID": head["USERID"].strip(), "CHGDAT": dt.date.today()}]


def test_a_sale_received_by_transfer_is_recorded_like_native(book):  # noqa: F811
    res = _sell(book, _sold(**_way("CQ", OTHER)))
    assert res.ok, res.error
    head, = _rows(book, "ARTRN", DOCNUM=res.docnum)
    assert [head[name] for name in ("CSHRCV", "CHQRCV", "CHQPAS", "RCVAMT", "IVCAMT", "REMAMT")] == [0.0, 107.0, 107.0, 107.0, 107.0, 0.0]
    assert [(row["CHQNUM"].strip(), row["RCVAMT"]) for row in _rows(book, "ARRCPCQ", RCPNUM=res.docnum)] == [(P.line_number("CQ", res.docnum), 107.0)]
    assert _journal(book, res.docnum, OTHER) == [("2", "0", 107.0)] and not _journal(book, res.docnum, CASH)
    assert _bank(book, res.docnum) == []  # 没挂户头的不记银行流水


def test_the_bank_line_follows_the_method_not_the_side(book):  # noqa: F811
    bought = _buy(book, _bought(**_way("TA", OTHER)))
    sold = _sell(book, _sold(**_way("TR", BANK)))
    assert bought.ok and sold.ok, (bought.error, sold.error)
    assert _bank(book, bought.docnum) == []
    line, = _bank(book, sold.docnum)
    assert (line["BKTRNTYP"], line["JNLTRNTYP"], line["BNKACC"], line["CUSCOD"], line["AMOUNT"]) == ("bR", "0", "BB", "C001", 107.0)


def test_cash_documents_and_older_payloads_do_not_read_the_key(book):  # noqa: F811
    old = {**_way("TN", BANK), "payload_version": 29}
    for res, table, column in ((_buy(book, _bought()), "APTRN", "CSHPAY"), (_buy(book, _bought(**old)), "APTRN", "CSHPAY"), (_sell(book, _sold()), "ARTRN", "CSHRCV")):
        assert res.ok, res.error
        head, = _rows(book, table, DOCNUM=res.docnum)
        assert (head[column], head["CHQPAS"]) == (107.0, 0.0) and len(_journal(book, res.docnum, CASH)) == 1
    assert not _rows(book, "APRCPCQ") and not _rows(book, "ARRCPCQ") and not _rows(book, "BKTRN")


def test_several_purchases_of_a_day_get_their_own_line_numbers(book):  # noqa: F811
    made = [_buy(book, _bought(**_way("TN", BANK))).docnum for _ in range(2)]
    numbers = [_bank(book, docnum)[0]["CHQNUM"] for docnum in made]
    assert len(set(made)) == len(set(numbers)) == 2 and all(len(number) <= 12 for number in numbers)
    assert numbers == [_rows(book, "APRCPCQ", RCPNUM=docnum)[0]["CHQNUM"].strip() for docnum in made]
    assert P.line_number("TN", "HP0000093") == "TNHP0000093"  # 放得下的同原生


@pytest.mark.parametrize("prefix, account, says", [
    ("TN", OTHER, "its account is now"),   # 账套里改过科目
    ("ZZ", BANK, "not_found"),
    ("CQ", OTHER, "not_found"),            # 收款那边的方式不能拿来付款
])
def test_a_method_the_book_no_longer_has_writes_nothing(book, prefix, account, says):  # noqa: F811
    before = _state(book)
    res = _buy(book, _bought(**_way(prefix, account)))
    assert not res.ok and res.error_code == "ACCOUNT_NOT_POSTABLE" and says in res.error, res.error
    assert _state(book) == before


def test_a_header_account_or_a_missing_table_writes_nothing(book):  # noqa: F811
    seed(book, "GLACC", [{"ACCNUM": "11-01-00-00", "ACCNAM": "กลุ่ม", "ACCTYP": "1"}])
    seed(book, "ISRUN", [{"DOCTYP": "ZP", "DOCCOD": "09", "PREFIX": "GR", "ACCNUM01": "11-01-00-00"}])
    res = _buy(book, _bought(**_way("GR", "11-01-00-00")))
    assert not res.ok and "not postable" in res.error
    (book / "BKTRN.DBF").unlink()
    res = _buy(book, _bought(**_way("TN", BANK)))
    assert not res.ok and res.error_code == "JOURNAL_BOOK_NOT_FOUND" and "BKTRN" in res.error
    assert _buy(book, _bought(**_way("TA", OTHER))).ok  # 不进户头的不需要它


@pytest.mark.parametrize("given", [None, [], {"prefix": "TN"}, {"prefix": " ", "account": BANK}, {"prefix": "TN", "account": 1}])
def test_a_malformed_key_is_refused(given):
    payload = {**_bought(), "payload_version": 30, "pay_method": given}
    assert validate_purchase_payload(payload, allowed=("DATAT",)).error_code == "PAYLOAD_INVALID"


def test_the_key_only_goes_on_plain_cash_documents():
    way = _way("TN", BANK)
    assert validate_purchase_payload({**_bought(**way), "doctype": "RR"}, allowed=("DATAT",)).error_code == "PAYLOAD_INVALID"
    assert validate_sales_payload({**_sold(**way), "doctype": "IV"}, allowed=("DATAT",)).error_code == "PAYLOAD_INVALID"
    assert validate_purchase_payload(_bought(**way), allowed=("DATAT",)).ok and validate_sales_payload(_sold(**way), allowed=("DATAT",)).ok


@pytest.mark.parametrize("table", ["APRCPCQ", "BKTRN"])
def test_a_readback_that_differs_is_undone(book, monkeypatch, table):  # noqa: F811
    real = shared_write.Recorder.append

    def wrong(self, name, values, *args, **kwargs):
        if name == table:
            values = {**values, "CHQNUM": "WRONG"}
        return real(self, name, values, *args, **kwargs)
    monkeypatch.setattr(shared_write.Recorder, "append", wrong)
    res = _buy(book, _bought(**_way("TN", BANK)))
    assert not res.ok and table in res.error
    assert not _rows(book, "APTRN") and not _rows(book, "APRCPCQ") and not _rows(book, "BKTRN")


def test_the_book_reports_its_own_methods(book):  # noqa: F811
    """Cowork 的目录上报与 ERP 的主档读回报同一份：``payment_types`` / ``receipt_types`` / ``cash_account``。"""
    from companion.catalog_probe import catalog_payload
    from companion.express_masters import _receipt_masters

    paid = [(row["prefix"], row["account"], (row.get("bank_account") or {}).get("code")) for row in catalog_payload(book)["payment_types"]]
    assert paid == [("TN", BANK, "BB"), ("TA", OTHER, None)]
    masters = _receipt_masters(book, {"rows": {}, "bad_rows": {}}, [])
    assert masters["payment_types"] == catalog_payload(book)["payment_types"] == payment_methods.reported(book, "ZP")
    assert masters["cash_account"] == catalog_payload(book)["cash_account"] == CASH


def test_reporting_30_means_28_and_29_are_written_right_too():
    """电脑只报一个最高号：报 30 的就会收到要 28（带换算的库存行）、29（调拨带部门）的单。"""
    assert {28, 29, 30} <= payload_contract.SUPPORTED_PAYLOAD_VERSIONS
    assert guided_keys.pays_by_method({"payload_version": 30, "pay_method": {}}) and not guided_keys.pays_by_method({"payload_version": 29, "pay_method": {}})


@pytest.mark.parametrize("table, way", [("GLACC", {}), ("ISINFO", {}), ("ISRUN", _way("TN", BANK)), ("GLACC", _way("TN", BANK))])
def test_a_table_held_by_express_waits_instead_of_asking(book, monkeypatch, table, way):  # noqa: F811
    from companion import account_rules

    real = account_rules._open

    def held(folder, name):
        if name == table:
            raise PermissionError(name)
        return real(folder, name)
    monkeypatch.setattr(account_rules, "_open", held)
    before = _state(book)
    res = _buy(book, _bought(**way))
    assert not res.ok and res.error_code == "ACCOUNT_BUSY_LOCKED" and table in res.error, (res.error_code, res.error)
    assert _state(book) == before


def test_unreadable_methods_are_left_out_of_the_report(book):  # noqa: F811
    """报成空的会盖掉服务端原来对的那一份。"""
    from companion.catalog_probe import _pay_methods

    assert set(_pay_methods(book)) == {"payment_types", "receipt_types", "cash_account"}
    (book / "ISINFO.DBF").unlink()
    assert set(_pay_methods(book)) == {"payment_types", "receipt_types"}
    (book / "ISRUN.DBF").unlink()
    assert _pay_methods(book) == {}


def test_a_book_held_on_the_tables_of_a_payment_method_makes_the_document_wait():
    """方式行、户头、银行流水被 Express 独占着：同别的表一样等账套，不当成写失败。"""
    from companion import worker
    paid = {"payload_version": 30, "pay_method": {"prefix": "TR", "account": "1112-01"}}
    assert {"APRCPCQ", "BKMAS", "BKTRN"} <= set(worker._tables_of(paid, "purchase"))
    assert {"ARRCPCQ", "BKMAS", "BKTRN"} <= set(worker._tables_of(paid, "sales"))
    assert not {"APRCPCQ", "BKTRN"} & set(worker._tables_of({"payload_version": 30}, "purchase"))
