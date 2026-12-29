# -*- coding: utf-8 -*-
"""整批停下以后（人点了停止，或登录 / 授权名额 / 公司 / 服务器 / 费用上限等整批停的原因）站点按原批次号再交来的单（2026-11-03）：

- 换了写账件号 = 人的新指令（作答、重试、整批继续）：已停的这一批重新打开，这张重录；第一张照常重开 Express、核登录与公司；
- 这张已存 → 不重录，回原单号；等人 / 跳过 → 换上新草稿重录；停下时正在录（结果不明）→ 先读账套判断存没存，存了不重录；
- 同一个写账件再派来（租约过期后派回这台）不是新指令，照上次的结果回执；
- 没交回来的单保持原状；人点停止后剩下没轮到的单照旧按停止跳过回执；
- 批次文件新加的两项（写账件号、再交来先核）旧文件没有照样读。
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict
from types import SimpleNamespace

import pytest
from _fake_express import FakeBook, FakeExpress, express_settings

from companion import worker
from companion.express_operator import contract as K
from companion.express_operator import recipe as R
from companion.express_operator.batch import BatchState, BatchStore, DocState, Runner, no_lock
from companion.express_operator.engine import Engine, NeedHuman, Stopped
from companion.express_operator.host import Host

RECIPE = R.load()


def job(doc, index, total, *, party="P001", ref=None, batch="b1"):
    return {"doctype": "RR", "docdate_be": "691020", "ref_no": ref or f"R-{doc}", "supplier": {"code": party},
            "items": [{"code": "501780", "qty": "1", "unit_price": "1.00"}], "payload_version": 16,
            "entry_mode": "operator", "operator": {"batch": {"id": batch, "index": index, "total": total, "doc": doc}}}


class Rig:
    """一台电脑：一个假 Express + 账套（跨宿主重启都在），会话能按次数登录失败，引擎能插一步。"""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.sim = FakeExpress(RECIPE.data)
        self.book = FakeBook(self.sim)
        self.opened = 0
        self.fail_open = []  # 依次弹出：这一次开 Express 遇到的整批停原因
        self.before_run = None  # (draft) -> None：引擎录这张之前做点什么（抛 Stopped 等）
        self.after_run = None  # (draft, rec) -> rec：引擎录完这张之后改结果
        self.reachable = True
        self.st = express_settings(str(tmp_path / "book"))

    def factory(self, state, store, settings, root, notify, member=None):
        rig, engine = self, Engine(self.sim, RECIPE, self.book, sleep=lambda _s: None)
        real = engine.run

        def run(draft, **more):
            if rig.before_run:
                rig.before_run(draft)
            rec = real(draft, **more)
            return rig.after_run(draft, rec) if rig.after_run else rec

        engine.run = run

        class Session:
            def ensure_open(self):
                rig.opened += 1
                if rig.fail_open:
                    raise NeedHuman(rig.fail_open.pop(0), "login window")
                rig.sim.alive = True

            def close(self):
                rig.sim.alive = False

        runner = Runner(state, store, engine, Session(), self.book, lock=no_lock, sleep=lambda _s: None, on_change=notify,
                        reachable=lambda: rig.reachable, net_wait_s=0, net_poll_s=0)
        return runner, {"desk": self.sim}

    def host(self):
        return Host(self.tmp, factory=self.factory)

    def heads(self):
        return [r["DOCNUM"] for r in self.sim.book["APTRN"] if not r.get("_del")]


def docs_of(host, batch="b1"):
    found = next(s for s in host.snapshots() if s["id"] == batch)
    return {d["doc_id"]: (d["status"], d["reason"]) for d in found["docs"]}, found


def test_after_a_login_failure_the_site_hands_the_documents_back_and_the_batch_reopens(tmp_path):
    """登录失败整批停：卡住的那张与停止跳过的那张都按原批次号重交（整批继续）→ 重新打开这一批，重开 Express、核登录，两张都录上。"""
    rig = Rig(tmp_path)
    rig.fail_open = ["login_failed"]
    host = rig.host()
    first = host.handle("w1", job("D1", 1, 2), rig.st)
    assert (first["status"], first["reason"]) == ("human", "login_failed")
    second = host.handle("w2", job("D2", 2, 2), rig.st)
    assert (second["status"], second["reason"]) == ("stopped", "stopped")       # 剩下的照旧按停止跳过
    docs, snap = docs_of(host)
    assert snap["status"] == "stopped" and docs["D2"] == ("skipped", "stopped")
    # 人在 CC 授权后点「继续」：站点新建写账件（新号）重交这两张
    again = [host.handle("w1b", job("D1", 1, 2), rig.st), host.handle("w2b", job("D2", 2, 2), rig.st)]
    assert [r["status"] for r in again] == ["saved", "saved"]
    assert rig.opened == 2                                                          # 第一张照常重开 Express、核登录
    assert rig.heads() == [r["docnum"] for r in again]
    docs, snap = docs_of(host)
    assert snap["status"] == "finished" and snap["reason"] == "" and docs["D2"] == ("saved", "")


def test_after_a_stop_the_same_job_sent_again_keeps_its_answer_and_a_new_one_enters_it(tmp_path):
    """人点了停止：剩下的按停止跳过回执；同一个写账件再派来（租约过期派回这台）照上次的结果、不录；人点重试（新写账件）才重录。
    没交回来的那张保持原状。"""
    rig = Rig(tmp_path)
    host = rig.host()
    assert host.handle("w1", job("D1", 1, 3), rig.st)["status"] == "saved"
    assert host.control("b1", "stop")
    assert host.handle("w2", job("D2", 2, 3), rig.st)["status"] == "stopped"
    assert host.handle("w3", job("D3", 3, 3), rig.st)["status"] == "stopped"
    assert host.handle("w2", job("D2", 2, 3), rig.st)["status"] == "stopped"     # 同一件再派来：不是新指令
    assert len(rig.heads()) == 1 and docs_of(host)[1]["status"] == "stopped"
    retried = host.handle("w2-retry", job("D2", 1, 1), rig.st)                     # 单张重试：站点按原批次号重交
    assert retried["status"] == "saved" and len(rig.heads()) == 2
    docs, _snap = docs_of(host)
    assert docs["D3"] == ("skipped", "stopped")                                     # 没交回来的不自动重录
    assert host.handle("w2-retry", job("D2", 1, 1), rig.st)["docnum"] == retried["docnum"]  # 同一件再派来：照上次（不重录）
    assert len(rig.heads()) == 2


def cut_network(rig, *, saved):
    """录这张时服务器断了：``saved`` = 断之前 Express 其实已存上（CC 没读到结论）；否则一行都没写。账套这时也读不了。"""
    def lost(draft, rec):
        rig.after_run, rig.reachable = None, False
        if not saved:
            rig.sim.book["APTRN"].clear()
        rig.book.rows_since = unreadable
        return {**rec, "outcome": "crash", "reason": "network_wait", "docnum": ""}

    def unreadable(*_a, **_k):
        raise OSError("network path not found")

    rig.after_run = lost


def back_online(rig):
    rig.reachable = True
    del rig.book.rows_since


def test_a_document_cut_off_by_the_network_says_it_may_be_half_way_until_the_book_is_read(tmp_path):
    """12-22：录明细时服务器断了，回执带 ``maybe_written``（站点钉回这台，不给别的电脑从头录）；网络没恢复、账套读不了，再派来还是带；
    恢复后读到已存好：回原单号，账套里只一张。"""
    rig = Rig(tmp_path)
    host = rig.host()
    cut_network(rig, saved=True)
    first = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (first["status"], first["reason"], first["meta"].get(K.MAYBE_WRITTEN)) == ("waiting", "network_down", True)
    again = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (again["status"], again["meta"].get(K.MAYBE_WRITTEN)) == ("human", True)
    back_online(rig)
    done = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (done["status"], done["docnum"]) == ("saved", rig.heads()[0]) and len(rig.heads()) == 1
    assert K.MAYBE_WRITTEN not in done["meta"]


def test_a_document_cut_off_by_the_network_that_is_not_in_the_book_is_let_go(tmp_path):
    """恢复后读过账套、确认没有：照上次的结论回、不再带「可能录到一半」（谁再录都不会多一张）；CC 中途重启过也一样先读。"""
    rig = Rig(tmp_path)
    cut_network(rig, saved=False)
    assert rig.host().handle("w1", job("D1", 1, 1), rig.st)["meta"][K.MAYBE_WRITTEN] is True
    back_online(rig)
    host = rig.host()                                                              # CC 重启：批次文件里还记着
    assert host.maybe_written(job("D1", 1, 1), "w1")
    again = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (again["status"], again["reason"]) == ("human", "network_down") and K.MAYBE_WRITTEN not in again["meta"]
    assert host.handle("w2", job("D1", 1, 1), rig.st)["status"] == "saved" and len(rig.heads()) == 1


def test_a_document_that_never_started_does_not_say_it_may_be_half_way(tmp_path):
    """登录 / 开公司时服务器连不上：还没开始录，照旧放开给别的电脑。"""
    rig = Rig(tmp_path)
    rig.fail_open = ["network_down"]
    host = rig.host()
    out = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (out["status"], out["reason"]) == ("waiting", "network_down") and K.MAYBE_WRITTEN not in out["meta"]
    assert not host.maybe_written(job("D1", 1, 1), "w1") and not rig.heads()


def test_a_half_document_whose_login_fails_after_the_network_came_back_is_read_before_it_is_let_go(tmp_path):
    """断网恢复了、重开 Express 时登录失败：还没读账套，也带；再派来读过、没有它，才照登录失败交给人（不带）。"""
    rig = Rig(tmp_path)
    host = rig.host()

    def lost(draft, rec):
        rig.after_run, rig.fail_open = None, ["login_failed"]
        rig.sim.book["APTRN"].clear()
        return {**rec, "outcome": "crash", "reason": "network_wait", "docnum": ""}

    rig.after_run = lost
    first = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (first["status"], first["reason"], first["meta"].get(K.MAYBE_WRITTEN)) == ("human", "login_failed", True)
    again = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (again["status"], again["reason"]) == ("human", "login_failed") and K.MAYBE_WRITTEN not in again["meta"]


@pytest.mark.parametrize("half", [True, False])
def test_the_write_line_says_half_way_when_it_cannot_even_reach_the_account_set(monkeypatch, half):
    """再派来时账套够不到 / 被别的电脑占着（还没交给宿主）：录到一半的带上，没录过的回执与以前一样；要人处理的原样回。"""
    from companion.express_operator import host as host_module

    monkeypatch.setattr(host_module, "host", lambda notify=None: SimpleNamespace(maybe_written=lambda payload, key: half))
    sent = []
    qc = SimpleNamespace(ack_failure=lambda task_id, error, **kw: sent.append(kw))

    def unreachable(_cfg, _payload):
        raise worker.AccountUnreachable("offline")

    monkeypatch.setattr(worker, "_task_settings", unreachable)
    monkeypatch.setattr(worker.task_journal, "written", lambda _key, **_: None)
    task = SimpleNamespace(id="t1", key="k1", payload={**job("D1", 1, 1), "account_set": "TEST"}, invoice_no="")  # 不带账套的在这之前就拒了
    assert worker._handle_dbf_task(SimpleNamespace(ui_lang="zh"), qc, task) == "waiting_lock"
    assert sent[0].get("meta") == ({"operator": {K.MAYBE_WRITTEN: True}} if half else None)
    worker._HalfwayAcks(qc, task).ack_failure("t1", "x", error_code="CHOICE", outcome="needs_review", meta={"choice": 1})
    assert sent[1]["meta"] == {"choice": 1}


def test_a_document_saved_with_a_difference_stays_with_a_person_when_the_same_job_comes_back(tmp_path):
    """存好了但读回对不上、交人核对的：回执没送到、同一件再派来，照样回「读回对不上」和单号，不改报成已写入。"""
    rig = Rig(tmp_path)
    host = rig.host()
    rig.after_run = lambda _draft, rec: {**rec, "outcome": "need_human", "reason": "readback_mismatch", "recheck": True}
    first = host.handle("w1", job("D1", 1, 1), rig.st)
    again = host.handle("w1", job("D1", 1, 1), rig.st)
    for out in (first, again):
        assert (out["status"], out["reason"], out["meta"]["docnum"]) == ("human", "readback_mismatch", rig.heads()[0])
        assert K.MAYBE_WRITTEN not in out["meta"]


def test_a_saved_document_handed_back_returns_its_number_without_entering_again(tmp_path):
    rig = Rig(tmp_path)
    host = rig.host()
    saved = host.handle("w1", job("D1", 1, 2), rig.st)
    rig.fail_open = ["license"]
    host.close_express(job("D2", 2, 2))                                            # 退出过 Express：下一张要重开
    assert host.handle("w2", job("D2", 2, 2), rig.st)["reason"] == "license"
    back = host.handle("w1b", job("D1", 1, 1), rig.st)
    assert (back["status"], back["docnum"]) == ("saved", saved["docnum"]) and rig.heads() == [saved["docnum"]]
    assert docs_of(host)[1]["status"] == "stopped"                                 # 已存的回原单号，不为它重开这一批


def test_a_document_stopped_halfway_is_checked_in_the_book_before_it_is_entered_again(tmp_path):
    """停下时正在录的那张（Express 其实已存上、CC 还没读到结论）：不当跳过重录。再派来（同一件或新指令）都先读账套，
    找到就记已存、回那张的单号，账套里只一张（12-22 前同一件照上次回「已停止」，站点会以为没录）。"""
    rig = Rig(tmp_path)
    host = rig.host()

    def stop_after_saving(draft, rec):
        rig.after_run = None
        raise Stopped()

    rig.after_run = stop_after_saving
    first = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (first["status"], first["reason"]) == ("stopped", "stopped")
    batch = BatchStore(tmp_path / "batches").load("b1")
    assert (batch.docs[0].status, batch.docs[0].recheck) == (K.SKIPPED, True)
    [written] = rig.heads()
    again = host.handle("w1", job("D1", 1, 1), rig.st)                              # 同一件再派来：如实回已写入
    assert (again["status"], again["docnum"]) == ("saved", written)
    back = host.handle("w1b", job("D1", 1, 1), rig.st)
    assert (back["status"], back["docnum"]) == ("saved", written)
    assert rig.heads() == [written]                                                # 没有录第二张
    assert {"reason": "express_restarted"} in back["meta"]["reports"]


def test_a_server_outage_before_the_document_is_started_goes_the_same_way(tmp_path):
    """开 Express 那一下服务器就连不上（A12，12-27）：先等；等满了第一次回「等」，同一件再派来回要人处理，不来回转；这张一格没录，
    服务器回来后整批继续就从头录成，只有一张。恢复得快的那种直接录成、不用人点。"""
    from companion.express_operator.engine import Crash

    rig = Rig(tmp_path)
    drops = [2]

    def factory(state, store, settings, root, notify, member=None):
        runner, parts = rig.factory(state, store, settings, root, notify, member)
        real = runner.session.ensure_open

        def ensure_open():
            if drops[0]:
                drops[0] -= 1
                raise Crash("network_wait", "Express window gone")
            return real()

        runner.session.ensure_open = ensure_open
        return runner, parts

    host = Host(tmp_path, factory=factory)
    rig.reachable = False
    first = host.handle("w1", job("D1", 1, 1), rig.st)
    assert (first["status"], first["reason"]) == ("waiting", "network_down") and rig.heads() == []
    again = host.handle("w1", job("D1", 1, 1), rig.st)
    # 不再「等」来回转：整批已停（原因「服务器无法连接」在批次上、页面出继续卡），这张还没开始，同停下的批次里别的单一样回「没写、退回」
    assert again["status"] == "stopped" and rig.heads() == []
    rig.reachable = True
    assert host.handle("w1b", job("D1", 1, 1), rig.st)["status"] == "saved" and len(rig.heads()) == 1
    drops[0] = 1                                                                   # 另一批：断一下马上恢复
    quick = Host(tmp_path / "quick", factory=factory)
    assert quick.handle("q1", job("D2", 1, 1, batch="b2"), rig.st)["status"] == "saved"


def test_a_server_outage_answers_waiting_once_then_the_same_job_is_not_looped(tmp_path):
    """服务器连不上超时（整批停）：第一次照旧回「等」（站点放回队列）；同一件再派来回要人处理（原因同整批），不再「等」来回转；
    整批继续（新写账件）后先读账套，没存上才重录一次。"""
    rig = Rig(tmp_path)
    crashed = []

    def factory(state, store, settings, root, notify, member=None):
        runner, parts = rig.factory(state, store, settings, root, notify, member)
        real = runner.engine.run

        def run(draft, **more):
            if not crashed:
                crashed.append(draft.doc_id)
                return {"outcome": "crash", "seconds": 0.0}             # -70：Express 崩、什么都没存
            return real(draft, **more)

        runner.engine.run = run
        return runner, parts

    host = Host(tmp_path, factory=factory)
    rig.reachable = False
    first = host.handle("w1", job("D1", 1, 2), rig.st)
    assert (first["status"], first["reason"]) == ("waiting", "network_down")
    again = host.handle("w1", job("D1", 1, 2), rig.st)                            # 站点按「等」放回、同一件再派来
    assert (again["status"], again["reason"]) == ("human", "network_down")
    assert host.handle("w2", job("D2", 2, 2), rig.st)["status"] == "stopped"
    rig.reachable = True
    out = [host.handle("w1b", job("D1", 1, 2), rig.st), host.handle("w2b", job("D2", 2, 2), rig.st)]
    assert [r["status"] for r in out] == ["saved", "saved"] and len(rig.heads()) == 2


def test_a_held_document_answered_after_the_batch_finished_reopens_express(tmp_path):
    """这一批录完已退出 Express，人在任务里作答交回「等人」的那张：先重开 Express、核公司再录（原来不重开，对着已退出的
    Express 录、按崩溃重开，这张记一次崩溃）。"""
    rig = Rig(tmp_path)
    host = rig.host()
    held = host.handle("w1", job("D1", 1, 1, party="NOPE"), rig.st)
    assert held["status"] == "human" and not rig.sim.alive and docs_of(host)[1]["status"] == "finished"
    opened = rig.opened
    out = host.handle("w1b", job("D1", 1, 1), rig.st)
    assert out["status"] == "saved" and rig.opened == opened + 1
    assert BatchStore(tmp_path / "batches").load("b1").docs[0].crashes == 0


def test_an_old_batch_file_without_the_new_fields_still_loads_and_continues(tmp_path):
    rig = Rig(tmp_path)
    store = BatchStore(tmp_path / "batches")
    state = BatchState("b1", "x", "TEST", rig.st.account_dir, [DocState("D1", "RR", {})], status=K.BATCH_STOPPED,
                       reason="login_failed", started=900.0)
    data = asdict(state)
    for doc in data["docs"]:
        doc.pop("task")
        doc.pop("recheck")
        doc["status"], doc["reason"] = K.SKIPPED, "stopped"
    store.root.mkdir(parents=True)
    store.path("b1").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    loaded = store.load("b1")
    assert (loaded.docs[0].task, loaded.docs[0].recheck) == ("", False)
    host = rig.host()                                                              # CC 升级后重启：续用旧批次文件
    out = host.handle("w9", job("D1", 1, 1), rig.st)
    assert out["status"] == "saved" and rig.opened == 1
    assert store.load("b1").docs[0].task == "w9"


def test_the_writing_line_passes_the_stable_job_key_not_the_delivery_number(monkeypatch, tmp_path):
    """Cowork 通道重派时投递号换新、``task_key`` 不变；ERP 通道投递号就是写账件号。宿主拿同一件每次都一样的那个。"""
    from companion.express_operator import host as host_module

    seen = []
    fake = SimpleNamespace(settle_book=lambda *_a: None, handle=lambda key, *_a, **_k: seen.append(key) or {"status": "human", "reason": "x", "meta": {}},
                           close_express=lambda _p: None)
    monkeypatch.setattr(host_module, "host", lambda notify=None: fake)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(worker, "activity", lambda *_a, **_k: None)

    class Queue:
        def ack_failure(self, *_a, **_k):
            pass

    st = express_settings(str(tmp_path), exe=r"\\s\ExpressI.exe")
    for task in (SimpleNamespace(id="delivery-2", key="record-key", payload={}, invoice_no=""),
                 SimpleNamespace(id="erp-job-1", key=None, payload={}, invoice_no="")):
        worker._handle_operator_task(SimpleNamespace(ui_lang="zh"), Queue(), task, st)
    assert seen == ["record-key", "erp-job-1"]


def test_a_document_entered_again_from_scratch_is_prechecked_and_fitted_again(tmp_path):
    """停过的单再交时先读账套；账套里没有、从头录的，照样先预检、换好单价（原来跳过，拿 4 位小数的单价录）。"""
    from companion.express_operator.draft import fit_lines
    from companion.express_operator.engine import Stopped

    rig, checked, typed = Rig(tmp_path), [], []

    def check(draft, _payload, _dir):
        checked.append(draft.doc_id)
        fit_lines(draft, 2, 1)

    def stop_once(draft):
        typed.append(draft.lines[0].unit_price)
        rig.before_run = lambda d: typed.append(d.lines[0].unit_price)
        raise Stopped()

    rig.before_run = stop_once
    host = Host(tmp_path, factory=rig.factory, precheck=check)
    payload = job("D1", 1, 1)
    payload["items"][0].update(qty="3", unit_price="3.3333", amount="10.00")
    host.handle("w1", payload, rig.st)
    assert host.handle("w2", payload, rig.st)["status"] == "saved"
    assert checked == ["D1", "D1"] and typed == ["3.34", "3.34"]


def test_a_document_already_in_the_book_is_read_back_against_the_fitted_prices_when_handed_in_again(tmp_path):
    """已经存进账套、之后才停下的单（付款页没走完、保存后出了框）再交：不从头录、不再预检，但读回要拿按账套小数位换算过的
    单价与折扣去比（上一次就是照它录进去的 3.34 加单头折扣 0.02）。以前批次里换进来的是没换算的 3.3333，真账套上读回会把这张
    对的单报成「读回不符」。"""
    from companion.express_operator.draft import fit_lines
    from companion.express_operator.engine import NeedHuman

    rig, fitted = Rig(tmp_path), []

    def stop_after_saving(_draft, _rec):
        rig.after_run = None
        raise NeedHuman("payment_left", "the payment page was not finished")

    def refit(draft, _dir):
        fitted.append(draft.doc_id)
        fit_lines(draft, 2, 1)
        return True

    rig.after_run = stop_after_saving
    host = Host(tmp_path, factory=rig.factory, precheck=lambda draft, _payload, _dir: fit_lines(draft, 2, 1) and None, refit=refit)
    payload = job("D1", 1, 1)
    payload["items"][0].update(qty="3", unit_price="3.3333", amount="10.00")
    assert host.handle("w1", payload, rig.st)["status"] == "human"
    assert len(rig.sim.book["APTRN"]) == 1 and fitted == []
    assert host.handle("w2", payload, rig.st)["status"] == "saved"
    kept = BatchStore(tmp_path / "batches").load("b1").doc("D1").draft
    assert fitted == ["D1"] and (kept["lines"][0]["unit_price"], kept["head_disc"]) == ("3.34", "0.02")
    assert len(rig.sim.book["APTRN"]) == 1                              # 没有录第二张


# ── 录到一半 CC 没了：标记要留到下一次再交（12-22，b1-catchup / cc-operator-void 读代码查出）──────────────────
class _Killed(BaseException):
    """CC 进程被杀：什么收尾都来不及做，批次文件停在「正在录」。"""


def _killed_after_saving(rig):
    """第一次：Express 已存好这张，CC 在记下结论之前没了。"""
    def die(_draft, _rec):
        raise _Killed

    rig.after_run = die
    host = rig.host()
    with pytest.raises(_Killed):
        host.handle("t1", job("d1", 1, 1), rig.st)
    rig.after_run = None
    assert len(rig.sim.book["APTRN"]) == 1
    assert BatchStore(rig.tmp / "batches").load("b1").doc("d1").status == K.ENTERING


@pytest.mark.parametrize("told", ["not_done", "cancelled"])
def test_a_document_cut_off_by_a_restart_is_checked_before_it_is_entered_again(tmp_path, told):
    """CC 重启后站点回「未完成」（或已撤回），这张从「正在录」改成等人 / 跳过；人点重试时先读账套：已经在里面就回原单号，不录第二张。"""
    rig = Rig(tmp_path)
    _killed_after_saving(rig)
    host = rig.host()
    host.settle("b1", {"d1": {"state": told, "reason": "cc_desktop.result_unknown"}})
    result = host.handle("t2", job("d1", 1, 1), rig.st)
    assert result["status"] == "saved" and result["docnum"] == rig.sim.book["APTRN"][0]["DOCNUM"]
    assert len(rig.sim.book["APTRN"]) == 1


def test_the_same_job_sent_back_to_be_checked_reads_the_book_and_never_enters_it(tmp_path):
    """站点把结果不明的同一件派回来核（停止后点继续）：在账套里 → 回原单号；不在 → 照上次的结论回，不当新指令去录。"""
    rig = Rig(tmp_path)
    _killed_after_saving(rig)
    host = rig.host()
    host.settle("b1", {"d1": {"state": "not_done", "reason": "cc_desktop.result_unknown"}})
    result = host.handle("t1", job("d1", 1, 1), rig.st)
    assert result["status"] == "saved" and result["docnum"] == rig.sim.book["APTRN"][0]["DOCNUM"]
    assert len(rig.sim.book["APTRN"]) == 1

    rig = Rig(tmp_path / "other")
    _killed_after_saving(rig)
    for table in rig.sim.book.values():
        table.clear()  # 其实没存进去
    host = rig.host()
    host.settle("b1", {"d1": {"state": "not_done", "reason": "cc_desktop.result_unknown"}})
    assert host.handle("t1", job("d1", 1, 1), rig.st)["status"] == "human" and rig.sim.book["APTRN"] == []
    assert host.handle("t2", job("d1", 1, 1), rig.st)["status"] == "saved" and len(rig.sim.book["APTRN"]) == 1


def test_an_unexpected_error_while_entering_is_checked_before_entering_again(tmp_path):
    """引擎没接住的意外（这时可能已经存好）：再交来先读账套。"""
    rig = Rig(tmp_path)

    def broken(_draft, _rec):
        raise RuntimeError("lost the window")

    rig.after_run = broken
    host = rig.host()
    host.handle("t1", job("d1", 1, 1), rig.st)
    rig.after_run = None
    assert host.handle("t2", job("d1", 1, 1), rig.st)["status"] == "saved"
    assert len(rig.sim.book["APTRN"]) == 1
