# -*- coding: utf-8 -*-
"""D-19 第 2 点（12-24）：代录中途退出在 Express 留下空单头时，回执说「这张是空单」；人点了【作废】带着单号再交，CC 按单号找到它、作废、
读回成了作废才接着录。认不准、找不到、有人在改、画面不是那张的，都不作废，照旧停下带单号交人。"""
from __future__ import annotations

import copy
import json

import pytest
import test_operator_resume as base
from _fake_express import FakeBook, FakeExpress, express_settings

from companion.express_operator import book as B
from companion.express_operator import recipe as R
from companion.express_operator.draft import from_payload
from companion.express_operator.engine import NeedHuman


def _recipe(verified=True):
    data = copy.deepcopy(R.load().data)
    data["find_document"].update(verified=verified, cmd=53513)
    return R.Recipe(data)


class Rig(base.Rig):
    def __init__(self, tmp_path, monkeypatch, *, user="BIT9", kind="RR", **left):
        monkeypatch.setattr(base, "RECIPE", _recipe())
        self.tmp, self.kind = tmp_path, kind
        self.sim = FakeExpress(base.RECIPE.data)
        self.book = FakeBook(self.sim)
        self.book.user = lambda: user
        self.opened, self.fail_open, self.after_run, self.reachable = 0, [], None, True
        self.st = express_settings(str(tmp_path / "book"))
        self.left = left
        self.before_run = self._killed

    def _killed(self, _draft):
        """点进明细第一格时 Express 已写下空单头（12-24 真机），这时 CC 没了。"""
        self.before_run = None
        head = {"DOCNUM": f"{self.kind}0000001", "DOCSTAT": "N", "DOCDAT": "2026-10-20", "NETAMT": 0.0, "VATAMT": 0.0, "USERID": "BIT9",
                **({"SUPCOD": "P001", "REFNUM": "R-D1"} if self.kind == "RR" else {"CUSCOD": "5001", "YOUREF": ""}), **self.left.get("head", {})}
        table = "APTRN" if self.kind == "RR" else "ARTRN"
        self.sim.book[table].append({"_row": len(self.sim.book[table]), "_del": False, **head})
        for name, row in self.left.get("rows", {}).items():
            self.sim.book[name].append({"_row": len(self.sim.book[name]), "_del": False, **row})
        self.sim.counters[self.kind] = 1
        raise RuntimeError("killed")

    def job(self, **operator):
        job = base.job("D1", 1, 1)
        if self.kind == "IV":
            job.update(doctype="IV", customer={"code": "5001"})
            job.pop("supplier")
        job["operator"].update(operator)
        return job

    def left_empty(self):
        """留下空单，换个写账件号再交一次：停在「未存完」。"""
        host = self.host()
        host.handle("t1", self.job(), self.st)
        return host, host.handle("t2", self.job(), self.st)


@pytest.fixture(autouse=True)
def _no_precheck(monkeypatch):
    from companion.express_operator.host import Host

    monkeypatch.setattr(Host, "precheck", staticmethod(lambda *_a, **_k: None), raising=False)


@pytest.mark.parametrize("kind", ["RR", "IV"])
def test_the_empty_document_is_voided_and_the_entry_goes_on(tmp_path, monkeypatch, kind):
    rig = Rig(tmp_path, monkeypatch, kind=kind)
    host, stopped = rig.left_empty()
    first = f"{kind}0000001"
    assert (stopped["status"], stopped["reason"]) == ("human", "partial_saved")
    assert (stopped["meta"]["partial"]["docnum"], stopped["meta"]["partial"].get("empty")) == (first, True)
    done = host.handle("t3", rig.job(void_empty=first), rig.st)
    assert (done["status"], done["docnum"], done["meta"]["voided"]) == ("saved", f"{kind}0000002", [first]), done
    assert "partial" not in done["meta"] and done["meta"]["placeholders"] == []
    assert rig.sim.log.count(f"void {first}") == 1
    # 同一件再派来：不再作废、不录第二张
    assert host.handle("t3", rig.job(void_empty=first), rig.st)["docnum"] == f"{kind}0000002"


@pytest.mark.parametrize("left", [
    {"head": {"NETAMT": 107.0}}, {"head": {"PAYAMT": 5.0}}, {"head": {"USERID": "AMY"}}, {"head": {"REFNUM": ""}},
    {"rows": {"STCRD": {"DOCNUM": "RR0000001"}}}, {"rows": {"GLJNL": {"VOUCHER": "RR0000001"}}},
    {"rows": {"ISVAT": {"DOCNUM": "RR0000001"}}},
    {"rows": {"APTRN": {"DOCNUM": "RR0000009", "DOCSTAT": "N", "DOCDAT": "2026-10-20", "NETAMT": 0.0, "USERID": "BIT9",
                        "SUPCOD": "P001", "REFNUM": "R-D1"}}},
], ids=["amount", "paid", "someone else", "no reference", "line", "journal", "tax", "two of them"])
def test_anything_short_of_an_empty_document_gets_no_offer_and_is_never_voided(tmp_path, monkeypatch, left):
    rig = Rig(tmp_path, monkeypatch, **left)
    host, stopped = rig.left_empty()
    assert stopped["reason"] == "partial_saved" and "empty" not in stopped["meta"]["partial"]
    again = host.handle("t3", rig.job(void_empty=stopped["meta"]["partial"]["docnum"]), rig.st)   # 站点就算带了也不作废
    assert again["reason"] == "partial_saved" and not any("void" in line for line in rig.sim.log)


@pytest.mark.parametrize("state, second", [("N", False), ("C", True), (None, True)], ids=["still there", "voided by hand", "gone"])
def test_a_void_asked_for_a_document_this_computer_has_no_record_of(tmp_path, monkeypatch, state, second):
    """12-28 真机：批次里没有这张的开录记录时，以前直接录第二张、空单头还留着，看着像作废了。拿掉就红。"""
    rig = Rig(tmp_path, monkeypatch)
    rig.before_run = None
    if state:
        rig.sim.book["APTRN"].append({"_row": len(rig.sim.book["APTRN"]), "_del": False, "DOCNUM": "RR0000777", "DOCSTAT": state,
                                      "DOCDAT": "2026-10-20", "NETAMT": 0.0, "USERID": "BIT9", "SUPCOD": "P001", "REFNUM": "R-D1"})
    rig.book.rows_with = lambda table, column, values: [r for r in rig.sim.book[table] if not r["_del"] and str(r.get(column) or "") in values]
    out = rig.host().handle("t1", rig.job(void_empty="RR0000777"), rig.st)
    if second:
        assert out["status"] == "saved" and out["docnum"] != "RR0000777"
    else:
        assert (out["status"], out["reason"], out["meta"]["partial"]["docnum"]) == ("human", "partial_saved", "RR0000777")
        assert "empty" not in out["meta"]["partial"] and len(rig.sim.book["APTRN"]) == 1


def test_without_a_known_sign_in_no_document_counts_as_empty(tmp_path, monkeypatch):
    _host, stopped = Rig(tmp_path, monkeypatch, user="").left_empty()
    assert "empty" not in stopped["meta"]["partial"]


def test_another_number_from_the_site_voids_nothing(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    assert host.handle("t3", rig.job(void_empty="RR0000777"), rig.st)["reason"] == "partial_saved"
    assert not any("void" in line for line in rig.sim.log)


@pytest.mark.parametrize("inject", [
    {"find_lands": "RR0000777"}, {"find_lands": "RR0000002"}, {"find_lands": "RR000001"}, {"find_lands": "RR00000010"}, {"find_lands": "rr0000001"},
    {"find_lands": ""}, {"lock_on_void": 10_000},
], ids=["another document", "next", "shorter", "longer", "lower case", "blank", "locked"])
def test_when_it_cannot_be_reached_safely_it_stays_and_is_named(tmp_path, monkeypatch, inject):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    rig.sim.inject.update(inject)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["status"], out["reason"], out["docnum"] if "docnum" in out else out["meta"]["docnum"]) == ("human", "partial_saved", "RR0000001")
    assert out["meta"]["partial"].get("empty") is True and out["meta"]["voided"] == []   # 还是空单：之后还能再点
    assert not any("void" in line for line in rig.sim.log) and rig.sim.dialogs == []
    assert [r["DOCSTAT"] for r in rig.sim.book["APTRN"]] == ["N"]
    if "lock_on_void" in inject:
        assert ("lock", "ยกเลิกการทำงาน") in rig.sim.pressed


@pytest.mark.parametrize("more", [{}, {"lock_reads_late": True}, {"lock_reads_late": True, "lock_busy": 3}], ids=["read in time", "read too late", "no answer to the first clicks"])
@pytest.mark.parametrize("late", [1, 4, 12])
def test_a_confirm_box_that_comes_after_the_lock_box_was_cancelled_is_cancelled_too(tmp_path, monkeypatch, late, more):
    """D-294（12-31 真机 I4）：别的电脑开着这张空单，等满后点掉锁框，Express 过一会儿又弹作废确认框。原来当成有人在编辑，留着框不退，
    之后再点【作废】一直原样退回。现在这个框照点「ยกเลิก」收掉，不动账；别人放开后再点一次就作废、接着录。"""
    rig = Rig(tmp_path, monkeypatch, kind="IV")
    host, _stopped = rig.left_empty()
    rig.sim.inject.update(lock_on_void=10_000, asks_after_lock_cancel=late, **more)
    out = host.handle("t3", rig.job(void_empty="IV0000001"), rig.st)
    assert (out["status"], out["reason"], out["meta"]["voided"]) == ("human", "partial_saved", []) and "held" not in out["meta"]
    assert rig.sim.dialogs == [] and ("void", "ยกเลิก") in rig.sim.pressed and ("void", "ตกลง") not in rig.sim.pressed
    assert [row["DOCSTAT"] for row in rig.sim.book["ARTRN"]] == ["N"] and not host.runners["b1"].state.held
    done = host.handle("t4", rig.job(void_empty="IV0000001"), rig.st)
    assert (done["status"], done["docnum"], done["meta"]["voided"]) == ("saved", "IV0000002", ["IV0000001"])


def _left_box(tmp_path, monkeypatch):
    """确认框来得比收尾等的还晚：照旧留着交人。"""
    rig = Rig(tmp_path, monkeypatch, kind="IV")
    host, _stopped = rig.left_empty()
    rig.sim.inject.update(lock_on_void=10_000, asks_after_lock_cancel=5_000)
    out = host.handle("t3", rig.job(void_empty="IV0000001"), rig.st)
    runner = host.runners["b1"]
    assert out["meta"]["held"] and runner.state.held and rig.sim.dialogs == []
    rig.sim.asks_late = 0
    return rig, host, runner


def test_its_own_confirm_box_left_behind_is_cancelled_at_the_next_look(tmp_path, monkeypatch):
    """D-294：收尾以后才弹出来的作废确认框，下一次看（人再点【作废】、或空闲检查）自己收掉，接着照常作废、录入。"""
    rig, host, runner = _left_box(tmp_path, monkeypatch)
    rig.sim.dialog("void", "ExpressI", "กรุณาเลือกตกลง เพื่อยืนยันให้ยกเลิกเอกสาร", buttons=("ตกลง", "ยกเลิก"))
    done = host.handle("t4", rig.job(void_empty="IV0000001"), rig.st)
    assert (done["status"], done["docnum"], done["meta"]["voided"]) == ("saved", "IV0000002", ["IV0000001"]), done
    assert ("void", "ยกเลิก") in rig.sim.pressed


def test_a_document_that_could_not_be_voided_is_named_once_in_the_answer(tmp_path, monkeypatch):
    """D-310：录到一半放弃、别人一直锁着没作废成：回执带单号，只带一遍。"""
    rig = Rig(tmp_path, monkeypatch)
    rig.before_run = None
    rig.sim.inject["lock_on_void"] = 10_000
    job = rig.job()
    job["items"][-1]["code"] = "NOPE"
    job["items"].insert(0, {**job["items"][0], "code": "501780"})
    out = rig.host().handle("t1", job, rig.st)
    assert out["status"] != "saved" and out["meta"]["placeholders"] == ["RR0000001"] and out["meta"]["voided"] == [], out
    assert rig.sim.dialogs == [] and [row["DOCSTAT"] for row in rig.sim.book["APTRN"]] == ["N"]


@pytest.mark.parametrize("busy", ["a person", "not responding"])
def test_clearing_its_own_box_never_waits(tmp_path, monkeypatch, busy):
    """空闲检查在取任务的线程里跑：有人在用也不等他停手，Express 无响应就不碰、也不等它恢复。"""
    rig, _host, runner = _left_box(tmp_path, monkeypatch)
    rig.sim.dialog("void", "ExpressI", "กรุณาเลือกตกลง เพื่อยืนยันให้ยกเลิกเอกสาร", buttons=("ตกลง", "ยกเลิก"))
    monkeypatch.setattr(runner.engine, "presence", lambda: pytest.fail("waited for the person"))
    monkeypatch.setattr(runner.engine, "_wait_blocked", lambda *_a, **_k: pytest.fail("waited for Express"))
    if busy == "a person":
        assert not runner.still_held() and rig.sim.dialogs == [] and rig.sim.pressed[-1] == ("void", "ยกเลิก")
    else:
        monkeypatch.setattr(runner.engine, "_probe", lambda: True)
        assert runner.still_held() and len(rig.sim.dialogs) == 1


@pytest.mark.parametrize("whose", ["another box", "another document"])
def test_a_box_that_is_not_its_own_is_left_to_the_person(tmp_path, monkeypatch, whose):
    rig, host, runner = _left_box(tmp_path, monkeypatch)
    pressed = list(rig.sim.pressed)
    if whose == "another box":
        rig.sim.dialog("x", "ExpressI", "ข้อความอื่น", buttons=("ตกลง", "ยกเลิก"))
    else:   # 人翻到了别的单、自己点了作废
        rig.sim.head[rig.sim.docnum_label()] = "IV0000777"
        rig.sim.dialog("void", "ExpressI", "กรุณาเลือกตกลง เพื่อยืนยันให้ยกเลิกเอกสาร", buttons=("ตกลง", "ยกเลิก"))
    assert runner.still_held() and rig.sim.pressed == pressed and len(rig.sim.dialogs) == 1


def _on_void(rig, change, *, lock=0):
    """作废命令发出去以后（等锁的那段时间里）另一台电脑动了这张单。"""
    real = rig.sim._command
    if lock:
        rig.sim.inject["lock_on_void"] = lock

    def command(cmd):
        real(cmd)
        if cmd == rig.sim_void:
            change()

    rig.sim_void = base.RECIPE.commands["void"]
    rig.sim._command = command


def test_lines_added_while_waiting_for_the_lock_stop_the_void_at_the_confirm_box(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    _on_void(rig, lambda: rig.sim.book["STCRD"] or rig.sim.book["STCRD"].append({"_row": 0, "_del": False, "DOCNUM": "RR0000001"}), lock=5)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "partial_saved" and "empty" not in out["meta"]["partial"]
    assert ("void", "ยกเลิก") in rig.sim.pressed and ("void", "ตกลง") not in rig.sim.pressed and rig.sim.dialogs == []


@pytest.mark.parametrize("change", ["finished", "party"])
def test_a_document_someone_took_over_is_never_entered_twice(tmp_path, monkeypatch, change):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    head = rig.sim.book["APTRN"][0]

    def take_over():
        if change == "party":
            head["SUPCOD"] = "P002"
            return
        head["NETAMT"] = 1.07
        for name, column in (("STCRD", "DOCNUM"), ("ISVAT", "DOCNUM"), ("GLJNL", "VOUCHER")):
            rig.sim.book[name].append({"_row": 0, "_del": False, column: "RR0000001"})

    _on_void(rig, take_over)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert rig.heads() == ["RR0000001"] and out["meta"]["voided"] == []
    assert (out["status"], out["reason"] if out["status"] == "human" else out["docnum"]) == (
        ("human", "partial_saved") if change == "party" else ("saved", "RR0000001")), out


def test_stop_during_the_void_closes_its_own_boxes_and_stops_the_batch(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine = host.runners["b1"].engine
    rig.sim.inject["lock_on_void"] = 10_000
    calls = []

    def presence():
        if rig.sim.dialogs:
            calls.append(1)
            raise base.Stopped()
        return False

    engine.presence = presence
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "partial_saved" and calls and rig.sim.dialogs == []
    assert host.runners["b1"].state.status == base.K.BATCH_STOPPED and host.runners["b1"].state.current == ""
    assert not any("void" in line for line in rig.sim.log)


def test_a_half_typed_document_of_a_person_is_left_as_it_is(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine = host.runners["b1"].engine
    real = engine.ensure_form

    def opened(kind):
        real(kind)
        rig.sim._command(base.RECIPE.commands["new"])   # 人正在这个窗口里录一张
        rig.sim.head["ผู้จำหน่าย"] = "P002"

    engine.ensure_form = opened
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] in ("partial_saved", "left_open") and "held" in out["meta"]
    assert rig.sim.editing and rig.sim.head["ผู้จำหน่าย"] == "P002" and not getattr(rig.sim, "pressed", [])


def test_a_server_failure_during_the_void_goes_through_the_usual_recovery(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    real, opened = rig.sim._find, rig.opened

    def broken(_number):
        rig.sim._find = real
        rig.sim.dialog("smb", "ExpressI", "Error -70 (90621) Reading File STMAS.CDX")

    rig.sim._find = broken
    session = host.runners["b1"].session
    session.close = lambda: rig.sim.dialogs.clear()   # 断线的 Express 关掉了，框也跟着没了
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["status"] == "saved" and rig.opened > opened and out["meta"]["voided"] == ["RR0000001"], out


def test_a_void_that_worked_counts_even_when_reading_it_back_fails_at_first(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine = host.runners["b1"].engine
    real = engine._voids_checked

    def unread(_since):
        engine._voids_checked = real
        raise RuntimeError("account_busy")

    engine._voids_checked = unread
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["status"], out["meta"]["voided"]) == ("saved", ["RR0000001"])


def test_a_notice_that_only_has_ok_is_closed(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    rig.sim._find = lambda _n: rig.sim.dialog("no", "ExpressI", "ยกเลิก รายการนี้ไม่ได้", buttons=("ตกลง",))
    assert host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)["reason"] == "partial_saved" and rig.sim.dialogs == []


def test_an_invoice_number_used_as_the_document_number_gets_no_offer():
    """票面号就是单号的销售单：作废后这个号用不了，重录会换号，税表与印出来的票对不上。"""
    draft = from_payload("D1", {**base.job("D1", 1, 1, ref="IV6912999"), "doctype": "IV", "customer": {"code": "5001"}})
    rows = {"STCRD": [], "ISVAT": [], "GLJNL": []}
    assert not B.is_empty(draft, {"DOCNUM": "IV6912999", "USERID": "BIT9"}, rows, "BIT9")
    assert B.is_empty(draft, {"DOCNUM": "IV0000007", "USERID": "BIT9"}, rows, "BIT9")


def test_someone_else_lets_go_in_time_and_the_void_goes_through(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    rig.sim.inject["lock_on_void"] = 5
    assert host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)["status"] == "saved"


def test_a_document_that_gained_lines_before_the_void_is_left_alone(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    real = rig.sim._find

    def found(number):
        real(number)
        rig.sim.book["STCRD"].append({"_row": 0, "_del": False, "DOCNUM": number})

    rig.sim._find = found
    assert host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)["reason"] == "partial_saved"
    assert not any("void" in line for line in rig.sim.log)


def test_a_missing_number_is_answered_with_no_never_with_the_next_document(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    rig.sim._find = lambda number: FakeExpress._find(rig.sim, "RR0000555")
    assert host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)["reason"] == "partial_saved"
    assert ("next", "ยกเลิก") in rig.sim.pressed and ("next", "ตกลง") not in rig.sim.pressed


def test_the_shipped_recipe_keeps_it_off_until_the_search_box_is_checked_on_a_real_machine():
    data = json.loads((R.RECIPES / f"express-{R.DEFAULT_VERSION}.json").read_text(encoding="utf-8"))["find_document"]
    assert (R.load().find_document is None) == (data["verified"] is not True)
    assert data["verified"] is not True or data["cmd"] > 0
    assert _recipe(False).find_document is None


def test_the_payload_carries_the_number_to_void():
    draft = from_payload("D1", {**base.job("D1", 1, 1), "operator": {"void_empty": " RR0000001 "}})
    assert draft.void_empty == "RR0000001" and from_payload("D1", base.job("D1", 1, 1)).void_empty == ""


def test_tables_that_were_not_read_never_prove_a_document_empty():
    draft = from_payload("D1", base.job("D1", 1, 1))
    head = {"DOCNUM": "RR0000001", "REFNUM": "R-D1", "USERID": "BIT9", "NETAMT": 0}
    rows = {"STCRD": [], "ISVAT": [], "GLJNL": []}
    assert B.is_empty(draft, head, rows, "BIT9")
    for name in rows:
        assert not B.is_empty(draft, head, {k: v for k, v in rows.items() if k != name}, "BIT9")


def _switch_before_the_press(engine, sim, switched):
    """正要按「ตกลง」、等人停手的那一下，人翻到了别的单。"""
    real, pressing = engine.act, []

    def act(actions, *args, **kwargs):
        pressing[:] = [a for a in actions if a["do"] == "dialog_button" and a.get("text") == "ตกลง"]
        return real(actions, *args, **kwargs)

    def presence():
        if pressing and not switched and "ยกเลิกเอกสาร" in str(sim.dialogs):
            switched.append(1)
            sim.head[sim.docnum_label()] = "RR0000050"
            return True
        return False

    engine.act, engine.presence = act, presence


def test_a_person_who_switches_documents_at_the_confirm_box_never_gets_theirs_voided(tmp_path, monkeypatch):
    """确认框核过之后、按下去之前人动了手：关掉框、翻到别的单、自己点了作废，弹出一样的框。等人停手后要重新核，不能照按。"""
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine, switched = host.runners["b1"].engine, []
    _switch_before_the_press(engine, rig.sim, switched)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert switched and out["reason"] == "partial_saved" and out["meta"]["voided"] == []
    assert ("void", "ตกลง") not in rig.sim.pressed and not any("void" in line for line in rig.sim.log)


def test_a_persons_half_typed_document_survives_closing_express_later(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    engine = runner.engine
    real = engine.ensure_form

    def opened(kind):
        real(kind)
        rig.sim._command(base.RECIPE.commands["new"])
        rig.sim.head["ผู้จำหน่าย"] = "P002"

    engine.ensure_form = opened
    host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    runner.still_held()   # 空闲检查：没有框了 → 放手 → 关 Express 前收尾
    assert rig.sim.editing and rig.sim.head["ผู้จำหน่าย"] == "P002" and not getattr(rig.sim, "pressed", [])
    assert runner.state.held


def test_settling_an_untouched_record_keeps_hands_off(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine = host.runners["b1"].engine
    engine.begin(engine.draft)
    engine._hands_off = True
    engine.settle_open()
    assert engine._hands_off and engine.rec["held"] is True


def _void_with(rig, host, monkeypatch, result):
    engine = host.runners["b1"].engine
    real, runs = engine.void_empty, []

    def void(*args):
        real(*args)
        return result

    monkeypatch.setattr(engine, "void_empty", void)
    monkeypatch.setattr(engine, "run", lambda draft: runs.append(draft) or pytest.fail("entered on top of an open box"))
    return runs


def test_a_void_that_worked_with_a_box_still_open_does_not_start_entering(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runs = _void_with(rig, host, monkeypatch, ("held", "a box stayed"))
    monkeypatch.setattr(host.runners["b1"], "still_held", lambda: False)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["status"], out["reason"], out["meta"]["voided"]) == ("human", "left_open", ["RR0000001"]) and not runs
    assert "partial" not in out["meta"] and "held" in out["meta"]


def test_a_box_met_while_opening_the_form_is_not_clicked(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine = host.runners["b1"].engine

    def refused(_kind):
        rig.sim.dialog("odd", "ExpressI", "คำถามที่ไม่รู้จัก", buttons=("ตกลง", "ยกเลิก"))
        raise base.Unexpected("unknown box")

    engine.ensure_form = refused
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "partial_saved" and "held" in out["meta"] and rig.sim.dialogs and not getattr(rig.sim, "pressed", [])


def test_earlier_disconnections_do_not_use_up_the_void(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    host.runners["b1"].state.docs[0].crashes = 5
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["status"], out["meta"]["voided"]) == ("saved", ["RR0000001"])


def test_stop_with_a_box_that_will_not_close_leaves_express_to_a_person(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    rig.sim.inject["lock_on_void"] = 10_000

    def presence():
        if rig.sim.dialogs:
            raise base.Stopped()
        return False

    runner.engine.presence = presence
    monkeypatch.setattr(runner.engine, "_leave_find", lambda: False)
    monkeypatch.setattr(runner.session, "close", lambda: pytest.fail("closed Express with its box still open"))
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "partial_saved" and "held" in out["meta"] and runner.state.held == "D1"


def test_giving_up_a_document_never_voids_the_one_a_person_switched_to():
    """同类：放弃收尾里的作废（取消时占了号的那张），按「ตกลง」之前人翻到了别的单。"""
    from companion.express_operator.draft import Draft, Line
    from companion.express_operator.engine import Engine

    sim = FakeExpress(base.RECIPE.data, items=("501780",), inject={"prewrite_on_grid": True})
    engine, switched = Engine(sim, base.RECIPE, FakeBook(sim), sleep=lambda _s: None), []
    _switch_before_the_press(engine, sim, switched)
    rec = engine.run(Draft("X-RR", "RR", "2026-10-22", "P001", [Line("NOPE", "1", "10.00")], ref_no="Z1"))
    assert switched and rec["voided"] == [] and rec["held"] is True
    assert ("void", "ตกลง") not in getattr(sim, "pressed", []) and not any("void" in line for line in sim.log)


def _give_up(presence_of):
    from companion.express_operator.draft import Draft, Line
    from companion.express_operator.engine import Engine

    sim = FakeExpress(base.RECIPE.data, items=("501780",), inject={"prewrite_on_grid": True})
    engine = Engine(sim, base.RECIPE, FakeBook(sim), sleep=lambda _s: None)
    presence_of(engine, sim)
    return engine.run(Draft("X-RR", "RR", "2026-10-22", "P001", [Line("NOPE", "1", "10.00")], ref_no="Z1")), sim


def test_giving_up_after_stop_still_looks_before_voiding():
    """人点了停止以后还在点 Express：收尾不等人，但作废前照样要重新看一眼画面。"""
    def moved(engine, sim):
        def presence():
            if "ยกเลิกเอกสาร" in str(sim.dialogs):
                sim.head[sim.docnum_label()] = "RR0000050"
                raise base.Stopped()
            return False
        engine.presence = presence

    rec, sim = _give_up(moved)
    assert rec["voided"] == [] and rec["held"] is True and not any("void" in line for line in sim.log)


def test_a_document_a_person_starts_during_the_search_is_left_alone(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]

    def started(_number):
        rig.sim._command(base.RECIPE.commands["new"])
        rig.sim.head["ผู้จำหน่าย"] = "P002"

    rig.sim._find = started
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    runner.still_held()
    assert "held" in out["meta"] and rig.sim.editing and rig.sim.head["ผู้จำหน่าย"] == "P002" and not getattr(rig.sim, "pressed", [])


def _late(rig, seconds):
    """作废命令发出去以后，确认框过 ``seconds`` 秒才弹。"""
    real, due = rig.sim._command, []

    def command(cmd):
        if cmd == base.RECIPE.commands["void"]:
            due.append(rig.sim.clock() + seconds)
        else:
            real(cmd)

    act = rig.sim.act

    def acting(actions, windows=True):
        if due and rig.sim.clock() >= due[0]:
            due.clear()
            real(base.RECIPE.commands["void"])
        return act(actions, windows)

    rig.sim._command, rig.sim.act = command, acting


def test_a_confirm_box_that_comes_late_is_still_answered(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    _late(rig, 20)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["status"], out["meta"]["voided"]) == ("saved", ["RR0000001"])


def test_a_confirm_box_that_never_came_is_not_taken_as_cleaned_up(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    _late(rig, 100_000)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "partial_saved" and "held" in out["meta"] and out["meta"]["voided"] == []


@pytest.mark.parametrize("state", ["voided", "taken over"])
def test_a_failure_right_after_the_press_is_judged_from_the_book(tmp_path, monkeypatch, state):
    """按了「ตกลง」服务器就断：恢复后先看那张空单，成了作废才补记、接着录；断开时被人改过的不录第二张。"""
    from companion.express_operator.engine import Crash

    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    runner.state.docs[0].crashes = 2
    head = rig.sim.book["APTRN"][0]

    def pressed(*_args):
        head.update({"DOCSTAT": "C"} if state == "voided" else {"SUPCOD": "P002", "REFNUM": "OTHER"})
        raise Crash("network_wait", "Error -70")

    monkeypatch.setattr(runner.engine, "void_empty", pressed)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    if state == "voided":
        assert (out["status"], out["docnum"], out["meta"]["voided"]) == ("saved", "RR0000002", ["RR0000001"])
    else:
        assert (out["reason"], out["meta"]["voided"], rig.heads()) == ("placeholder_left", [], ["RR0000001"]) and "empty" not in out["meta"]["partial"]


def test_a_press_that_did_not_go_out_is_looked_at_again_before_it_is_repeated(tmp_path, monkeypatch):
    """按「ตกลง」时 Express 无响应没发出去，等它恢复的那段时间人翻到了别的单：重发前再看一眼。"""
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    act, stuck = rig.sim.act, []

    def acting(actions, windows=True):
        if not stuck and actions[0]["do"] == "dialog_button" and "ยกเลิกเอกสาร" in str(rig.sim.dialogs):
            stuck.append(1)
            rig.sim.head[rig.sim.docnum_label()] = "RR0000050"
            reply = act([{"do": "wait", "ms": 0}], windows)
            return {**reply, "hung": True, "results": [{"ok": False, "hung": True}] + [{"ok": False, "skipped": True}] * (len(actions) - 1)}
        return act(actions, windows)

    rig.sim.act = acting
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert stuck and out["meta"]["voided"] == [] and not any("void" in line for line in rig.sim.log)
    assert ("void", "ตกลง") not in rig.sim.pressed


@pytest.mark.parametrize("title, text", [
    ("ป้อนข้อมูลที่ต้องการค้นหา", ""), ("ExpressI", "ค้นหาไม่พบ RR1 ต้องการข้อมูลถัดไปหรือไม่ (Y/N)"), ("Message#. 1031", "ค้นหาข้อมูล 'RR1' ไม่พบ")])
def test_a_search_box_left_open_keeps_the_account_set_held(tmp_path, monkeypatch, title, text):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    monkeypatch.setattr(runner.engine, "_leave_find", lambda: False)
    rig.sim._find = lambda _n: rig.sim.dialog("left", title, text, buttons=("ตกลง", "ยกเลิก"))
    host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert runner.state.held == "D1" and runner.still_held() is True
    rig.sim.dialogs.clear()
    assert runner.still_held() is False


def test_a_menu_that_needs_choosing_is_asked_as_in_ordinary_entry(tmp_path, monkeypatch):
    from companion.express_operator.engine import MenuChoice

    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    monkeypatch.setattr(host.runners["b1"].engine, "ensure_form", lambda kind: (_ for _ in ()).throw(MenuChoice(kind, ["A", "B"])))
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["reason"], out["meta"]["menu_options"], out["meta"]["partial"]["docnum"]) == ("menu_choice", ["A", "B"], "RR0000001")


def test_a_licence_refusal_while_opening_stops_the_batch(tmp_path, monkeypatch):
    from companion.express_operator.engine import Blocked

    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    monkeypatch.setattr(runner.engine, "ensure_form", lambda _kind: (_ for _ in ()).throw(Blocked("license", "-330")))
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "license" and runner.state.status == base.K.BATCH_STOPPED


def test_stop_pressed_during_the_void_keeps_the_void_but_enters_nothing(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    real = runner.engine.void_empty

    def void(*args):
        result = real(*args)
        assert runner.stop_now() is False   # 正在做：不许另一条线程这会儿去关 Express
        return result

    monkeypatch.setattr(runner.engine, "void_empty", void)
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["status"] != "saved" and out["meta"]["voided"] == ["RR0000001"]
    assert rig.heads() == ["RR0000001"] and runner.state.status == base.K.BATCH_STOPPED and runner.state.current == ""


@pytest.mark.parametrize("stop", ["Stopped", "Interrupted", "ExpressHung"])
def test_closing_the_refusal_box_never_hides_why_it_stopped(tmp_path, monkeypatch, stop):
    from companion.express_operator import engine as E

    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    engine = host.runners["b1"].engine
    error = {"Stopped": E.Stopped(), "ExpressHung": E.ExpressHung("hung")}.get(stop) or E.Interrupted.__new__(E.Interrupted)
    monkeypatch.setattr(engine, "ensure_form", lambda _kind: (_ for _ in ()).throw(E.Blocked("license", "-330")))
    monkeypatch.setattr(engine, "_close_dialogs", lambda: (_ for _ in ()).throw(error))
    assert host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)["reason"] == "license"


def test_a_lock_met_after_the_confirmation_is_waited_out(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    real = rig.sim.dialog

    def dialog(name, title, text, buttons=("ตกลง",), after=None):
        real(name, title, text, buttons=buttons, after=after)

    press, held = rig.sim.act, []

    def acting(actions, windows=True):
        if actions[0]["do"] == "dialog_button" and "ยกเลิกเอกสาร" in str(rig.sim.dialogs) and not held:
            held.append(1)   # 确认了，写表时撞上别人的锁：锁放开后才写成作废
            rig.sim.dialogs.clear()
            head = rig.sim.book["APTRN"][0]
            rig.sim.lock_left, rig.sim.after_lock = 5, lambda: head.update(DOCSTAT="C")
            dialog("lock", "", "ไฟล์ APTRN กำลังพยายามล็อค... ข้อมูลมีผู้อื่นใช้งานอยู่", buttons=("ยกเลิกการทำงาน",))
            actions = [{"do": "wait", "ms": 0}] * len(actions)
        return press(actions, windows)

    rig.sim.act = acting
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert held and (out["status"], out["meta"]["voided"]) == ("saved", ["RR0000001"])
    assert ("lock", "ยกเลิกการทำงาน") not in getattr(rig.sim, "pressed", [])


def test_a_document_a_person_starts_after_the_line_dropped_is_not_cancelled(tmp_path, monkeypatch):
    from companion.express_operator.engine import Crash

    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]

    def dropped(_number):
        rig.sim._command(base.RECIPE.commands["new"])   # 断线后人在同一个 Express 里新开了一张
        rig.sim.head["ผู้จำหน่าย"] = "P002"
        raise Crash("network_wait", "Error -70")

    monkeypatch.setattr(runner.engine, "_wait_for", lambda *_a: dropped(""))
    monkeypatch.setattr(runner.session, "close", lambda: pytest.fail("closed Express over a person's document"))
    host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert rig.sim.editing and rig.sim.head["ผู้จำหน่าย"] == "P002" and not getattr(rig.sim, "pressed", []) and runner.state.held


def test_a_tool_failure_while_opening_stops_the_batch(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    monkeypatch.setattr(runner.engine, "ensure_form", lambda _kind: (_ for _ in ()).throw(base.Unexpected("menu not found")))
    assert host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)["reason"] == "partial_saved"
    assert runner.state.status == base.K.BATCH_STOPPED


def test_the_same_invoice_entered_by_someone_meanwhile(tmp_path, monkeypatch):
    """作废成了、同时账套里已有别人录好的这张：回已写入，但作废掉的那张也要说。还没作废就录好了的，不再作废。"""
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    draft = runner.draft_type(**{**runner.state.docs[0].draft, "void_empty": "RR0000001"})
    empty = {"docnum": "RR0000001", "missing": [], "empty": True}
    assert runner._to_void(draft, {"docnum": "", "partial": [empty]}) == "RR0000001"
    assert runner._to_void(draft, {"docnum": "RR0000050", "partial": [empty]}) == ""
    monkeypatch.setattr(runner.engine, "void_empty", lambda *_a: ("done", ""))
    monkeypatch.setattr(runner, "_in_book", lambda *_a: {"docnum": "RR0000050", "partial": [], "placeholders": []})
    d = runner.state.docs[0]
    found = runner._void_empty(d, draft, {"docnum": "", "partial": [empty], "placeholders": ["RR0000001"]})
    assert found["docnum"] == "RR0000050" and d.voided == ["RR0000001"]


def test_stop_with_a_box_left_after_a_void_that_worked_keeps_express_open(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    runner = host.runners["b1"]
    real = runner.engine.void_empty

    def void(*args):
        real(*args)
        runner.stop_now()
        rig.sim.dialog("odd", "ExpressI", "คำถามที่ไม่รู้จัก", buttons=("ตกลง", "ยกเลิก"))
        return "held", "a box stayed"

    monkeypatch.setattr(runner.engine, "void_empty", void)
    monkeypatch.setattr(runner.session, "close", lambda: pytest.fail("closed Express with a box open"))
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert out["reason"] == "left_open" and out["meta"]["voided"] == ["RR0000001"]
    assert runner.still_held() is True and runner.state.status == base.K.BATCH_STOPPED


def test_a_void_express_writes_slowly_is_not_reported_as_failed():
    """作废键按下后 Express 把单头改成作废要一会儿（账套在网络盘上、机器忙）。原来只在 2 秒里读 3 次，没读到就报「没作废成」、
    把已作废的空单头交给人；现在多等几次（共约 10 秒）再下结论，真没作废成的照旧带单号报（12-27 整批审查 O5）。"""
    from types import SimpleNamespace

    from companion.express_operator.engine import Engine

    def engine(reads_before_void):
        seen, slept, events = [], [], []

        def rows_since(_before, _tables):
            seen.append(1)
            status = "N" if len(seen) <= reads_before_void else "C"
            return {"APTRN": [{"DOCNUM": "RR0000001", "DOCSTAT": status, "_del": False}]}

        me = SimpleNamespace(book=SimpleNamespace(rows_since=rows_since), draft=from_payload("D1", base.job("D1", 1, 1)),
                             rec={"voided": ["RR0000001"], "reports": [{"reason": "voided", "docnum": "RR0000001"}]},
                             sleep=slept.append, _event=lambda name, **more: events.append(name))
        Engine._voids_checked(me, {})
        return me, slept, events

    late, slept, events = engine(4)                            # 第 5 次才读到作废
    assert late.rec["voided"] == ["RR0000001"] and "void_failed" not in late.rec and events == []
    assert 4.0 <= sum(slept) <= 10.0
    never, slept, events = engine(99)                          # 真没作废成：等满了照旧报
    assert never.rec["voided"] == [] and never.rec["void_failed"] == ["RR0000001"] and never.rec["recheck"] is True
    assert events == ["void_failed"] and never.rec["reports"] == [] and sum(slept) <= 12.0
    at_once, slept, _ = engine(0)                              # 平常：一次就读到，不等
    assert at_once.rec["voided"] == ["RR0000001"] and slept == []


def test_entering_again_after_the_half_document_was_voided_by_hand_looks_for_its_bank_line_first(tmp_path, monkeypatch):
    """人在 Express 里作废了半截单再点重试：从头录之前先去收它留在户头上的流水（``payment.clear_left_bank_line``）；收不了照样录。"""
    from companion.express_operator import payment

    asked = []

    def clear(_book, doctype, docnum):
        asked.append((doctype, docnum, len(rig.sim.book["APTRN"])))
        raise OSError("busy")

    monkeypatch.setattr(payment, "clear_left_bank_line", clear)
    rig = Rig(tmp_path, monkeypatch)
    rig.book.rows_with, rig.book.dir = (lambda *_a: []), tmp_path / "book"
    host, stopped = rig.left_empty()
    assert stopped["reason"] == "partial_saved" and asked == []
    rig.sim.book["APTRN"][0]["DOCSTAT"] = "C"
    assert host.handle("t3", rig.job(), rig.st)["status"] == "saved"
    assert asked == [("RR", "RR0000001", 1)]


def test_an_express_given_up_while_voiding_is_not_held_for_a_person(tmp_path, monkeypatch):
    """D-252：作废上次留下的空单头时才看出人把 Express 换到了别的公司：整批停、不算留着等人，再交能接着办。"""
    rig = Rig(tmp_path, monkeypatch)
    host, _stopped = rig.left_empty()
    start = host._start

    def started(*args, **more):
        runner = start(*args, **more)

        def changed():
            stop = NeedHuman("company_mismatch", "TEST")
            stop.hands_off = runner.session.hands_off = True
            raise stop

        runner.engine.confirm_book = changed
        return runner

    monkeypatch.setattr(host, "_start", started)
    for runner in host.runners.values():
        runner.session.hands_off = True   # 逼它另起一个录单台
    out = host.handle("t3", rig.job(void_empty="RR0000001"), rig.st)
    assert (out["status"], out["reason"]) == ("human", "company_mismatch") and "held" not in out["meta"] and not host.runners
    monkeypatch.setattr(host, "_start", start)
    done = host.handle("t4", rig.job(void_empty="RR0000001"), rig.st)
    assert (done["status"], done["meta"]["voided"]) == ("saved", ["RR0000001"])
