# -*- coding: utf-8 -*-
"""单头底部两格（单头折扣、税率）补的几条：凑整留在单头之后，下一张、别的对方都不带出折扣；没有税的单不碰税率；现购同样能录税率 0 的供应商
（12-22 原生样本 RR0000668 / RR0000670 / IV0000603，``原生税率与折扣记录.md``）。走格本身在 ``test_operator_engine`` 里测。"""
from __future__ import annotations

import copy

import pytest
from _fake_express import FakeBook, FakeExpress, samples

from companion.express_operator import recipe as R
from companion.express_operator.book import compare
from companion.express_operator.draft import Draft, Line, fit_lines
from companion.express_operator.engine import Engine

RECIPE = R.load()


@pytest.fixture(autouse=True, params=[False, True], ids=["enter", "click"])
def clicks(request, monkeypatch):
    """底部合计区两种走法都要对：按回车走过去、直接点过去（D-98）。"""
    data = copy.deepcopy(R.load().data)
    data["field_click"]["verified"] = request.param
    monkeypatch.setattr(f"{__name__}.RECIPE", R.Recipe(data))
    return request.param


class CarryingExpress(FakeExpress):
    """存盘后把各行的折扣记成这件物料下次的默认折扣。"""

    def _save(self):
        editing = self.editing
        super()._save()
        if editing and not self.editing:
            for row in self.saved_grid:
                if row.get("item"):
                    self.carried[row["item"]] = row.get("disc", "")


def _run(drafts, rates=None, prefilled=""):
    sim = CarryingExpress(RECIPE.data)
    sim.party_rates = dict(rates or {})
    if prefilled:
        command = sim._command

        def new(cmd):
            editing = sim.editing
            command(cmd)
            if sim.editing and not editing:
                sim.foot["disc"] = prefilled

        sim._command = new
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock)
    return [engine.run(draft) for draft in drafts], sim


def _rounded(doc):
    draft = Draft(doc.doc_id, doc.doc_type, doc.date, doc.party_code,
                  [Line("501780", "120", "15.8925", want="1907.10"), Line("500310", "2", "100")], ref_no=doc.ref_no)
    assert fit_lines(draft, 3, 1) == [] and draft.head_disc == "0.06"
    return draft


def test_the_next_document_of_another_party_gets_no_discount_from_a_rounded_one():
    for doc, other in ((samples()[0], "P002"), (samples()[2], "CASH")):
        recs, sim = _run([_rounded(doc), Draft("NEXT", doc.doc_type, doc.date, other, [Line("501780", "3", "90")])])
        assert [rec["outcome"] for rec in recs] == ["saved", "saved"], [rec.get("detail") for rec in recs]
        assert all(rec["readback"]["ok"] for rec in recs) and not sim.carried["501780"]
        heads = sim.book["APTRN" if doc.side == "purchase" else "ARTRN"]
        assert [head["DISCAMT"] for head in heads] == [0.06, 0.0]


def test_a_document_that_mixes_exempt_and_taxable_lines_keeps_the_difference_on_its_line():
    draft = Draft("D1", "RR", "2026-10-20", "P001",
                  [Line("501780", "120", "15.8925", want="1907.10"), Line("500310", "2", "100", exempt=True)])
    assert fit_lines(draft, 3, 1) == [] and (draft.lines[0].disc, draft.head_disc) == ("0.06", "")


def test_the_header_discount_is_read_back():
    draft = _rounded(samples()[0])
    recs, sim = _run([draft])
    sim.book["APTRN"][0]["DISCAMT"] = 0.05
    assert [diff["field"] for diff in compare(draft, sim.book, recs[0]["docnum"])["diffs"]] == ["head_disc"]


def test_a_discount_express_prefills_in_the_header_is_cleared():
    """对方档上有默认单头折扣（APMAS / ARMAS 的 DISC）时 Express 会带出来；单据上没有就清掉，不等到存盘前才发现合计不对、作废占号。"""
    for doc in samples():
        recs, sim = _run([doc], prefilled="5")
        assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"], (doc.doc_type, recs[0].get("detail"))
        assert not sim.foot["disc"]


def test_a_cash_purchase_takes_the_invoice_rate_and_a_document_without_vat_leaves_the_rate_alone():
    cash = samples()[1]
    cash.tax_rate = "7"
    recs, sim = _run([cash], rates={cash.party_code: "0.00"})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"], recs[0].get("detail")
    assert sim.book["APTRN"][0]["VATRAT"] == 7.0
    free = samples()[0]
    free.expected = {"net": "671.00", "vat": "0.00", "total": "671.00"}
    recs, sim = _run([free], rates={free.party_code: "0.00"})
    assert recs[0]["outcome"] == "saved" and recs[0]["readback"]["ok"] and "rate" not in sim.foot, recs[0].get("detail")


def test_a_form_without_the_cell_stops_without_taking_a_number():
    """表单没有要填的格、或光标跳过了它：不能一直按回车走进明细（一进去就占号）。"""
    for missing in (True, False):
        draft = samples()[0]
        draft.tax_rate = "7"
        sim = CarryingExpress(RECIPE.data, inject={"click_ignored": True})
        footer, enter = sim.footer, sim._enter
        if missing:
            sim.footer = lambda: [cell for cell in footer() if cell["label"] != "ภาษีมูลค่าเพิ่ม"]
        else:
            sim._enter = lambda: sim.do({"do": "grid_click"}) if sim.focus and sim.focus[0] == "foot" else enter()
        rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
        assert rec["outcome"] == "need_human" and not rec["voided"] and not sim.book["APTRN"], rec["detail"]
        assert "header.footer" in rec["detail"] and not sim.editing


def test_a_book_with_vat_by_item_has_its_rate_cell_left_of_the_percent_sign():
    """12-22 真机 NLTTEST：税率格左边没有字、「%=」在右边；填法与别的账套一样，进明细前填。"""
    def run(**inject):
        draft = samples()[0]
        draft.tax_rate = "7"
        sim = CarryingExpress(RECIPE.data, inject={"per_item_vat": True, **inject})
        sim.party_rates = {draft.party_code: "0.00"}
        return Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft), sim

    rec, sim = run()
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], (rec["detail"], rec["readback"])
    assert sim.book["APTRN"][0]["VATRAT"] == 7.0 and sim.book["APTRN"][0]["VATAMT"] > 0
    # 认不出税率格（右边也没有「%=」）：进明细前就停，不占号
    sim_row, FakeExpress.per_item_row = FakeExpress.per_item_row, lambda self: []
    try:
        rec, sim = run()
    finally:
        FakeExpress.per_item_row = sim_row
    assert rec["outcome"] != "saved" and not sim.book["APTRN"]


@pytest.mark.parametrize("disc, tax", [("0.06", "7"), ("", "7"), ("0.06", "")])
@pytest.mark.parametrize("ignored", [False, True])
def test_the_walk_that_makes_express_send_a_tab_is_not_taken_when_the_cells_take_a_click(clicks, ignored, disc, tax):
    """D-98：从定金单格起按回车，Express 会补发真键盘的 Tab、落到人正在用的窗口。点过去就不走那一段；格子不收点击的照旧走回车，照样录对。"""
    draft = _rounded(samples()[0]) if disc else samples()[0]
    draft.tax_rate = tax
    sim = CarryingExpress(RECIPE.data, inject={"click_ignored": ignored, "disc_sticks": 99})
    sim.party_rates = {draft.party_code: "0.00" if tax else "7.00"}
    enter, pressed = sim._enter, []

    def counted():
        if sim.focus and sim.focus[0] == "foot":
            pressed.append(sim.foot_key())
        enter()

    sim._enter = counted
    rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
    assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec.get("detail")
    head = sim.book["APTRN"][0]
    assert (head["VATRAT"], head["DISCAMT"]) == (7.0, float(disc or 0))
    if clicks and not ignored:
        assert pressed == ([] if tax else ["disc"])
    else:
        assert pressed


def test_a_click_express_handles_late_is_not_followed_by_an_enter(clicks):
    """Express 卡住时点击排着队：恢复后先处理点击。这时不能已经跟着一下回车，光标会走过头。"""
    if not clicks:
        return
    for op in ("field_click", "grid_click"):
        draft = samples()[0]
        draft.tax_rate = "7"
        sim = CarryingExpress(RECIPE.data)
        sim.party_rates = {draft.party_code: "0.00"}
        act, late, enters = sim.do, [], []

        def do(a, act=act, late=late, enters=enters, op=op, sim=sim):
            if late and sim.now >= late[0][0]:
                act(late.pop()[1])
            if a["do"] == op and not enters:
                late.append((sim.now + 8, a))
                enters.append(0)
                return {"xy": [210, 471]}
            if a["do"] == "keys" and "ENTER" in a["text"] and late:
                enters.append(1)
            return act(a)

        sim.do = do
        rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
        assert rec["outcome"] == "saved" and rec["readback"]["ok"] and enters == [0], (op, rec.get("detail"))


def test_when_only_the_first_cell_takes_the_click_the_rest_is_still_reached(clicks):
    """先点折扣、后点税率（照表单的先后）：后一格不收点击，按回车往后走仍到得了。"""
    draft = samples()[0]
    draft.tax_rate = "7"
    sim = CarryingExpress(RECIPE.data)
    sim.party_rates = {draft.party_code: "0.00"}
    command, act, order = sim._command, sim.do, []

    def new(cmd):
        editing = sim.editing
        command(cmd)
        if sim.editing and not editing:
            sim.foot["disc"] = "5"   # 对方档带出的默认折扣，要清掉

    def do(a):
        if a["do"] == "field_click":
            order.append(a["hwnd"])
            if len(order) > 1:
                return {"clicked": a["hwnd"]}
        return act(a)

    sim._command, sim.do = new, do
    rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
    assert rec["outcome"] == "saved" and rec["readback"]["ok"] and order == sorted(order), rec.get("detail")


def test_a_box_met_on_the_way_stops_only_this_document(clicks):
    """点过去时弹出配方外的框：同按回车走过去一样交接手、只停这一张，不停整批。"""
    if not clicks:
        return
    draft = samples()[0]
    draft.tax_rate = "7"
    sim = CarryingExpress(RECIPE.data)
    sim.party_rates = {draft.party_code: "0.00"}
    act = sim.do

    def do(a):
        out = act(a)
        if a["do"] == "field_click":
            sim.dialog("odd", "ExpressI", "คำถามที่ไม่รู้จัก", buttons=("ตกลง", "ยกเลิก"))
        return out

    sim.do = do
    rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
    assert rec["outcome"] == "need_human" and "header." in rec["detail"] and not rec.get("stop_batch"), rec


def test_a_line_the_ai_already_entered_is_not_typed_again(clicks, monkeypatch):
    if not clicks:
        return
    draft = samples()[0]
    draft.tax_rate = "7"
    sim = CarryingExpress(RECIPE.data)
    sim.party_rates = {draft.party_code: "0.00"}
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock)
    typed, item_x = [], []
    monkeypatch.setattr(engine, "_into_lines", lambda *_a: setattr(engine, "_line_recovered", True))
    monkeypatch.setattr(engine, "_type_cell", lambda where, *_a, **_k: typed.append(where))
    engine.begin(draft)
    engine._cell = lambda: {"rect": [100, 500, 240, 528], "cls": "Edit", "hwnd": 5000}
    engine._onto_item_column = lambda _w, _t, x: item_x.append(x) or (_ for _ in ()).throw(RuntimeError("second line"))
    try:
        engine.enter_lines()
    except RuntimeError:
        assert item_x == [101]
    assert typed == [] and engine._lines_done >= 1


def test_nothing_is_typed_until_the_cursor_has_left_the_totals(clicks):
    """12-24 真机：光标还留在单头，物料码就打进去了。没离开就再按一下回车；始终离不开就停下，什么都不打、不占号。"""
    if not clicks:
        return
    for stuck, ways in ((1, [("click", False), ("enter", True)]), (99, [("click", False), ("enter", False)])):
        draft = samples()[0]
        draft.tax_rate = "7"
        sim = CarryingExpress(RECIPE.data)
        sim.party_rates = {draft.party_code: "0.00"}
        act, left = sim.do, [stuck]

        def do(a, act=act, left=left):
            if a["do"] == "grid_click" and left[0]:
                left[0] -= 1
                return {"xy": [210, 471]}
            return act(a)

        sim.do = do
        rec = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None, clock=sim.clock).run(draft)
        assert [(e["way"], e["ok"]) for e in rec["events"] if e["kind"] == "into_lines"] == ways
        if stuck == 1:
            assert rec["outcome"] == "saved" and rec["readback"]["ok"], rec.get("detail")
        else:
            assert rec["outcome"] == "need_human" and not sim.book["APTRN"] and not sim.editing and "totals" in rec["detail"]
