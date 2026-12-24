# -*- coding: utf-8 -*-
"""代录现购 / 现销在付款页选付款方式（12-24）：先照旧存成付现金，再改这张、存第二次。中间断了不作废、不录第二张，说清账套里此刻是什么样；
配方里没写真机走通的单种一张都不录，付现金的单逐个按键同以前。"""
from __future__ import annotations

import copy
from dataclasses import replace

import pytest
import test_operator_resume as base
from _fake_payment import EDIT, PayBook, PayExpress

from companion.express_operator import contract as K
from companion.express_operator import payment
from companion.express_operator import recipe as R
from companion.express_operator.batch import Runner, no_lock
from companion.express_operator.draft import Draft, Line
from companion.express_operator.engine import Engine

WAYS = {"HP": ("TN", "BB", "03"), "HS": ("CQ", "", "04")}


def _recipe(forms=("HP", "HS"), resume=()):
    data = copy.deepcopy(R.load().data)
    data["payment_page"].update(forms=list(forms), resume=list(resume))
    return R.Recipe(data)


def _doc(kind="HP", paid=True, **more):
    party = "P001" if kind == "HP" else "CASH"
    way = dict(zip(("pay_prefix", "pay_bank", "pay_seq"), WAYS[kind])) if paid else {}
    return Draft("D1", kind, "2026-10-21", party, [Line("501780", "2", "50.00")], ref_no="RC-1" if kind == "HP" else "", **{**way, **more})


def _run(draft, *, recipe=None, background=True, **inject):
    recipe = recipe or _recipe()
    sim = PayExpress(recipe.data, inject=inject, background=background)
    engine = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None)
    return engine.run(draft), sim, engine


@pytest.mark.parametrize("background", [True, False])
@pytest.mark.parametrize("kind", ["HP", "HS"])
def test_the_document_is_saved_then_changed_to_the_chosen_method(kind, background):
    rec, sim, _engine = _run(_doc(kind), background=background)
    assert (rec["outcome"], rec["docnum"], rec["readback"]["ok"]) == ("saved", f"{kind}0000001", True), rec
    lines = sim.book["APRCPCQ" if kind == "HP" else "ARRCPCQ"]
    assert [row["CHQNUM"] for row in lines] == [f"{WAYS[kind][0]}{kind}0000001"]
    assert [row["BNKACC"] for row in sim.book["BKTRN"]] == ([WAYS[kind][1]] if WAYS[kind][1] else [])
    assert sim.edits == 1 and not sim.dialogs and not sim.editing and not sim.log.count(f"void {kind}0000001")
    assert not [key for key in sim.keys_sent if key in ("{ESC}", "%a")]  # 后台发不出 Alt；Esc 会存档


@pytest.mark.parametrize("kind", ["HP", "HS"])
def test_a_cash_document_is_entered_key_for_key_as_before(kind):
    """开关关着、开着，付现金的单都和没有付款页这回事时一样：同样的动作、不碰编辑和付款页。"""
    seen = []
    for recipe in (_recipe(()), _recipe()):
        sim = PayExpress(recipe.data, background=True)
        sent, real = [], sim.act
        sim.act = lambda actions, windows=True, sent=sent, real=real: (sent.append(copy.deepcopy(actions)), real(actions, windows))[1]
        rec = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None).run(_doc(kind, paid=False))
        assert rec["outcome"] == "saved" and sim.edits == 0 and "{F7}" not in sim.keys_sent
        seen.append(sent)
    assert seen[0] == seen[1] and not any(a.get("cmd") == EDIT or a.get("double") for batch in seen[0] for a in batch)


def test_a_kind_not_proven_in_express_is_not_opened_at_all():
    rec, sim, _engine = _run(_doc("HS"), recipe=_recipe(("HP",)))
    assert (rec["outcome"], rec["reason"]) == ("need_human", "unsupported") and sim.form is None and not sim.book["ARTRN"]


def test_nothing_is_open_yet_in_the_shipped_recipe():
    """第二次保存途中断掉的样子真机没验过之前，一种都不许开（主会话 12-24）。"""
    assert R.load().payment_page["forms"] == R.load().payment_page["resume"] == frozenset()
    assert not payment.allowed("HP") and not payment.allowed("HS")


def test_the_right_number_giving_the_wrong_method_is_not_saved():
    """序号对、选出来的不是要的方式：不存第二次，取消；重试还不对就停，账套里仍是完整的付现金。"""
    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    engine = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None)
    real = sim._press
    sim._press = lambda d, button: (sim.inject.update(pay_lands="05") if d["name"] == "methods" else None, real(d, button))[1]
    rec = engine.run(_doc())
    assert (rec["outcome"], rec["reason"]) == ("need_human", "payment_left") and "'PAHP0000001'" in rec["detail"]
    assert rec["partial"]["docnum"] == "HP0000001" and not rec.get("held") and rec["recheck"] and rec["voided"] == []
    assert sim.edits == 2 and not sim.editing and not sim.dialogs and not sim.book["APRCPCQ"]
    head, = sim.book["APTRN"]
    assert (head["CSHPAY"], head["CHQPAY"], head["DOCSTAT"]) == (107.0, 0.0, "N")


def test_one_slip_on_the_page_is_tried_once_more():
    rec, sim, _engine = _run(_doc(), pay_lands="05")
    assert rec["outcome"] == "saved" and sim.edits == 2 and [row["CHQNUM"] for row in sim.book["APRCPCQ"]] == ["TNHP0000001"]


@pytest.mark.parametrize("inject", [{"pay_page_shut": True}, {"pay_note_shut": True}])
def test_a_page_that_does_not_answer_leaves_the_cash_document_and_says_so(inject):
    rec, sim, _engine = _run(_doc(), **inject)
    assert (rec["outcome"], rec["reason"], rec["partial"]["docnum"]) == ("need_human", "payment_left", "HP0000001")
    assert not rec.get("held") and not sim.editing and len(sim.book["APTRN"]) == 1 and rec["voided"] == []


def test_trouble_during_the_second_save_is_never_called_a_plain_cash_document():
    """第二次保存途中：改了一半的带单号交人，Express 原样留着，不取消、不再试、不作废；没存进去、账套仍是付现金的也不说成没事。"""
    rec, sim, _engine = _run(_doc(), pay_save="half")
    assert (rec["outcome"], rec["reason"], rec["held"]) == ("need_human", "partial_saved", True)
    assert rec["partial"]["docnum"] == "HP0000001" and "cash" not in rec["partial"]
    assert sim.edits == 1 and sim.dialogs[-1]["name"] == "odd" and sim.book["APTRN"][0]["DOCSTAT"] == "N"
    rec, sim, _engine = _run(_doc(), pay_save="ignored")
    assert (rec["outcome"], rec["reason"], sim.edits) == ("need_human", "partial_saved", 1)


def test_a_stop_while_on_the_page_leaves_the_cash_document():
    from companion.express_operator.engine import Stopped

    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    asked = []

    def presence():
        if sim.page and not asked:
            asked.append(1)
            raise Stopped("stopped")

    rec = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None, presence=presence).run(_doc())
    assert asked and rec["reason"] == "payment_left" and sim.edits == 1 and not sim.editing and not rec.get("held")


class Rig(base.Rig):
    """宿主整条：断在空档里、再交。``cut`` = 第一次存完就让 CC 没了。"""

    def __init__(self, tmp_path, monkeypatch, *, resume=()):
        monkeypatch.setattr(base, "RECIPE", _recipe(resume=resume))
        super().__init__(tmp_path)
        self.sim = PayExpress(base.RECIPE.data)
        self.book = PayBook(self.sim)

    def job(self):
        return {"doctype": "HP", "docdate_be": "691021", "ref_no": "RC-1", "supplier": {"code": "P001"}, "entry_mode": "operator", "payload_version": 30,
                "items": [{"code": "501780", "qty": "2", "unit_price": "50.00"}], "pay_method": {"prefix": "TN", "account": "X", "bank": "BB", "seq": "03"},
                "operator": {"batch": {"id": "b1", "index": 1, "total": 1, "doc": "D1"}}}


@pytest.fixture(autouse=True)
def _no_precheck(monkeypatch):
    from companion.express_operator.host import Host

    monkeypatch.setattr(Host, "precheck", staticmethod(lambda *_a, **_k: None), raising=False)


def _left_as_cash(rig, monkeypatch):
    from companion.express_operator import payment_page

    real = payment_page.finish
    monkeypatch.setattr(payment_page, "finish", lambda engine: (_ for _ in ()).throw(RuntimeError("killed")))
    host = rig.host()
    first = host.handle("t1", rig.job(), rig.st)
    monkeypatch.setattr(payment_page, "finish", real)
    rig.sim.alive, rig.sim.editing = True, False
    return rig.host(), first


@pytest.mark.parametrize("resume", [False, True])
def test_a_document_left_as_cash_is_never_entered_twice(tmp_path, monkeypatch, resume):
    rig = Rig(tmp_path, monkeypatch, resume=("HP",) if resume else ())
    host, _first = _left_as_cash(rig, monkeypatch)
    again = host.handle("t2", rig.job(), rig.st)
    assert len(rig.sim.book["APTRN"]) == 1 and rig.sim.book["APTRN"][0]["DOCSTAT"] == "N"
    if resume:   # 走通了的单种：按单号找回来补完，单号不变
        assert (again["status"], again["docnum"], rig.sim.finds) == ("saved", "HP0000001", 1), again
        assert [row["CHQNUM"] for row in rig.sim.book["APRCPCQ"]] == ["TNHP0000001"] and "partial" not in again["meta"]
    else:        # 没走通：带单号交人，说清记的是付现金
        assert (again["status"], again["reason"]) == ("human", "payment_left") and rig.sim.finds == 0
        assert again["meta"]["partial"]["docnum"] == "HP0000001" and again["meta"]["partial"]["missing"] == ["payment"]


def test_one_a_person_has_already_changed_is_recognised(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _first = _left_as_cash(rig, monkeypatch)
    head, = rig.sim.book["APTRN"]
    head.update(CSHPAY=0.0, CHQPAY=107.0, CHQPAS=107.0)
    rig.sim.book["APRCPCQ"].append({"_row": 0, "_del": False, "RCPNUM": "HP0000001", "CHQNUM": "TNHP0000001", "PAYAMT": 107.0})
    rig.sim.book["BKTRN"].append({"_row": 0, "_del": False, "VOUCHER": "HP0000001", "BNKACC": "BB", "NETAMT": 107.0})
    again = host.handle("t2", rig.job(), rig.st)
    assert (again["status"], again["docnum"], rig.sim.edits) == ("saved", "HP0000001", 0)


def test_express_dying_in_the_second_save_says_what_the_book_holds(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    rig.sim.inject["pay_save"] = "dead"
    out = rig.host().handle("t1", rig.job(), rig.st)
    assert out["status"] == "human" and out["reason"] != "payment_left" and out["meta"]["partial"]["docnum"] == "HP0000001"
    assert len(rig.sim.book["APTRN"]) == 1 and rig.sim.edits == 1


def test_money_cells_need_one_clear_row():
    from decimal import Decimal

    from companion.express_operator.payment_page import money_cells

    def row(top, *texts):
        return [{"hwnd": top * 10 + n, "cls": "Edit", "rect": [n * 100, top, n * 100 + 90, top + 28], "text": text} for n, text in enumerate(texts)]

    total, none = Decimal("1070.00"), Decimal(0)
    page = row(44, "0.00", "1,070.00", "0.00", "0.00")
    assert money_cells(page + row(80, "1,070.00"), total, none) == (441, 442)
    assert money_cells(page + row(90, "0.00", "1,070.00", "0.00"), total, none) is None
    assert money_cells(row(44, "0.00", "", "1,070.00"), total, none) is None


assert K.level("payment_left") == K.HUMAN and Runner and no_lock and replace
