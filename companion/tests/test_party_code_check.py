# -*- coding: utf-8 -*-
"""写账线写前现查对方代码（12-16，`companion.party_code_check`）：载荷给的码在账套里没有 → 整单不写，回「对方不在账套里」。"""

from __future__ import annotations

from types import SimpleNamespace

import dbf

from account_rules_fixture import seed
from companion import dbf_schema as S, party_code_check, worker
from test_dbf_writer import _payload, _rows, datat  # noqa: F401
from test_dbf_writer_sales import _sale


class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append({"ok": True, "docnum": extracted_invoice_no})
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append({"ok": False, "error_code": error_code})
        return True


def _run(monkeypatch, account_dir, payload):
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, p: SimpleNamespace(
        account_dir=str(account_dir), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    task = SimpleNamespace(id="CWP-GONE-1", payload=payload, invoice_no="INV-9001", attended=False)
    worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue, task)
    return queue.acks


def _delete(acct, table, field, code):
    t = dbf.Table(str(acct / f"{table}.DBF"), codepage=S.CODEPAGE)
    t.open(dbf.READ_WRITE)
    try:
        for r in t:
            if str(getattr(r, field) or "").strip() == code:
                dbf.delete(r)
    finally:
        t.close()


def test_a_supplier_code_deleted_in_express_is_not_written(datat, monkeypatch):
    seed(datat, "APMAS", [{"SUPCOD": "S001", "SUPNAM": "TEST"}])
    _delete(datat, "APMAS", "SUPCOD", "S001")   # Express 里删掉（软删行不算数）
    acks = _run(monkeypatch, datat, _payload())
    assert acks == [{"ok": False, "error_code": "SUPPLIER_NOT_IN_APMAS"}]
    assert _rows(datat, "APTRN") == []


def test_a_customer_code_not_in_the_book_is_not_written(datat, monkeypatch):
    acks = _run(monkeypatch, datat, {**_sale(), "direction": "sales"})
    assert acks == [{"ok": False, "error_code": "CUSTOMER_NOT_IN_ARMAS"}]
    assert _rows(datat, "ARTRN") == []


def test_a_present_code_goes_on_to_the_writer(datat):
    seed(datat, "APMAS", [{"SUPCOD": "S001", "SUPNAM": "TEST"}])
    assert party_code_check.gone(_payload(), datat, "purchase") is None


def test_no_code_cash_customer_and_other_directions_are_left_to_the_writer(datat):
    sale = _sale()
    sale_no_code = {**sale, "customer": {**(sale.get("customer") or {}), "code": ""}} if isinstance(sale.get("customer"), dict) else sale
    assert party_code_check.gone(_payload(), datat, "stock") is None
    assert party_code_check.gone(_payload(), datat, "receipt") is None
    if sale_no_code is not sale:
        assert party_code_check.gone(sale_no_code, datat, "sales") is None


def _walk_in():
    sale = _sale()
    return {**sale, "direction": "sales", "customer": {**sale["customer"], "code": "เงินสด", "name": "เงินสด"}}


def test_several_cash_customers_stop_for_a_person_instead_of_creating_one_more(datat, monkeypatch):
    """服务端读客户表以后，有人刚在 Express 里新建了两个以上现金客户，这时来一张散客票：原来再建一个标准的「เงินสด」。"""
    assert party_code_check.gone(_walk_in(), datat, "sales") is None   # 一个都没有：照旧由写路建
    seed(datat, "ARMAS", [{"CUSCOD": "K1", "CUSNAM": "เงินสด"}])
    assert party_code_check.gone(_walk_in(), datat, "sales") is None   # 正好一个：就是它
    seed(datat, "ARMAS", [{"CUSCOD": "K2", "CUSNAM": "ขายสด"}])
    before = len(_rows(datat, "ARMAS"))
    assert _run(monkeypatch, datat, _walk_in()) == [{"ok": False, "error_code": "CUSTOMER_NOT_IN_ARMAS"}]
    assert _rows(datat, "ARTRN") == [] and len(_rows(datat, "ARMAS")) == before
    assert party_code_check.gone({**_walk_in(), "pos": {"count": 1}}, datat, "sales") is None   # 收银日汇总照旧不问（D-54）
    seed(datat, "ARMAS", [{"CUSCOD": "เงินสด", "CUSNAM": "เงินสด"}])
    assert party_code_check.gone(_walk_in(), datat, "sales") is None   # 有这个码的就用它
