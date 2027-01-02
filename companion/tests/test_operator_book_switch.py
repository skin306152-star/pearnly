# -*- coding: utf-8 -*-
"""写哪一本账套（D-252，12-29 真机：同一个任务录完 1 张停下，剩下的改写 TEST2，主档建进 TEST2、两张单却录进 TEST，还报成功）。

底线：录单台、开着的 Express、读回，都得是载荷指定的那本；对不上一个字都不写，也不拿别的账套里的单号报成功。"""
from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from _fake_express import FakeBook, FakeExpress, express_settings

from companion import worker
from companion.express_operator import book as book_module
from companion.express_operator import contract as K
from companion.express_operator import host as host_module
from companion.express_operator import recipe as R
from companion.express_operator import session as session_module
from companion.express_operator.batch import BatchStore, Runner, no_lock
from companion.express_operator.engine import Engine, NeedHuman, Stopped
from companion.express_operator.host import Host
from companion.express_operator.session import Session, another_book, same_book

RECIPE = R.load()


def job(ref, index, total=3, *, doc="", batch="task-1", party="P001"):
    return {"doctype": "RR", "docdate_be": "691020", "ref_no": ref, "supplier": {"code": party},
            "items": [{"code": "501780", "qty": "1", "unit_price": "10.00"}], "payload_version": 16, "entry_mode": "operator",
            "operator": {"batch": {"id": batch, "index": index, "total": total, "doc": doc or ref}}}


class Books:
    """两本账套，各一个 Express；``opened`` 按先后记开过哪本，``now`` 是哪本还开着。"""

    def __init__(self, tmp_path, monkeypatch):
        self.root, self.sims, self.opened, self.now, self.runners = tmp_path, {}, [], set(), []
        self.a, self.b = (str(tmp_path / "69EXP" / name) for name in ("TEST", "TEST2"))
        monkeypatch.setattr(book_module, "DbfBook", self.book)
        self.host = self.fresh()

    def fresh(self):
        return Host(self.root / "op", factory=self.factory, precheck=lambda *_a: None, refit=lambda *_a: False, clock=self.tick)

    ticks = 1000.0

    def tick(self):
        """每看一次就往前走一点的钟：先后分得清，不靠机器的时钟精度。"""
        Books.ticks += 0.001
        return Books.ticks

    def sim(self, path):
        if path not in self.sims:
            self.sims[path] = FakeExpress(RECIPE.data)
        return self.sims[path]

    def book(self, path):
        found = FakeBook(self.sim(str(path)))
        found.dir = str(path)
        found.rows_with = lambda table, column, values: [r for r in found._table(table) if r.get(column) in values and not r.get("_del")]
        return found

    def factory(self, state, store, settings, root, notify, member=None):
        books, path = self, str(settings.account_dir)
        sim = self.sim(path)

        class Desk:
            account_dir, pid = path, 7

            def ensure_open(self):
                sim.alive = True
                books.opened.append(path)
                books.now.add(path)

            def close(self):
                sim.alive = False
                books.now.discard(path)

            def _claim(self, pid):
                pass

            release = stage = lambda self: ""

        runner = Runner(state, store, Engine(sim, RECIPE, self.book(path), sleep=lambda _s: None), Desk(), self.book(path), lock=no_lock,
                        sleep=lambda _s: None, on_change=notify)
        self.runners.append(runner)
        return runner, {"desk": sim}

    def enter(self, path, ref, index, *, key="", **more):
        return self.host.handle(key or f"k-{ref}-{index}-{path[-5:]}", job(ref, index, **more), express_settings(path))

    def docs(self, path):
        return [(r["DOCNUM"], r.get("REFNUM") or r.get("YOUREF")) for r in self.sim(path).book.get("APTRN", [])]


@pytest.fixture
def books(tmp_path, monkeypatch):
    return Books(tmp_path, monkeypatch)


def test_the_rest_of_a_stopped_task_goes_into_the_book_it_is_now_meant_for(books):
    first = books.enter(books.a, "R1", 1)
    assert first["status"] == "saved" and first["meta"]["account_dir"] == books.a
    books.host.control("task-1", "stop")
    out = [books.enter(books.b, ref, index) for ref, index in (("R2", 2), ("R3", 3))]
    assert [one["status"] for one in out] == ["saved", "saved"] and {one["meta"]["account_dir"] for one in out} == {books.b}
    assert len(books.docs(books.a)) == 1 and len(books.docs(books.b)) == 2   # 原来：3 张都在 TEST，照样报成功
    assert books.opened == [books.a, books.b] and books.now == set()


def test_without_stopping_the_old_express_is_closed_before_the_other_book_opens(books):
    books.enter(books.a, "R1", 1)
    assert books.now == {books.a}
    books.enter(books.b, "R2", 2)
    assert books.now == {books.b} and [len(books.docs(p)) for p in (books.a, books.b)] == [1, 1]


def test_after_a_restart_the_records_of_the_old_book_are_not_used_for_the_new_one(books):
    books.enter(books.a, "R1", 1)
    books.host = books.fresh()
    out = books.enter(books.b, "R2", 2)
    assert out["status"] == "saved" and len(books.docs(books.b)) == 1
    state = BatchStore(books.root / "op" / "batches").load("task-1")
    assert state.account_dir == books.b and state.counts_start["APTRN"] == 0 and [d.doc_id for d in state.docs] == ["R2"]   # 开录前行数是新这本的


def test_going_back_takes_up_the_records_of_the_first_book(books):
    books.enter(books.a, "R1", 1, total=9)
    books.enter(books.b, "R2", 2, total=9)
    again = books.enter(books.a, "R1", 1, total=9, key="other")
    assert again["status"] == "saved" and again["docnum"] == books.docs(books.a)[0][0] and len(books.docs(books.a)) == 1   # 已存的不重录
    assert books.enter(books.a, "R3", 3, total=9)["status"] == "saved"
    assert [len(books.docs(p)) for p in (books.a, books.b)] == [2, 1]
    store = BatchStore(books.root / "op" / "batches")
    assert store.load("task-1").account_dir == books.a and [one.account_dir for one in store.aside("task-1")] == [books.b]


def test_a_document_already_in_the_old_book_is_neither_entered_again_nor_reported_as_written(books):
    saved = books.enter(books.a, "R1", 1)
    out = books.enter(books.b, "R1", 1, key="other")
    assert (out["status"], out["reason"]) == ("human", "company_mismatch") and saved["docnum"] in out["detail"] and "docnum" not in out["meta"]
    assert out["meta"]["written_in"] == {"account_dir": books.a, "docnum": saved["docnum"]} and K.MAYBE_WRITTEN not in out["meta"]   # 确定的：站点写明在哪本、几号
    assert books.docs(books.b) == [] and len(books.docs(books.a)) == 1
    # 人在 Express 里把原来那张作废了：可以录进新的这本
    books.sim(books.a).book["APTRN"][0]["DOCSTAT"] = "C"
    assert books.enter(books.b, "R1", 1, key="third")["status"] == "saved" and len(books.docs(books.b)) == 1


def test_a_document_that_may_be_in_the_old_book_stays_unknown(books):
    books.enter(books.a, "R1", 1)
    store = BatchStore(books.root / "op" / "batches")
    state = store.load("task-1")
    state.docs[0].status, state.docs[0].docnum, state.docs[0].recheck = K.WAITING, "", True
    before = state.docs[0].counts_before
    for counts, said in (({}, True), (before, False)):   # 没有开录前行数：说不准；有：读出来已经在那本里
        state.docs[0].counts_before = counts
        store.save(state)
        books.host = books.fresh()
        out = books.enter(books.b, "R1", 1, key="again")
        assert out["status"] == "human" and out["reason"] == "company_mismatch" and out["meta"].get(K.MAYBE_WRITTEN, False) is said
        assert ("written_in" in out["meta"]) is not said
        assert books.docs(books.b) == [] and books.host.maybe_written(job("R1", 1), "again")
        store.path("task-1").unlink(missing_ok=True)
        for one in store.aside("task-1"):
            store.path(one.id).unlink()


def test_a_document_never_saved_in_the_old_book_is_entered_from_the_start(books):
    assert books.enter(books.a, "R1", 1, party="NOPE")["reason"] == "party_missing"
    assert books.enter(books.b, "R1", 1, key="other")["status"] == "saved"
    assert books.docs(books.a) == [] and len(books.docs(books.b)) == 1


def test_records_that_cannot_be_read_stop_the_document(books):
    books.enter(books.a, "R1", 1)
    books.enter(books.b, "R2", 2)
    store = BatchStore(books.root / "op" / "batches")
    store.path(store.aside("task-1")[0].id).write_text("{", encoding="utf-8")
    out = books.enter(books.b, "R3", 3)
    assert out["status"] == "human" and out["meta"][K.MAYBE_WRITTEN] and len(books.docs(books.b)) == 1


def test_a_switch_cut_off_half_way_is_done_again(books, monkeypatch):
    books.enter(books.a, "R1", 1, total=9)
    books.enter(books.b, "R2", 2, total=9)
    save, calls = BatchStore.save, []

    def dies(self, state):
        save(self, state)
        if "@" in state.id:
            calls.append(state.id)
            raise OSError("power cut")

    monkeypatch.setattr(BatchStore, "save", dies)
    with pytest.raises(OSError):
        books.host.settle_book("x", job("R3", 3), express_settings(books.a))
    monkeypatch.setattr(BatchStore, "save", save)
    books.host = books.fresh()
    assert calls and books.enter(books.a, "R3", 3, total=9)["status"] == "saved"
    assert [len(books.docs(p)) for p in (books.a, books.b)] == [2, 1]
    assert books.enter(books.b, "R4", 4, total=9)["status"] == "saved" and len(books.docs(books.b)) == 2


def test_an_express_held_for_a_person_is_left_alone_and_the_document_waits(books, monkeypatch):
    books.enter(books.a, "R1", 1)
    runner = books.host.runners["task-1"]
    monkeypatch.setattr(runner, "still_held", lambda: True)
    runner.state.held = "R1"
    out = books.enter(books.b, "R2", 2)
    assert (out["status"], out["reason"]) == ("waiting", "account_busy") and books.now == {books.a} and books.docs(books.b) == []


def test_a_stop_pressed_while_the_old_express_closes_is_kept(books):
    """退出原来那本要等 Express 关掉（最长约 30 秒）：这期间点的停止不能丢。以前点过、又让它接着录的那次停止不算。"""
    books.enter(books.a, "R1", 1)
    books.host.control("task-1", "stop")
    runner = books.host.runners["task-1"]
    close = runner.session.close
    runner.session.close = lambda: (close(), books.host.control("task-1", "stop"))
    out = books.enter(books.b, "R2", 2)
    assert out["status"] == "stopped" and books.docs(books.b) == [] and books.now == set()
    assert books.enter(books.b, "R2", 2, key="continue")["status"] == "saved" and len(books.docs(books.b)) == 1


def test_a_stop_pressed_while_the_new_express_opens_is_kept(books, monkeypatch):
    """B6（12-29 真机）：换账套途中点了停止，送到时正在打开 Express（十几秒），一格都还没录：这张不录。原来打开以后直接录第一格，不再看停止。"""
    opened = Runner._open

    def slow(self):
        opened(self)
        assert books.host.control("task-1", "stop")

    books.enter(books.a, "R1", 1)
    monkeypatch.setattr(Runner, "_open", slow)
    out = books.enter(books.b, "R2", 2)
    assert (out["status"], books.docs(books.b)) == ("stopped", [])
    monkeypatch.setattr(Runner, "_open", opened)
    assert books.enter(books.b, "R2", 2, key="continue")["status"] == "saved" and len(books.docs(books.b)) == 1


@pytest.mark.parametrize("action", ["stop", "skip"])
def test_the_first_document_is_not_entered_when_told_so_while_express_opens(books, monkeypatch, action):
    """同类：不换账套、一批的头一张，打开 Express 途中点了停止或跳过。"""
    opened = Runner._open

    def slow(self):
        opened(self)
        assert books.host.control("task-1", action, "R1")

    monkeypatch.setattr(Runner, "_open", slow)
    out = books.enter(books.a, "R1", 1)
    assert (out["status"], books.docs(books.a)) == ("stopped" if action == "stop" else "skipped", [])


@pytest.mark.parametrize("action", ["stop", "skip"])
def test_a_document_handed_in_again_is_not_entered_when_told_so_while_express_opens(books, monkeypatch, action):
    """独立审查：录到一半停过、点了继续的那张（状态是正在录），打开 Express 途中又点停止、跳过，也不录。"""
    entered = Engine.run

    def halted(self, _draft, **_more):
        self.rec = {"outcome": "stopped", "reason": "stopped", "reports": [], "issues": [], "voided": [], "placeholders": []}
        return self.rec

    monkeypatch.setattr(Engine, "run", halted)
    assert books.enter(books.a, "R1", 1)["status"] == "stopped"
    monkeypatch.setattr(Engine, "run", entered)
    opened = Runner._open
    monkeypatch.setattr(Runner, "_open", lambda self: (opened(self), books.host.control("task-1", action, "R1")))
    books.enter(books.a, "R1", 1, key="again")
    assert books.docs(books.a) == []


@pytest.mark.parametrize("action", ["stop", "skip"])
def test_a_stop_just_before_the_first_cell_is_kept(books, monkeypatch, action):
    """独立审查：读开录前的样子那一下点停止、跳过，还没标「正在录」：界面写已停止，单不能又录进去。"""
    there = Runner._still_there
    monkeypatch.setattr(Runner, "_still_there", lambda self, d, draft: (there(self, d, draft), books.host.control("task-1", action, d.doc_id))[0])
    out = books.enter(books.a, "R1", 1)
    assert (out["status"], books.docs(books.a)) == ("stopped" if action == "stop" else "skipped", [])


def test_a_stop_pressed_at_any_moment_of_the_change_is_kept(books, monkeypatch):
    """合成审查 12-29：① 单已领到、还没开始换；② 已换过来、正建主档，录单台还没建。两种都没有录单台接停止，以前丢了、照录。"""
    from companion.express_operator import masters

    monkeypatch.setattr(host_module, "host", lambda notify=None: books.host)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(worker.time, "time", books.tick)
    monkeypatch.setattr(worker, "activity", lambda *_a, **_k: None)
    monkeypatch.setattr(worker.task_journal, "remember", lambda *_a: None)
    cfg, st = SimpleNamespace(ui_lang="zh"), express_settings(books.b, exe=r"P:\ExpressI.exe")
    real = Host.settle_book

    def run(key, *, before=False, masters_stage=False):
        def settle(self, task_id, payload, settings, since=None):
            if before and since is not None:
                self.control("task-1", "stop")
            return real(self, task_id, payload, settings, since)

        def prepare(payload, _st):
            if masters_stage:
                assert books.host.control("task-1", "stop")
            return SimpleNamespace(ok=True, payload=payload, created=[], notes={})

        monkeypatch.setattr(Host, "settle_book", settle)
        monkeypatch.setattr(masters, "prepare", prepare)
        qc = Queue()
        worker._handle_operator_task(cfg, qc, SimpleNamespace(id=key, key=key, payload=job("R2", 2, 9), invoice_no=""), st)
        return qc.acks[0]

    books.enter(books.a, "R1", 1, total=9)
    for way in ({"before": True}, {"masters_stage": True}):
        books.enter(books.a, "R1", 1, total=9)   # 又是原来那本绑着
        kind, told = run(f"k-{way}", **way)
        assert kind == "failed" and told["error_code"] == "OPERATOR_STOPPED" and books.docs(books.b) == [], way
    assert run("again")[0] == "success" and len(books.docs(books.b)) == 1   # 停过以后又让它接着录：照录


def test_a_stop_right_after_the_same_document_is_handed_in_again_is_kept(books):
    """同一本账套也一样：重新交来会清掉以前的停止，领到之后才点的不许一起清掉。"""
    books.enter(books.a, "R1", 1, party="NOPE", total=9)
    assert books.host.settle_book("again", job("R1", 1, 9), express_settings(books.a)) is None
    books.host.control("task-1", "stop")
    assert books.enter(books.a, "R1", 1, key="again", total=9)["status"] == "stopped" and books.docs(books.a) == []


def test_stop_works_in_the_book_it_was_changed_to(books):
    books.enter(books.a, "R1", 1)
    books.enter(books.b, "R2", 2)
    assert books.host.control("task-1", "stop") and books.now == set()
    assert books.enter(books.b, "R3", 3)["status"] == "stopped" and len(books.docs(books.b)) == 1


def test_nothing_is_written_when_any_part_is_bound_to_another_book(books):
    """最后一道：哪怕前面换账套的那段漏了。"""
    for part, name in (("session", "account_dir"), ("book", "dir")):
        books.host = books.fresh()
        books.enter(books.b, "R1", 1, batch=part, doc=part)
        before = len(books.docs(books.b))
        setattr(getattr(books.host.runners[part], part), name, books.a)
        out = books.enter(books.b, "R2", 2, batch=part, doc=part + "2")
        assert out["reason"] == "company_mismatch" and len(books.docs(books.b)) == before


def test_the_late_answer_of_a_document_in_the_old_book_is_still_reported(books):
    books.enter(books.a, "R1", 1)
    doc = books.host.runners["task-1"].state.docs[0]
    doc.late_ack, doc.late_profile = "ack-1", "me"
    books.enter(books.b, "R2", 2)
    assert [(one["ack"], one["docnum"], one["account_dir"]) for one in books.host.late_results("me")] == [("ack-1", doc.docnum, books.a)]
    late = books.host.late_results
    books.host._held_checked = 0.0
    batch = late("me")[0]
    books.host.late_done(batch["batch"], batch["doc"])
    books.host._held_checked = 0.0
    assert late("me") == []


def test_the_window_shows_one_task_and_deleting_it_leaves_nothing(books):
    books.enter(books.a, "R1", 1)
    books.enter(books.b, "R2", 2, total=2)
    assert [one["id"] for one in books.host.snapshots()] == ["task-1"]
    books.host = books.fresh()
    assert [one["id"] for one in books.host.snapshots()] == ["task-1"] and books.host.delete("task-1")
    assert list((books.root / "op" / "batches").glob("*.json")) == []


def test_a_batch_file_can_still_be_read_by_the_version_before(books):
    """退回旧版 CC 时照样读得了：不加字段。1.12.49 与退回包 1.12.90 的字段就是这些。"""
    books.enter(books.a, "R1", 1)
    books.enter(books.b, "R2", 2)
    for path in (books.root / "op" / "batches").glob("*.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        assert set(data) == {"id", "company", "account_set", "account_dir", "docs", "status", "reason", "start_at", "created", "started", "finished",
                             "current", "counts_start", "detail", "site", "held"}
        assert set(data["docs"][0]) == {"doc_id", "doc_type", "draft", "status", "docnum", "voided", "placeholders", "reason", "detail", "reports",
                                        "issues", "counts_before", "crashes", "seconds", "readback_ok", "task", "recheck", "menu_options",
                                        "evidence", "held", "partial", "dialog", "interrupt", "late_ack", "late_profile"}


def test_a_document_not_saved_here_is_looked_for_in_the_other_book(books):
    """审查 12-29：A 里没录成（缺码、停止跳过）→ 录进 B → 又选回 A。以前看到 A 有它的旧记录就放行，两本各一张。"""
    books.enter(books.a, "R1", 1, party="NOPE", total=9)
    saved = books.enter(books.b, "R1", 1, key="k2", total=9)
    out = books.enter(books.a, "R1", 1, key="k3", total=9)
    assert out["reason"] == "company_mismatch" and saved["docnum"] in out["detail"] and books.docs(books.a) == []
    books.sim(books.b).book["APTRN"][0]["DOCSTAT"] = "C"   # 人作废了 B 那张：可以录进 A
    assert books.enter(books.a, "R1", 1, key="k4", total=9)["status"] == "saved" and len(books.docs(books.a)) == 1


def test_a_voided_number_of_this_book_is_not_given_for_a_document_now_in_the_other(books):
    books.enter(books.a, "R1", 1, total=9)
    books.sim(books.a).book["APTRN"][0]["DOCSTAT"] = "C"
    saved = books.enter(books.b, "R1", 1, key="k2", total=9)
    out = books.enter(books.a, "R1", 1, key="k3", total=9)
    assert saved["status"] == "saved" and out["reason"] == "company_mismatch" and books.b in out["detail"]


def test_choosing_the_first_book_again_after_being_kept_out_enters_nothing_twice(books):
    """审查 12-29：存进 A、回执丢了 → 改交 B 被拦 → 又改回 A。以前 A 的记录挪开后没人换回来，当没录过，A 里两张。"""
    first = books.enter(books.a, "R1", 1, total=9)
    assert books.enter(books.b, "R1", 1, key="k2", total=9)["reason"] == "company_mismatch"
    assert [one["id"] for one in books.host.snapshots()] == ["task-1"]   # 拦下的这会儿，任务列表里也还有它
    for restart in (False, True):
        books.host = books.fresh() if restart else books.host
        again = books.enter(books.a, "R1", 1, key=f"k3{restart}", total=9)
        assert (again["status"], again["docnum"]) == ("saved", first["docnum"]) and len(books.docs(books.a)) == 1


def test_a_half_written_document_is_still_known_after_the_round_trip(books):
    books.enter(books.a, "R1", 1, total=9)
    books.host = books.fresh()
    store = BatchStore(books.root / "op" / "batches")
    state = store.load("task-1")
    state.docs[0].status, state.docs[0].docnum, state.docs[0].recheck = K.WAITING, "", True   # 存了、CC 却没来得及记
    store.save(state)
    assert books.enter(books.b, "R1", 1, key="k2", total=9)["reason"] == "company_mismatch"
    out = books.enter(books.a, "R1", 1, key="k3", total=9)
    assert out["status"] == "saved" and len(books.docs(books.a)) == 1


def test_a_batch_record_that_cannot_be_read_is_not_taken_for_a_new_batch(books):
    books.enter(books.a, "R1", 1)
    books.host = books.fresh()
    (books.root / "op" / "batches" / "task-1.json").write_text("{", encoding="utf-8")
    for path in (books.a, books.b):
        out = books.enter(path, "R1", 1, key="k2")
        assert out["status"] == "human" and out["meta"][K.MAYBE_WRITTEN]
    assert len(books.docs(books.a)) == 1 and books.docs(books.b) == []


def test_the_answer_of_the_site_is_kept_only_for_the_book_that_has_the_document(books):
    """审查 12-29：CC 重启后页面按站点结论收尾，把 B 的单号记到了 A 的那张上；人作废 B 那张、再交 A，就拿它报成功。"""
    books.enter(books.a, "R1", 1, party="NOPE", total=9)
    saved = books.enter(books.b, "R1", 1, key="k2", total=9)
    books.enter(books.a, "R5", 5, total=9)
    assert saved["docnum"] == books.docs(books.a)[0][0]   # 两本恰好同号，最容易认错
    books.host = books.fresh()
    said = {"R1": {"state": "saved", "docnum": saved["docnum"]}, "R5": {"state": "saved", "docnum": saved["docnum"]}}
    assert books.host.control("task-1", "settle", results=said)
    store = BatchStore(books.root / "op" / "batches")
    assert [(d.doc_id, d.status) for d in store.load("task-1").docs] == [("R1", K.SKIPPED), ("R5", K.SAVED)]
    books.sim(books.b).book["APTRN"][0]["DOCSTAT"] = "C"
    out = books.enter(books.a, "R1", 1, key="k9", total=9)
    assert out["status"] == "saved" and out["docnum"] != saved["docnum"] and len(books.docs(books.a)) == 2


def test_a_batch_only_ever_in_one_book_takes_the_answer_without_reading_the_book(books, monkeypatch):
    books.enter(books.a, "R1", 1, party="NOPE")
    books.host = books.fresh()
    monkeypatch.setattr(book_module, "DbfBook", lambda *_a: pytest.fail("读了账套"))
    assert books.host.control("task-1", "settle", results={"R1": {"state": "saved", "docnum": "RR9"}})
    assert BatchStore(books.root / "op" / "batches").load("task-1").docs[0].docnum == "RR9"


def test_a_stopped_batch_goes_on_when_its_book_is_chosen_again(books):
    books.enter(books.a, "R1", 1, total=9)
    books.host.control("task-1", "stop")
    books.enter(books.b, "R2", 2, total=9)
    assert books.enter(books.a, "R3", 3, total=9)["status"] == "saved" and len(books.docs(books.a)) == 2


def test_the_records_cannot_be_deleted_or_settled_between_the_two_books(books, monkeypatch):
    books.enter(books.a, "R1", 1, total=9)
    assert books.host.settle_book("k", job("R2", 2, 9), express_settings(books.b)) is None   # 换过来了，还在建主档
    assert not books.host.delete("task-1") and not books.host.settle("task-1", {})
    books.host.clock = lambda: books.tick() + host_module.CHANGING_S + 1   # 一直没建起来：不永远护着
    assert books.host.delete("task-1")


def test_after_a_restart_only_the_express_of_this_batch_is_put_away_first(books, monkeypatch):
    books.enter(books.a, "R1", 1)
    books.enter(books.a, "X1", 1, batch="other")
    books.host = books.fresh()
    root = books.root / "op"
    for pid, batch in ((41, "task-1"), (42, "other")):
        host_module.mark_opened(root, pid, batch, "", books.a)
    books.host.alive = lambda pid: pid != 41 or not put_away   # 收拾完就退出了
    put_away = []
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: put_away.append((self.state.id, self.state.account_dir)))
    assert books.enter(books.b, "R2", 2)["status"] == "saved"
    assert put_away == [("task-1", books.a)] and list(host_module.read_marks(root)) == ["42"]


def test_after_a_restart_an_express_still_held_for_a_person_is_waited_for(books, monkeypatch):
    books.enter(books.a, "R1", 1)
    store = BatchStore(books.root / "op" / "batches")
    state = store.load("task-1")
    state.held, state.docs[0].held, state.docs[0].status, state.docs[0].counts_before = "R1", True, K.WAITING, {}
    store.save(state)
    books.host = books.fresh()
    host_module.mark_opened(books.root / "op", 41, "task-1", "", books.a)
    books.host.alive = lambda _pid: True
    monkeypatch.setattr(Runner, "left_blocked", lambda self: True)   # 框还没答
    assert books.enter(books.b, "R2", 2)["reason"] == "account_busy" and books.docs(books.b) == []
    books.host.alive = lambda _pid: False   # 人把它关了：放手，接着录
    assert books.enter(books.b, "R2", 2)["status"] == "saved"
    # 记号也没了的（Express 早关了）同样放得了手
    books.host = books.fresh()
    state = store.load("task-1")
    state.held, state.docs[0].held, state.docs[0].status, state.docs[0].counts_before = "R2", True, K.WAITING, {}
    store.save(state)
    assert books.enter(books.a, "R3", 3)["status"] == "saved"


def test_a_web_book_is_told_apart_by_address_company_and_name():
    state = SimpleNamespace(account_dir="https://erp", company="ACME", account_set="2019")
    same = dict(account_dir="https://erp", account_company="ACME", account_set="2019")
    assert Host._same_book(K.TARGET_MRERP, state, SimpleNamespace(**same))
    for name in same:
        assert not Host._same_book(K.TARGET_MRERP, state, SimpleNamespace(**{**same, name: "x"})), name


def test_screenshots_of_an_unsettled_document_are_kept_whichever_book_it_is_in(books):
    from companion.express_operator import evidence

    books.enter(books.a, "R1", 1, total=9)
    doc = books.host.runners["task-1"].state.docs[0]
    doc.status, doc.docnum, doc.recheck = K.WAITING, "", True
    books.enter(books.b, "R2", 2, total=9)
    needed = evidence._needed(books.root / "op" / "batches", "task-1")
    assert needed("R1") and not needed("R2")


# ── Express 此刻开着哪本 ──────────────────────────────────────────────────


class Desk:
    """只有主窗与占用查询的桌面；``line`` 是状态栏上的字，可以中途换。"""

    def __init__(self, line, holders=None, kids=()):
        self.line, self.holders, self.kids, self.acts, self.pid = line, holders or {}, list(kids), [], None

    def bind(self, pid):
        self.pid = pid

    def instances(self):
        return [{"pid": 7, "title": "", "texts": [self.line]}]

    def act(self, actions, windows=True):
        self.acts.append(actions[0]["do"])
        window = {"title": "x", "texts": [self.line], "kids": self.kids, "rect": [0, 0, 9, 9], "owned": False}
        return {"results": [{"ok": True, "windows": [window], "holders": self.holders}]}


def session(line, account, **desk):
    gone, one = [], None
    d = Desk(line, **desk)
    one = Session(d, RECIPE, express_exe="", account_dir=account, company_name="ACME", credential_target="", share=lambda _p: "", uid=lambda _p: "",
                  own_pids=lambda: (7,), on_gone=gone.append, sleep=lambda _s: None)
    one._main = lambda: {"title": "x", "texts": [d.line], "kids": d.kids}
    one._windows = lambda: [one._main()]
    return one, d, gone


TEST, TEST2 = r"P:\69EXP\TEST", r"P:\69EXP\TEST2"


@pytest.fixture
def claimed():
    yield
    session_module._CLAIMED.discard(7)


def test_each_document_checks_the_book_express_has_open(claimed):
    one, _desk, _gone = session("ACME (P:\\69EXP\\test2) by BIT", TEST2)
    one.still_here()
    one.confirm_company()
    for check in ("still_here", "confirm_company"):   # 两本公司名相同，只差账套
        one, desk, gone = session("ACME (P:\\69EXP\\TEST) by BIT", TEST2)
        one._claim(7)
        one.attached = one.opened_by_us = True
        one.picked = {"ok": True, "row": 43, "search": "skipped", "name": "9.ACME"}
        with pytest.raises(NeedHuman) as stopped:
            getattr(one, check)()
        assert stopped.value.reason == "company_mismatch" and one.hands_off and gone == [7]
        assert stopped.value.detail == "ACME (P:\\69EXP\\TEST) by BIT"   # 会给用户看：只有 Express 上写着的公司与账套（D-288）
        one.close()   # 是人换的公司，他在用：不退出，只放手；记号也没了，以后不当成 CC 留下的收拾
        assert "close_express" not in desk.acts and one.pid is None


def test_the_edit_a_person_has_open_is_not_cancelled(books):
    """审查 12-29：退出之前会先把编辑中的单按「取消」收掉，有明细时那就是存档。人换到别的公司、正在录他的单时，这些都不许做。"""
    books.enter(books.a, "R1", 1)
    runner = books.host.runners["task-1"]

    def other():
        runner.session.hands_off = True
        raise NeedHuman("company_mismatch", "TEST")

    runner.session.still_here = other
    runner._leave_clean = lambda: pytest.fail("动了人的单")
    assert books.enter(books.a, "R2", 2)["reason"] == "company_mismatch" and "task-1" not in books.host.runners
    assert books.enter(books.a, "R2", 2, key="again")["status"] == "saved" and len(books.runners) == 2   # 再录：另起一个


def test_nothing_of_a_person_working_in_another_company_is_touched_by_the_engine(books, monkeypatch):
    """合成审查 12-29：换公司发生在开了单据窗口、点新增之前才查出来。走完整引擎：不关窗、不取消、不截图（那是别家的画面）、不算留着等人。"""
    books.enter(books.a, "R1", 1, total=9)
    runner = books.host.runners["task-1"]
    engine, sim, acts, shots = runner.engine, books.sim(books.a), [], []

    def changed():
        stop = NeedHuman("company_mismatch", "TEST")
        stop.hands_off = runner.session.hands_off = True
        acts.clear()
        raise stop

    act = sim.act
    monkeypatch.setattr(sim, "act", lambda actions, *a, **k: (acts.extend(str(one.get("cmd") or one["do"]) for one in actions), act(actions, *a, **k))[1])
    engine.confirm_book, engine._need_human_shot = changed, lambda *_a: shots.append(1)
    out = books.enter(books.a, "R2", 2, total=9)
    assert (out["status"], out["reason"]) == ("human", "company_mismatch") and "held" not in out["meta"]
    assert acts == [] and shots == [] and "task-1" not in books.host.runners
    assert not BatchStore(books.root / "op" / "batches").load("task-1").held
    assert books.enter(books.a, "R2", 2, total=9, key="again")["status"] == "saved"   # 另起一个，不用等谁


def test_after_a_restart_an_express_left_in_the_earlier_book_is_put_away_as_that_book(books, monkeypatch):
    books.enter(books.a, "R1", 1, total=9)
    books.enter(books.b, "R2", 2, total=9)
    books.host = books.fresh()
    root = books.root / "op"
    for pid, path in ((41, books.a), (42, books.b), (43, str(books.root / "69EXP" / "TEST3"))):
        host_module.mark_opened(root, pid, "task-1", "", path)
    books.host.alive, put_away = lambda _pid: True, []
    monkeypatch.setattr(Runner, "recover_orphan", lambda self: put_away.append((self.state.id, self.state.account_dir[-5:].replace("\\", "/"), [d.doc_id for d in self.state.docs])))
    books.host.recover_orphans()
    assert [one[1:] for one in put_away] == [("/TEST", ["R1"]), ("TEST2", ["R2"]), ("TEST3", [])] and put_away[1][0] == "task-1"


def test_a_status_line_that_cannot_be_read(claimed):
    # 本地：临时显示别的字，等它变回来
    one, desk, _gone = session("กำลังทำงาน", TEST)
    waits = []
    one.sleep = lambda s: (waits.append(s), setattr(desk, "line", "ACME (P:\\69EXP\\TEST) by BIT"))
    one.confirm_company()
    assert waits == [2] and not one.hands_off
    # 变成的是别的那本：停
    one, desk, _gone = session("กำลังทำงาน", TEST)
    one.sleep = lambda s: setattr(desk, "line", "ACME (P:\\69EXP\\TEST2) by BIT")
    with pytest.raises(NeedHuman):
        one.confirm_company()
    # 本地一直读不到、占用也查不出：开的时候核过，照录（录完还要在这本里读回）；查得出开着别的：停
    one, desk, _gone = session("กำลังทำงาน", TEST)
    one._held_by_me = lambda: "none"
    one.confirm_company()
    one._held_by_me = lambda: "other"
    with pytest.raises(NeedHuman):
        one.confirm_company()
    # 云端本来就读不到：查不到占用就是不知道，不录
    one, desk, _gone = session("", TEST, kids=[["BCGPStatusBar", ""]])
    one._held_by_me = lambda: "none"
    with pytest.raises(NeedHuman) as stopped:
        one.confirm_company()
    assert stopped.value.reason == "unknown_screen" and not one.hands_off
    one._held_by_me = lambda: "ok"
    one.confirm_company()


def test_a_folder_of_the_same_name_that_cannot_be_compared_is_not_called_another_book(claimed):
    """断网时映射盘换不成网络路径：写法不同、文件夹同名，说不准就不当成人换了公司；看占用。"""
    one, _desk, _gone = session(r"ACME (\\srv\d$\69EXP\TEST) by BIT", TEST)
    one.still_here()
    one._held_by_me = lambda: "ok"
    one.confirm_company()
    assert not one.hands_off


def test_the_same_folder_name_in_another_year_is_another_book(claimed):
    """审查 12-29：要写 69EXP\\TEST，有人换到 70EXP\\TEST。文件夹同名不能当「说不准」放过去。"""
    year70 = r"P:\70EXP\TEST"
    mapped = lambda p: p.upper().replace("P:", r"\\SRV\ACCOUNT", 1) if p.upper().startswith("P:") else p
    for shown, share, uid in ((year70, None, None), (r"\\srv\account\70EXP\TEST", mapped, None),
                              (r"\\srv\d$\70EXP\TEST", None, lambda p: "2" if "70" in p else "1")):
        for check in ("still_here", "confirm_company"):
            one, _desk, _gone = session(f"ACME ({shown}) by BIT", TEST)
            one.attached, one.share, one._read_uid = True, share or (lambda _p: ""), uid or (lambda _p: "")
            with pytest.raises(NeedHuman) as stopped:
                getattr(one, check)()
            assert stopped.value.reason == "company_mismatch" and one.hands_off, (shown, check)


def test_a_path_that_cannot_be_told_apart_is_not_an_unreadable_status_line(claimed):
    one, _desk, _gone = session(r"ACME (\\srv\d$\70EXP\TEST) by BIT", TEST)   # 断网：盘符换不成网络路径，文件号也取不到
    one._held_by_me = lambda: "none"
    with pytest.raises(NeedHuman) as stopped:
        one.confirm_company()
    assert stopped.value.reason == "unknown_screen" and "70EXP" in stopped.value.detail and not one.hands_off


def test_an_express_of_a_longer_folder_name_is_not_taken_for_this_book(claimed):
    for shown, account, taken in ((TEST2, TEST, False), (TEST, TEST, True), (TEST, TEST2, False)):
        one, _desk, _gone = session(f"ACME ({shown}) by BIT", account)
        one._bind_existing()
        assert (one.pid == 7) is taken, (shown, account)
        one.release()


def test_a_book_changed_by_hand_stops_the_batch_before_a_key_is_pressed(books):
    books.enter(books.a, "R1", 1)

    def other():
        raise NeedHuman("company_mismatch", "TEST")

    books.host.runners["task-1"].session.still_here = other
    out = books.enter(books.a, "R2", 2)
    assert (out["status"], out["reason"]) == ("human", "company_mismatch") and len(books.docs(books.a)) == 1


# ── 写账线 ────────────────────────────────────────────────────────────────


class Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, **more):
        self.acks.append(("success", more))

    def ack_failure(self, task_id, error, **more):
        self.acks.append(("failed", more))


def test_a_document_kept_out_builds_no_masters_either(books, monkeypatch):
    from companion.express_operator import masters

    books.enter(books.a, "R1", 1)
    monkeypatch.setattr(host_module, "host", lambda notify=None: books.host)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(masters, "prepare", lambda *_a: pytest.fail("建了主档"))
    qc = Queue()
    task = SimpleNamespace(id="t2", key="k2", payload=job("R1", 1), invoice_no="")
    out = worker._handle_operator_task(SimpleNamespace(ui_lang="zh"), qc, task, express_settings(books.b, exe=r"P:\ExpressI.exe"))
    assert out == "needs_review" and qc.acks[0][1]["error_code"] == "OPERATOR_COMPANY_MISMATCH" and books.docs(books.b) == []


def test_the_note_of_an_earlier_write_counts_only_for_its_own_book(monkeypatch):
    """直写、代录同一件改了账套再派来：上次写进的是另一本，不报成功、不写第二张；同一本、说不准的照旧。"""
    monkeypatch.setattr(session_module, "_file_uid", lambda p: {"X:\\A\\T": "1", "Y:\\B\\T": "2"}.get(p, ""))
    test, other = r"P:\69EXP\TEST", r"P:\69EXP\TEST2"
    for meta, wanted, ok in (({"account_dir": test}, other, False), ({"operator": {"account_dir": test}}, other, False), ({"account_dir": test}, test.lower(), True),
                             ({}, other, True), ({"account_dir": test}, "", True), ({"account_dir": test}, "TEST2", True), ({"account_dir": "X:\\A\\T"}, "Y:\\B\\T", False),
                             ({"account_dir": "Z:\\A\\T"}, "Y:\\B\\T", True), ({"account_dir": test}, r"P:\70EXP\TEST", False)):   # 同名文件夹、有一边取不到文件号：说不准
        for mode in ("", "operator"):
            qc = Queue()
            task = SimpleNamespace(id="t", payload={"account_set": wanted, "entry_mode": mode})
            worker._ack_already_written(qc, task, {"docnum": "HP0000334", "meta": meta})
            assert (qc.acks[0][0] == "success") is ok, (meta, wanted)
            if not ok:
                told = qc.acks[0][1]
                assert told["outcome"] == "needs_review" and (told["meta"]["operator"]["written_in"] == {"account_dir": meta.get("account_dir") or test, "docnum": "HP0000334"} if mode
                                                              else told["meta"]["maybe_written"]["docnum"] == "HP0000334")


def test_a_document_cut_off_in_the_first_book_and_written_in_the_second_is_not_entered_again(books):
    """审查 12-29（随机测试）：在 A 录到一半停下、在 B 录成，再改回 A：A 里没有它，以前就在 A 又录一张。"""
    for restart in (False, True):
        ref = f"R{restart}"
        books.enter(books.a, "R0", 1, key=f"k0{ref}", total=9)
        run = books.host.runners["task-1"].engine.run

        def stopped(_draft, **_more):
            raise Stopped()

        books.host.runners["task-1"].engine.run = stopped
        assert books.enter(books.a, ref, 2, key=f"k1{ref}", total=9)["status"] != "saved"
        books.host.runners["task-1"].engine.run = run
        saved = books.enter(books.b, ref, 2, key=f"k2{ref}", total=9)
        assert saved["status"] == "saved"
        if restart:
            books.host = books.fresh()
        out = books.enter(books.a, ref, 2, key=f"k3{ref}", total=9)
        assert out["reason"] == "company_mismatch" and out["meta"]["written_in"] == {"account_dir": books.b, "docnum": saved["docnum"]}
        assert ref not in [one[1] for one in books.docs(books.a)]


def test_the_site_saying_saved_elsewhere_does_not_hide_that_it_may_be_here_too(books):
    """审查 12-29（随机测试）：正在录的那张 CC 没了，站点说存在另一本：这本里可能也有，再交来先读账套，不从头录。"""
    first = books.enter(books.a, "R1", 1, total=9)
    books.enter(books.b, "R9", 9, key="k2", total=99)
    books.enter(books.a, "R8", 8, key="k3", total=99)
    books.host = books.fresh()
    store = BatchStore(books.root / "op" / "batches")
    state = store.load("task-1")
    doc = state.doc("R1")
    doc.status, doc.docnum = K.ENTERING, ""
    store.save(state)
    books.host.control("task-1", "settle", results={"R1": {"state": "saved", "docnum": "ZZ0000001"}})
    assert store.load("task-1").doc("R1").recheck
    out = books.enter(books.a, "R1", 1, key="k4", total=99)
    assert (out["status"], out["docnum"]) == ("saved", first["docnum"]) and [one[1] for one in books.docs(books.a)].count("R1") == 1


def test_the_same_book_once_taken_for_two_is_not_written_twice(books, monkeypatch):
    """断网时盘符与共享名换不成一样，同一本被认成两本；连上以后认得出了，旧份里存过的照样算数。"""
    share, real = books.a.replace("TEST", "share"), session_module.same_book
    books.sims[share] = books.sim(books.a)
    online = [True]
    monkeypatch.setattr(session_module, "same_book", lambda a, b, **k: real(a, b) or online[0] and {str(a), str(b)} == {books.a, share})
    first = books.enter(books.a, "R1", 1, total=9)
    online[0] = False
    books.enter(share, "R2", 2, total=9)
    online[0] = True
    out = books.enter(share, "R1", 1, key="k3", total=9)
    assert (out["status"], out["docnum"]) == ("saved", first["docnum"]) and [one[1] for one in books.docs(books.a)] == ["R1", "R2"]


@pytest.mark.parametrize("left", ["readback", "half", "number of another"])
def test_what_an_earlier_record_of_the_same_book_cannot_prove_goes_to_a_person(books, monkeypatch, left):
    """审查 12-29：旧份里是读回不符、录到一半的，或单号已经是别的单的：不改成已存，也不在这本再录一张。"""
    share, real = books.a.replace("TEST", "share"), session_module.same_book
    books.sims[share] = books.sim(books.a)
    online = [True]
    monkeypatch.setattr(session_module, "same_book", lambda a, b, **k: real(a, b) or online[0] and {str(a), str(b)} == {books.a, share})
    books.enter(books.a, "R1", 1, total=9)
    online[0] = False
    books.enter(share, "R2", 2, total=9)
    store = BatchStore(books.root / "op" / "batches")
    [old] = store.aside("task-1")
    doc = old.doc("R1")
    if left == "readback":
        doc.status, doc.reason = K.WAITING, "readback_mismatch"
    elif left == "half":
        doc.status, doc.docnum, doc.counts_before = K.ENTERING, "", {}
    else:
        books.sim(books.a).book["APTRN"][0].update(REFNUM="ZZ", SUPCOD="OTHER")
    store.save(old)
    online[0] = True
    out = books.enter(share, "R1", 1, key="k3", total=9)
    assert out["status"] == "human" and out["meta"][K.MAYBE_WRITTEN] and "written_in" not in out["meta"]
    assert len(books.docs(books.a)) == 2


@pytest.mark.parametrize("way", ["idle", "stop", "other book", "server back", "restart", "masters"])
def test_an_express_a_person_took_over_after_the_last_document_is_left_alone(books, monkeypatch, way):
    """审查 12-29：一张录完、Express 还开着，人把它换到别的公司在录。收尾、断线恢复、重启收拾以前不核公司，会按「取消」（有明细时就是存档）再退出。"""
    books.enter(books.a, "R1", 1, total=9)
    runner, sim, acts = books.host.runners["task-1"], books.sim(books.a), []
    act = sim.act
    monkeypatch.setattr(sim, "act", lambda actions, *a, **k: (acts.extend(str(one.get("cmd") or one["do"]) for one in actions), act(actions, *a, **k))[1])
    closed, desk = [], runner.session
    desk.hands_off, desk.close = False, lambda: closed.append(desk.hands_off)

    def taken_over():
        desk.hands_off = True
        return True

    desk.taken_over = taken_over
    if way == "idle":
        books.host.last_used["task-1"] = 0
        books.host.idle()
    elif way == "stop":
        books.host.control("task-1", "stop")
    elif way == "other book":
        assert books.enter(books.b, "R2", 2, total=9)["status"] == "saved"
    elif way == "server back":
        assert runner._recover_crash() is False and runner.state.reason == "company_mismatch"
    elif way == "restart":
        runner.state.docs[0].status = K.ENTERING
        desk.stage = lambda: "main"
        runner.recover_orphan()
        assert (runner.state.docs[0].status, runner.state.docs[0].recheck) == (K.WAITING, True)
    else:
        runner.close_express()
    assert acts == [] and all(closed) and not runner.state.held and runner.engine.given_up
    if way in ("masters", "idle"):   # 再录：另起一个，不用归了人的那个
        assert books.enter(books.a, "R3", 3, total=9, key="again")["status"] == "saved" and len(books.runners) == 2


def test_the_session_tells_before_closing_that_a_person_took_it_over(claimed):
    one, desk, gone = session("ACME (P:\\69EXP\\TEST) by BIT", TEST2)
    one._claim(7)
    one.attached = one.opened_by_us = True
    assert one.taken_over() and one.hands_off and gone == [7]
    one.close()
    assert "close_express" not in desk.acts
    for line in ("ACME (P:\\69EXP\\TEST2) by BIT", "busy"):   # 还是这本、或看不出：照原来的收
        one, desk, gone = session(line, TEST2)
        one._claim(7)
        assert not one.taken_over() and not one.hands_off and gone == []
        one.release()


def test_the_real_check_tells_the_engine_to_keep_its_hands_off(claimed):
    """会话抛出的停下要带着「归人了」：引擎只认这个标记。"""
    for check in ("still_here", "confirm_company"):
        one, _desk, _gone = session("ACME (P:\\69EXP\\TEST) by BIT", TEST2)
        one._claim(7)
        one.attached = True
        with pytest.raises(NeedHuman) as stopped:
            getattr(one, check)()
        assert stopped.value.hands_off
        one.release()


def test_a_number_that_comes_late_does_not_make_one_book_two():
    seen = iter(["", "", "17", "17"])
    assert not another_book(r"\\nas\a\TEST", r"P:\69EXP\TEST", share=lambda _p: "", uid=lambda _p: next(seen))
    assert same_book(r"P:\\69EXP\TEST", r"P:\69EXP\TEST\\", share=lambda _p: "", uid=lambda _p: "")
    assert not same_book(r"\\nas\TEST", r"\nas\TEST", share=lambda _p: "", uid=lambda _p: "")


def test_whatever_step_finds_the_other_company_says_so_and_holds_nothing(books):
    """补付款方式那条路上才看出换了公司：原因是「公司与任务不符」，不是「认不出的画面」，也不算留着等人。"""
    books.enter(books.a, "R1", 1, total=9)
    runner = books.host.runners["task-1"]

    def run(draft, **_more):
        runner.engine.begin(draft)
        runner.engine.given_up = runner.session.hands_off = True
        return {**runner.engine.rec, "outcome": "need_human", "reason": "unknown_screen", "held": True, "recheck": True}

    runner.engine.run = run
    out = books.enter(books.a, "R2", 2, total=9)
    assert (out["status"], out["reason"]) == ("human", "company_mismatch") and "held" not in out["meta"] and "task-1" not in books.host.runners
    assert BatchStore(books.root / "op" / "batches").load("task-1").doc("R2").recheck


@pytest.mark.parametrize("deferred", [False, True])
def test_an_express_cc_itself_opened_in_the_wrong_book_is_still_closed(claimed, deferred):
    """审查 12-29：开的时候就进错了账套（或占用查不到、留到开了单据窗口才核出来），不是有人换的：照旧退出，不留在那里占授权名额。"""
    one, desk, gone = session("ACME (P:\\69EXP\\TEST) by BIT", TEST2)
    one._claim(7)
    one.opened_by_us, one.attached, one.company_deferred = True, deferred, deferred
    with pytest.raises(NeedHuman) as stopped:
        one.confirm_company()
    assert stopped.value.reason == "company_mismatch" and not stopped.value.hands_off and not one.taken_over()
    one._wait = lambda *_a: True
    one.close()
    assert "close_express" in desk.acts and not one.hands_off


def test_an_express_opened_again_has_to_be_checked_again(claimed):
    one, _desk, _gone = session("ACME (P:\\69EXP\\TEST) by BIT", TEST2)
    one._claim(7)
    one.attached = True
    one.release()
    one._claim(7)   # 重开的这个还没核过：开错了照旧退出
    assert not one.taken_over() and not one.hands_off


def test_a_stop_pressed_while_the_account_set_is_being_looked_for_is_kept(books, monkeypatch):
    """合成审查 12-29：领到以后先读设置、找账套（网络盘慢时要一会儿），这期间点的停止也是冲着这张来的。同一刻点的也算。"""
    books.enter(books.a, "R1", 1, total=9)
    seen, st = [], express_settings(books.b, exe=r"P:\ExpressI.exe")

    def settings(_cfg, _payload):
        books.host._stops["task-1"] = seen[0]   # 与领到同一刻
        return st

    real = worker.time.time
    monkeypatch.setattr(worker.time, "time", lambda: (seen.append(real()), seen[-1])[1] if not seen else real())
    monkeypatch.setattr(worker, "_task_settings", settings)
    monkeypatch.setattr(worker, "_yield_to_recalc", lambda *_a: None)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(host_module, "host", lambda: books.host)
    qc = Queue()
    payload = {**job("R2", 2, 9), "account_set": books.b, "payload_version": 1, "entry_mode": "operator", "direction": "purchase"}
    worker._handle_dbf_task(SimpleNamespace(ui_lang="zh"), qc, SimpleNamespace(id="t9", key="t9", payload=payload, invoice_no=""))
    assert "STOPPED" in str(qc.__dict__).upper() and books.docs(books.b) == []


@pytest.mark.parametrize("left", ["nothing", "half", "unread"])
def test_the_receipt_tells_when_the_chosen_book_may_hold_a_part_too(books, monkeypatch, left):
    """B 里确定有，要写的 A 里也留着半张或读不准：两样都说，站点不能写「所选账套中没有此单」。A 里什么都没有的只说在 B。"""
    books.enter(books.a, "R0", 1, total=9)

    def stopped(_draft, **_more):
        raise Stopped()

    books.host.runners["task-1"].engine.run = stopped
    assert books.enter(books.a, "R1", 2, total=9)["status"] != "saved"
    saved = books.enter(books.b, "R1", 2, key="k2", total=9)
    if left == "half":
        head = {**books.sim(books.a).book["APTRN"][0], "_row": 1, "DOCNUM": "RR0000002", "REFNUM": "R1", "NETAMT": 0.0, "VATAMT": 0.0}
        books.sim(books.a).book["APTRN"].append(head)
    elif left == "unread":
        real = books.book

        def book(path):
            found = real(path)
            if str(path) == books.a:
                found.rows_since = lambda *_a, **_k: (_ for _ in ()).throw(OSError("busy"))
            return found

        monkeypatch.setattr(book_module, "DbfBook", book)
    out = books.enter(books.a, "R1", 2, key="k3", total=9)
    assert out["reason"] == "company_mismatch" and out["meta"]["written_in"] == {"account_dir": books.b, "docnum": saved["docnum"]}
    assert (out["meta"].get(K.MAYBE_WRITTEN) is True) is (left != "nothing")
