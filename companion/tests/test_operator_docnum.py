# -*- coding: utf-8 -*-
"""销售票面号当 Express 单号（12-22）：Express 把单号当票号写进销项税表，由它往下编时税表上就不是票面那个号。判定与直写同一个。"""
from __future__ import annotations

import pytest
from _fake_express import FakeBook, FakeExpress, samples
from _synth_account import _seed, build

from companion import dbf_sales
from companion.express_operator import precheck
from companion.express_operator import recipe as R
from companion.express_operator.book import DbfBook, compare
from companion.express_operator.draft import Draft, Line
from companion.express_operator.engine import Engine

RECIPE = R.load()


def _sale(doc_type="IV", number="IV6912999"):
    doc = next(d for d in samples() if d.doc_type == doc_type)
    return Draft("D1", doc_type, doc.date, doc.party_code, [Line("501780", "2", "90")], ref_no=number, docnum=number)


def _run(draft, **inject):
    sim = FakeExpress(RECIPE.data, inject=inject)
    rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
    return rec, sim


@pytest.mark.parametrize("inject", [{}, {"docnum_free": True}])
@pytest.mark.parametrize("doc_type,number", [("IV", "IV6912999"), ("HS", "HS69120001")])
def test_the_printed_number_becomes_the_document_number(doc_type, number, inject):
    rec, sim = _run(_sale(doc_type, number), **inject)
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec
    assert [head["DOCNUM"] for head in sim.book["ARTRN"]] == [number]
    assert sim.book["ISVAT"][0]["DOCNUM"] == number


def test_a_gap_in_the_number_is_not_taken_for_the_number(monkeypatch):
    """12-23 真机 D-28：格里是「IV  6912999」，忽略空格比就当成打对了，离开那一格 Express 补成 IV006912999。照旧打法（右移两格）也要在
    占号之前改正，录成的就是票面号。"""
    real = Engine.act
    monkeypatch.setattr(Engine, "act", lambda self, acts, *a, **k: real(self, [
        dict(x, text=x["text"].replace("{HOME}{DEL 12}", "{HOME}{RIGHT 2}{DEL 10}")) if x.get("do") == "keys" else x for x in acts], *a, **k))
    draft = _sale()
    rec, sim = _run(draft, docnum_free=True)
    assert rec["outcome"] == "saved" and [head["DOCNUM"] for head in sim.book["ARTRN"]] == ["IV6912999"]
    rec, sim = _run(_sale())  # 前缀锁着、怎么打都不对：停下，没占号
    assert rec["outcome"] == "need_human" and not sim.book["ARTRN"], rec


def test_a_number_express_changes_on_leaving_the_cell_stops_before_any_number_is_taken():
    rec, sim = _run(_sale(), docnum_tail="0")
    assert rec["outcome"] == "need_human" and not sim.book["ARTRN"], rec
    assert "IV69129990" in rec["detail"]


def test_a_printed_number_with_a_space_inside_is_left_to_express():
    draft = _sale(number="IV 6912999")
    rec, sim = _run(draft)
    assert rec["outcome"] == "saved" and draft.docnum == "" and sim.book["ARTRN"][0]["DOCNUM"] == "IV0000001"


def test_without_a_number_express_goes_on_counting():
    draft = _sale()
    draft.docnum = ""
    rec, sim = _run(draft)
    assert rec["outcome"] == "saved" and sim.book["ARTRN"][0]["DOCNUM"] == "IV0000001"


def test_another_book_on_the_form_is_left_to_express():
    draft = _sale(number="IO2400999")
    rec, sim = _run(draft)
    assert rec["outcome"] == "saved" and draft.docnum == "" and sim.book["ARTRN"][0]["DOCNUM"] == "IV0000001"


def test_entering_again_after_the_number_was_used_is_left_to_express():
    """录到一半崩了、作废过的，同一批里重录不再经过开工前那一查：号已在账套里就不再打。"""
    sim = FakeExpress(RECIPE.data)
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock)
    assert engine.run(_sale())["outcome"] == "saved"
    sim.book["ARTRN"][0]["DOCSTAT"] = "C"
    again = _sale()
    assert engine.run(again)["outcome"] == "saved" and again.docnum == ""
    assert [head["DOCNUM"] for head in sim.book["ARTRN"]] == ["IV6912999", "IV0000001"]


def test_a_typed_number_is_not_taken_for_saved_while_express_is_still_saving():
    """单号格早就是正式号：存盘正忙、工具栏读不到「保存」时，不能当成已存好。"""
    sim = FakeExpress(RECIPE.data, inject={"slow_save": 4})
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock)
    real = engine.toolbar_on
    engine.toolbar_on = lambda: real() if not sim.save_delay else set()
    rec = engine.run(_sale())
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec
    assert sim.book["ARTRN"][0]["NETAMT"] > 0


def test_the_readback_reports_a_number_that_differs():
    rec, sim = _run(_sale())
    other = _sale(number="IV6912998")
    other.ref_no = "IV6912999"
    assert "docnum" in [d["field"] for d in compare(other, sim.book)["diffs"]]
    assert rec["readback"]["ok"]


@pytest.fixture
def account(tmp_path):
    acct = build(tmp_path)
    _seed(acct, "ISRUN", [{"DOCTYP": "IV", "PREFIX": "IV", "DOCNUM": "0000010"}, {"DOCTYP": "IV", "PREFIX": "IO", "DOCNUM": "0000001"}])
    return acct


def _number(account, ref_no):
    draft = _sale(number=ref_no)
    draft.docnum, draft.party_code, draft.lines = "", "", []  # 只看单号：物料、对方另有用例
    assert precheck.before_open(draft, {"items": []}, account, book=DbfBook(account)) is None
    return draft.docnum


def test_the_number_is_used_only_when_the_direct_write_would_use_it(account):
    assert _number(account, "IV6912999") == "IV6912999"
    assert _number(account, "SI2569-000032") == ""       # 不是任何一本簿的前缀
    assert _number(account, "IV69129990001") == ""       # 放不进 12 位
    assert _number(account, "IO2400999") == ""           # 别的簿：代录开的是 IV 那本
    books = dbf_sales._sales_books(account, "IV")
    assert dbf_sales.printed_book(books, "IO2400999")["prefix"] == "IO"


def test_a_number_already_in_the_book_is_left_to_express(account):
    _seed(account, "ARTRN", [{"RECTYP": "3", "DOCNUM": "IV6912999", "CUSCOD": "C001"}])
    assert _number(account, "IV6912999") == ""
    assert _number(account, "IV6913000") == "IV6913000"
