# -*- coding: utf-8 -*-
"""代录打字途中人关掉单据窗口、点开「选公司」（D-291，12-31 测试机真机）：接着发的回车选中了公司列表第一行，差点切进别家账套。

底线：自己那张单据窗口没了、或光标在人的窗口里，一个键都不发；人在换公司的，那个 Express 整个不碰。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from _fake_express import FakeBook, FakeExpress, samples
from test_operator_batch import RECIPE, make

from companion.express_operator import contract as K
from companion.express_operator import win32_desk
from companion.express_operator.desk import Away, run
from companion.express_operator.engine import Crash, Engine, NeedHuman
from companion.express_operator.session import Session

LIST_BUTTONS = ("ตกลง", "ยกเลิก", "ค้นหา", "เรียงใหม่ <Tab>")


def _engine(at=None, act="choose_company_by_hand", *, switching=True, background=True):
    """``at`` = 第几个键发出去之前人动手；回引擎与假 Express。"""
    sim = FakeExpress(RECIPE.data, background=background)
    engine = Engine(sim, RECIPE, FakeBook(sim), sleep=lambda _s: None)
    sim.keys = 0

    def on_key():
        sim.keys += 1
        if sim.keys == at:
            getattr(sim, act)()
            sim.saved_then = sim.trap_saves, len(getattr(sim, "pressed", []))

    sim.on_key = on_key
    engine.taken_over = lambda: switching and any(d["name"] == "companies" for d in sim.dialogs)
    return engine, sim


def _keys_in(draft):
    engine, sim = _engine()
    assert engine.run(draft)["outcome"] == "saved"
    return sim.keys


@pytest.mark.parametrize("background", [True, False])
@pytest.mark.parametrize("index", range(4))
def test_choosing_a_company_before_any_key_never_gets_a_key(index, background):
    draft = samples()[index]
    total = _keys_in(draft)
    assert total > 20
    after_form_opened = 0
    for at in range(1, total + 1):
        engine, sim = _engine(at, background=background)
        rec = engine.run(draft)
        if not hasattr(sim, "saved_then"):   # 前台做法的键数不同：这一轮没动到手
            continue
        boxes = [d["name"] for d in sim.dialogs]
        pressed = getattr(sim, "pressed", [])[sim.saved_then[1]:]
        assert boxes == ["companies"] and pressed == [] and sim.trap_saves == sim.saved_then[0], (at, engine.where(), pressed)
        assert engine.given_up and (rec["outcome"], rec["reason"], rec["voided"]) == ("need_human", "company_mismatch", []), (at, rec)
        after_form_opened += bool(rec.get("recheck"))
    assert after_form_opened > total * 0.8   # 余下的几个是开菜单那几下：单据窗口还没开，账套里不会有这张


def test_closing_the_form_only_stops_that_document():
    draft = samples()[0]
    engine, sim = _engine(_keys_in(draft) // 2, "close_form_by_hand")
    rec = engine.run(draft)
    assert (rec["outcome"], rec["reason"], rec.get("held"), rec.get("recheck")) == ("need_human", "interrupted", None, True)
    assert not engine.given_up and sim.dialogs == [] and sim.trap_saves == 0
    sim.on_key = lambda: None
    assert engine.run(samples()[1])["outcome"] == "saved"


def test_an_express_that_is_gone_altogether_is_still_a_crash():
    engine, sim = _engine()
    engine.begin(samples()[0])
    engine.held_form, sim.alive = 800, False
    sim.do = lambda _a: (_ for _ in ()).throw(Away("gone"))
    with pytest.raises(Crash):
        engine.check_form()


def test_keys_do_not_go_into_the_users_window():
    draft = samples()[0]
    engine, sim = _engine()
    sim.can_activate, sim.covered = True, False
    count = [0]

    def cover():
        count[0] += 1
        if count[0] == 30:
            sim.covered = True

    sim.on_key = cover
    rec = engine.run(draft)
    assert (rec["outcome"], rec["reason"]) == ("need_human", "interrupted") and "another document window" in rec["detail"]


def test_a_box_the_user_opened_while_cc_waited_is_not_answered():
    """人点了关窗，Express 问要不要丢掉这张：CC 等他停手以后，接着的回车不能替他按「ตกลง」。"""
    draft = samples()[0]
    engine, sim = _engine()
    paused = [False]

    def presence():
        if engine._stage == "line" and not paused[0]:
            paused[0] = True
            sim.dialog("1312", "Message#. 1312", "กรุณายืนยัน", buttons=("ตกลง", "ยกเลิก"))
            return True
        return False

    engine.presence = presence
    rec = engine.run(draft)
    assert paused[0] and (rec["outcome"], rec["reason"], rec["held"]) == ("need_human", "left_open", True) and "1312" in rec["detail"]
    assert getattr(sim, "pressed", []) == [] and sim.editing   # 框和那张单原样留给他


def test_the_batch_leaves_that_express_alone(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples())
    count = [0]

    def on_key():
        count[0] += 1
        if count[0] == 40:
            sim.choose_company_by_hand()

    sim.on_key = on_key
    session.hands_off = session.leave_open = False

    def taken_over():
        session.hands_off = session.hands_off or any(d["name"] == "companies" for d in sim.dialogs)
        session.leave_open = session.hands_off
        return session.hands_off

    real_close = session.close
    session.taken_over = r.engine.taken_over = taken_over
    session.close = lambda: None if session.leave_open else real_close()
    state = r.run()
    assert (state.status, state.reason, state.held) == (K.BATCH_STOPPED, "company_mismatch", "")
    assert [d.status for d in state.docs][1:] == [K.PENDING] * 3 and state.docs[0].recheck
    assert sim.alive and [d["name"] for d in sim.dialogs] == ["companies"] and getattr(sim, "pressed", []).count(("companies", "ตกลง")) == 0


@pytest.mark.parametrize("title, other", [("Express Accounting", True), ("Express Accounting - RR - ซื้อเงินเชื่อ", False)])
def test_the_company_list_counts_as_another_company_though_the_status_bar_still_shows_ours(tmp_path, title, other):
    """公司列表开着时状态栏还写着原来那家（12-31 真机）：不能照它当没换。单据上选物料的列表钮一样，不算。"""
    here = str(tmp_path)
    windows = [{"hwnd": 1, "title": title, "owned": False, "rect": [0, 0, 9, 9], "pid": 7, "texts": [f"บริษัท ก ({here}) by A"]},
               {"hwnd": 2, "title": "", "owned": True, "rect": [0, 0, 5, 5], "pid": 7, "texts": list(LIST_BUTTONS)}]
    desk = SimpleNamespace(act=lambda actions, windows=True, _w=windows: {"results": [{"ok": True, "windows": _w}]})
    session = Session(desk, RECIPE, company_name="บริษัท ก", account_dir=here, express_exe="", credential_target="t")
    session.attached, session.pid = True, 7
    assert session.taken_over() is other and session.hands_off is other
    if other:
        session.hands_off, session.attached, session.company_deferred = False, True, True   # 云端推迟核公司的也认
        assert session.taken_over()
        session.hands_off, session.attached, session.company_deferred = False, True, False
        with pytest.raises(NeedHuman) as stop:
            session.still_here()
        assert stop.value.reason == "company_mismatch" and stop.value.hands_off


@pytest.mark.parametrize("presses, stays", [(3, False), (99, True)])
def test_a_slow_work_date_box_after_a_restart_is_not_taken_for_the_user_changing_company(tmp_path, presses, stays):
    """CC 在工作日期那一步被结束、重开后收拾：框关得慢的接着收，一直进不去的直接退出，都不当成人在换公司留着（占着授权名额）。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    pressed, left, gave = [0], [], []
    act = sim.act

    def slow(actions, windows=True):
        if actions[0] == {"do": "dialog_button", "text": "ตกลง"}:
            pressed[0] += 1
            return {"results": [{"ok": True}]}
        return act(actions, windows)

    session.desk = SimpleNamespace(act=slow, pid=7)
    session.stage = lambda: "main" if pressed[0] >= presses else "work_date"
    session.leave_unopened = lambda: left.append(1)
    session.taken_over = lambda: gave.append(session.stage()) or False
    r.recover_orphan()
    assert bool(left) is stays and "work_date" not in gave and session.closed == (0 if stays else 1)


# ── 桌面层：只问系统，不给 Express 发消息 ───────────────────────────────────────────────
MAIN, AREA, MINE, HIS, CELL, HIS_CELL, BOX, BOX_CELL = 1, 2, 3, 4, 5, 6, 7, 8


class Windows:
    parents = {AREA: MAIN, MINE: AREA, HIS: AREA, CELL: MINE, HIS_CELL: HIS, BOX: MAIN, BOX_CELL: BOX}
    classes = {AREA: "MDIClient", BOX: "#32770"}

    def __init__(self):
        self.gone = set()

    def IsWindow(self, hwnd):
        return int(hwnd) not in self.gone

    def GetParent(self, hwnd):
        return None if int(hwnd) in self.gone else self.parents.get(int(hwnd))


@pytest.fixture
def desk(monkeypatch):
    user32 = Windows()
    monkeypatch.setattr(win32_desk, "user32", user32, raising=False)
    monkeypatch.setattr(win32_desk, "HWND", int, raising=False)
    one = object.__new__(win32_desk.WindowsDesk)
    one._cls = lambda hwnd: user32.classes.get(int(hwnd or 0), "")
    one.holding, one.user32 = MINE, user32
    return one


def _how(desk, focus):
    try:
        desk.ours(focus)
    except Away as away:
        return away.how
    return ""


def test_only_our_own_window_and_its_boxes_take_keys(desk):
    assert [_how(desk, at) for at in (CELL, MINE, BOX_CELL, None, HIS_CELL)] == ["", "", "", "", "covered"]
    desk.user32.gone = {MINE, CELL}
    assert [_how(desk, at) for at in (CELL, BOX_CELL, HIS_CELL, None)] == ["gone"] * 4
    desk.holding = 0
    assert _how(desk, HIS_CELL) == ""


def test_a_command_goes_only_to_our_window_in_front(desk):
    sent = []
    desk._gate, desk._do = lambda: None, lambda a: sent.append(a["do"]) or {}
    for front, ok in ((MINE, True), (0, True), (HIS, False)):   # 0 = 忙，没读到激活的是哪个：窗口还在，照发
        desk.front_form = lambda front=front: front
        out = run(desk.do, [{"do": "command", "cmd": 1}, {"do": "keys", "text": "{ENTER}"}])
        assert [r["ok"] for r in out] == [ok, ok] and (ok or out[0]["away"] == "covered" and out[1]["skipped"])
    assert sent == ["command", "keys"] * 2
