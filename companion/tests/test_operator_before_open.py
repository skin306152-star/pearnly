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
