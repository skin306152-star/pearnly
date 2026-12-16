# -*- coding: utf-8 -*-
"""Express 独占账套的等待有上限、长写入时看门狗不误判（12-03 NLT 分支一，12-04 并入照写）。

NLT 现场：一笔写 331 秒，看门狗 180 秒判卡死、反复重启取任务线程；Express 占着账套时等账套不烧重试次数，永远不成功也不转人工。
照写之后只有表被独占（Express 重算 / 期末 / 重建索引，``shared_write.commit`` 写前探到）才等账套；同一张单连续第 20 次转人工
（真机 12-04 测试机1：脚本模拟占 69EXP\\TEST，第 20 次 ``ACCOUNT_BUSY_TOO_LONG``，无 RE）。分支一另一半「重建索引超时不当占用」随照写删掉
（不再重建索引）。
"""

from __future__ import annotations

import time
from types import SimpleNamespace

from companion import account_lock, dbf_writer as W, gui_tray_workers, worker
import party_present
from test_dbf_writer import _payload, datat  # noqa: F401  合成账套夹具与载荷
from test_express_open_no_touch import _Queue, _held_by_express


# ---------------- 独占等待有上限 ----------------


def _run(monkeypatch, account_dir, task_id):
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir=str(account_dir), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    cfg = SimpleNamespace(default_depcod="", ui_lang="en")
    task = SimpleNamespace(id=task_id, payload=_payload(), invoice_no="INV-9001", attended=False)
    party_present.ensure(account_dir, task.payload)
    return worker._handle_dbf_task(cfg, queue, task), queue.acks


def test_express_kept_open_waits_then_goes_to_a_person_with_the_reason(datat, monkeypatch):
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("APTRN"), raising=False)
    outcomes = [_run(monkeypatch, datat, "CWP-BUSY-1") for _ in range(worker.BUSY_MAX_WAITS)]

    waits = outcomes[:-1]
    assert all(outcome == "waiting_lock" for outcome, _acks in waits)
    assert all(acks == [{"ok": False, "error_code": W.ERR_WAITING_LOCK, "outcome": "waiting_lock"}] for _o, acks in waits)
    last_outcome, last_acks = outcomes[-1]
    assert last_outcome == "needs_review"
    assert last_acks == [{"ok": False, "error_code": worker.ERR_BUSY_TOO_LONG, "outcome": "needs_review"}]
    assert "CWP-BUSY-1" not in worker._busy_waits   # 转了人工：之后再推是新的一轮


def test_each_task_counts_its_own_waits(datat, monkeypatch):
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("APTRN"), raising=False)
    for _ in range(worker.BUSY_MAX_WAITS - 1):
        _run(monkeypatch, datat, "CWP-BUSY-A")
    outcome, _acks = _run(monkeypatch, datat, "CWP-BUSY-B")
    assert outcome == "waiting_lock"


def test_a_written_task_forgets_its_waits(datat, monkeypatch):
    monkeypatch.setattr(account_lock, "_shared_error", _held_by_express("APTRN"), raising=False)
    _run(monkeypatch, datat, "CWP-BUSY-W")
    monkeypatch.setattr(account_lock, "_shared_error", lambda path: 0, raising=False)
    outcome, acks = _run(monkeypatch, datat, "CWP-BUSY-W")
    assert outcome is None and acks[-1]["ok"] is True
    assert "CWP-BUSY-W" not in worker._busy_waits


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
