# -*- coding: utf-8 -*-
"""代录现购 / 现销在付款页选付款方式（12-24）：先照旧存成付现金，再改这张、存第二次。中间断了不作废、不录第二张，说清账套里此刻是什么样；
配方里没写真机走通的单种一张都不录，付现金的单逐个按键同以前。"""
from __future__ import annotations

import copy
from dataclasses import replace

import pytest
import test_operator_resume as base
from _fake_payment import ACCOUNT, EDIT, PayBook, PayExpress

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
    way = dict(zip(("pay_prefix", "pay_bank", "pay_seq"), WAYS[kind]), pay_account=ACCOUNT) if paid else {}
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
    assert [event["ok"] for event in rec["events"] if event["kind"] == "payment_page"] == [True]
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


def test_a_method_on_the_cash_account_goes_through_the_page_too(monkeypatch):
    import _fake_payment

    monkeypatch.setattr(_fake_payment, "ACCOUNT", _fake_payment.CASH)
    rec, sim, _engine = _run(_doc(pay_account=_fake_payment.CASH, pay_is_cash=True))
    assert (rec["outcome"], sim.edits) == ("saved", 1) and [row["CHQNUM"] for row in sim.book["APRCPCQ"]] == ["TNHP0000001"], rec


def test_a_kind_not_proven_in_express_is_not_opened_at_all():
    rec, sim, _engine = _run(_doc("HS"), recipe=_recipe(("HP",)))
    assert (rec["outcome"], rec["reason"]) == ("need_human", "unsupported") and sim.form is None and not sim.book["ARTRN"]


def test_only_the_kinds_walked_through_in_express_are_open_in_the_shipped_recipe():
    """现购、现销连同「断了按单号补完」12-26 真机都走通了才开（主会话 12-26）；别的单种没走过，不许混进来，补完也不许比录的多。"""
    page = R.load().payment_page
    assert page["forms"] == page["resume"] == frozenset({"HP", "HS"})
    assert page["banked"] == frozenset({"HP", "HS"})   # 挂银行户头的：现购 12-26、现销 12-27 真机走通
    assert payment.allowed("HP") and payment.allowed("HS") and not any(payment.allowed(kind) for kind in ("RR", "IV", "SR", "GR", "", None))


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
    rec, sim, _engine = _run(_doc(), pay_save="cash_journal")   # 单头、方式行、银行流水都改了，凭证还贷现金：不报录成
    assert (rec["outcome"], rec["reason"], rec["partial"]["missing"]) == ("need_human", "partial_saved", ["payment"])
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
                "items": [{"code": "501780", "qty": "2", "unit_price": "50.00"}], "pay_method": {"prefix": "TN", "account": ACCOUNT, "bank": "BB", "seq": "03"},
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


@pytest.mark.parametrize("at", ["batch", "document"])
def test_a_document_whose_book_cannot_be_counted_waits_and_is_entered_later(tmp_path, monkeypatch, at):
    """开录前数不到行数（D-265）：一个字不录，按「等账套」放回，不标可能录过；同一件再派来，数得到了就录好，只录一张。"""
    from companion.account_write_lock import Busy

    rig = Rig(tmp_path, monkeypatch)
    calls, shut = [], [True]

    def opening_counts(needed, sleep=None):
        calls.append(tuple(needed))
        if shut[0] and ("GLJNLIT" in needed) == (at == "document"):
            raise Busy("rows not counted before entry: GLJNLIT")
        return rig.book.counts()

    rig.book.opening_counts = opening_counts
    host = rig.host()
    for _again in range(2):
        first = host.handle("t1", rig.job(), rig.st)
        assert (first["status"], first["reason"]) == ("waiting", "account_busy") and "maybe_written" not in first["meta"]
        assert rig.heads() == [] and not rig.sim.editing
    shut[0] = False
    done = host.handle("t1", rig.job(), rig.st)
    assert done["status"] == "saved" and len(rig.heads()) == 1
    assert set(calls[-1]) == {"APTRN", "ARTRN", "STCRD", "ISVAT", "GLJNL", "APRCPCQ", "ARRCPCQ", "BKTRN", "GLJNLIT"}


@pytest.mark.parametrize("at", ["batch", "document"])
def test_stop_pressed_while_waiting_for_the_book_really_stops(tmp_path, monkeypatch, at):
    """等账套那几秒里点停止：当场停，不会说了停、等到了又接着录进账套。"""
    rig = Rig(tmp_path, monkeypatch)
    said = []

    def opening_counts(needed, sleep=None):
        if ("GLJNLIT" in needed) == (at == "document") and not said:
            runner = host.runners["b1"]
            said.append(runner.stop_now())
            sleep(10.0)   # 等着的时候点的；放开以后数得到了
        return rig.book.counts()

    rig.book.opening_counts = opening_counts
    host = rig.host()
    first = host.handle("t1", rig.job(), rig.st)
    assert said == [False] and first["status"] == "stopped" and rig.heads() == []
    assert host.handle("t2", rig.job(), rig.st)["status"] == "saved" and len(rig.heads()) == 1   # 人再点继续（新写账件）：照常录一张


def test_a_form_that_does_not_match_leaves_nothing_being_entered(tmp_path, monkeypatch):
    """探路对不上、这张交了人：不再显示正在录它，这时点停止当场停下（后面还有单、批次开着）。"""
    from companion.express_operator.host import Host

    rig = Rig(tmp_path, monkeypatch)
    payload = rig.job()
    payload["operator"]["batch"]["total"] = 2

    def factory(*args, **kwargs):
        runner, parts = rig.factory(*args, **kwargs)
        runner.probe = lambda _kind: {"ok": False, "missing": ["party"]}
        return runner, parts

    host = Host(rig.tmp, factory=factory)
    assert host.handle("t1", payload, rig.st)["reason"] == "recipe_mismatch"
    runner = host.runners["b1"]
    assert runner.state.current == "" and runner.stop_now() is True and rig.heads() == []


def test_stop_pressed_while_express_is_being_opened_stops_before_entry(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    rig.book.opening_counts = lambda needed, sleep=None: (host.runners["b1"].stop_now() if "GLJNLIT" in needed else None) and None or rig.book.counts()
    host = rig.host()
    assert host.handle("t1", rig.job(), rig.st)["status"] == "stopped" and rig.heads() == []


def test_the_book_is_counted_once_for_a_document_and_the_engine_uses_that_count(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    seen = []
    rig.book.opening_counts = lambda needed, sleep=None: seen.append("GLJNLIT" in needed) or rig.book.counts()
    host = rig.host()
    rig.before_run = lambda draft: seen.append("run")
    assert host.handle("t1", rig.job(), rig.st)["status"] == "saved"
    assert seen == [False, True, "run"]   # 批次开始一次、这张一次；引擎不再自己数
    runner = host.runners.get("b1")
    assert runner is None or runner.engine._before == runner.state.doc("D1").counts_before


def test_a_start_that_was_not_counted_goes_to_a_person_with_a_clear_reason(tmp_path, monkeypatch):
    """上次开录前没记下付款方式的表、这次改选了付款方式：弄不清录没录过，说清原因交人，不重录、不说成认不出的画面。"""
    from companion.express_operator import book as B

    rig = Rig(tmp_path, monkeypatch)
    host, first = _left_as_cash(rig, monkeypatch)
    before = len(rig.heads())
    monkeypatch.setattr(B, "state_of", lambda *_a: (_ for _ in ()).throw(B.Uncounted("rows before entry unknown: BKTRN")))
    again = host.handle("t2", rig.job(), rig.st)
    assert (again["status"], again["reason"]) == ("human", "readback_mismatch") and "BKTRN" in again["detail"]
    assert len(rig.heads()) == before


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
    assert (again["status"], again["reason"]) == ("human", "partial_saved")   # 凭证还记在现金上：没改完
    assert again["detail"].startswith("bank ledger")   # 付款方式挂着银行户头：站点多说一句核对银行流水
    rig.sim.book["GLJNLIT"][0]["ACCNUM"] = ACCOUNT
    again = host.handle("t3", rig.job(), rig.st)
    assert (again["status"], again["docnum"], rig.sim.edits) == ("saved", "HP0000001", 0)


def test_express_dying_in_the_second_save_says_what_the_book_holds(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    rig.sim.inject["pay_save"] = "dead"
    out = rig.host().handle("t1", rig.job(), rig.st)
    assert out["status"] == "human" and out["reason"] != "payment_left" and out["meta"]["partial"]["docnum"] == "HP0000001"
    assert len(rig.sim.book["APTRN"]) == 1 and rig.sim.edits == 1


@pytest.mark.parametrize("where", ["entry", "page"])
def test_a_cc_restart_never_voids_a_document_that_was_already_saved(tmp_path, monkeypatch, where):
    """CC 在付款页上没了：重启后收拾 Express 只取消这次修改，存好的那张不作废。还没存过的照旧作废。"""
    from companion.express_operator import payment_page

    rig = Rig(tmp_path, monkeypatch)
    sim = rig.sim
    if where == "page":
        monkeypatch.setattr(payment_page, "_cancel", lambda *_a: False)
        monkeypatch.setattr(payment_page, "money_cells", lambda *_a: (_ for _ in ()).throw(RuntimeError("killed")))
        rig.host().handle("t1", rig.job(), rig.st)
        assert sim.editing and sim.edited and sim.book["APTRN"][0]["NETAMT"] == 107.0
    draft = _doc()
    engine = Engine(sim, base.RECIPE, rig.book, sleep=lambda _s: None)
    engine.begin(draft)
    engine._before = {name: 0 for name in PayBook.TABLES}
    if where == "entry":
        engine.ensure_form("HP")
        engine.command("new")
        sim.head.update({"ผู้จำหน่าย": "P001", "เลขที่บิล": "RC-1", "วันที่": "20261021"})
        sim.grid = [{"item": "501780", "qty": "2", "price": "50.00", "loc": "01"}]
        sim._prewrite()
    voided = engine.settle_open()
    head, = sim.book["APTRN"]
    assert not sim.editing and not engine.rec["held"], engine.rec
    assert (voided, head["DOCSTAT"]) == (([], "N") if where == "page" else (["HP0000001"], "C"))


def test_a_persons_own_document_is_left_alone_when_coming_back_to_finish(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    _host, _first = _left_as_cash(rig, monkeypatch)
    engine = Engine(rig.sim, base.RECIPE, rig.book, sleep=lambda _s: None)
    real = engine.ensure_form
    engine.ensure_form = lambda kind: (real(kind), engine.command("new"))   # 人在同一个窗口点了「新建」
    rec = engine.run(_doc(), unpaid="HP0000001", since={name: 0 for name in PayBook.TABLES})
    assert (rec["outcome"], rec["reason"], rec["held"]) == ("need_human", "payment_left", True) and rig.sim.finds == 0
    assert engine.settle_open() == [] and rig.sim.editing and not rig.sim.dialogs   # 关 Express 前的收尾也不碰


@pytest.mark.parametrize("trouble, held", [("gone", False), ("slow", None)])
def test_looking_the_document_up(tmp_path, monkeypatch, trouble, held):
    """找不到：收掉自己的框、说清记的是付现金、不占着 Express。还在找（查找框没关）：等，不当成找不到。"""
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    _left_as_cash(rig, monkeypatch)
    sim, real = rig.sim, rig.sim._find

    def find(number):
        if trouble == "gone":
            real("HP9999999")
        else:
            sim.dialog("find", base.RECIPE.find_document["title"], "ค้นหา", buttons=("ไป", "ยกเลิก"))
            sim.finding = [number, 4]

    monkeypatch.setattr(sim, "_find", find)
    if trouble == "slow":
        do = sim.do

        def later(a):
            if a["do"] == "wait" and a.get("ms") and getattr(sim, "finding", None):
                sim.finding[1] -= 1
                if not sim.finding[1]:
                    sim.dialogs.clear()
                    real(sim.finding[0])
                    sim.finding = None
            return do(a)

        monkeypatch.setattr(sim, "do", later)
    engine = Engine(sim, base.RECIPE, rig.book, sleep=lambda _s: None)
    rec = engine.run(_doc(), unpaid="HP0000001", since={name: 0 for name in PayBook.TABLES})
    if trouble == "slow":
        assert (rec["outcome"], rec["docnum"]) == ("saved", "HP0000001"), rec
    else:
        assert (rec["reason"], bool(rec.get("held")), rec["partial"]["docnum"]) == ("payment_left", held, "HP0000001") and not sim.dialogs


def test_the_journal_arriving_late_is_waited_for():
    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    book, left = PayBook(sim), [3]
    real = book.rows_since

    def rows_since(since, tables=("APTRN", "ARTRN", "STCRD", "ISVAT")):
        rows = real(since, tables)
        if "GLJNL" in rows and rows["GLJNL"] and left[0]:
            left[0] -= 1
            rows["GLJNL"] = []
        return rows

    book.rows_since = rows_since
    rec = Engine(sim, recipe, book, sleep=lambda _s: None).run(_doc())
    assert rec["outcome"] == "saved" and sim.edits == 1, rec


def test_a_box_nobody_knows_is_left_for_a_person():
    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    real = sim._key_token
    sim._key_token = lambda token: sim.dialog("odd", "ExpressI", "คำถามที่ไม่รู้จัก", buttons=("ตกลง", "ยกเลิก")) if token == "{F7}" else real(token)
    rec = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None).run(_doc())
    assert (rec["reason"], rec["held"], sim.edits) == ("payment_left", True, 0) and sim.dialogs[-1]["name"] == "odd"


def test_the_note_box_closing_slowly_is_not_an_unexpected_box():
    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    real, do, slow = sim._press, sim.do, []
    sim._press = lambda d, button: slow.append([d, button, 3]) if d["name"] == "note" and not slow else real(d, button)

    def later(a):
        if a["do"] == "wait" and a.get("ms") and slow and slow[0][2]:
            slow[0][2] -= 1
            if not slow[0][2]:
                real(*slow[0][:2])
        return do(a)

    sim.do = later
    rec = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None).run(_doc())
    assert rec["outcome"] == "saved" and sim.edits == 1, rec


def test_running_out_of_budget_after_the_first_save_still_says_it_is_cash(monkeypatch):
    from companion.express_operator import payment_page
    from companion.express_operator.helper import BudgetStop

    monkeypatch.setattr(payment_page, "finish", lambda _engine: (_ for _ in ()).throw(BudgetStop("budget")))
    rec, _sim, _engine = _run(_doc())
    assert rec["reason"] == "payment_left" and rec["stop_batch"]


def test_the_number_is_pressed_not_typed_and_checked_before_enter():
    """送字会打两遍（真机「003」）：发的是按键；框里不是要的序号就不回车、不选。"""
    rec, sim, _engine = _run(_doc())
    assert rec["outcome"] == "saved" and not any(line == "type 03" for line in sim.log) and not rec["events"][-1].get("error")
    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    real = sim._search
    sim._search = lambda text: real(text * 2)
    rec = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None).run(_doc())
    assert (rec["reason"], bool(rec.get("held"))) == ("payment_left", False) and "search box" in rec["detail"]
    assert not sim.dialogs and not sim.editing and not sim.book["APRCPCQ"]


def test_the_boxes_of_the_page_are_not_waited_out_as_unknown():
    """备注框、名单不在配方的认框名单里：不当成认不出的框多等 5 秒（真机一张多等 10 秒）。"""
    rec, _sim, _engine = _run(_doc())
    assert rec["outcome"] == "saved" and not [event for event in rec["events"] if event["kind"] == "lock_wait"], rec["events"]


@pytest.mark.parametrize("digit", ["", "12", "a", "๓"])
def test_only_one_plain_digit_can_be_pressed(digit):
    from companion.express_operator.bg_desk import BackgroundDesk
    from companion.express_operator.desk import Refused

    sent = []
    desk = BackgroundDesk.__new__(BackgroundDesk)
    desk._press = sent.append
    desk.press_digit("3")
    with pytest.raises(Refused):
        desk.press_digit(digit)
    assert sent == [0x63]


@pytest.mark.parametrize("front", [False, True])
def test_a_digit_key_is_a_digit_under_the_thai_keyboard_too(front):
    """录过泰文码（客户、物料）后 Express 停在泰文输入法：主键区的 0 打出「จ」，查找框里没有序号（12-27 测试机 2）。小键盘那排哪种输入法都是数字。"""
    from companion.express_operator.bg_desk import BackgroundDesk
    from companion.express_operator.win32_desk import WindowsDesk

    sent = []
    kind, press = (WindowsDesk, "_tap") if front else (BackgroundDesk, "_press")
    desk = kind.__new__(kind)
    setattr(desk, press, sent.append)
    for digit in "0123456789":
        desk.press_digit(digit)
    assert sent == list(range(0x60, 0x6A))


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


class Killed(BaseException):
    """CC 进程被结束：任何 except Exception 都接不到，磁盘上留着「正在录」。"""


def _killed_at(rig, where):
    """录到付款页的这一步 CC 没了；Express 与它弹着的框原样留着。"""
    sim, real = rig.sim, rig.sim.act

    def act(actions, windows=True):
        reply = real(actions, windows)
        now = sim.dialogs[-1]["name"] if sim.dialogs else "edit" if sim.page and sim.page["row"] else ""
        if sim.page and now == where:
            raise Killed(where)
        return reply

    sim.act = act
    with pytest.raises(Killed):
        rig.host().handle("t1", rig.job(), rig.st)
    sim.act = real
    assert sim.editing and sim.edited and sim.book["APTRN"][0]["CSHPAY"] == 107.0


@pytest.mark.parametrize("where", ["methods", "search", "edit", "note"])
def test_a_restarted_cc_puts_its_own_payment_page_away_and_finishes_the_document(tmp_path, monkeypatch, where):
    """12-26 真机：CC 在名单上的查找框弹着时没了，重启后不认得自己的框、停下等人。现在先收掉再按单号补完，不录第二张。"""
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    _killed_at(rig, where)
    again = rig.host().handle("t1", rig.job(), rig.st)
    assert (again["status"], again["docnum"]) == ("saved", "HP0000001"), again
    assert [row["CHQNUM"] for row in rig.sim.book["APRCPCQ"]] == ["TNHP0000001"] and len(rig.sim.book["APTRN"]) == 1
    assert not rig.sim.dialogs and not rig.sim.editing and not rig.sim.log.count("void HP0000001")


@pytest.mark.parametrize("other", ["document", "box"])
def test_a_restarted_cc_leaves_what_is_not_its_payment_page_alone(tmp_path, monkeypatch, other):
    """画面换成了别的单、或框里有认不出的：一下不碰，带单号交人。"""
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    _killed_at(rig, "methods" if other == "box" else "edit")
    if other == "box":
        rig.sim.dialog("odd", "ExpressI", "คำถามที่ไม่รู้จัก", buttons=("ตกลง", "ยกเลิก"))
    else:
        rig.sim.head[rig.sim.docnum_label()] = "HP0000777"
    boxes, log = [d["name"] for d in rig.sim.dialogs], list(rig.sim.log)
    again = rig.host().handle("t1", rig.job(), rig.st)
    assert (again["status"], again["reason"], again["meta"]["partial"]["docnum"]) == ("human", "payment_left", "HP0000001"), again
    assert [d["name"] for d in rig.sim.dialogs] == boxes and rig.sim.editing and not rig.sim.book["APRCPCQ"], (log, rig.sim.log)


@pytest.mark.parametrize("where", ["methods", "search", "note"])
def test_the_page_is_put_away_when_nobody_sends_the_document_again(tmp_path, monkeypatch, where):
    """这张没再派回来：关 Express 前的收尾也认得付款页自己的框，只取消这次修改，存好的那张不作废。"""
    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    _killed_at(rig, where)
    engine = Engine(rig.sim, base.RECIPE, rig.book, sleep=lambda _s: None)
    engine.begin(_doc())
    engine._before = {name: 0 for name in PayBook.TABLES}
    assert engine.settle_open() == [] and not engine.rec["held"], engine.rec
    assert not rig.sim.editing and not rig.sim.dialogs and rig.sim.book["APTRN"][0]["DOCSTAT"] == "N"


@pytest.mark.parametrize("again_at_once", [True, False])
def test_express_ending_on_the_page_is_opened_again_for_the_same_document(tmp_path, monkeypatch, again_at_once):
    """12-26 真机：付款页开着、还没存第二次时 Express 没了，CC 一直开着。这张说清记的是付现金；再交来要重新开 Express、按单号补完，
    不能每次都停在「没有 Express 窗口」。空闲检查先放过手的（等一分钟以后再交）也一样。"""
    from companion.express_operator.desk import Refused

    rig = Rig(tmp_path, monkeypatch, resume=("HP",))
    sim, real = rig.sim, rig.sim.act
    ends = [True]

    def act(actions, windows=True):
        if not sim.alive:   # 真机：桌面层直接抛，不是回一份空的窗口清单
            raise Refused("no Express window")
        reply = real(actions, windows)
        if ends and sim.page and sim.page["row"]:
            ends.clear()
            sim.alive, sim.form, sim.editing, sim.edited, sim.page, sim.dialogs = False, None, False, False, None, []
        return reply

    sim.act = act
    host = rig.host()
    first = host.handle("t1", rig.job(), rig.st)
    assert (first["status"], first["reason"], first["meta"]["partial"]["docnum"]) == ("human", "payment_left", "HP0000001"), first
    if not again_at_once:
        assert not next(iter(host.runners.values())).still_held()
    again = host.handle("t2", rig.job(), rig.st)
    assert (again["status"], again["docnum"], rig.opened) == ("saved", "HP0000001", 2), again
    assert [row["CHQNUM"] for row in sim.book["APRCPCQ"]] == ["TNHP0000001"] and len(sim.book["APTRN"]) == 1


def test_a_document_is_not_said_to_be_open_when_express_is_gone(tmp_path, monkeypatch):
    """收尾读 Express 时它已经没了：不说「Express 里还开着没存的单」（12-26 真机 HS0000029，账上其实是改了一半）。"""
    from companion.express_operator.desk import Refused

    recipe = _recipe()
    sim = PayExpress(recipe.data, background=True)
    engine = Engine(sim, recipe, PayBook(sim), sleep=lambda _s: None)
    engine.begin(_doc())
    monkeypatch.setattr(sim, "act", lambda *_a, **_k: (_ for _ in ()).throw(Refused("no Express window")))
    assert engine.unsaved_open() is False
    monkeypatch.setattr(sim, "act", lambda *_a, **_k: (_ for _ in ()).throw(Refused("the button is disabled")))
    assert engine.unsaved_open() is True


assert K.level("payment_left") == K.HUMAN and Runner and no_lock and replace
