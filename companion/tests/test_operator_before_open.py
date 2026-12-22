# -*- coding: utf-8 -*-
"""动 Express 之前核这张要的码都在账套里（12-22）：缺的在开工前就停下，不开 Express、不占号。"""
from __future__ import annotations

from _fake_express import FakeBook, FakeExpress
from test_operator_host import fake_factory, payload

from companion.express_operator import precheck
from companion.express_operator.draft import from_payload
from companion.express_operator.host import Host

from types import SimpleNamespace


def _book(**names):
    from companion.express_operator import recipe as R

    book = FakeBook(FakeExpress(R.load().data))
    book.warehouses = lambda: names or {"01": "main", "02": "second"}
    return book


def _look(pay, **kw):
    return precheck.before_open(from_payload("D1", pay), pay, "/nowhere", book=_book(**kw))


def _iv(code="501780", party="5001", loc="01"):
    pay = payload("IV", party, code, "1", "10.00", 1, 1)
    pay["items"][0]["loccod"] = loc
    return pay


def test_a_document_whose_codes_are_all_in_the_book_goes_on():
    assert _look(_iv()) is None


def test_each_missing_code_is_named_with_its_line():
    assert _look(_iv(party="NOPE"))["reason"] == "party_missing"
    found = _look(_iv(code="NOPE"))
    assert found["reason"] == "item_missing" and found["detail"] == "NOPE"
    assert found["missing"][0]["line"] == 1 and found["missing"][0]["code"] == "NOPE"
    found = _look(_iv(loc="77"))
    assert found["reason"] == "warehouse_missing" and found["missing"][0]["code"] == "77"


def test_what_cannot_be_read_is_not_called_missing():
    pay = _iv(code="NOPE")
    book = _book()
    book.rows_since = None
    assert precheck.before_open(from_payload("D1", pay), pay, "/nowhere", book=book) is None


def test_the_host_stops_before_opening_express_and_a_new_task_checks_again(tmp_path):
    sims, answers = [], [{"kind": "precheck", "reason": "warehouse_missing", "detail": "77",
                          "missing": [{"kind": "warehouse", "code": "77", "line": 1}]}, None]
    host = Host(tmp_path, factory=fake_factory(sims), precheck=lambda *_a: answers.pop(0))
    settings = SimpleNamespace(account_dir="X", account_company="x", account_set="TEST")
    first = host.handle("T1", _iv(), settings)
    assert first["status"] == "human" and first["reason"] == "warehouse_missing" and first["detail"] == "77"
    assert first["meta"]["missing"] == [{"kind": "warehouse", "code": "77", "line": 1}]
    assert all(not sim.book["ARTRN"] and not sim.counters for sim in sims)
    assert host.handle("T1", _iv(), settings)["reason"] == "warehouse_missing"  # 同一件再派：原样回，不重查
    again = host.handle("T2", _iv(), settings)  # 改好后重交
    assert again["status"] == "saved" and "missing" not in again["meta"]


def _iv_book(monkeypatch, per_item=True, **master):
    from companion import account_rules

    monkeypatch.setattr(account_rules, "per_item_vat", lambda _d: per_item)
    book = _book()
    for row in book.masters["STMAS"]:
        row.update({"STKTYP": "0", "QUCOD": "EA", "SQUCOD": "", "PQUCOD": "", "CQUCOD": "", "VATCOD": "1", **master})
    return book


def _judge(book, exempt=False, vat="0.70"):
    pay = _iv()
    pay["items"][0]["vat_exempt"] = exempt
    pay.update(base_amount="10.00", vat_amount=vat, total_amount=str(10 + float(vat)))
    return precheck.before_open(from_payload("D1", pay), pay, "/nowhere", book=book)


def test_an_item_with_no_unit_at_all_stops_before_express(monkeypatch):
    assert _judge(_iv_book(monkeypatch)) is None
    assert _judge(_iv_book(monkeypatch, QUCOD=""))["reason"] == "unit_missing"
    assert _judge(_iv_book(monkeypatch, QUCOD="", STKTYP="3")) is None  # 服务品不问单位


def test_a_unit_that_is_not_the_one_the_form_brings_stops_before_express(monkeypatch):
    """D-11（12-22 真机 RR2400204）：后台换不了单位，录到单位框才停就占一个作废号。"""
    from companion.express_operator.draft import from_payload

    units = {"QUCOD": "ชน", "PQUCOD": "พค", "PFACTOR": 7.0, "SQUCOD": "", "SFACTOR": 0.0, "CQUCOD": ""}
    book = _iv_book(monkeypatch, **units)

    def look(doctype, party, code, factor):
        pay = payload(doctype, party, "501780", "1", "10.00", 1, 1)
        pay["items"][0]["entry_unit"] = {"code": code, "factor": factor}
        found = precheck.before_open(from_payload("D1", pay), pay, "/nowhere", book=book)
        return found and (found["reason"], found["missing"][0]["line"])

    assert look("RR", "P001", "พค", "7") is None and look("IV", "5001", "ชน", "1") is None  # 销售单位空着：带出库存单位
    assert look("RR", "P001", "ชน", "1") == ("unsupported", 1) and look("IV", "5001", "พค", "7") == ("unsupported", 1)
    assert look("RR", "P001", "พค", "1") == ("unsupported", 1)  # 单位码相同、系数不同
    assert look("RR", "P001", "", "") is None


def test_an_item_whose_vat_code_disagrees_with_the_line_stops_only_in_books_that_take_vat_from_items(monkeypatch):
    found = _judge(_iv_book(monkeypatch, VATCOD="0"))
    assert (found["reason"], found["detail"]) == ("item_tax_mismatch", "501780")
    assert _judge(_iv_book(monkeypatch, VATCOD="0"), exempt=True) is None
    assert _judge(_iv_book(monkeypatch, VATCOD="1"), exempt=True)["reason"] == "item_tax_mismatch"
    assert _judge(_iv_book(monkeypatch, VATCOD=""), exempt=True) is None and _judge(_iv_book(monkeypatch, VATCOD="")) is None
    assert _judge(_iv_book(monkeypatch, per_item=False, VATCOD="0")) is None
    assert _judge(_iv_book(monkeypatch, VATCOD="0"), vat="0.00") is None  # 整单不收税


def _lines(*rows, doctype="RR"):
    pay = payload(doctype, "P001", "501780", "1", "10.00", 1, 1)
    pay["items"] = [{"code": "501780", "qty": q, "unit_price": p, "amount": a} for q, p, a in rows]
    return pay


def _fit(*rows, places=(3, 1)):
    from companion.express_operator.draft import fit_lines

    draft = from_payload("D1", _lines(*rows))
    unfit = fit_lines(draft, *places)
    assert all(not line.disc for line in draft.lines)
    return unfit, [(line.unit_price, str(line.amount)) for line in draft.lines], draft.head_disc


def test_lines_take_the_books_decimals_and_still_make_the_line_amount():
    assert _fit(("3", "33.3333", "100.00"), ("120", "15.8925", "1907.10"), ("2", "100", "200.00")) == \
        ([], [("33.333", "100.00"), ("15.893", "1907.16"), ("100", "200.00")], "0.06")
    assert _fit(("3", "33.3333", "100.00"), ("3", "33.3333", "100.00"), places=(2, 3)) == \
        ([], [("33.34", "100.02")] * 2, "0.04")  # 怎么取都差几分：各行合起来填单头折扣
    assert _fit(("10", "100", "900.00")) == ([], [("90", "900.00")], "")  # 真折扣体现在单价里，不进折扣格
    assert _fit(("120", "15.89", "1907.10")) == ([], [("15.893", "1907.16")], "0.06")  # 服务端摊折扣后单价只留两位：不误拦
    assert _fit(("2", "90", "200.00")) == ([], [("100", "200.00")], "")  # 票面单价乘出来不够：按行金额
    assert _fit(("2.25", "10", "22.50"))[0] == [1]  # 数量只留一位
    assert _fit(("2.25", "10", "22.50"), places=(2, 3))[0] == []


def test_a_document_with_exempt_and_taxable_lines_keeps_the_leftover_on_its_line():
    from companion.express_operator.draft import fit_lines

    pay = _lines(("3", "33.3333", "100.00"), ("2", "100", "200.00"))
    pay["items"][1]["vat_exempt"] = True
    draft = from_payload("D1", pay)
    assert fit_lines(draft, 2, 1) == [] and (draft.head_disc, [line.disc for line in draft.lines]) == ("", ["0.02", ""])


def test_a_quantity_the_book_cannot_hold_stops_before_express(monkeypatch):
    monkeypatch.setattr(precheck, "places", lambda _d: (2, 1))
    found = _look(_lines(("2.25", "10", "22.50")))
    assert found["reason"] == "qty_decimals" and found["detail"] == "501780 · 2.25"
    monkeypatch.setattr(precheck, "places", lambda _d: None)
    assert _look(_lines(("2.25", "10", "22.50"))) is None  # 读不到小数位不拦


def test_a_purchase_with_vat_from_a_supplier_whose_rate_is_zero_gets_the_invoice_rate(monkeypatch):
    """D-13（12-22 真机 RR0000665）：Express 按供应商档上的税率 0 带出，税算不出来——进明细前改成票面的（同直写）。客户档没有这一栏。"""
    def look(doctype, party, table, column, vat="0.70", rate=7.0, **master):
        pay = payload(doctype, party, "501780", "1", "10.00", 1, 1)
        pay.update(base_amount="10.00", vat_amount=vat, total_amount=str(10 + float(vat)), vat_rate=rate)
        book = _book()
        next(r for r in book.masters[table] if r[column] == party).update(master)
        draft = from_payload("D1", pay)
        found = precheck.before_open(draft, pay, "/nowhere", book=book)
        return found["reason"] if found else draft.tax_rate

    assert look("RR", "P001", "APMAS", "SUPCOD", VATRAT=0.0) == "7"
    assert look("RR", "P001", "APMAS", "SUPCOD", rate=0, VATRAT=0.0) == "tax_setting_mismatch"  # 不知道该填几
    assert look("RR", "P001", "APMAS", "SUPCOD", VATRAT=7.0) == ""
    assert look("RR", "P001", "APMAS", "SUPCOD", VATRAT=None) == ""
    assert look("RR", "P001", "APMAS", "SUPCOD", vat="0.00", VATRAT=0.0) == ""
    assert look("IV", "5001", "ARMAS", "CUSCOD", VATRAT=0.0) == ""
    # 按商品记增值税的账套单头底部没有「ภาษีมูลค่าเพิ่ม」那一格（12-22 真机 NLTTEST 留证）：照旧开工前停
    from companion import account_rules

    monkeypatch.setattr(account_rules, "per_item_vat", lambda _d: True)
    assert look("RR", "P001", "APMAS", "SUPCOD", VATRAT=0.0) == "tax_setting_mismatch"
    assert look("RR", "P001", "APMAS", "SUPCOD", VATRAT=7.0) == ""
