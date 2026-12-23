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
from companion.express_operator.engine import Engine, same_number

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


@pytest.mark.parametrize("number", ["IV 6912999", "IV997"])
def test_a_number_the_cell_does_not_keep_stops_when_it_is_typed_anyway(number):
    """开工前没认出来、录到一半才发现存进去的不是原样：停下交人，没占号。"""
    rec, sim = _run(_sale(number=number))
    assert rec["outcome"] == "need_human" and number in rec["detail"] and not sim.book["ARTRN"]


@pytest.mark.parametrize("number", ["IV0000012", "IVTEST", "IV69129999", "IV6912999999", "IV69/0012", "IV69A12"])
@pytest.mark.parametrize("doc_type", ["IV", "HS"])
def test_a_number_of_any_length_goes_in_as_printed(doc_type, number):
    """等于、长于账套流水 7 位的，到这一格放得下的 12 位为止，还有带字母的，都原样进单号与税表，前面的 0 不多不少。"""
    number = doc_type + number[2:]
    rec, sim = _run(_sale(doc_type, number))
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec
    assert sim.book["ARTRN"][0]["DOCNUM"] == sim.book["ISVAT"][0]["DOCNUM"] == sim.book["ARTRN"][0]["YOUREF"] == number


@pytest.mark.parametrize("change", ["IV0000001", "IV06912999"])
def test_a_number_changed_after_the_lines_is_not_saved(change):
    """录明细时单号被换掉（别的电脑先用了、Express 自己改）：按「保存」之前发现，不存，占的号照放弃流程作废。"""
    sim = FakeExpress(RECIPE.data)
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock)
    real = engine.check_totals

    def swap(text):
        sim.head[sim.docnum_label()] = change
        return real(text)

    engine.check_totals = swap
    rec = engine.run(_sale())
    assert rec["outcome"] == "need_human" and change in rec["detail"], rec
    assert not any(e.get("name") == "saved" for e in rec.get("events", []))


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
@pytest.mark.parametrize("number", ["7", "0012", "69-0045", "1,234", "INV69 0001", "PDMINV0926018OP"])
def test_the_other_side_number_goes_in_as_printed(doc_type, number):
    doc = next(d for d in samples() if d.doc_type == doc_type)
    draft = Draft("D1", doc_type, doc.date, doc.party_code, [Line("501780", "2", "90")], ref_no=number)
    rec, _sim = _run(draft)
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec


@pytest.mark.parametrize("want,seen", [("0012", "12"), ("1,234", "1234"), ("INV 1", "INV1"), ("INV1", "INV  1"), ("INV1", "inv1"), ("INV1", "")])
def test_numbers_are_compared_as_they_stand(want, seen):
    assert not same_number(want, seen) and same_number(want, want + "   ")


def test_a_no_break_space_is_the_same_as_the_dot_express_shows():
    assert same_number("INV\u00a01", "INV•1  ") and not same_number("INV\u00a01", "INV1")


def test_a_number_a_person_changed_is_reported_as_interrupted():
    """人在 Express 里动过号码格：说成被打断（对话里给「继续 / 停止」），不说成认不出的画面。"""
    sim = FakeExpress(RECIPE.data, inject={"docnum_tail": "0"})
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock)
    real = engine._check_numbers

    def touched():
        engine._touched = True
        real()

    engine._check_numbers = touched
    rec = engine.run(_sale())
    assert rec["outcome"] == "need_human" and rec["reason"] == "interrupted" and rec["interrupt"]["stage"] == "editing", rec
    assert not sim.book["ARTRN"]


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_a_reference_the_cell_did_not_keep_is_not_saved(doc_type, monkeypatch):
    """对方单号格少收了字（打丢前面的 0）：原来按数值比当成一样，存进去才报不符；现在占号之前就停。"""
    doc = next(d for d in samples() if d.doc_type == doc_type)
    draft = Draft("D1", doc_type, doc.date, doc.party_code, [Line("501780", "2", "90")], ref_no="0012")
    real = Engine.act
    monkeypatch.setattr(Engine, "act", lambda self, acts, *a, **k: real(self, [
        dict(x, text="12") if x.get("do") == "type" and x.get("text") == "0012" else x for x in acts], *a, **k))
    rec, sim = _run(draft)
    assert rec["outcome"] == "need_human" and not sim.book["ARTRN"] and not sim.book["APTRN"], rec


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


@pytest.mark.parametrize("number", ["IV", "IV997", "IV000012", "IV 6912999", "IV69 12999", "IV\u00a06912999"])
def test_a_number_the_cell_cannot_keep_is_left_to_express(account, number):
    """短号、带空格的：Express 离开单号格时会补 0，开工前就由 Express 编号，票面号原样进参考号栏（主会话 12-23）。"""
    assert _number(account, number) == ""


@pytest.mark.parametrize("number", ["IV0000012", "IV69/0012", "IV69A12", "IVTEST", "IV691207-001"])
def test_a_number_the_cell_keeps_is_still_the_document_number(account, number):
    assert _number(account, number) == number


@pytest.mark.parametrize("doc_type", ["IV", "HS"])
@pytest.mark.parametrize("tail", ["997", " 6912999", "V-2569/12-000124-ABCDEFGH"])
def test_a_number_left_to_express_is_entered_with_the_printed_one_as_reference(tmp_path, doc_type, tail):
    acct = build(tmp_path)
    _seed(acct, "ISRUN", [{"DOCTYP": doc_type, "PREFIX": doc_type, "DOCNUM": "0000010"}])
    draft = _sale(doc_type, doc_type + tail)
    party, lines, draft.docnum, draft.party_code, draft.lines = draft.party_code, draft.lines, "", "", []
    assert precheck.before_open(draft, {"items": []}, acct, book=DbfBook(acct)) is None
    draft.party_code, draft.lines = party, lines
    rec, sim = _run(draft)
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec
    assert (sim.book["ARTRN"][0]["DOCNUM"], sim.book["ARTRN"][0]["YOUREF"]) == (f"{doc_type}0000001", doc_type + tail)


def test_a_number_already_in_the_book_is_left_to_express(account):
    _seed(account, "ARTRN", [{"RECTYP": "3", "DOCNUM": "IV6912999", "CUSCOD": "C001"}])
    assert _number(account, "IV6912999") == ""
    assert _number(account, "IV6913000") == "IV6913000"
