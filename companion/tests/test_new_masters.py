# -*- coding: utf-8 -*-
"""写成回执带回这一件新建的主档行（``meta.new_masters``，12-05）：服务端不等定时读回就并进对方档 / 物料目录。

钉住：直写进货新建的供应商与物料、销货新建的客户、代录开工前建的主档、库存单随单新建的库存品都按定时读回同一种行形状记下
（与 ``catalog_probe`` 读回的那一行逐键相同）；复用已有的档不报；没套着记录什么都不记；写账线写成才放进回执、没写成（整单回滚）不放。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from companion import catalog_probe, new_masters, product_master, worker
from test_stock_location import _buy, _item, _no_runner, _purchase, _rows, _sale, _sell, acct  # noqa: F401


def _new_supplier(name="บริษัท ใหม่มาก จำกัด", tax="0105555000099", branch="00003"):
    return {"code": "", "name": name, "tax_id": tax, "prename": "บริษัท", "supplier_new": True, "branch": branch}


def _new(name, qty, amount, mode):
    """票上这一行的物料账套里没有、要随单新建（没带物料码，按品名找不到）。"""
    return {**_item(name, qty, amount, mode), "code": ""}


def _probe(rows, code):
    return next(row for row in rows if row["code"] == code)


def test_a_purchase_reports_the_new_supplier_and_item_in_the_shape_of_the_routine_read(acct):
    line = _new("ค่าบริการใหม่", 1, 100.0, "non_stock_item")
    with new_masters.recording() as made:
        res = _buy(acct, _purchase([line], supplier=_new_supplier()))
    assert res.ok, res.error
    sent = made.payload()
    supplier, = sent["suppliers"]
    assert supplier["code"] == res.party_code
    probed = _probe(catalog_probe.probe_suppliers(acct), res.party_code)
    assert supplier == {key: probed[key] for key in ("code", "name", "tax_id", "branch")}
    assert supplier["branch"] == "00003" and supplier["tax_id"] == "0105555000099"
    product, = sent["products"]
    probed = _probe(catalog_probe.probe_products(acct)[0], product["code"])
    # 回执的新建行只带目录的基本三键（服务端 `report_rules.PRODUCT_KEYS`）；挂的科目（account / income）由下一次读回补上
    assert product == {key: probed[key] for key in ("code", "name", "kind")}
    assert product["kind"] == "non_stock"
    assert probed["account"] == probed["income"] == "51-03-00-00"
    assert "customers" not in sent


def test_a_stock_line_created_with_the_document_is_reported_as_stock(acct):
    with new_masters.recording() as made:
        res = _buy(acct, _purchase([_new("น้ำแข็งก้อนใหม่", 3, 60.0, "stock_item")]))
    assert res.ok, res.error
    product, = made.payload()["products"]
    # 库存品另带建出的「允许负库存」（12-17，服务端写后读回核对）；没给值留空 = 跟账套
    assert product["kind"] == "stock" and product == {**_probe(catalog_probe.probe_products(acct)[0], product["code"]),
                                                     "negallow": ""}
    assert "suppliers" not in made.payload()   # S001 已有：复用不报


def test_a_new_stock_item_reports_the_allow_negative_stock_it_was_created_with(acct):
    """12-17：载荷 21 新建行带 ``negallow`` 建出的物料，回执行带同一值（服务端写后读回核对用）。"""
    with new_masters.recording() as made:
        res = _buy(acct, _purchase([dict(_new("น้ำแข็งแบบ ย", 1, 10.0, "stock_item"), negallow="Y")], payload_version=21))
    assert res.ok, res.error
    assert made.payload()["products"][0]["negallow"] == "Y"


def test_a_sale_reports_the_new_customer(acct):
    customer = {"code": "", "name": "ร้านลูกค้าใหม่", "tax_id": "0105559876543", "prename": "", "customer_new": True}
    with new_masters.recording() as made:
        res = _sell(acct, _sale([_item("ICE01", 1, 20.0, "stock_sale")], customer=customer))
    assert res.ok, res.error
    row, = made.payload()["customers"]
    probed = _probe(catalog_probe.probe_customers(acct), res.party_code)
    assert row == {key: probed[key] for key in ("code", "name", "tax_id", "branch")}


def test_reused_masters_and_calls_outside_a_recording_report_nothing(acct):
    first = _buy(acct, _purchase([_item("ICE01", 1, 20.0, "stock_item")], supplier=_new_supplier()))  # 没在记：不记、不出错
    assert first.ok, first.error
    with new_masters.recording() as made:
        again = _buy(acct, _purchase([_item("ICE01", 1, 20.0, "stock_item")], supplier=_new_supplier(), ref_no="PO-2"))
    assert again.ok and again.party_code == first.party_code
    assert made.payload() == {}


def test_a_stock_entry_item_and_an_account_item_are_reported(acct):
    import datetime as dt

    with new_masters.recording() as made:
        stock = product_master.ensure_stock_item(acct, "สินค้านับสต็อกใหม่", unit="ถัง")
        code, created = product_master.ensure_account_item(acct, "52-08-00-00", created_date=dt.date(2026, 1, 15))
    assert stock.created and created
    assert [row["code"] for row in made.payload()["products"]] == [stock.stkcod, code]
    assert [row["kind"] for row in made.payload()["products"]] == ["stock", "non_stock"]


def test_one_item_on_two_lines_is_reported_once():
    with new_masters.recording() as made:
        new_masters.note_product({"STKCOD": "P1", "STKDES": "ก ", "STKTYP": "3"})
        new_masters.note_product({"STKCOD": "P1", "STKDES": "ก", "STKTYP": "3"})
        new_masters.note_party("ARMAS", "C1", "ลูกค้า", "", 0)
        with new_masters.recording() as inner:   # 外层套过：沿用同一个
            new_masters.note_party("APMAS", "S1", "ผู้ขาย", "0105555000011", 12.0)
    assert inner is made
    assert made.payload() == {"suppliers": [{"code": "S1", "name": "ผู้ขาย", "tax_id": "0105555000011", "branch": "00012"}],
                              "customers": [{"code": "C1", "name": "ลูกค้า", "tax_id": "", "branch": "00000"}],
                              "products": [{"code": "P1", "name": "ก", "kind": "non_stock"}]}



def test_each_list_reports_at_most_the_server_limit():
    """一件写账建得再多，每张表也只报 MAX_ROWS 行（同服务端 report_rules.MAX_NEW_MASTERS），回执 meta 不被撑大；已记的码重来不算新行。"""
    with new_masters.recording() as made:
        for n in range(new_masters.MAX_ROWS + 20):
            new_masters.note_product({"STKCOD": f"P{n}", "STKDES": "ก", "STKTYP": "3"})
        new_masters.note_product({"STKCOD": "P0", "STKDES": "ข", "STKTYP": "3"})
        new_masters.note_party("APMAS", "S1", "ผู้ขาย", "", 0)
    payload = made.payload()
    assert new_masters.MAX_ROWS == 500
    assert len(payload["products"]) == new_masters.MAX_ROWS
    assert payload["products"][0] == {"code": "P0", "name": "ก", "kind": "non_stock"}
    assert payload["suppliers"] == [{"code": "S1", "name": "ผู้ขาย", "tax_id": "", "branch": "00000"}]

class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append(("success", meta or {}))
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append(("failed", meta or {}))
        return True


def _handle(acct, monkeypatch, payload):
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, p: SimpleNamespace(
        account_dir=str(acct), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    worker._handle_dbf_task(SimpleNamespace(default_depcod="", ui_lang="en"), queue,
                            SimpleNamespace(id="T-NM", payload={**payload, "direction": "purchase"}, invoice_no="PO-1",
                                            attended=False))
    return queue.acks


def test_the_write_line_puts_the_new_rows_into_the_success_receipt(acct, monkeypatch):
    acks = _handle(acct, monkeypatch, _purchase([_new("น้ำแข็งใหม่", 2, 40.0, "stock_item")],
                                                supplier=_new_supplier()))
    (status, meta), = acks
    assert status == "success"
    assert [row["code"] for row in meta[new_masters.META_KEY]["suppliers"]] == [meta["party_code"]]
    assert meta[new_masters.META_KEY]["products"][0]["kind"] == "stock"


def test_a_rolled_back_write_reports_no_new_rows(acct, monkeypatch):
    from companion import dbf_writer

    def fail(*args, **kwargs):
        raise dbf_writer._WriteError("readback", dbf_writer.ERR_VERIFY)

    monkeypatch.setattr(dbf_writer, "_verify_index", fail)
    acks = _handle(acct, monkeypatch, _purchase([_new("น้ำแข็งใหม่", 2, 40.0, "stock_item")],
                                                supplier=_new_supplier()))
    (status, meta), = acks
    assert status == "failed" and new_masters.META_KEY not in meta
    assert not [r for r in _rows(acct, "APMAS") if str(r["TAXID"]).strip() == "0105555000099"]  # 建的档随整单撤了
