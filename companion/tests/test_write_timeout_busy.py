# -*- coding: utf-8 -*-
"""重建索引超时不当占用、占用等待有上限、长写入时看门狗不误判（12-03 NLT 上线）。

NLT 现场：收款账套的 GLJNLIT 274 MB 经网络盘重建超过 90 秒 → 原来超时被归成「Express 占用」（``ACCOUNT_BUSY_LOCKED``）
→ 等账套不烧重试次数，每轮 5 分钟、永远不成功也不转人工；一笔写 331 秒，看门狗 180 秒判卡死、反复重启取任务线程。
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from companion import account_lock, cdx_reindex as C, dbf_writer as W, gui_tray_workers, worker
from test_dbf_writer import _payload, datat  # noqa: F401  合成账套夹具与载荷
from test_express_open_no_touch import _Queue, _held_by_express

_AD = Path(r"\\acc\X")


# ---------------- 超时 ≠ 占用 ----------------


def test_a_runner_timeout_is_its_own_error_not_busy(monkeypatch, tmp_path):
    runner = tmp_path / "cdx_reindex_runner.exe"
    runner.write_bytes(b"")
    monkeypatch.setattr(C, "runner_path", lambda: runner)

    def too_slow(cmd, timeout, **kw):
        raise subprocess.TimeoutExpired(cmd, timeout)

    monkeypatch.setattr(C.subprocess, "run", too_slow)
    with pytest.raises(C.CdxTimeoutError) as caught:
        C.reindex(_AD, ["GLJNLIT"])
    assert not isinstance(caught.value, C.CdxBusyError)
    assert "GLJNLIT" in str(caught.value)


def test_a_reindex_timeout_is_written_as_index_timeout_and_counts_as_a_retry(monkeypatch):
    monkeypatch.setattr(C, "runner_available", lambda: True)

    def slow(account_dir, tables):
        raise C.CdxTimeoutError("REINDEX GLJNLIT timed out after 90s")

    monkeypatch.setattr(C, "reindex", slow)
    with pytest.raises(W._WriteError) as caught:
        W._reindex(_AD, ("GLJNLIT",))
    assert W._error_code(caught.value) == W.ERR_INDEX_TIMEOUT == "INDEX_TIMEOUT"
    # 回滚了、按普通失败回报：服务端计重试次数，到次数转人工（不是 waiting_lock 的不计次数）
    assert worker._outcome_for(W.ERR_INDEX_TIMEOUT) == "rolled_back"


def test_a_lookup_timeout_after_writing_is_also_index_timeout(monkeypatch):
    monkeypatch.setattr(C, "runner_available", lambda: True)

    def slow(account_dir, header, docnum):
        raise C.CdxTimeoutError("SEEK ARTRN timed out after 90s")

    monkeypatch.setattr(C, "verify_indexed", slow)
    with pytest.raises(W._WriteError) as caught:
        W._verify_index(_AD, C.TAG_AR_DOCNUM, "RE0001")
    assert W._error_code(caught.value) == W.ERR_INDEX_TIMEOUT


def test_a_real_lock_refusal_still_waits_for_the_account_set(monkeypatch):
    monkeypatch.setattr(C, "_run", lambda *a, **k: "action=REINDEX\nerror=open error: sharing violation\n")
    with pytest.raises(C.CdxBusyError):
        C.reindex(_AD, ["ARTRN"])


# ---------------- 占用等待有上限 ----------------


@pytest.fixture
def clean_busy():
    worker._busy_waits.clear()
    yield
    worker._busy_waits.clear()


def _run(monkeypatch, account_dir, task_id):
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir=str(account_dir), account_set="DATAT", account_company="", has_selection=lambda: True))
    queue = _Queue()
    cfg = SimpleNamespace(default_depcod="", ui_lang="en")
    task = SimpleNamespace(id=task_id, payload=_payload(), invoice_no="INV-9001", attended=False)
    return worker._handle_dbf_task(cfg, queue, task), queue.acks


def test_express_kept_open_waits_then_goes_to_a_person_with_the_reason(datat, monkeypatch, clean_busy):
    monkeypatch.setattr(account_lock, "_exclusive_error", _held_by_express("ISRUN"), raising=False)
    outcomes = [_run(monkeypatch, datat, "CWP-BUSY-1") for _ in range(worker.BUSY_MAX_WAITS)]

    waits = outcomes[:-1]
    assert all(outcome == "waiting_lock" for outcome, _acks in waits)
    assert all(acks == [{"ok": False, "error_code": W.ERR_WAITING_LOCK, "outcome": "waiting_lock"}] for _o, acks in waits)
    last_outcome, last_acks = outcomes[-1]
    assert last_outcome == "needs_review"
    assert last_acks == [{"ok": False, "error_code": worker.ERR_BUSY_TOO_LONG, "outcome": "needs_review"}]
    assert "CWP-BUSY-1" not in worker._busy_waits   # 转了人工：之后再推是新的一轮


def test_each_task_counts_its_own_waits(datat, monkeypatch, clean_busy):
    monkeypatch.setattr(account_lock, "_exclusive_error", _held_by_express("ISRUN"), raising=False)
    for _ in range(worker.BUSY_MAX_WAITS - 1):
        _run(monkeypatch, datat, "CWP-BUSY-A")
    outcome, _acks = _run(monkeypatch, datat, "CWP-BUSY-B")
    assert outcome == "waiting_lock"


def test_a_written_task_forgets_its_waits(datat, monkeypatch, clean_busy):
    monkeypatch.setattr(account_lock, "_exclusive_error", _held_by_express("ISRUN"), raising=False)
    _run(monkeypatch, datat, "CWP-BUSY-W")
    monkeypatch.setattr(account_lock, "_exclusive_error", lambda path: 0, raising=False)
    outcome, acks = _run(monkeypatch, datat, "CWP-BUSY-W")
    assert outcome is None and acks[-1]["ok"] is True
    assert "CWP-BUSY-W" not in worker._busy_waits


def test_old_waits_are_forgotten():
    worker._busy_waits.clear()
    try:
        assert worker._note_busy("T1", now=0.0) == 1
        assert worker._note_busy("T1", now=10.0) == 2
        assert worker._note_busy("T1", now=10.0 + worker.BUSY_FORGET_SECONDS + 1) == 1
    finally:
        worker._busy_waits.clear()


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
    monkeypatch.setattr(poll, "_beating", lambda run, limit=None: used.append(limit) or run(), raising=False)
    cfg = SimpleNamespace(profile_id="P1")
    task = SimpleNamespace(id="T1", payload={"direction": "receipt"}, invoice_no="RE1")
    poll.handle_task(cfg, None, task, None, "en", write=lambda *a, **k: None)
    assert used == [gui_tray_workers.DIRECT_WRITE_BEAT_SECONDS]
