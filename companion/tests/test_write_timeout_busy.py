# -*- coding: utf-8 -*-
"""账套被占着时一直等、值一再对不上才转人工，长写入时看门狗不误判（12-03 NLT 分支一，12-04 并入照写，12-24 改等法）。

NLT 现场：一笔写 331 秒，看门狗 180 秒判卡死、反复重启取任务线程；Express 占着账套时等账套不烧重试次数，永远不成功也不转人工。
照写之后只有表被独占（Express 重算 / 期末 / 重建索引，``shared_write.commit`` 写前探到）才等账套。12-04 起同一张单连续第 20 次转人工；
12-24（M24）起被占着就一直等、不计次数，只有比对后改一再撞上仍是 20 次。分支一另一半「重建索引超时不当占用」随照写删掉
（不再重建索引）。
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from companion import account_lock, dbf_writer as W, gui_tray_workers, worker
import party_present
from test_dbf_writer import _payload, datat  # noqa: F401  合成账套夹具与载荷
from test_express_open_no_touch import _Queue, _held_by_express


# ---------------- 等账套 ----------------


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    for name in ("_busy_waits", "_held_waits", "_held_tables"):
        monkeypatch.setattr(worker, name, {})


def _run(monkeypatch, account_dir, task_id):
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir=str(account_dir), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    cfg = SimpleNamespace(default_depcod="", ui_lang="en")
    task = SimpleNamespace(id=task_id, payload=_payload(), invoice_no="INV-9001", attended=False)
    party_present.ensure(account_dir, task.payload)
    return worker._handle_dbf_task(cfg, queue, task), queue.acks


WAITING = {"ok": False, "error_code": W.ERR_WAITING_LOCK, "outcome": "waiting_lock"}


def test_a_book_held_for_long_is_waited_for_and_written_once_it_is_free(datat, monkeypatch):
    """月底重算占着账套几十分钟：一直等、不转人工；等着时不整张重新计划，活动日志只记一次；放开就写。"""
    planned, noted = [], []
    real = W.write_purchase
    monkeypatch.setattr(W, "write_purchase", lambda *a, **k: planned.append(1) or real(*a, **k))
    monkeypatch.setattr(worker, "activity", lambda key, **_k: noted.append(key))
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("APTRN"), raising=False)
    for _ in range(worker.BUSY_MAX_WAITS * 3):
        assert _run(monkeypatch, datat, "CWP-BUSY-1") == ("waiting_lock", [WAITING])
    assert planned == [1] and noted == ["log_doc_failed"]

    monkeypatch.setattr(account_lock, "_shared_error", lambda path: 0, raising=False)
    outcome, acks = _run(monkeypatch, datat, "CWP-BUSY-1")
    assert outcome is None and acks[-1]["ok"] is True
    assert "CWP-BUSY-1" not in worker._held_waits and worker._held_tables == {}


@pytest.mark.parametrize("answer", [
    PermissionError(13, "Permission denied"),
    W.DbfWriteResult(False, error_code=W.ERR_WRITE, error="[Errno 13] Permission denied"),
    W.DbfWriteResult(False, error_code="ACCOUNT_NOT_POSTABLE", error="cash account '11-01' is not a postable account"),
], ids=["raised", "write_error", "wrong_conclusion"])
def test_a_failure_while_the_book_is_held_is_a_wait_not_a_failure(datat, monkeypatch, answer):
    """独占打开时连读都不让：读不了表出的错、得出的「不能记账」都不算这张单的失败。没被占着时照旧。"""
    def write(*_a, **_k):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(W, "write_purchase", write)
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("STCRD", "ISVAT"), raising=False)
    assert _run(monkeypatch, datat, "CWP-READ-1") == ("waiting_lock", [WAITING])

    monkeypatch.setattr(account_lock, "_shared_error", lambda path: 0, raising=False)
    if isinstance(answer, Exception):
        with pytest.raises(PermissionError):
            _run(monkeypatch, datat, "CWP-READ-1")
    else:
        _outcome, acks = _run(monkeypatch, datat, "CWP-READ-1")
        assert acks[-1]["error_code"] == answer.error_code


def test_a_document_not_fully_undone_goes_to_a_person_even_while_the_book_is_held(datat, monkeypatch):
    monkeypatch.setattr(W, "write_purchase", lambda *a, **k: W.DbfWriteResult(
        False, error_code=W.ERR_UNDO_INCOMPLETE, error="index busy APTRN, undo failed"))
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("APTRN"), raising=False)
    outcome, acks = _run(monkeypatch, datat, "CWP-HALF-1")
    assert outcome == "needs_review" and acks[-1]["error_code"] == W.ERR_UNDO_INCOMPLETE


def _conflict(monkeypatch, text):
    monkeypatch.setattr(W, "write_purchase", lambda *a, **k: W.DbfWriteResult(
        False, error_code=W.ERR_WAITING_LOCK, error=text))
    monkeypatch.setattr(worker, "_quick_retry", lambda write_once, _task: (write_once(), []))


def test_a_table_this_document_does_not_use_has_nothing_to_do_with_it(datat, monkeypatch):
    """别的表（银行流水）被独占着：采购单自己的失败照实报，不说成在等账套。"""
    monkeypatch.setattr(W, "write_purchase", lambda *a, **k: W.DbfWriteResult(False, error_code="FIELD_TOO_LONG", error="x"))
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("BKTRN"), raising=False)
    _outcome, acks = _run(monkeypatch, datat, "CWP-OTHER-1")
    assert acks[-1]["error_code"] == "FIELD_TOO_LONG" and worker._held_tables == {}


@pytest.mark.parametrize("table", sorted({name for names in worker.DOC_TABLES.values() for name in names}))
def test_the_tables_watched_are_real_express_tables(table):
    from companion.table_specs import TABLE_SPECS

    assert table in {*TABLE_SPECS, "ISINFO", "GLBAL"}


@pytest.mark.parametrize("text", ["row busy ARMAS:12", "ISRUN:7:DOCNUM"])
def test_a_row_kept_open_or_a_value_that_never_matches_goes_to_a_person_with_the_reason(datat, monkeypatch, text):
    """表没被独占、只是一行被人开着不放或比对后改一再对不上：第 20 次转人工，不挡住这本账套后面别家的单。每张各数各的。"""
    _conflict(monkeypatch, text)
    outcomes = [_run(monkeypatch, datat, "CWP-VALUE-1") for _ in range(worker.BUSY_MAX_WAITS - 1)]
    assert all(found == ("waiting_lock", [WAITING]) for found in outcomes)
    assert _run(monkeypatch, datat, "CWP-VALUE-2")[0] == "waiting_lock"
    outcome, acks = _run(monkeypatch, datat, "CWP-VALUE-1")
    assert outcome == "needs_review"
    assert acks == [{"ok": False, "error_code": worker.ERR_BUSY_TOO_LONG, "outcome": "needs_review"}]
    assert "CWP-VALUE-1" not in worker._busy_waits   # 转了人工：之后再推是新的一轮


def test_old_waits_are_forgotten():
    assert worker._note_busy("T1", now=0.0) == 1
    assert worker._note_busy("T1", now=10.0) == 2
    assert worker._note_busy("T1", now=10.0 + worker.BUSY_FORGET_SECONDS + 1) == 1


# ---------------- 长写入时看门狗不误判 ----------------


class _Live:
    def __init__(self):
        self.ticks = 0

    def tick(self):
        self.ticks += 1


def _worker_with_live():
    poll = gui_tray_workers.PollWorker.__new__(gui_tray_workers.PollWorker)
    poll._live = _Live()
    return poll


def _fast_beat(monkeypatch):
    """旁路每 5 毫秒盖一次（真机每秒一次），测试不用等。"""
    monkeypatch.setattr(gui_tray_workers.threading.Event, "wait",
                        lambda self, timeout=None: (time.sleep(0.005), self.is_set())[1])


def test_a_direct_write_keeps_the_liveness_stamp_fresh(monkeypatch):
    _fast_beat(monkeypatch)
    poll = _worker_with_live()

    def write():
        deadline = time.monotonic() + 2
        while poll._live.ticks < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
        return "done"

    assert poll._beating(write, limit=60) == "done"
    assert poll._live.ticks >= 3


def test_the_stamp_stops_after_the_limit_so_a_real_hang_is_still_seen(monkeypatch):
    _fast_beat(monkeypatch)
    calls = []
    # 第一次读钟定上限（0 + 10 秒），之后每次读都已是 100 秒：写入卡住、早已超过上限
    monkeypatch.setattr(gui_tray_workers.time, "monotonic", lambda: 0.0 if not calls.append(1) and len(calls) == 1 else 100.0)
    poll = _worker_with_live()
    seen = []

    def write():
        time.sleep(0.05)
        seen.append(poll._live.ticks)
        return "done"

    assert poll._beating(write, limit=10) == "done"
    assert seen == [0]


def test_direct_writes_are_handled_with_the_beat(monkeypatch):
    poll = _worker_with_live()
    poll._stop = False
    poll._batch_stats = {}
    used = []
    monkeypatch.setattr(poll, "_beating", lambda run, limit=None, name="", progress=True: used.append(limit)
                        or used.append(progress) or run(), raising=False)
    cfg = SimpleNamespace(profile_id="P1")
    task = SimpleNamespace(id="T1", payload={"direction": "receipt"}, invoice_no="RE1")
    poll.handle_task(cfg, None, task, "en", write=lambda *a, **k: None)
    # 直写按时限报活、不看代录进展（12-05 变基合并：代录按进展，直写 progress=False）
    assert used == [gui_tray_workers.DIRECT_WRITE_BEAT_SECONDS, False]
