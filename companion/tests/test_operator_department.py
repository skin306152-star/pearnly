# -*- coding: utf-8 -*-
"""代录填表头「แผนก」（部门，12-18 原生实录 `代录部门格实录-1218`）：在假 Express 上回放。

三种情形（主会话 12-18 定）：
- 载荷 ``depcod``（选了部门）：清掉单据簿预填后键入这个码，读回单头 / 明细的 DEPCOD 是它；
- 载荷 ``depcod_none``（选了「不记部门」）：主动清空这一格，读回为空——Express 新建时会预填单据簿默认，不清就会带着它保存；
- 都没带（没选 / 账套没有部门）：不碰这一格，Express 的单据簿默认照常生效（同直写旧口径）。
进项（RR / HP）、销项（IV / HS）都要；泰文部门码照其它格的泰文一样输入（``type`` → 非 ASCII 走粘贴）；码不在部门主档弹查找框 → 停下、
原因「部门在 Express 里没有」，不在框里选。"""
from __future__ import annotations

import pytest
from _fake_express import FakeBook, FakeExpress, FakeSite

from companion.express_operator import book as B
from companion.express_operator import recipe as R
from companion.express_operator.draft import Draft, Line, from_payload
from companion.express_operator.engine import Engine
from companion.express_operator.helper import ComputerUseHelper, NoHelper

RECIPE = R.load()
DOCS = {"RR": ("P001", "INV-D1"), "HP": ("P002", "RC-D1"), "IV": ("5001", ""), "HS": ("CASH", "")}


def draft(doc_type, **dept) -> Draft:
    party, ref = DOCS[doc_type]
    return Draft(f"D-{doc_type}", doc_type, "2026-10-20", party, [Line("501780", "2", "100.00")], ref_no=ref, **dept)


def run(d, **fake):
    sim = FakeExpress(RECIPE.data, **fake)
    site = FakeSite(sim)
    site.draft = d
    engine = Engine(sim, RECIPE, FakeBook(sim), helper=ComputerUseHelper(site, sleep=lambda _s: None),
                    evidence=lambda *_a: None, sleep=lambda _s: None)
    return engine.run(d), sim


def depcods(sim, docnum):
    table = "APTRN" if docnum[:2] in ("RR", "HP") else "ARTRN"
    return ({r["DEPCOD"] for r in sim.book[table] if r["DOCNUM"] == docnum}
            | {r["DEPCOD"] for r in sim.book["STCRD"] if r["DOCNUM"] == docnum}
            | {r["DEPCOD"] for r in sim.book["ISVAT"] if r["DOCNUM"] == docnum})


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_a_chosen_department_replaces_the_book_default_and_reads_back(doc_type):
    rec, sim = run(draft(doc_type, department="02"), inject={"dept_default": "01"})
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert depcods(sim, rec["docnum"]) == {"02"}  # 清掉预填的 01 再打，不接在后面


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_no_department_clears_the_book_default_and_reads_back_empty(doc_type):
    rec, sim = run(draft(doc_type, department_none=True), inject={"dept_default": "01"})
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert depcods(sim, rec["docnum"]) == {""}


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_without_a_choice_the_book_default_stays(doc_type):
    rec, sim = run(draft(doc_type), inject={"dept_default": "01"})
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert depcods(sim, rec["docnum"]) == {"01"}  # 不碰这一格：Express 单据簿默认生效


@pytest.mark.parametrize("doc_type", ["RR", "IV"])
def test_a_thai_department_code_is_entered_like_other_thai_text(doc_type):
    rec, sim = run(draft(doc_type, department="ขาย2"))
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert depcods(sim, rec["docnum"]) == {"ขาย2"}


@pytest.mark.parametrize("doc_type", ["RR", "IV"])
def test_a_department_missing_from_the_master_stops_without_picking(doc_type):
    rec, sim = run(draft(doc_type, department="ZZ"))
    assert rec["outcome"] == "blocked" and rec["reason"] == "department_missing"
    assert not sim.dialogs and not sim.editing  # 查找框按「ยกเลิก」关，不选第一项


def test_readback_compares_the_department_only_when_it_was_chosen():
    d = draft("RR", department="02")
    head = {"DOCNUM": "RR1", "DOCDAT": "2026-10-20", "SUPCOD": "P001", "REFNUM": "INV-D1", "NETVAL": 200.0,
            "VATAMT": 14.0, "NETAMT": 214.0, "DEPCOD": "01"}
    line = {"DOCNUM": "RR1", "SEQNUM": "1", "STKCOD": "501780", "TRNQTY": 2.0, "UNITPR": 100.0, "TRNVAL": 200.0, "DEPCOD": "01"}
    rows = {"APTRN": [head], "STCRD": [line], "ISVAT": [{"DOCNUM": "RR1", "AMT01": 200.0, "VAT01": 14.0}]}
    fields = {diff["field"] for diff in B.compare(d, rows)["diffs"]}
    assert {"department", "line1.department"} <= fields
    assert not {"department", "line1.department"} & {diff["field"] for diff in B.compare(draft("RR"), rows)["diffs"]}


def test_the_payload_keys_become_the_draft_department():
    base = {"doctype": "RR", "docdate_be": "691020", "supplier": {"code": "P001"},
            "items": [{"code": "501780", "qty": 1, "unit_price": 10}]}
    chosen = from_payload("a", {**base, "depcod": "02"})
    assert (chosen.department, chosen.department_none) == ("02", False)
    none = from_payload("b", {**base, "depcod_none": True})
    assert (none.department, none.department_none) == ("", True)
    plain = from_payload("c", base)
    assert (plain.department, plain.department_none) == ("", False)


def test_the_department_field_is_not_required_when_probing_a_book():
    # 表头没有「แผนก」的账套（没开部门）探路照样通过，不整类停成 recipe_mismatch
    for doc_type in ("RR", "HP", "IV", "HS"):
        form = RECIPE.form(doc_type)
        assert "แผนก" in form.values and "แผนก" not in form.required_labels()


# ── 后台做法（12-19 真机测试机 1，CC 1.12.43：「不记部门」报 background mode has no modifier keys，停下未保存）──
def run_background(d, **fake):
    sim = FakeExpress(RECIPE.data, background=True, **fake)
    site = FakeSite(sim)
    site.draft = d
    engine = Engine(sim, RECIPE, FakeBook(sim), helper=ComputerUseHelper(site, sleep=lambda _s: None),
                    evidence=lambda *_a: None, sleep=lambda _s: None)
    return engine.run(d), sim


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_in_background_mode_no_department_clears_the_book_default(doc_type):
    """后台做法下「全选后删除」（``{HOME}+{END}{DEL}``）照样清空单据簿预填的部门：后台按键层认得全选再接着发键。"""
    rec, sim = run_background(draft(doc_type, department_none=True), inject={"dept_default": "01"})
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert depcods(sim, rec["docnum"]) == {""}


@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_in_background_mode_a_chosen_department_replaces_the_book_default(doc_type):
    rec, sim = run_background(draft(doc_type, department="02"), inject={"dept_default": "01"})
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert depcods(sim, rec["docnum"]) == {"02"}


# ── 「不记部门」清空成功读回来就是空，不算读不到（D-37：每张都去看一次图，AI 接不上时整张停下）──
@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("default", ["01", ""])
@pytest.mark.parametrize("doc_type", ["RR", "HP", "IV", "HS"])
def test_no_department_is_entered_without_looking_at_the_screen(doc_type, default, background):
    rec, sim = (run_background if background else run)(draft(doc_type, department_none=True), inject={"dept_default": default})
    assert rec["outcome"] == "saved" and rec["readback"]["ok"]
    assert (rec["shots_ai"], rec["checkpoints"]) == (0, 0) and "unreadable" not in rec["layers"]
    assert depcods(sim, rec["docnum"]) == {""}


@pytest.mark.parametrize("doc_type", ["RR", "IV"])
def test_no_department_does_not_need_the_ai(doc_type):
    d = draft(doc_type, department_none=True)
    sim = FakeExpress(RECIPE.data, inject={"dept_default": "01"})
    rec = Engine(sim, RECIPE, FakeBook(sim), helper=NoHelper(), evidence=lambda *_a: None, sleep=lambda _s: None).run(d)
    assert rec["outcome"] == "saved" and depcods(sim, rec["docnum"]) == {""}


def test_a_screen_that_gives_no_text_is_still_looked_at(monkeypatch):
    monkeypatch.setattr(Engine, "seen", staticmethod(lambda _st: ("none", "")))
    rec, _sim = run(draft("RR", department_none=True), inject={"dept_default": "01"})
    assert rec["checkpoints"] == 1


@pytest.mark.parametrize("doc_type", ["RR", "IV"])
def test_a_department_left_in_a_field_that_reads_blank_is_caught_in_the_ledger(monkeypatch, doc_type):
    """清空没生效、这一格又偏偏读成空：保存前看不出，存后读账套比部门拦下，交人。"""
    step, state = Engine.step, Engine.state

    def no_clear(self, where, actions, *args, **kwargs):
        if where == "header.แผนก" and any("{DEL}" in str(action.get("text")) for action in actions):
            self._blind = True
            return None
        return step(self, where, actions, *args, **kwargs)

    def blank(self):
        found = state(self)
        if not getattr(self, "_blind", False):
            return found
        self._blind = False
        return {**found, "focus": {**(found.get("focus") or {}), "text": ""}}

    monkeypatch.setattr(Engine, "step", no_clear)
    monkeypatch.setattr(Engine, "state", blank)
    rec, _sim = run(draft(doc_type, department_none=True), inject={"dept_default": "01"})
    assert (rec["outcome"], rec["reason"]) == ("need_human", "readback_mismatch")
    assert {"department", "line1.department"} <= {diff["field"] for diff in rec["readback"]["diffs"]}
