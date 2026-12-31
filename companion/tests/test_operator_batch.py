# -*- coding: utf-8 -*-
"""代录批次：进度落盘、暂停 / 停止 / 跳过、断点续录不重录、服务器断线、整批停的原因、探路、等账套、指定时刻开始。"""
from __future__ import annotations

from contextlib import contextmanager

import pytest
from _fake_express import FakeBook, FakeExpress, samples

from companion.express_operator import contract as K
from companion.express_operator import recipe as R
from companion.express_operator.batch import BatchState, BatchStore, Runner, no_lock
from companion.express_operator.draft import Draft, Line
from companion.express_operator.engine import Crash, Engine, NeedHuman

RECIPE = R.load()


class FakeSession:
    def __init__(self, sim, *, fail_open=None):
        self.sim, self.fail_open = sim, fail_open
        self.opened = self.closed = 0

    def ensure_open(self):
        if self.fail_open:
            raise NeedHuman(self.fail_open)
        self.sim.alive = True
        self.sim.dialogs = []
        self.opened += 1

    def close(self):
        self.sim.alive = False
        self.closed += 1


def make(tmp_path, drafts=None, *, inject=None, **runner):
    sim = FakeExpress(RECIPE.data, inject=inject)
    book = FakeBook(sim)
    engine = Engine(sim, RECIPE, book, sleep=lambda _s: None)
    state = BatchState.new("บริษัท ทดสอบ จำกัด", "TEST", str(tmp_path / "book"), drafts or samples())
    store = BatchStore(tmp_path / "batches")
    seen = []
    session = runner.pop("session", None) or FakeSession(sim)
    r = Runner(state, store, engine, session, book, lock=runner.pop("lock", no_lock), on_change=seen.append,
               sleep=lambda _s: None, **runner)
    return r, sim, session, store, seen


def test_express_is_left_open_when_the_users_half_done_form_was_kept(tmp_path):
    """开窗时留住过用户没存的半张单：收尾只放手、不退出 Express（退出就把那张丢了）。"""
    for kept in (False, True):
        r, sim, session, _store, _seen = make(tmp_path / str(kept))
        session.leave_open = False
        sim.under = [{"name": "IV - ขายเงินเชื่อ", "editing": True}] if kept else []
        r.run()
        assert session.leave_open is kept


def test_whole_batch_saved_and_express_closed(tmp_path):
    r, sim, session, store, seen = make(tmp_path)
    state = r.run()
    assert state.status == K.BATCH_FINISHED
    assert [d.status for d in state.docs] == [K.SAVED] * 4
    assert session.closed == 1  # 录完正常退出，释放授权名额
    assert store.load(state.id).docs[0].docnum == "RR0000001"  # 进度落盘
    last = seen[-1]
    assert last["counts"] == {K.SAVED: 4} and last["total"] == 4 and last["status"] == K.BATCH_FINISHED


def test_a_document_needing_a_human_is_held_and_the_rest_continue(tmp_path):
    drafts = samples()
    drafts.insert(1, Draft("X", "RR", "2026-10-20", "NOPE", [Line("501780", "1", "1.00")], ref_no="Q"))
    r, *_ = make(tmp_path, drafts)
    state = r.run()
    assert state.status == K.BATCH_FINISHED
    held = state.doc("X")
    assert held.status == K.WAITING and held.reason == "party_missing"
    assert sum(d.status == K.SAVED for d in state.docs) == 4


def test_stop_finishes_the_current_document_then_stops(tmp_path):
    r, sim, session, *_ = make(tmp_path)
    original = r.engine.run

    def run_then_stop(draft, **more):
        rec = original(draft, **more)
        r.stop()
        return rec

    r.engine.run = run_then_stop
    state = r.run()
    assert state.status == K.BATCH_STOPPED
    assert [d.status for d in state.docs] == [K.SAVED, K.PENDING, K.PENDING, K.PENDING]
    assert session.closed == 1


def test_skip_marks_pending_document(tmp_path):
    r, *_ = make(tmp_path)
    r.skip("S-HP-1")
    state = r.run()
    assert state.doc("S-HP-1").status == K.SKIPPED
    assert sum(d.status == K.SAVED for d in state.docs) == 3


def test_resume_after_restart_does_not_enter_a_saved_document_twice(tmp_path):
    r, sim, session, store, _ = make(tmp_path, samples()[:1])
    # 上次录到一半 CC 被关：单其实已经存上了，批次文件里还是「正在录」
    first = r.state.docs[0]
    first.status, first.counts_before = K.ENTERING, r.book.counts()
    sim.alive = True
    Engine(sim, RECIPE, r.book, sleep=lambda _s: None).run(Draft(**first.draft))
    store.save(r.state)
    state = r.run()
    assert state.docs[0].status == K.SAVED and state.docs[0].docnum == "RR0000001"
    assert {"reason": "express_restarted"} in state.docs[0].reports
    assert sim.counters == {"RR": 1}  # 没有再录一张


def test_resume_finds_a_blank_placeholder_and_asks_a_human(tmp_path):
    r, sim, *_ = make(tmp_path, samples()[:1])
    doc = r.state.docs[0]
    doc.status, doc.counts_before = K.ENTERING, r.book.counts()
    sim.book["APTRN"].append({"_row": 0, "_del": False, "DOCNUM": "RR0000009", "DOCDAT": "2026-10-20",
                              "SUPCOD": "P001", "REFNUM": "INV-7781", "NETVAL": 0.0, "VATAMT": 0.0, "NETAMT": 0.0})
    state = r.run()
    # 开录后账套里只多了这张的金额 0 单头（CC 重启前停在半路）：半截单带单号交人，不重录
    assert state.docs[0].status == K.WAITING and state.docs[0].reason == "partial_saved"
    assert "RR0000009" in state.docs[0].detail and state.docs[0].partial["docnum"] == "RR0000009"


def test_network_error_waits_reopens_and_does_not_enter_twice(tmp_path):
    checks = iter([False, False, True])
    r, sim, session, *_ = make(tmp_path, samples()[2:3] + samples()[3:], inject={"crash_on_save:5001": True},
                               reachable=lambda: next(checks))
    state = r.run()
    crashed, after = state.docs
    assert state.status == K.BATCH_FINISHED and crashed.crashes == 1
    assert session.opened == 2  # 服务器恢复后重开 Express
    # 崩在保存那一下：Express 已写了金额 0 的空单头占号 → 交给人作废，不重录
    assert crashed.status == K.WAITING and crashed.reason == "placeholder_left" and crashed.detail == "IV0000001"
    assert len(sim.book["ARTRN"]) == 2 and after.status == K.SAVED  # 下一张照录


def test_network_down_too_long_stops_the_batch(tmp_path):
    r, *_ = make(tmp_path, samples()[2:3], inject={"crash_on_save:5001": True}, reachable=lambda: False,
                 net_wait_s=120, net_poll_s=60)
    state = r.run()
    assert state.status == K.BATCH_STOPPED and state.reason == "network_down"
    assert state.docs[0].status == K.ENTERING  # 续录时先读账套判断


@pytest.mark.parametrize("reason", ["login_missing", "company_mismatch", "license"])
def test_batch_stoppers_stop_before_entering(tmp_path, reason):
    sim = FakeExpress(RECIPE.data)
    r, *_ = make(tmp_path, session=FakeSession(sim, fail_open=reason))
    state = r.run()
    assert state.status == K.BATCH_STOPPED and state.reason == reason
    assert all(d.status == K.PENDING for d in state.docs)


def test_probe_mismatch_holds_that_document_type(tmp_path):
    r, *_ = make(tmp_path, probe=lambda t: {"ok": t != "IV", "missing": ["รหัสลูกค้า"] if t == "IV" else []})
    state = r.run()
    iv = state.doc("S-IV-1")
    assert iv.status == K.WAITING and iv.reason == "recipe_mismatch"
    assert sum(d.status == K.SAVED for d in state.docs) == 3


def test_writer_busy_waits_for_the_other_computer(tmp_path):
    class Busy(Exception):
        pass

    @contextmanager
    def busy(_dir):
        raise Busy()
        yield

    r, *_ = make(tmp_path, lock=busy)
    state = r.run()
    assert state.status == K.BATCH_READY and state.reason == "account_busy"


def test_scheduled_start_waits_until_the_time(tmp_path):
    now = [1000.0]
    r, *_ = make(tmp_path, samples()[:1], clock=lambda: now[0])
    r.state.start_at = 1100.0
    r.sleep = lambda s: now.__setitem__(0, now[0] + s)
    state = r.run()
    assert state.status == K.BATCH_FINISHED and state.started >= 1100.0


def test_every_reason_has_a_level():
    for reason in ("party_missing", "duplicate_ref", "screen_locked", "placeholder_left", "network_down"):
        assert K.level(reason) in (K.AUTO, K.AUTO_REPORTED, K.HUMAN)
    assert K.BATCH_STOPPERS <= set(K.REASONS)


def test_void_gate_only_allows_documents_new_in_this_batch_and_not_saved(tmp_path):
    """两道硬保护（10-26 实机误作废 HP0000026 / IV0000022 / HS0000007 之后加）。"""
    drafts = [samples()[1], Draft("BAD", "HP", "2026-10-21", "P002", [Line("501871", "1", "1.00")], ref_no="Z")]
    r, *_ = make(tmp_path, drafts, inject={"typo_price:P002": "9"})
    r.book.sim.book["APTRN"].append({"_row": 0, "_del": False, "DOCNUM": "HP0000099", "SUPCOD": "P002", "NETAMT": 1.0})
    state = r.run()
    assert r.may_void("HP0000099") is False  # 批次开始前就有的单：不许
    saved = [d.docnum for d in state.docs if d.status == K.SAVED]
    for docnum in saved:
        assert r.may_void(docnum) is False  # 本批次已存好的单：不许
    assert all(r2.get("DOCSTAT") != "C" for r2 in r.book.sim.book["APTRN"] if r2["DOCNUM"] in saved + ["HP0000099"])


def test_an_empty_header_left_by_an_abandoned_document_is_voided_by_the_batch_gate(tmp_path):
    """12-03 MRERP03：点进明细格时 Express 已占号写下 0 行表头，品码查不到、引擎放弃。正式批次的第二道闸（本批次开录后新建、
    不是本批已存好的）放行，这张空单照「放弃即作废」作废，不报成要人去作废的空单头（实验脚本的闸恒为否才留下了 RR0000318）。"""
    drafts = [Draft("X", "RR", "2026-10-20", "P001", [Line("NOPE", "1", "1.00")], ref_no="Q")] + samples()[1:2]
    r, sim, *_ = make(tmp_path, drafts, inject={"prewrite_on_grid": True})
    state = r.run()
    doc = state.doc("X")
    assert doc.voided == ["RR0000001"] and doc.placeholders == []
    assert [x["DOCSTAT"] for x in sim.book["APTRN"] if x["DOCNUM"] == "RR0000001"] == ["C"]
    assert state.doc(drafts[1].doc_id).status == K.SAVED


def test_a_held_document_handed_back_after_a_choice_is_entered_again(tmp_path):
    """10-30 实机：任务里选了选项，站点按原批次号把「等人」的这张交回，CC 原样回了上次的结果、没去录。改为换上新草稿重录。"""
    from dataclasses import replace

    drafts = samples()
    drafts.insert(1, Draft("X", "RR", "2026-10-20", "NOPE", [Line("501780", "1", "1.00")], ref_no="Q"))
    r, *_ = make(tmp_path, drafts)
    r.run()
    assert r.state.doc("X").status == K.WAITING
    fixed = replace(samples()[0], doc_id="X", ref_no="Q")
    held = r.add(fixed)
    assert held.status == K.PENDING and held.reason == "" and held.draft["party_code"] == fixed.party_code
    done = r.run_one("X")
    assert done.status == K.SAVED and done.docnum
    assert r.add(fixed).status == K.SAVED  # 录成的再交回不重录


def test_an_unexpected_error_marks_that_document_and_stops_instead_of_cascading(tmp_path):
    # 11-01 录制机：一张出意外后 Express 上留着认不出的框，后面每张都报「命令被禁用」，页面上一直「进行中」
    from companion.express_operator.engine import Unexpected

    r, sim, session, *_ = make(tmp_path)
    second = r.state.docs[1].doc_id
    real = r.engine.run

    def run(draft, **more):
        if draft.doc_id == second:
            raise Unexpected("refused: command 53504 is disabled")
        return real(draft, **more)

    r.engine.run = run
    state = r.run()
    assert state.status == K.BATCH_STOPPED and state.reason == "unknown_screen"
    held = state.doc(second)
    assert held.status == K.WAITING and held.reason == "unknown_screen" and "53504" in held.detail
    assert state.docs[0].status == K.SAVED
    assert all(d.status in (K.PENDING, K.SKIPPED) for d in state.docs[2:])  # 后面的不再撞上去；写账线交来时记「已跳过」
    assert not any(d.status == K.ENTERING for d in state.docs)


def test_an_answer_that_could_not_be_pressed_while_express_hung_is_pressed_at_the_next_held_check(tmp_path):
    """对话里答了留着的框，Express 这时无响应（answer_held 回 busy）：答案留在本机，下一次「留着等人」检查再点（审查第 6 条）。"""
    r, *_ = make(tmp_path)
    d = r.state.docs[0]
    d.status, d.dialog = K.WAITING, {"stage": "saving"}
    r.state.held = d.doc_id
    answers = []

    class Engine:
        busy = True

        def answer_held(self, doc_type, digest, button):
            answers.append((digest, button, self.busy))
            return {"state": "busy"} if self.busy else {"state": "pressed"}

        def open_unknown(self):
            return [{"title": "?"}]

    r.engine = Engine()
    assert r.answer(d.doc_id, "abc", "แบบ ก")["state"] == "busy"
    r.engine.busy = False
    assert r.still_held() is True
    assert answers == [("abc", "แบบ ก", True), ("abc", "แบบ ก", False)]
    assert r.still_held() is True and len(answers) == 2  # 点上了就不再重点


def test_a_document_handed_over_on_a_lock_is_not_picked_up_again_by_the_held_check(tmp_path, monkeypatch, caplog):
    """12-05 真机 706 复测：锁 7 分钟，第一轮等满交人（record_locked）后，「留着等人」检查只看认不出的框、锁框还在就放手，
    关 Express 前的收尾又去等锁，同一张等了三轮。现在锁框还在就一直留着、不放手、不再等；锁放开后收尾把编辑中的单取消干净，
    这张仍等人（用户点重试 / 服务端重派才再录），批次自己不重录。"""
    import logging

    from companion.express_operator import engine as E

    monkeypatch.setattr(E, "LOCK_WAIT_S", 30)
    caplog.set_level(logging.INFO)
    r, sim, session, store, _ = make(tmp_path, [samples()[1]], inject={"lock_at:party": 10 ** 6})
    state = r.run()
    r.finish()  # 批次收尾（宿主照常调）：留着等人，不退出 Express
    d = state.docs[0]
    assert d.status == K.WAITING and d.reason == "record_locked" and state.held == d.doc_id
    assert state.status == K.BATCH_FINISHED
    runs = []
    real_run = r.engine.run
    r.engine.run = lambda draft: runs.append(draft) or real_run(draft)
    for _ in range(3):  # 锁一直在：一直留着，不放手、不再等
        assert r.still_held() is True
    starts = [m for m in caplog.messages if m.startswith("operator wait start")]
    assert len(starts) == 1 and [x["name"] for x in sim.dialogs] == ["lock"] and session.closed == 0
    sim.lock_left = 1  # 另一台存完：锁放开
    sim.do({"do": "wait", "ms": 500})
    assert r.still_held() is False  # 放手：关 Express 前把编辑中的单取消干净
    assert not sim.editing and session.closed == 1
    assert len([m for m in caplog.messages if m.startswith("operator wait start")]) == 1
    assert runs == [] and state.doc(d.doc_id).status == K.WAITING  # 不自己重录，等用户重试 / 服务端重派


# ── 准备阶段（开 Express、探路）遇到服务器断开：同录单途中一样先等、恢复后重开接着做（A12，12-27）──────────
class _DropsOnOpen(FakeSession):
    """头 ``drops`` 次开 Express 时服务器断开（引擎抛 ``Crash``）。"""

    def __init__(self, sim, drops):
        super().__init__(sim)
        self.drops = self.dropped = drops

    def ensure_open(self):
        if self.drops:
            self.drops -= 1
            raise Crash("network_wait", "Express window gone")
        super().ensure_open()


def _first(tmp_path, drops=0, **runner):
    drafts = samples()[:1]
    r, sim, _session, _store, _seen = make(tmp_path, drafts, **runner)
    r.session = _DropsOnOpen(sim, drops)
    return r, r.session, drafts[0].doc_id


def test_a_server_drop_while_opening_express_is_waited_out_and_the_document_is_entered(tmp_path):
    """以前开 Express 那一下断线当成「没接住的意外」，整批停、要人点继续；现在同录单途中：每分钟探一次，恢复了重开接着录。"""
    checks = iter([False, False, True])
    r, session, doc_id = _first(tmp_path, 1, reachable=lambda: next(checks))
    done = r.run_one(doc_id)
    assert done.status == K.SAVED and r.state.status == K.BATCH_RUNNING and r.state.reason == ""
    assert session.opened == 1 and done.crashes == 0   # 准备阶段的断线不算进「录单途中崩过几次」（那个数管途中重录的额度）


def test_a_server_that_drops_again_while_express_is_reopened_is_tried_again(tmp_path):
    """恢复后重开 Express 的那一下又断：也算一次、接着等接着试，不当成没接住的意外整批停（12-28 独立审查）。"""
    r, session, doc_id = _first(tmp_path, 2)
    done = r.run_one(doc_id)
    assert done.status == K.SAVED and session.opened == 1 and done.crashes == 0


def test_a_drop_before_entering_does_not_use_up_the_retry_of_a_drop_while_entering(tmp_path):
    """开 Express 时断过一次，录到保存那一下又断一次：途中这一次照旧有它自己的那次重来，不因为准备阶段断过就直接交人。"""
    checks = iter([True, True, True, True])
    plain, *_ = make(tmp_path / "plain", samples()[2:3], inject={"crash_on_save:5001": True}, reachable=lambda: True)
    want = plain.run().docs[0]
    r, sim, _session, _store, _seen = make(tmp_path / "dropped", samples()[2:3], inject={"crash_on_save:5001": True},
                                           reachable=lambda: next(checks, True))
    r.session = _DropsOnOpen(sim, 1)
    got = r.run_one(samples()[2].doc_id)
    assert (got.status, got.reason, got.crashes) == (want.status, want.reason, want.crashes)


def test_a_server_that_stays_down_while_opening_stops_the_batch_as_network_down_with_nothing_entered(tmp_path):
    r, session, doc_id = _first(tmp_path, 9, reachable=lambda: False, net_wait_s=120, net_poll_s=60)
    with pytest.raises(NeedHuman) as stopped:
        r.run_one(doc_id)
    assert stopped.value.reason == "network_down" and r.state.status == K.BATCH_STOPPED and r.state.reason == "network_down"
    assert r.state.doc(doc_id).status == K.PENDING and session.opened == 0        # 一格都没录：再交从头来，不会重录


def test_stopping_while_waiting_for_the_server_before_entering_skips_the_document(tmp_path):
    r, session, doc_id = _first(tmp_path, 9, reachable=lambda: False)
    r._stop.set()                                                                  # 人点了停止：不再试
    done = r.run_one(doc_id)
    assert done.status == K.SKIPPED and done.reason == "stopped" and r.state.status == K.BATCH_STOPPED
    assert session.opened == 0


def test_a_server_drop_during_the_probe_probes_again_after_it_is_back(tmp_path):
    probes = []

    def probe(doc_type):
        probes.append(doc_type)
        if len(probes) == 1:
            raise Crash("network_wait", "-70")
        return {"ok": True}

    r, session, doc_id = _first(tmp_path, 0, probe=probe)
    done = r.run_one(doc_id)
    assert done.status == K.SAVED and len(probes) == 2 and session.opened == 2     # 恢复后重开 Express、这种单重新探一次


def test_express_dropping_again_and_again_before_entering_ends_as_before(tmp_path):
    """服务器明明连得上、Express 却一开就没：不是断线，试几次就照原来的口径停下交人，不无限重开。"""
    r, session, doc_id = _first(tmp_path, 99)
    done = r.run_one(doc_id)
    assert done.status == K.WAITING and done.reason == "unknown_screen" and r.state.status == K.BATCH_STOPPED
    assert 2 <= session.dropped - session.drops <= 10
