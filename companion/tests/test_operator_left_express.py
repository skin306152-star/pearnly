# -*- coding: utf-8 -*-
"""代录到一半 CC 被结束、马上重开（D-282，12-31 测试机 2 RR0000121）：上一个 CC 开的 Express 还开着那张半截单、锁着自己的记录。

这一批的单再交来（自动派回、人点作废 / 重试 / 继续是同一条路）先把它收拾掉再录；原来只在「启动后没录过单」时才收，而重开二十秒后自动派回来的
那一件就算录过了，之后每点一次都等满两分钟报有人占着。编辑中的若是人自己的单，照旧不碰。"""
from __future__ import annotations

import pytest

from _fake_express import FakeBook, FakeExpress
from companion.express_operator import contract as K
from companion.express_operator import host as H
from companion.express_operator.batch import BatchStore, Runner, no_lock
from companion.express_operator.engine import Engine, NeedHuman
from companion.express_operator.host import Host
from companion.express_operator.session import Session
from test_operator_host import RECIPE, express_settings, payload

PID = 4242


class _Killed(BaseException):
    """CC 进程被结束：谁也接不住。"""


class _Left(FakeExpress):
    """能按进程号绑定；单头存下、开始录明细那一刻 CC 没了。"""
    kill = False

    def bind(self, pid):
        self.bound = pid

    def instances(self):
        return []

    def windows(self):
        """真机：开着单据窗口时主窗口标题带着它的名字（弹着框也一样）。"""
        out = super().windows()
        if out and self.form:
            name = self.data["forms"][self.form]["title"]
            out[0]["title"] = f"Express Accounting - {name} - [{name}]"
        return out

    def act(self, *args, **kwargs):
        if self.kill and self.book.get("APTRN"):
            self.kill = False
            raise _Killed()
        return super().act(*args, **kwargs)


class _Rig:
    def __init__(self, root):
        self.root, self.left, self.now, self.opened = root, _Left(RECIPE.data), 1000.0, 0
        self.settings = express_settings(str(root / "book"))
        self.restart()

    def restart(self):
        self.host = Host(self.root, factory=self.factory, alive=lambda pid: pid == PID and self.left.alive, clock=lambda: self.now,
                         precheck=lambda *_a: None, refit=lambda *_a: False)

    def factory(self, state, store, settings, root, notify, member=None):
        rig, sim = self, self.left

        class Bound(Session):
            def ensure_open(self):
                if sim.alive and (sim.editing or sim.dialogs) and not rig.first:   # 另开一个也动不了那张：记录被它锁着
                    raise NeedHuman("record_locked", "record locked by the left Express")
                rig.opened += 1
                sim.alive = True
                self.attached = True

        book = FakeBook(sim)
        book.user = lambda: "BIT9"
        session = Bound(sim, RECIPE, express_exe="", account_dir=state.account_dir, company_name="", credential_target="t", sleep=lambda _s: None)
        return Runner(state, store, Engine(sim, RECIPE, book, sleep=lambda _s: None), session, book, lock=no_lock, sleep=lambda _s: None,
                      on_change=notify), {"desk": sim}

    first = True

    def send(self, task, void="", doc="D1", index=1, total=2):
        job = payload("RR", "P001", "501780", "2", "10.00", index, total, ref="INV-77")
        job["operator"]["batch"]["doc"] = doc
        if void:
            job["operator"]["options"] = {"void_empty": void}
            job["operator"]["void_empty"] = void
        return self.host.handle(task, job, self.settings)

    def cut(self):
        """录到单头刚存下，CC 被结束，马上重开。"""
        self.first, self.left.kill = True, True
        with pytest.raises(_Killed):
            self.send("t1")
        self.first = False
        self.left.book["APTRN"][0]["USERID"] = "BIT9"   # 真单头带建单人（代录登录 Express 用的账号）
        H.mark_opened(self.root, PID, "b1", "", str(self.root / "book"))
        self.restart()

    def voided_by_hand(self):
        """人在那个 Express 里取消编辑、把空单作废了，Express 没关。"""
        self.left.editing, self.left.form = False, None
        self.left.book["APTRN"][0]["DOCSTAT"] = "C"

    def heads(self):
        return [(r["DOCNUM"], str(r.get("DOCSTAT") or "")) for r in self.left.book["APTRN"] if not r.get("_del")]

    def doc(self):
        return BatchStore(self.root / "batches").load("b1").docs[0]


@pytest.fixture
def rig(tmp_path, monkeypatch):
    made = _Rig(tmp_path)
    monkeypatch.setattr("companion.express_operator.book.DbfBook", lambda *_a: FakeBook(made.left))   # 假账套没有 DBF 文件
    return made


def _one_good(rig, out):
    assert out["status"] == "saved", out
    good = [number for number, status in rig.heads() if status != "C"]
    assert good == [out["docnum"]]   # 半截的作废了，录成的只有一张


def test_the_same_document_sent_back_after_a_restart_first_puts_the_left_express_away(rig):
    """重开后自动派回来的同一件：收掉留下的那个，接着录成，不用人点。"""
    rig.cut()
    assert rig.left.alive and rig.heads()
    _one_good(rig, rig.send("t1"))
    assert not H.read_marks(rig.root)


@pytest.mark.parametrize("void", [False, True], ids=["重试", "作废"])
def test_a_person_pressing_void_or_retry_right_after_the_restart_gets_through(rig, void):
    rig.cut()
    number = rig.heads()[0][0]
    _one_good(rig, rig.send("t2", void=number if void else ""))


@pytest.mark.parametrize("changed", [{"REFNUM": "INV-78"}, {"SUPCOD": "P002"}], ids=["改了票号", "改了对方"])
def test_a_document_the_person_finished_under_other_words_is_not_entered_twice(rig, changed):
    """D-284 ①：CC 中断后，人在留下的 Express 里改了票号或对方、存好；自动派回来时按草稿认不出，以前再录一张。"""
    rig.cut()
    rig.left.editing, rig.left.form = False, None
    rig.left.book["APTRN"][0].update({"NETAMT": 21.4, **changed})
    number = rig.heads()[0][0]
    out = rig.send("t1")
    assert (out["status"], out["reason"]) == ("human", "readback_mismatch") and [n for n, _s in rig.heads()] == [number] and rig.doc().docnum == number
    out = rig.send("t2")   # 人核对过、点了继续：照他说的录
    assert out["status"] == "saved" and out["docnum"] != number and len(rig.heads()) == 2


@pytest.mark.parametrize("by", ["直写", "别的对话代录", "另一本账套的对话", "人"])
def test_only_what_cc_did_not_write_is_taken_for_the_persons(rig, monkeypatch, by):
    """中断期间这本账套里多出一张同一个 Express 账号的单：CC 直写的（录入人记的也是这个账号）、别的对话代录的都不是人改的那张，照常接着录；
    别的账套里正好同号的不算数。"""
    rig.cut()
    rig.voided_by_hand()
    rows = rig.left.book["APTRN"]
    rows.append({**rows[0], "DOCNUM": "RR0000900", "DOCSTAT": "N", "SUPCOD": "P009", "REFNUM": "OTHER-1", "NETAMT": 99.0})
    if by == "直写":
        from companion import writer_id
        monkeypatch.setattr(writer_id, "cc_written", lambda account_dir, numbers: {"RR0000900"} & set(numbers))
    elif by != "人":
        store = BatchStore(rig.root / "batches")
        state = store.load("b1")
        state.id, state.docs[0].docnum, state.docs[0].status = "b2", "RR0000900", K.SAVED
        if by == "另一本账套的对话":
            state.account_dir = str(rig.root / "another")
        store.save(state)
        (rig.root / "batches" / "b3.json").write_text("{", encoding="utf-8")   # 读不出的一份不挡着
    out = rig.send("t1")
    if by in ("直写", "别的对话代录"):
        assert out["status"] == "saved" and out["docnum"] != "RR0000900"
    else:
        assert (out["status"], out["reason"]) == ("human", "readback_mismatch") and rig.doc().docnum == "RR0000900"


def test_a_document_of_this_batch_is_not_taken_for_the_persons(rig):
    rig.cut()
    rig.left.editing, rig.left.form = False, None
    rig.left.book["APTRN"][0]["DOCSTAT"] = "C"   # 人作废了半截的：没有别的单，照常接着录
    _one_good(rig, rig.send("t1"))


def test_cut_again_after_the_empty_one_was_already_gone(rig):
    """D-284 ②：要作废的空单早被人删掉，点【作废】后直接从头录；录到一半 CC 又被结束，以前当成人的单放手、锁留着。"""
    rig.cut()
    number = rig.heads()[0][0]
    rig.left.editing, rig.left.form = False, None
    rig.left.book["APTRN"].clear()
    rig.first, rig.left.kill = True, True
    with pytest.raises(_Killed):
        rig.send("t2", void=number)
    rig.first = False
    assert [one["docnum"] for one in rig.doc().issues if one["kind"] == "past_void"] == [number] and rig.left.editing
    rig.left.book["APTRN"][0]["USERID"] = "BIT9"
    H.mark_opened(rig.root, PID, "b1", "", str(rig.root / "book"))
    rig.restart()
    _one_good(rig, rig.send("t2", void=number))
    assert not H.read_marks(rig.root)


def test_the_page_cannot_settle_the_document_before_the_left_express_is_put_away(rig):
    """页面先来收尾：那个 Express 还开着就先不收，不然这张不再是「正在录」，收拾时会当成人的单放手、锁一直留着。"""
    rig.cut()
    assert not rig.host.settle("b1", {"D1": {"state": "not_done", "reason": "record_locked"}})
    assert rig.doc().status == K.ENTERING
    rig.now += H.ORPHAN_GRACE_S
    rig.host.idle()
    assert not rig.left.alive and rig.host.settle("b1", {"D1": {"state": "not_done", "reason": "record_locked"}})


def test_another_document_of_the_batch_arriving_first_does_not_cost_the_cut_one_a_click(rig):
    rig.cut()
    job = payload("RR", "P002", "501780", "1", "5.00", 2, 9, ref="INV-88")
    job["operator"]["batch"]["doc"] = "D2"
    assert rig.host.handle("t9", job, rig.settings)["status"] == "saved"
    out = rig.send("t1")   # 自动派回来的原来那一件
    assert out["status"] == "saved" and len([1 for _n, status in rig.heads() if status != "C"]) == 2


def test_what_the_person_changed_before_sending_it_again_is_what_gets_entered(rig):
    """人改过再交的是新指令：收拾完换上新草稿，不拿重启前的接着录。"""
    rig.cut()
    seen = []
    real = Runner.add
    def add(self, draft, task=""):
        doc = real(self, draft, task)
        seen.append((doc.status, doc.draft["party_code"]))
        return doc
    Runner.add = add
    try:
        job = payload("RR", "P002", "501780", "2", "10.00", 1, 2, ref="INV-78")
        job["operator"]["batch"]["doc"] = "D1"
        rig.host.handle("t2", job, rig.settings)
    finally:
        Runner.add = real
    assert seen[0][1] == "P002"


def test_an_express_that_could_not_be_cleaned_keeps_the_document_waiting_instead_of_opening_another(rig, monkeypatch):
    rig.cut()
    def stuck(self, *_a):
        doc = self.state.docs[0]
        doc.status, doc.reason, doc.held, doc.recheck, self.state.held = K.WAITING, "left_open", True, True, doc.doc_id
        self._set()
    monkeypatch.setattr(Runner, "recover_orphan", stuck)
    opened = rig.opened
    for task in ("t2", "t3"):
        out = rig.send(task)
        assert (out["status"], out["reason"]) == ("waiting", "account_busy") and rig.opened == opened
    assert str(PID) in H.read_marks(rig.root) and rig.host._changing == ("", 0.0)
    rig.left.alive = False   # 人处理完、关了那个 Express
    assert rig.send("t4")["status"] != "waiting"


def test_an_express_that_cannot_be_read_right_now_is_not_forgotten(rig, monkeypatch):
    """收拾时一直无响应、或出了错：不当成已经归人，记录留着，这一批先等；它好了，再交来照样收拾、录成。"""
    rig.cut()
    rig.left.hung_left = 10_000
    for task in ("t1", "t2"):
        assert rig.send(task)["reason"] == "account_busy"
    assert rig.left.alive and str(PID) in H.read_marks(rig.root)
    rig.left.hung_left = 0
    rig.voided_by_hand()
    rig.left.dialogs.clear()
    _one_good(rig, rig.send("t3"))


def test_an_error_while_putting_it_away_keeps_the_document_waiting(rig, monkeypatch):
    rig.cut()
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: (_ for _ in ()).throw(RuntimeError("desk")))
    opened = rig.opened
    assert rig.send("t1")["reason"] == "account_busy" and rig.opened == opened
    assert rig.doc().held and str(PID) in H.read_marks(rig.root)


def test_once_the_person_has_dealt_with_it_express_need_not_be_closed(rig, monkeypatch):
    """没收干净、留着等人的：还在编辑中就接着等、只看不动；人作废了，再交来就放行。"""
    rig.cut()
    real = Runner.recover_orphan
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: None)
    assert rig.send("t1")["reason"] == "account_busy"
    monkeypatch.setattr(Runner, "recover_orphan", real)
    log = len(rig.left.log)
    assert rig.send("t2")["reason"] == "account_busy" and rig.left.editing and len(rig.left.log) == log
    rig.voided_by_hand()
    assert not rig.host._held_elsewhere("b2", str(rig.root / "book"))   # 同一本账套别的批次也不用等人关 Express
    assert not rig.left.alive   # 放手时正常退出，不占着授权名额
    assert rig.send("t1")["status"] == "human" and len(rig.heads()) == 1   # 停下等过人的，同一件自动派回来不接着录
    _one_good(rig, rig.send("t3"))


def test_a_stop_pressed_while_it_is_being_put_away_counts(rig, monkeypatch):
    rig.cut()
    def slow(self):
        rig.now += 5
        assert rig.host.control("b1", "stop")
    monkeypatch.setattr(Runner, "recover_orphan", slow)
    out = rig.send("t1")
    assert out["status"] == "stopped" and out["meta"][K.MAYBE_WRITTEN] is True   # 半截单可能在账里，站点不能当没写过


def test_cut_while_voiding_with_the_persons_own_document_open_does_not_block_the_batch(rig):
    """停在作废那一步时 CC 没了，编辑中的是人自己的单：不碰、不等它录完，记录删掉。"""
    rig.cut()
    store = BatchStore(rig.root / "batches")
    state = store.load("b1")
    state.docs[0].draft = {**state.docs[0].draft, "void_empty": rig.heads()[0][0]}
    store.save(state)
    out = rig.send("t1")
    assert out["reason"] != "account_busy" and rig.left.alive and rig.left.editing and not H.read_marks(rig.root)


def test_cut_while_voiding_and_unreadable_is_not_taken_for_the_persons(rig):
    rig.cut()
    store = BatchStore(rig.root / "batches")
    state = store.load("b1")
    state.docs[0].draft = {**state.docs[0].draft, "void_empty": rig.heads()[0][0]}
    store.save(state)
    rig.left.hung_left = 10_000
    assert rig.send("t1")["reason"] == "account_busy" and str(PID) in H.read_marks(rig.root)


def test_a_document_already_handed_to_a_person_is_not_entered_again_without_being_asked(rig):
    """重启前就按未完成交给人的：人处理完了，同一件派回来核对，只放手、关掉那个 Express，不重录、原因不改。"""
    rig.cut()
    store = BatchStore(rig.root / "batches")
    state = store.load("b1")
    doc = state.docs[0]
    doc.status, doc.reason, doc.held, doc.recheck, state.held = K.WAITING, "left_open", True, True, "D1"
    store.save(state)
    assert rig.send("t1")["reason"] == "account_busy"   # 还在编辑中
    rig.voided_by_hand()
    assert rig.send("t1")["reason"] == "left_open" and len(rig.heads()) == 1 and not H.read_marks(rig.root)
    _one_good(rig, rig.send("t2"))   # 人点了重试


def test_an_express_waiting_for_the_company_is_taken_over_not_closed(rig, monkeypatch):
    """没有录到一半的单（人刚在里头选好公司）：不收拾，照旧由开 Express 那一步接着用。"""
    rig.cut()
    store = BatchStore(rig.root / "batches")
    state = store.load("b1")
    state.docs[0].status, state.docs[0].reason, state.docs[0].counts_before = K.WAITING, "company_pick", {}
    store.save(state)
    rig.left.editing, rig.left.form = False, None
    rig.left.book["APTRN"].clear()
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: pytest.fail("put away"))
    assert rig.send("t2")["status"] == "saved"


def test_an_express_that_would_not_exit_is_kept_in_mind(rig, monkeypatch):
    """收了单、却退不掉（弹着框挡着关）：不当成收干净了，不另开。"""
    rig.cut()
    def stuck(self):
        rig.left.dialog("login", "เข้าสู่ระบบ/LogIn", "รหัสผู้ใช้", buttons=("OK", "Cancel"))
        self.release()
    monkeypatch.setattr(Session, "close", stuck)
    opened = rig.opened
    assert rig.send("t1")["reason"] == "account_busy" and rig.opened == opened and str(PID) in H.read_marks(rig.root)


def test_failing_to_get_ready_does_not_forget_the_left_express(rig, monkeypatch):
    rig.cut()
    good, calls = rig.host.factory, []
    def once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("credential store")
        return good(*args, **kwargs)
    rig.host.factory = rig.host.assemblers[K.TARGET_EXPRESS] = once
    assert rig.send("t1")["reason"] == "account_busy" and str(PID) in H.read_marks(rig.root)


def test_a_book_that_cannot_be_read_does_not_make_our_document_the_persons(rig, monkeypatch):
    rig.cut()
    rig.left.head["เลขที่ใบรับสินค้า"] = rig.heads()[0][0]
    monkeypatch.setattr(FakeBook, "rows_since", lambda self, *_a, **_k: (_ for _ in ()).throw(OSError("network")))
    assert rig.send("t1")["reason"] == "account_busy" and str(PID) in H.read_marks(rig.root)


def test_a_document_the_person_corrected_and_saved_is_not_entered_a_second_time(rig, monkeypatch):
    """没收干净、留着等人；人改对了票号存好。同一件自动派回来：按草稿认不出它，也不许自己再录一张。"""
    rig.cut()
    real = Runner.recover_orphan
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: None)
    rig.send("t1")
    monkeypatch.setattr(Runner, "recover_orphan", real)
    rig.left.editing, rig.left.form = False, None
    rig.left.book["APTRN"][0].update(REFNUM="INV-78", NETAMT=21.4)
    for _again in range(2):
        assert rig.send("t1")["status"] == "human" and len(rig.heads()) == 1


def test_our_document_that_was_not_cleaned_is_kept_in_mind_even_above_the_persons_form(rig):
    """后面压着人的半张单、CC 自己那张又收不掉：不能只因为压着人的单就当归人、忘掉它。"""
    rig.cut()
    H.mark_user_form(rig.root, PID)
    rig.left.under = [{"name": "RR - ซื้อเงินเชื่อ", "editing": True}]
    rig.left.hung_left = 10_000
    assert rig.send("t1")["reason"] == "account_busy" and str(PID) in H.read_marks(rig.root)


def test_a_broken_express_is_not_waited_for(rig, monkeypatch):
    """留着等人的那个弹出读写错、已经坏了：没有东西可等，关掉，人再点就能录。"""
    rig.cut()
    real = Runner.recover_orphan
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: None)
    assert rig.send("t1")["reason"] == "account_busy"
    monkeypatch.setattr(Runner, "recover_orphan", real)
    rig.left.dialog("70", "Message#. -70", "Read error -70", buttons=("ตกลง",))
    assert rig.send("t2")["reason"] != "account_busy" and not H.read_marks(rig.root)


def test_looking_at_another_window_in_front_of_our_half_document_does_not_lose_it(rig):
    """人在那个 Express 里开着别的单种窗口（只是看），CC 那张压在后面：不算归人、也不算处理完，不关、不忘。"""
    rig.cut()
    rig.left.form = "HP"
    for task in ("t1", "t2", "t3"):
        assert rig.send(task)["reason"] == "account_busy" and rig.left.alive
    assert str(PID) in H.read_marks(rig.root)


def test_a_document_finished_just_as_it_is_looked_at_keeps_its_receipt(rig, monkeypatch):
    rig.cut()
    store = BatchStore(rig.root / "batches")
    state = store.load("b1")
    doc = state.docs[0]
    doc.status, doc.reason, doc.held, doc.recheck, state.held = K.WAITING, "partial_saved", True, True, "D1"
    doc.late_ack, doc.late_profile = "ack-A", "p"
    store.save(state)
    rig.left.editing, rig.left.form = False, None
    from companion.express_operator import book as B
    states = [{"docnum": "", "partial": [], "placeholders": []}, {"docnum": "RR0000001", "partial": [], "placeholders": []}]
    monkeypatch.setattr(B, "state_of", lambda *_a, **_k: states.pop(0) if len(states) > 1 else states[0])
    rig.host._stored_held(str(rig.root / "book"))
    kept = rig.doc()
    assert (kept.status, kept.docnum, kept.late_ack) == (K.SAVED, "RR0000001", "ack-A")


def test_a_box_the_person_has_not_answered_still_counts_as_in_use(rig):
    """人按了保存、弹出认得的框还没答：保存键是灰的，也不能当处理完了去关 Express。"""
    rig.cut()
    store = BatchStore(rig.root / "batches")
    state = store.load("b1")
    doc = state.docs[0]
    doc.status, doc.reason, doc.held, doc.recheck, state.held = K.WAITING, "left_open", True, True, "D1"
    doc.late_ack, doc.late_profile = "ack-A", "p"
    store.save(state)
    rig.left.editing = False
    rig.left.dialog("login", "เข้าสู่ระบบ/LogIn", "รหัสผู้ใช้", buttons=("OK", "Cancel"))
    assert rig.send("t2")["reason"] == "account_busy" and rig.left.alive and rig.left.dialogs
    rig.left.dialogs.clear()
    rig.voided_by_hand()
    rig.send("t3")
    assert rig.doc().late_ack == ""   # 旧回执已了结，录成后不再补报一次


def test_an_express_that_goes_away_by_itself_meanwhile_does_not_leave_the_document_waiting(rig, monkeypatch):
    rig.cut()
    def gone(self):
        doc = self.state.docs[0]
        doc.status, doc.reason, doc.held, doc.recheck, self.state.held = K.WAITING, "left_open", True, True, "D1"
        self._set(current="")
        rig.left.alive, rig.left.editing, rig.left.form = False, False, None
        rig.left.book["APTRN"][0]["DOCSTAT"] = "C"
    monkeypatch.setattr(Runner, "recover_orphan", gone)
    assert rig.send("t1")["status"] == "human" and not H.read_marks(rig.root)
    _one_good(rig, rig.send("t2"))


def test_a_void_pressed_after_another_document_came_back_first_is_carried_out(rig, monkeypatch):
    """别的单先回来，收拾时空单头没作废成：人随后点的【作废】是新指令，第一下就要算数。"""
    rig.cut()
    number = rig.heads()[0][0]
    def left_the_head(self):
        doc = self.state.docs[0]
        doc.status, doc.reason, doc.recheck = K.WAITING, "cc_restarted", True
        self._set(current="")
        rig.left.editing, rig.left.form, rig.left.alive = False, None, False
    monkeypatch.setattr(Runner, "recover_orphan", left_the_head)
    job = payload("RR", "P002", "501780", "1", "5.00", 2, 9, ref="INV-88")
    job["operator"]["batch"]["doc"] = "D2"
    assert rig.host.handle("t9", job, rig.settings)["status"] == "saved"
    asked = []
    monkeypatch.setattr(Runner, "_to_void", lambda self, draft, found: asked.append(draft.void_empty) or "")
    rig.send("t2", void=number)
    assert number in asked


def test_the_batch_counts_as_being_worked_on_while_the_left_express_is_put_away(rig, monkeypatch):
    rig.cut()
    seen = []
    monkeypatch.setattr(Runner, "recover_orphan", lambda self, *_a: seen.append((rig.host.delete("b1"), rig.host.settle("b1", {}), rig.host.control("b1", "stop"))))
    rig.send("t1")
    assert seen == [(False, False, True)]


def test_waiting_for_the_grace_puts_it_away_even_when_another_batch_was_entered_since(rig):
    """没有单再交来：满三分钟自己收拾。启动后录过别的批次也照收（原来录过一张就再也不收）。"""
    rig.cut()
    rig.host.runners["other"] = object()   # 录完了的批次，记录还留着
    rig.now += H.ORPHAN_GRACE_S
    rig.host.idle()
    assert not rig.left.alive and rig.doc().reason == "cc_restarted" and [s for _n, s in rig.heads() if s != "C"] == []


def test_nothing_is_put_away_while_a_batch_has_its_express_open(rig):
    rig.cut()
    rig.host.last_used["other"] = rig.now + H.ORPHAN_GRACE_S
    rig.now += H.ORPHAN_GRACE_S
    rig.host.idle()
    assert rig.left.alive


@pytest.mark.parametrize("head", [{"ผู้จำหน่าย": "USER"}, {"เลขที่บิล": "USER-9"}, {"เลขที่ใบรับสินค้า": "RR0000999"}])
def test_a_document_the_person_is_typing_is_left_alone_and_does_not_keep_the_book_busy(rig, head):
    """按「新建」之前 CC 没了，编辑中的是人自己的：不取消、不关，那个 Express 从此归人，记录删掉，不拿它挡着这本账套。"""
    rig.cut()
    rig.left.head.update(head)
    before = rig.heads()
    out = rig.send("t2")
    assert rig.left.alive and rig.left.editing and rig.heads() == before
    assert all(rig.left.head[key] == value for key, value in head.items())
    assert out["reason"] != "account_busy" and not H.read_marks(rig.root)


ITEM_LIST = ("ตกลง", "ยกเลิก", "ค้นหา", "เรียงใหม่ <Tab>", "เพิ่ม <Alt+A>", "แก้ไข <Alt+E>")


@pytest.mark.parametrize("task", ["t1", "t2"], ids=["自动派回", "重试"])
def test_a_list_of_items_left_open_is_not_the_list_of_companies(rig, task):
    """留下的 Express 正开着选物料的列表（D-286）：钮跟公司列表一样，不能当成还没进公司、按取消就退出。关掉列表、取消、作废，不留半截单。"""
    rig.cut()
    rig.left.head["เลขที่ใบรับสินค้า"] = rig.heads()[0][0]   # 真机：点进明细以后单号格就是正式号
    rig.left.dialog("picker", "", "รหัส รายละเอียด", buttons=ITEM_LIST)
    _one_good(rig, rig.send(task))


def test_another_box_over_the_half_document_never_leaves_it_half_done(rig):
    """留下的半截单上压着认不出的框：收不干净就不退出，等人；不会退出 Express、只留下已扣的库存。"""
    rig.cut()
    rig.left.head["เลขที่ใบรับสินค้า"] = rig.heads()[0][0]
    rig.left.dialog("other", "", "ข้อความที่ไม่รู้จัก", buttons=("ตกลง", "ยกเลิก"))
    before = rig.heads()
    rig.send("t1")
    assert rig.left.alive and rig.left.editing and rig.left.dialogs and rig.heads() == before


def test_the_persons_document_with_the_list_open_is_left_alone(rig):
    rig.cut()
    rig.left.head["ผู้จำหน่าย"] = "USER"
    rig.left.dialog("picker", "", "รหัส รายละเอียด", buttons=ITEM_LIST)
    before = rig.heads()
    rig.send("t1")
    assert rig.left.alive and rig.left.dialogs and rig.left.editing and rig.heads() == before


def test_the_list_of_companies_is_known_while_the_status_bar_still_names_the_old_one():
    lists = {"title": "", "owned": True, "texts": ["ค้นหา", "เรียงใหม่ <Tab>"]}
    main = {"title": "Express Accounting", "owned": False, "texts": ["บริษัท (C:\\A) by X"]}
    s = Session.__new__(Session)
    s.recipe = RECIPE
    s._windows = lambda: [main, lists]
    assert s.stage() == "company"
    s._windows = lambda: [dict(main, title="Express Accounting - IV - ขายเงินเชื่อ"), lists]
    assert s.stage() == "main"
