# -*- coding: utf-8 -*-
"""人在 CC 开的那个 Express 里录到一半的单（D-283，12-31 测试机 2）：CC 关窗口、退 Express、放弃收尾之前先看有没有在编辑中的单，不是 CC 自己
这会儿开的就不关、不退、不取消。以前靠关的时候弹不弹 1312（未存）来认，单头已落账的 Express 不弹：没录完的行丢、留空单头，录完一行的直接存成真单。"""
from __future__ import annotations

import pytest

from companion.express_operator import contract as K
from test_operator_batch import make as _make, samples


def make(tmp_path, drafts):
    """会话照真的：``leave_open`` 时只放手、不退出 Express。"""
    r, sim, session, *rest = _make(tmp_path, drafts)
    closing = session.close
    session.close = lambda: None if getattr(session, "leave_open", False) else closing()
    return (r, sim, session, *rest)

HEAD, HALF_LINE, ONE_LINE = "只填单头", "单头已落账、第一行没录完", "录完一行"
STATES = [HEAD, HALF_LINE, ONE_LINE]


def _users(state, name="IV - ขายเงินเชื่อ"):
    return {"name": name, "editing": True, **({} if state == HEAD else {"docnum": "IV0000049"})}


def _untouched(sim, half):
    return half in sim.under and not getattr(sim, "lost", []) and not getattr(sim, "discarded", []) and sim.alive


@pytest.mark.parametrize("state", STATES)
def test_opening_a_form_over_the_users_half_document(tmp_path, state):
    """开单据窗口之前：只填了单头的，新窗口开在它上面、录完也不退出；单头已落账的，停下请人先处理。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(state)
    sim.under = [half]
    r.run()
    doc = r.state.docs[0]
    assert _untouched(sim, half)
    if state == HEAD:
        assert doc.status == K.SAVED
    else:
        assert (doc.status, doc.reason, doc.held) == (K.WAITING, "left_open", True)
        assert not any(sim.book.values())   # CC 自己的也一个字没录


def test_forms_with_nothing_being_typed_are_still_closed_first(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    sim.under = [{"name": "HP - ซื้อเงินสด", "editing": False}]
    r.run()
    assert r.state.docs[0].status == K.SAVED and sim.under == [] and session.closed == 1


@pytest.mark.parametrize("state", STATES)
def test_a_half_document_behind_ours_keeps_express_from_being_closed(tmp_path, state):
    """CC 录着的时候人在后面开了一张：录完收尾、建主档前退出，都不退。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(state)
    real = r.engine.enter_lines

    def meanwhile():
        real()
        sim.under = [half]

    r.engine.enter_lines = meanwhile
    r.run()
    assert r.state.docs[0].status == K.SAVED and _untouched(sim, half)
    r._reopen = False
    r.close_express()
    assert _untouched(sim, half)


def test_a_document_the_user_starts_after_ours_was_saved_is_not_cancelled(tmp_path):
    """CC 的单存好以后，人在同一个窗口里按「新建」录自己的：收尾时不取消、不作废、不退出。"""
    from _fake_express import NEW

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    assert r.run_one(r.state.docs[0].doc_id).status == K.SAVED
    sim._command(NEW)
    sim.head["ผู้จำหน่าย"] = "USER"
    r.finish()
    assert sim.alive and sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and session.leave_open is True


@pytest.mark.parametrize("number", ["RR**NEW**", "RR0000050"])
def test_the_same_kind_of_document_in_front_is_never_typed_over(tmp_path, number):
    """菜单把人录到一半的同一种单带到前面：单号格是 NEW 的、已经占了号的，都停下，不按「新建」。"""
    from _fake_express import NEW

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    real = r.engine.ensure_form

    def brought(kind):
        real(kind)
        sim._command(NEW)
        sim.head.update({"ผู้จำหน่าย": "USER", sim.docnum_label(): number})

    r.engine.ensure_form = brought
    r.run()
    doc = r.state.docs[0]
    assert (doc.status, doc.reason) == (K.WAITING, "left_open") and sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and sim.alive


@pytest.mark.parametrize("users", [False, True])
def test_when_the_forms_cannot_be_listed_only_the_front_one_is_watched(tmp_path, users):
    """逐个窗口读不了的电脑：照样录得了单、录完照常退出；前台是人录到一半的，照样不碰。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(ONE_LINE)
    sim.under = [half] if users else []
    real = sim.do
    sim.do = lambda a: (_ for _ in ()).throw(RuntimeError("no such control")) if a.get("do") == "editing_forms" else real(a)
    r.run()
    if users:
        assert r.state.docs[0].reason == "left_open" and _untouched(sim, half)
    else:
        assert r.state.docs[0].status == K.SAVED and not sim.alive


def test_a_busy_express_does_not_read_as_everything_finished(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.engine.users, r.engine.user_form_kept = {900}, True
    real = r.engine.act
    busy = [True]

    def act(actions, *a, **k):
        if actions[0]["do"] == "editing_forms":
            return {"hung": True, "results": [{"ok": True, "forms": []}]}
        return {"results": [{"ok": True, "hung": busy[0]}]} if actions[0]["do"] == "responsive" else real(actions, *a, **k)
    r.engine.act = act
    with pytest.raises(Exception, match="not responding"):
        r.engine.sync_forms()
    assert r.engine.users == {900}
    busy[0] = False   # Express 有响应，只是哪个格子读字总超时：退回只看前台，不因此录不了单
    assert r.engine.sync_forms() == set() and r.engine.users == {900}


def test_the_users_saved_document_over_ours_is_never_voided(tmp_path):
    """CC 录到一半，人在上面另开一张同种的、录完存好了：CC 停下收尾时读到的是他的单号，不能拿去作废。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:1])

    def users_saved():
        sim.covered = True
        sim.book["APTRN"].append({"DOCNUM": "RR0000050", "SUPCOD": "USER", "DOCSTAT": "N", "_del": False, "_row": 9, "NETAMT": 5.0})
        fields = sim.fields
        sim.fields = lambda: [{"hwnd": 1, "cls": "Edit", "rect": [0, 0, 1, 1], "label": sim.docnum_label(), "text": "RR0000050"}] if sim.covered else fields()
        raise NeedHuman("unknown_screen", "covered")

    _cut_in(r, sim, "enter_lines", users_saved)
    r.run()
    assert not any("void" in line for line in sim.log) and next(h for h in sim.book["APTRN"] if h["DOCNUM"] == "RR0000050")["DOCSTAT"] == "N"
    assert r.state.held and sim.alive


def test_a_users_document_over_our_leftover_keeps_ours_in_mind(tmp_path):
    from companion.express_operator.batch import Held
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    _cut_in(r, sim, "enter_lines", lambda: (_ for _ in ()).throw(NeedHuman("unknown_screen", "x")))
    r.engine.abandon = lambda: r.engine.rec.update(held=True, recheck=True) or []   # 没收掉
    first, second = r.state.docs
    r.run_one(first.doc_id)
    del r.engine.abandon
    mine, sim.covered = r.engine.my_form, True
    real = sim.do
    sim.do = lambda a: {"front": 901, "forms": [{"hwnd": 800, "title": "RR", "active": False}, {"hwnd": 901, "title": "IV", "active": True}]} \
        if a.get("do") == "editing_forms" else real(a)
    with pytest.raises(Held):
        r.run_one(second.doc_id)
    assert r.engine.mine and r.engine.my_form == mine == 800 and 901 in r.engine.users


def test_the_users_unmaximized_document_behind_is_not_taken_for_ours_when_new_did_not_open(tmp_path):
    """「新建」被框拦下、没开出单：后面人的半张单早已登记，不当成自己没收掉的，批次不停住。"""
    from _fake_express import NEW

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    half = _users(HALF_LINE)
    sim.maximized, sim.under = False, [half]
    real, once = sim._command, [True]

    def command(cmd):
        if cmd == NEW and once:
            once.clear()
            sim.dialog("70", "Message#. 70", "วันที่ไม่อยู่ในช่วง")
            return
        real(cmd)
    sim._command = command
    first, second = r.state.docs
    r.run_one(first.doc_id)
    assert first.status == K.WAITING and not r.state.held
    assert r.run_one(second.doc_id).status == K.SAVED and _untouched(sim, half)


def _cut_in(r, sim, at, do):
    """CC 走到 ``at`` 这一步时，先发生 ``do``，再接着走（``do`` 只来一次）。"""
    real, once = getattr(r.engine, at), [True]

    def step(*args, **kwargs):
        if once:
            once.clear()
            do()
        return real(*args, **kwargs)
    setattr(r.engine, at, step)


def _users_new(sim, number=""):
    from _fake_express import NEW

    sim._command(NEW)
    sim.head["ผู้จำหน่าย"] = "USER"
    if number:
        sim.head[sim.docnum_label()] = number


def test_the_user_starting_just_before_new_is_pressed_is_noticed(tmp_path):
    """看过一遍没有在录的单，等人停手的那会儿人自己按了「新建」：真要按之前再看一次，不按、不取消。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    real, waited = r.engine._person, []

    def person():
        real()
        if r.engine.form_open and not waited:
            waited.append(1)
            _users_new(sim)

    r.engine._person = person
    r.run()
    assert waited and sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and not sim.dialogs and r.state.docs[0].reason == "left_open"


def test_our_half_document_covered_by_another_window_is_not_taken_for_the_users(tmp_path):
    """CC 录到一半停下，人另开了个窗口盖在上面看：不能当成人的单放手，按没收干净留着等人。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:1])

    def cover():
        sim.covered = True
        raise NeedHuman("unknown_screen", "covered")

    _cut_in(r, sim, "enter_lines", cover)
    r.run()
    doc = r.state.docs[0]
    assert sim.alive and sim.editing and r.state.held == doc.doc_id and not r.engine.user_form_kept


def test_our_half_document_after_the_person_answered_a_box_is_still_ours(tmp_path):
    """录入中途的框，人在对话里答了：编辑中的那张照旧是 CC 自己的，取消、收干净。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    draft = samples()[0]
    d = r.state.docs[0]
    r.engine.begin(draft)
    r.engine._before = d.counts_before = r.engine.book.counts()
    r.state.counts_start = dict(d.counts_before)
    r.engine.ensure_form(draft.doc_type)
    r.engine._press_new(draft.doc_type)
    d.status, d.held, d.dialog, r.state.held = K.WAITING, True, {"stage": "editing"}, d.doc_id
    r.engine.answer_held = lambda *_a: {"state": "pressed"}
    assert r.answer(d.doc_id, "x", "ตกลง") == {"state": "pressed", "redo": True}
    assert not sim.editing and not r.engine.user_form_kept


def test_after_our_held_document_was_saved_the_next_one_in_the_window_is_the_users(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    d = r.state.docs[0]
    assert r.run_one(d.doc_id).status == K.SAVED
    number, d.status, d.docnum, d.held, r.state.held, r.engine.mine = d.docnum, K.WAITING, "", True, d.doc_id, True   # 保存途中弹框停住，人答完存好了
    _users_new(sim)
    r.still_held()
    r.finish()
    assert (d.status, d.docnum) == (K.SAVED, number) and sim.alive and sim.editing and sim.head["ผู้จำหน่าย"] == "USER"


def test_an_express_that_is_gone_does_not_mark_the_next_one_as_the_users(tmp_path):
    from companion.express_operator.desk import Refused

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    real = sim.act
    r.run_one(r.state.docs[0].doc_id)
    sim.act = lambda *a, **k: (_ for _ in ()).throw(Refused("no Express window"))
    r._close()
    sim.act = real
    assert not r.engine.user_form_kept and not getattr(session, "leave_open", False)


def test_a_toolbar_that_greys_a_moment_later_is_not_the_users_document(tmp_path):
    """自己上一张刚存完，「保存」过一会儿才灰：接着录别的单种，不停。"""
    drafts = samples()[:2]
    r, sim, session, *_ = make(tmp_path, drafts)
    assert drafts[0].doc_type != drafts[1].doc_type
    r.run_one(r.state.docs[0].doc_id)
    real, late = sim.do, [2]

    def do(a):
        out = real(a)
        if late[0] and not sim.editing:
            if a.get("do") == "toolbar":
                late[0] -= 1
                return {"buttons": [dict(b, enabled=True) for b in out["buttons"]]}
        return out
    sim.do = do
    assert r.run_one(r.state.docs[1].doc_id).status == K.SAVED and not r.engine.user_form_kept


def test_a_report_window_over_the_users_head_only_document_does_not_stop_the_batch(tmp_path):
    """前台是没有「保存」的报表窗口，工具栏读到的是后面那张的：照旧先关掉报表，后面只填了单头的留着，接着录。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(HEAD)
    sim.under = [half, {"name": "รายงาน", "editing": False}]
    r.run()
    assert r.state.docs[0].status == K.SAVED and _untouched(sim, half) and sim.under == [half]


def test_the_batch_waits_for_the_person_instead_of_failing_one_after_another(tmp_path):
    """因为人的单停下的：后面的单一起等，不一张张报；他处理完，接着录。"""
    from companion.express_operator.batch import Held

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    half = _users(ONE_LINE)
    sim.under = [half]
    first, second = r.state.docs
    assert r.run_one(first.doc_id).reason == "left_open"
    for _again in range(3):
        with pytest.raises(Held):
            r.run_one(second.doc_id)
    assert second.status == K.PENDING and _untouched(sim, half)
    half["editing"] = False
    assert r.run_one(second.doc_id).status == K.SAVED
    r.finish()
    assert not sim.alive and not r.engine.user_form_kept   # 他处理完了，照常退出


def test_only_the_document_in_the_way_is_waited_for(tmp_path):
    """挡路的那张处理完就接着录；后面只填了单头的本来就不挡。"""
    r, sim, session, *_ = make(tmp_path, samples()[:2])
    head, way = _users(HEAD, "HP - ซื้อเงินสด"), _users(ONE_LINE)
    sim.under = [head, way]
    first, second = r.state.docs
    r.run_one(first.doc_id)
    sim.under.remove(way)
    assert r.run_one(second.doc_id).status == K.SAVED and sim.under == [head]


def test_a_document_the_person_typed_in_our_window_meanwhile_is_not_put_away(tmp_path):
    """停在框上等人；人收掉 CC 那张，在同一个窗口录自己的。下一张之前收尾时不碰它。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])

    def cover():
        sim.covered = True
        raise NeedHuman("unknown_screen", "covered")

    _cut_in(r, sim, "enter_lines", cover)
    first, second = r.state.docs
    r.run_one(first.doc_id)
    sim.covered, sim.editing, sim.grid, sim.head = False, False, [], {}
    _users_new(sim, "RR0000077")
    try:
        r.run_one(second.doc_id)
    except Exception:   # 等人也行，只要不碰他的
        pass
    assert sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and not sim.dialogs and not any("void" in line for line in sim.log)


def test_express_hanging_right_after_new_was_sent_still_leaves_our_own_document(tmp_path):
    from companion.express_operator.engine import Blocked

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    engine = r.engine
    engine.begin(samples()[0])
    engine.ensure_form(samples()[0].doc_type)
    real = engine._health
    engine._health = lambda: (_ for _ in ()).throw(Blocked("record_locked", "after new")) if sim.editing else real()
    with pytest.raises(Blocked):
        engine._press_new(samples()[0].doc_type)
    assert engine.mine


def test_failing_to_write_the_forms_down_does_not_stop_the_document(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.engine.on_user_form = lambda: (_ for _ in ()).throw(PermissionError("in use"))
    r.run()
    assert r.state.docs[0].status == K.SAVED


def test_building_a_master_does_not_forget_our_covered_document(tmp_path):
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])

    def cover():
        sim.covered = True
        raise NeedHuman("unknown_screen", "covered")

    _cut_in(r, sim, "enter_lines", cover)
    r.run_one(r.state.docs[0].doc_id)
    r.state.held = ""
    r.close_express()
    assert r.state.held and r.engine.mine and not r._reopen and sim.alive


def test_our_own_covered_leftover_waits_for_the_person_and_is_never_taken_for_his(tmp_path):
    """上一张被别的窗口盖住没收掉，停下时看不到它的内容：之后说不准动没动过，不自己取消；人在 Express 里取消了就接着录。"""
    from companion.express_operator.batch import Held
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])

    def cover():
        sim.covered = True
        raise NeedHuman("unknown_screen", "covered")

    _cut_in(r, sim, "enter_lines", cover)
    first, second = r.state.docs
    r.run_one(first.doc_id)
    sim.covered = False
    with pytest.raises(Held):
        r.run_one(second.doc_id)
    assert sim.editing and not r.engine.user_form_kept
    sim.editing, sim.form = False, None
    assert r.run_one(second.doc_id).status == K.SAVED


def test_the_first_look_at_a_kind_of_form_meeting_the_users_document_stops_one_document(tmp_path):
    from companion.express_operator.probe import probe_form

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    r.probe = lambda kind: probe_form(r.engine, kind)
    sim.under = [_users(HALF_LINE)]
    d = r.run_one(r.state.docs[0].doc_id)
    assert (d.status, d.reason, d.held) == (K.WAITING, "left_open", True) and r.state.status != K.BATCH_STOPPED


def test_new_that_was_not_sent_leaves_the_persons_document_alone(tmp_path):
    """按「新建」时 Express 无响应、没发出去；人这时自己开了一张：放弃收尾不碰它。"""
    from companion.express_operator.engine import Interrupted

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    real = r.engine._desk_act

    def desk(actions, windows=True, guard=None):
        if actions[0].get("do") == "command" and actions[0]["cmd"] == r.engine.recipe.commands["new"]:
            _users_new(sim)
            raise Interrupted("new", "someone is using Express")
        return real(actions, windows, guard)

    r.engine._desk_act = desk
    r.run()
    assert sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and not sim.dialogs and sim.alive


def test_after_a_restart_both_windows_are_known_by_what_was_written_down(tmp_path):
    """CC 被结束：本机记着自己那张、人那张各在哪个窗口。自己的收掉，人的留着；自己的被盖住时也不当成人的。"""
    from companion.express_operator import host as H

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    H.mark_opened(tmp_path, 7, "b", "", "x")
    r.engine.on_user_form = lambda: H.mark_user_form(tmp_path, 7, r.engine)
    half = _users(HEAD)
    sim.under = [half]

    class Killed(BaseException):
        pass

    _cut_in(r, sim, "enter_lines", lambda: (_ for _ in ()).throw(Killed()))
    with pytest.raises(Killed):
        r.run_one(r.state.docs[0].doc_id)
    info = H.read_marks(tmp_path)["7"]
    assert info["users"] == [900] and info["own_form"] == 800 and info["user_form"] is True
    from companion.express_operator.engine import Engine
    from _fake_express import FakeBook
    again = Engine(sim, r.engine.recipe, FakeBook(sim), sleep=lambda _s: None)   # 新的 CC
    again.mine = True
    H._know_forms(again, info)
    sim.covered = True
    assert again.mine_behind()
    sim.covered = False
    assert not again.mine_behind() and again._front_is_mine()


def _on_person(r, when, do):
    """等人停手的那一会儿，人先做了 ``do``（``when()`` 为真的第一次）。"""
    real, once = r.engine._person, [True]

    def person():
        real()
        if once and when():
            once.clear()
            do()
    r.engine._person = person
    return once


def test_the_user_starting_while_a_form_is_about_to_be_closed_is_noticed(tmp_path):
    """换单种要先关掉前台的窗口：看的时候没在录，等人停手的那会儿他录起来了（单头已落账），不关。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    window = {"name": "IV - ขายเงินเชื่อ", "editing": False}
    sim.under = [window]
    once = _on_person(r, lambda: sim.under == [window] and sim.form is None and r.state.started, lambda: window.update(editing=True, docnum="IV0000049"))
    r.run()
    assert not once and _untouched(sim, window) and r.state.docs[0].status == K.WAITING


def test_cancel_is_not_pressed_on_the_window_the_user_just_went_to(tmp_path):
    """放弃自己那张：核过前台以后人点到了自己的窗口，「取消」不能落在他那张上。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    state = {"over": False}
    real = sim.do

    def do(a):
        if state["over"] and a.get("do") == "editing_forms":
            return {"front": 901, "forms": [{"hwnd": 800, "title": "RR", "active": False}, {"hwnd": 901, "title": "IV", "active": True}]}
        if state["over"] and a.get("do") == "command":
            sim.log.append(f"command on users {a['cmd']}")
        return real(a)
    sim.do = do
    _cut_in(r, sim, "enter_lines", lambda: (_ for _ in ()).throw(NeedHuman("unknown_screen", "x")))
    abandon = r.engine.abandon

    def leaving():
        _on_person(r, lambda: True, lambda: state.update(over=True))
        return abandon()
    r.engine.abandon = leaving
    r.run()
    assert state["over"] and not any("command on users" in line for line in sim.log) and r.state.held and r.engine.mine


@pytest.mark.parametrize("where", ["录单", "探路"])
def test_the_user_going_back_to_his_window_right_after_new_is_not_typed_over(tmp_path, where):
    from companion.express_operator.probe import probe_form

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(HEAD)
    sim.under = [half]
    if where == "探路":
        r.probe = lambda kind: probe_form(r.engine, kind)
    real, pressed = sim.do, []

    def do(a):
        if a.get("do") == "editing_forms" and pressed:
            return {"front": 900, "forms": [{"hwnd": 900, "title": "IV", "active": True}, {"hwnd": 800, "title": "RR", "active": False}]}
        if a.get("do") == "command" and a["cmd"] == r.engine.recipe.commands["new"]:
            pressed.append(1)
        elif pressed and a.get("do") in ("command", "type", "paste", "keys", "key"):
            sim.log.append("typed over the user")
        return real(a)
    sim.do = do
    r.run_one(r.state.docs[0].doc_id)
    assert pressed and "typed over the user" not in sim.log and r.engine.my_form == 800 and 900 in r.engine.users
    assert _untouched(sim, half) and r.state.held


def test_closing_the_batch_does_not_cancel_what_the_user_typed_in_our_window(tmp_path):
    """最后一张没收干净；人把它收了，在同一个窗口录自己的。空闲放手、收尾时认得出单换了，不取消、不退出。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:1])

    def cover():
        sim.covered = True
        raise NeedHuman("unknown_screen", "covered")

    _cut_in(r, sim, "enter_lines", cover)
    r.run()
    assert r.state.held and r.engine.mine
    sim.covered, sim.editing, sim.grid, sim.head = False, False, [], {}
    _users_new(sim)
    r.still_held()
    r.finish()
    assert sim.alive and sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and not sim.dialogs and not any("void" in line for line in sim.log)


def test_the_users_document_behind_is_remembered_where_only_the_front_can_be_watched(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(HEAD)
    sim.under = [half]
    real = sim.do
    sim.do = lambda a: (_ for _ in ()).throw(RuntimeError("no such control")) if a.get("do") == "editing_forms" else real(a)
    r.run()
    assert r.state.docs[0].status == K.SAVED and _untouched(sim, half)


def test_new_that_was_held_back_does_not_make_the_document_ours(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    engine = r.engine
    engine.begin(samples()[0])
    engine.ensure_form(samples()[0].doc_type)
    _users_new(sim)
    with pytest.raises(Exception, match="left_open"):
        engine._press_new(samples()[0].doc_type)
    assert not engine.mine


def test_an_express_kept_for_the_user_is_claimed_again_when_it_goes_on_being_used(tmp_path):
    from types import SimpleNamespace

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    claimed = []
    session.pid, session.desk = None, SimpleNamespace(pid=7)
    session.alive = lambda pid: pid == 7
    session._claim = lambda pid: (claimed.append(pid), setattr(session, "pid", pid))
    r._left_pid, r.engine.users, r.engine.user_form_kept = 7, {900}, True
    r._open()
    assert claimed == [7] and r.engine.users == {900} and r.engine.user_form_kept


def _stuck(r, sim):
    """CC 录到一半、没收掉（人看不清的框之类），留着等人；画面上还是它那张。"""
    from companion.express_operator.engine import NeedHuman, Unexpected

    _cut_in(r, sim, "enter_lines", lambda: (_ for _ in ()).throw(NeedHuman("unknown_screen", "x")))
    real, once = r.engine._close_dialogs, [True]

    def boxes():
        if once:
            once.clear()
            raise Unexpected("unknown dialog left open")
        return real()
    r.engine._close_dialogs = boxes
    first = r.state.docs[0]
    r.run_one(first.doc_id)
    assert r.state.held and r.engine.mine and sim.editing
    return first


@pytest.mark.parametrize("touched", [False, True], ids=["没人动过", "人照同一张票自己录了"])
def test_only_a_document_left_exactly_as_it_was_is_put_away(tmp_path, touched):
    r, sim, session, *_ = make(tmp_path, samples()[:2])
    _stuck(r, sim)
    if touched:   # 同一个窗口、同一个供应商、同一个票号，多填了一格
        sim.head["หมายเหตุ"] = "by hand"
    r.finish() if touched else r.run_one(r.state.docs[1].doc_id)
    if touched:
        assert sim.alive and sim.editing and sim.head["หมายเหตุ"] == "by hand" and not any("void" in line for line in sim.log)
    else:
        assert r.state.docs[1].status == K.SAVED


def test_when_ownership_cannot_be_read_nothing_is_cancelled(tmp_path):
    from companion.express_operator.batch import Held

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    _stuck(r, sim)
    before = dict(sim.head)
    r.engine.sync_forms = lambda: (_ for _ in ()).throw(RuntimeError("not responding"))
    with pytest.raises(Held):
        r.run_one(r.state.docs[1].doc_id)
    assert sim.editing and sim.head == before


def test_our_leftover_under_a_window_only_being_looked_at_is_brought_forward(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:2])
    _stuck(r, sim)
    sim.covered, sim.can_activate = True, True
    assert r.run_one(r.state.docs[1].doc_id).status == K.SAVED


def test_one_failed_look_does_not_forget_the_users_document(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(HALF_LINE)
    r.run_one(r.state.docs[0].doc_id)
    sim.under, r.engine.users, r.engine.user_form_kept = [half], {900}, True
    real, once = sim.do, [True]

    def do(a):
        if a.get("do") == "editing_forms" and once:
            once.clear()
            raise RuntimeError("once")
        return real(a)
    sim.do = do
    r.finish()
    assert _untouched(sim, half) and not once
    r.engine._look()
    assert not r.engine.front_only


def test_a_box_of_our_own_does_not_keep_express_open(tmp_path):
    """登录、工作日期这类框弹着、没有人的单：照常退出，不留一个占着授权名额的。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.state.started = 1.0
    sim.dialog("70", "Message#. 70", "วันที่ไม่อยู่ในช่วง")
    r._close()
    assert not sim.alive


def test_the_window_of_an_earlier_document_does_not_stop_a_void_later(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.engine.begin(samples()[0])
    r.engine.mine, r.engine.my_form = True, 555
    r.engine.mine = False
    assert r.engine.my_form == 0
    r.engine.ensure_form("RR")
    r.engine._owner_guard([{"do": "command", "cmd": r.engine.recipe.commands["void"]}])()


@pytest.mark.parametrize("keys", ["ctrl+F4", "Ctrl + f4"])
def test_the_helper_cannot_close_a_form_by_key(tmp_path, keys):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(ONE_LINE)
    sim.under = [half]
    with pytest.raises(ValueError):
        r.engine.member("key", {"text": keys})
    assert _untouched(sim, half)


def test_a_document_stopped_while_saving_is_not_confused_with_the_same_invoice_typed_by_hand(tmp_path):
    """保存途中停下、人收掉后照同一张票自己录：不取消、不作废。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    first = r.state.docs[0]
    engine, draft = r.engine, samples()[0]
    engine.begin(draft)
    engine._before = first.counts_before = engine.book.counts()
    r.state.counts_start, r.state.started = dict(engine._before), 1.0
    engine.ensure_form(draft.doc_type)
    engine._press_new(draft.doc_type)
    engine._note_my_form()
    engine.walk_header("h")
    engine._save_pressed = True
    engine._after_save_trouble = lambda *_a: engine.rec.update(held=True, recheck=True) or ""
    engine._leave(draft, RuntimeError("x"))
    assert engine.mine and engine.my_shown
    sim.head["เลขที่ใบรับสินค้า"] = "RR0000009"   # 人的那张已经占了自己的号
    first.status, first.held, r.state.held = K.WAITING, False, ""
    r.finish()
    assert sim.alive and sim.editing and sim.head["เลขที่ใบรับสินค้า"] == "RR0000009" and not any("void" in line for line in sim.log)


def test_answering_the_box_alone_does_not_make_our_document_the_persons(tmp_path):
    """人只是把挡着的框答掉，Express 自己补了明细格：还是 CC 自己的，照样收掉、接着录。"""
    r, sim, session, *_ = make(tmp_path, samples()[:2])
    _stuck(r, sim)
    if sim.grid:
        sim.grid[-1]["price"] = "99.00"
    assert r.run_one(r.state.docs[1].doc_id).status == K.SAVED and not r.engine.user_form_kept


def test_a_box_over_the_users_document_is_not_answered_for_him(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(ONE_LINE)
    sim.under = [half]
    sim.dialog("4653", "Message#. 4653", "ต่ำกว่าทุน")
    r.engine.begin(samples()[0])
    r.engine.baseline = {100}
    r.engine.act([{"do": "wait", "ms": 0}])
    r.engine.abandon()
    assert sim.dialogs and _untouched(sim, half) and r.engine.rec["held"]


def test_express_exits_once_the_user_is_done_even_in_a_later_document(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:2])
    half = _users(HEAD)
    first, second = r.state.docs
    r.run_one(first.doc_id)
    sim.under = [half]
    r._close()
    assert sim.alive and session.leave_open
    sim.under = []
    assert r.run_one(second.doc_id).status == K.SAVED
    r.finish()
    assert not sim.alive and session.leave_open is False


def test_an_express_that_cannot_be_read_at_the_end_is_looked_at_again(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.run_one(r.state.docs[0].doc_id)
    unsaved, front = r.engine.unsaved_open, r.engine._front_users
    r.engine.unsaved_open = lambda: True
    r.engine._front_users = lambda: (_ for _ in ()).throw(RuntimeError("not responding"))
    r.finish()
    assert sim.alive and r.state.held and not r.engine.user_form_kept
    r.engine.unsaved_open, r.engine._front_users = unsaved, front
    r.still_held()
    assert not sim.alive and not r.state.held


def test_a_lock_that_goes_away_by_itself_lets_the_batch_go_on(tmp_path):
    """等锁等满停下：框还挡着，读不出自己那张的内容。锁自己放开、没人动过：收掉自己的，接着录。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])

    def locked():
        r.engine._no_wait = True
        raise NeedHuman("record_locked", "waited out")

    _cut_in(r, sim, "enter_lines", locked)
    blocked = [True]
    r.engine._still_blocked = lambda: blocked[0]
    first, second = r.state.docs
    r.run_one(first.doc_id)
    assert r.state.held and sim.editing
    blocked[0] = False
    assert r.run_one(second.doc_id).status == K.SAVED and not r.engine.user_form_kept


@pytest.mark.parametrize("numbered", [True, False])
def test_what_express_fills_in_after_a_box_does_not_make_it_the_persons(tmp_path, numbered):
    """答完框以后 Express 自己补了空着的表头格：已占号的照样是自己的；还没占号的说不准，等人取消，但不登记成人的单。"""
    from companion.express_operator.batch import Held

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    _stuck(r, sim)
    if numbered:
        sim.head["เลขที่ใบรับสินค้า"] = "RR0000001"
        r.engine.my_shown = r.engine._shown()
    label = next(k for k, v in r.engine.my_shown if not v)
    sim.head[label] = "30"
    second = r.state.docs[1]
    if numbered:
        assert r.engine.still_as_left() == "same"
    else:
        with pytest.raises(Held):
            r.run_one(second.doc_id)
        assert sim.editing
    assert not r.engine.user_form_kept


def test_a_saved_document_with_a_box_still_up_is_closed_once_the_box_is_answered(tmp_path):
    """单已完整进账，Express 上还弹着框：不当成人的单，留着等人；答完了照常退出。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    first = r.state.docs[0]
    assert r.run_one(first.doc_id).status == K.SAVED
    r.engine.mine, sim.editing = True, True
    sim.dialog("odd", "ExpressI", "something nobody knows")
    r.finish()
    assert sim.alive and r.state.held and not r.engine.user_form_kept
    sim.dialogs.clear()
    sim.editing = False
    r.still_held()
    assert not sim.alive


def test_looking_fails_at_the_end_is_tried_again_and_a_document_behind_is_seen(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(ONE_LINE)
    r.run_one(r.state.docs[0].doc_id)
    sim.under = [half]
    real, left = sim.do, [1]

    def do(a):
        if a.get("do") == "editing_forms" and left[0]:
            left[0] -= 1
            raise RuntimeError("a control did not answer")
        return real(a)
    sim.do = do
    r.finish()
    assert _untouched(sim, half) and not left[0]


def test_the_forms_not_read_at_the_very_end_are_looked_at_again_later(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.run_one(r.state.docs[0].doc_id)
    real = r.engine._look
    r.engine._look = lambda: (_ for _ in ()).throw(RuntimeError("Express is not responding"))
    r.finish()
    assert sim.alive and r.state.held and not r.engine.user_form_kept and not getattr(session, "leave_open", False)
    r.engine._look = real
    r.still_held()
    assert not sim.alive


def test_the_empty_document_of_a_slow_first_look_is_put_away_first(tmp_path):
    """探路开的空单取消得慢、探完还在编辑中：先收掉再录，不当成人的单、不停下。"""
    from companion.express_operator.probe import probe_form

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    real, slow = sim._command, [True]
    cancel = r.engine.recipe.commands["cancel"]

    def command(cmd):
        if cmd == cancel and slow:
            slow.clear()   # 这一下没生效
            return
        real(cmd)
    sim._command = command
    r.probe = lambda kind: probe_form(r.engine, kind)
    assert r.run_one(r.state.docs[0].doc_id).status == K.SAVED and not slow and not r.engine.user_form_kept


def test_our_document_is_remembered_while_save_is_grey(tmp_path):
    from companion.express_operator.engine import NeedHuman, Unexpected

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    real, grey = sim.do, [True]

    def do(a):
        out = real(a)
        if a.get("do") == "toolbar" and grey[0] and sim.editing:
            return {"buttons": [dict(b, enabled=False) for b in out["buttons"]]}
        return out
    _cut_in(r, sim, "enter_lines", lambda: (setattr(sim, "do", do), (_ for _ in ()).throw(NeedHuman("unknown_screen", "x"))))
    boxes, once = r.engine._close_dialogs, [True]

    def close():
        if once:
            once.clear()
            raise Unexpected("unknown dialog left open")
        return boxes()
    r.engine._close_dialogs = close
    r.run_one(r.state.docs[0].doc_id)
    assert r.state.held and r.engine.my_shown
    grey[0] = False
    assert r.run_one(r.state.docs[1].doc_id).status == K.SAVED


def test_an_express_the_user_took_to_another_company_is_left_to_him(tmp_path):
    from types import SimpleNamespace

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    session.pid, session.desk, session.alive = None, SimpleNamespace(pid=7), lambda pid: True
    session._claim = lambda pid: setattr(session, "pid", pid)
    session.release = lambda: setattr(session, "pid", None)
    session.hands_off = False
    session.taken_over = lambda: session.pid == 7
    r._left_pid, r.engine.users, r.engine.user_form_kept = 7, {900}, True
    opened = session.opened
    r._open()
    assert session.opened == opened + 1
    assert r._left_pid is None and not r.engine.users and not session.leave_open and not session.hands_off and not r.engine.given_up


def test_the_user_saving_with_a_box_still_unanswered_is_not_finished(tmp_path):
    """等着他处理；他按了保存，弹出认得的框还没答（「保存」是灰的）：接着等，不退出 Express。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(ONE_LINE)
    sim.under = [half]
    r.run_one(r.state.docs[0].doc_id)
    half["editing"] = False
    sim.dialog("4653", "Message#. 4653", "ต่ำกว่าทุน")
    assert r.still_held()
    r.finish()
    assert sim.alive and sim.dialogs
    sim.dialogs.clear()
    assert not r.still_held()
    r.finish()
    assert not sim.alive


def test_a_window_only_being_looked_at_right_after_new_does_not_block_the_batch(tmp_path):
    from companion.express_operator.probe import probe_form

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.probe = lambda kind: probe_form(r.engine, kind)
    real, once = sim._command, [True]
    new = r.engine.recipe.commands["new"]

    def command(cmd):
        real(cmd)
        if cmd == new and once:
            once.clear()
            sim.covered = True   # 人点开了一个报表，自己没在录单
    sim._command, sim.can_activate = command, True
    assert r.run_one(r.state.docs[0].doc_id).status == K.SAVED and not r.engine.waits_user


def test_a_document_known_as_saved_from_the_book_while_express_is_still_writing_stays_ours(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    real = r.engine.run_fixed

    def slow():
        number = real()
        sim.editing = True   # 账套里已完整，画面还没退出编辑
        return number
    r.engine.run_fixed = slow
    assert r.run_one(r.state.docs[0].doc_id).status == K.SAVED
    assert r.engine.mine and not r.engine.user_form_kept
    r.finish()
    assert not r.engine.user_form_kept and not any("void" in line for line in sim.log)


def test_after_building_a_master_a_new_express_is_opened(tmp_path):
    """建过主档要重新读：为人的单留下的那个不接着用。"""
    from types import SimpleNamespace

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    claimed = []
    session.pid, session.desk, session.alive = None, SimpleNamespace(pid=7), lambda pid: True
    session._claim = claimed.append
    r.state.started, r._reopen, r._left_pid = 1.0, False, 7
    r.close_express()
    r._left_pid = 7
    r._open()
    assert claimed == []


@pytest.mark.parametrize("whose", ["自己的", "人照同一张票录的"])
def test_after_a_lock_the_number_tells_our_document_from_the_same_invoice_typed_by_hand(tmp_path, whose):
    """等锁等满停下，那时读不出画面。锁放开后：单号还是自己那个的收掉、接着录；同对方同票号、号却不同的是人录的，不碰。"""
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])
    blocked = [True]
    r.engine._still_blocked = lambda: blocked[0]
    real = r.engine._note_number

    def numbered():
        if sim.grid or r.engine._stage == "line":
            sim.head["เลขที่ใบรับสินค้า"] = "RR0000001"
        real()
    r.engine._note_number = numbered
    _cut_in(r, sim, "_settle_discount", lambda: (setattr(r.engine, "_no_wait", True), (_ for _ in ()).throw(NeedHuman("record_locked", "x"))))
    first, second = r.state.docs
    r.run_one(first.doc_id)
    assert r.state.held and r.engine.my_number == "RR0000001" and r.engine.my_shown is None
    blocked[0] = False
    if whose == "自己的":
        assert r.run_one(second.doc_id).status == K.SAVED
    else:
        sim.head["เลขที่ใบรับสินค้า"] = "RR0000008"
        r.finish()
        assert sim.alive and sim.editing and sim.head["เลขที่ใบรับสินค้า"] == "RR0000008" and not any("void" in line for line in sim.log)


@pytest.mark.parametrize("touched", [False, True], ids=["没人碰过", "有人碰过"])
def test_a_header_express_stored_by_itself_once_the_lock_went_is_our_own(tmp_path, touched):
    """D-285：停在单头刚要落账，单号格还是 NEW；锁放开后 Express 自己落了单头、换成正式号。没人碰过这个 Express 的就是自己那张：收掉、
    接着录，不用人取消。碰过的说不准，照旧留着等人。"""
    from companion.express_operator.batch import Held
    from companion.express_operator.engine import NeedHuman

    r, sim, session, *_ = make(tmp_path, samples()[:2])

    class Eyes:
        asked = []

        def __call__(self):
            return False

        def now(self):
            return 1000

        def untouched_since(self, tick):
            self.asked.append(tick)
            return not touched
    r.engine.presence = Eyes()
    blocked = [True]
    r.engine._still_blocked = lambda: blocked[0]
    real = r.engine._note_number

    def unnumbered():
        sim.head["เลขที่ใบรับสินค้า"] = "NEW"
        real()
    r.engine._note_number = unnumbered
    _cut_in(r, sim, "enter_lines", lambda: (setattr(r.engine, "_no_wait", True), (_ for _ in ()).throw(NeedHuman("record_locked", "x"))))
    first, second = r.state.docs
    r.run_one(first.doc_id)
    assert r.state.held and r.engine.my_number == "NEW" and r.engine.my_shown is None
    blocked[0] = False
    sim.head["เลขที่ใบรับสินค้า"] = "RR0000001"
    r.engine._note_number = real
    r.engine._ours = lambda docnum: docnum == "RR0000001"   # 账套里是开录之后新出来的单头
    if touched:
        with pytest.raises(Held):
            r.run_one(second.doc_id)
        assert sim.editing and sim.head["เลขที่ใบรับสินค้า"] == "RR0000001"
    else:
        assert r.run_one(second.doc_id).status == K.SAVED
    assert Eyes.asked and set(Eyes.asked) == {1000} and not r.engine.user_form_kept


def test_the_users_document_in_our_window_under_a_report_is_checked_before_it_is_brought_forward_and_cancelled(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    _stuck(r, sim)
    sim.head["ผู้จำหน่าย"] = "USER"   # 人收了 CC 那张，在同一个窗口录自己的，又点开一个报表
    sim.covered, sim.can_activate = True, True
    r.finish()
    assert sim.alive and sim.editing and sim.head["ผู้จำหน่าย"] == "USER" and not any("void" in line for line in sim.log)


def test_a_document_finished_the_moment_it_was_noticed_does_not_keep_express_open_for_ever(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.run_one(r.state.docs[0].doc_id)
    r.engine._users_form()   # 刚看见在编辑中，记的时候他已经存好了
    r.finish()
    assert not sim.alive


def test_building_a_master_closes_the_express_the_user_is_done_with(tmp_path):
    from types import SimpleNamespace

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    session.pid, session.desk, session.alive = None, SimpleNamespace(pid=7), lambda pid: True
    session._claim = lambda pid: setattr(session, "pid", pid)
    r.state.started, r._reopen, r._left_pid, r._kept_open, session.leave_open, sim.alive = 1.0, True, 7, True, True, True
    r.close_express()
    assert not sim.alive and r._fresh and r._reopen


def test_a_dropped_line_does_not_close_the_express_holding_the_users_document(tmp_path):
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(HEAD)
    r.run_one(r.state.docs[0].doc_id)
    sim.under, r.engine.users, r.engine.user_form_kept = [half], {900}, True
    sim.dialog("70", "Message#. -70", "Read error -70", buttons=("ตกลง",))
    r._close()
    assert _untouched(sim, half) and session.leave_open


def test_a_batch_that_never_opened_express_does_not_look_at_the_users_own_one(tmp_path):
    from types import SimpleNamespace

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    session.pid, session.desk = None, SimpleNamespace(pid=None)
    r.engine.users_form_open = lambda: pytest.fail("looked at an Express that is not ours")
    r.finish()
    assert not r.state.held and not getattr(session, "leave_open", False)


def test_an_express_another_batch_took_over_is_not_claimed_back(tmp_path):
    from types import SimpleNamespace

    from companion.express_operator import session as S

    r, sim, session, *_ = make(tmp_path, samples()[:1])
    session.pid, session.desk, session.alive = None, SimpleNamespace(pid=7), lambda pid: True
    session._claim = lambda pid: pytest.fail("claimed twice")
    r._left_pid, r.engine.users, r.engine.user_form_kept = 7, {900}, True
    S._CLAIMED.add(7)
    try:
        assert not r._reclaim()
    finally:
        S._CLAIMED.discard(7)
    assert session.desk.pid is None and r._left_pid is None and not r.engine.users


@pytest.mark.parametrize("leaves", [True, False], ids=["过一会儿退出编辑", "一直没退出"])
def test_a_stored_document_that_does_not_match_is_never_voided_before_the_next_one(tmp_path, monkeypatch, leaves):
    """单已进账、只是读回对不上，画面还没退出编辑：录下一张之前收画面，不能把这张作废，留给人核对。"""
    from _fake_express import CANCEL, VOID
    from companion.express_operator import engine as En

    pressed, voids = [], []
    r, sim, session, *_ = make(tmp_path, samples()[:2])
    first, second = r.state.docs
    real, compare, command = r.engine.run_fixed, En.B.compare, sim._command

    def slow():
        number = real()
        sim.editing = True   # 账套里已完整，画面还没退出编辑
        return number

    def cancel(cmd):
        if cmd == CANCEL and sim.editing:
            pressed.append(cmd)
            sim.editing = False   # 早存好了：取消只是退出编辑
        elif cmd == VOID:
            voids.append(cmd)
        else:
            command(cmd)
    r.engine.run_fixed, sim._command = slow, cancel
    monkeypatch.setattr(En.B, "compare", lambda *a, **k: {**compare(*a, **k), "ok": False})
    assert (r.run_one(first.doc_id).reason, r.engine.mine) == ("readback_mismatch", True)
    r.engine.run_fixed, sim._command = real, cancel
    monkeypatch.setattr(En.B, "compare", compare)
    r.engine.my_number = first.docnum   # 真机：点进明细时单号格已换成正式号，记下的就是它
    if leaves:
        real_act, looks = r.engine.act, []

        def act(actions, *a, **k):
            looks.append(1)
            if len(looks) > 6:
                sim.editing = False   # 等着的时候画面自己退出了编辑
                r.engine.act = real_act
            return real_act(actions, *a, **k)
        r.engine.act = act
    r.run_one(second.doc_id)
    assert second.status == K.SAVED and (first.status, first.reason) == (K.WAITING, "readback_mismatch")
    assert not first.voided and not first.placeholders and not voids and bool(pressed) is not leaves


def test_our_half_document_under_an_unanswered_box_stays_ours(tmp_path):
    """CC 自己的半截单上弹着认得的框，「保存」是灰的：不当成已经收了，Express 不退出；框答完照自己的收。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    r.engine.mine, r.engine.my_form = True, 800
    sim.form, sim.editing = "RR", False
    sim.dialog("4224", "Message#. 4224", "ติดลบ")
    r.engine.sync_forms()
    assert r.engine.mine and r.engine.my_form == 800
    sim.dialogs.clear()
    r.engine.sync_forms()
    assert not r.engine.mine and not r.engine.my_form


@pytest.mark.parametrize("state", STATES)
def test_the_users_document_with_a_list_open_stops_before_anything_is_opened(tmp_path, state):
    """人的单上开着选物料、选对方的列表：前台窗口是列表，标题里没有单据名（12-31 真机）。照样认出是人的单，不开自己的窗口、不关他的列表。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    half = _users(state)
    sim.under = [half]
    opening = session.ensure_open

    def opened():
        opening()   # 模拟的「打开 Express」会清掉弹着的框
        if half in sim.under:
            sim.dialog("picker", "", "รหัส รายละเอียด", buttons=("ตกลง", "ยกเลิก", "ค้นหา", "เรียงใหม่ <Tab>"))
    session.ensure_open = opened
    title = sim.title
    sim.title = lambda: "" if sim.dialogs else title()
    r.run()
    doc = r.state.docs[0]
    assert (doc.status, doc.reason, doc.held) == (K.WAITING, "left_open", True)
    assert _untouched(sim, half) and sim.dialogs and sim.form is None and not any(sim.book.values())
    sim.dialogs.clear()
    sim.under = []
    r.still_held()
    r.add(samples()[0], "again")
    assert r.run_one(doc.doc_id).status == K.SAVED


def test_a_list_with_nothing_being_typed_is_left_as_before(tmp_path):
    """开着的单据窗口没在编辑，只弹着个框：不当成人的单。"""
    r, sim, session, *_ = make(tmp_path, samples()[:1])
    sim.under = [{"name": "HP - ซื้อเงินสด", "editing": False}]
    sim.dialog("picker", "", "รหัส รายละเอียด", buttons=("ตกลง", "ยกเลิก"))
    title = sim.title
    sim.title = lambda: "" if sim.dialogs else title()
    r.engine.act([{"do": "wait", "ms": 0}])
    r.engine._close_forms("")
    assert not r.engine.user_form_kept and not r.engine.waits_user and sim.dialogs and sim.under
