# -*- coding: utf-8 -*-
"""同一个推送任务重发不写第二张;会计再推(新任务)照写 —— 不查重(用户 2026-09-30、2026-10-08)。"""

import multiprocessing
import threading
import time
from types import SimpleNamespace

from companion import task_journal, worker


class _Queue:
    def __init__(self):
        self.acks = []

    def ack_success(self, task_id, extracted_invoice_no=None, line_modes=None, meta=None):
        self.acks.append(("success", task_id, extracted_invoice_no, meta))
        return True

    def ack_failure(self, task_id, error, error_code=None, outcome=None, meta=None):
        self.acks.append(("failed", task_id, error_code, meta))
        return True


def _run(monkeypatch, task_id, writes):
    from companion import dbf_writer
    from companion.write_result import DbfWriteResult

    def write_purchase(payload, account_dir, **kwargs):
        writes.append(task_id)
        return DbfWriteResult(True, docnum=f"RR-{len(writes)}")

    monkeypatch.setattr(dbf_writer, "write_purchase", write_purchase)
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: SimpleNamespace(
        account_dir="C:/acct", account_set="A", account_company="", has_selection=lambda: True))
    queue = _Queue()
    cfg = SimpleNamespace(default_depcod="", ui_lang="en")
    worker._handle_dbf_task(cfg, queue, SimpleNamespace(id=task_id, payload={"direction": "purchase", "account_set": "A"}, invoice_no="X"))
    return queue.acks[-1] if queue.acks else None


def test_redelivered_task_is_not_written_twice(monkeypatch):
    writes = []
    first = _run(monkeypatch, "CWP-1", writes)
    again = _run(monkeypatch, "CWP-1", writes)
    assert writes == ["CWP-1"]
    assert first[0] == again[0] == "success" and again[2] == first[2] == "RR-1"
    assert again[3]["written"] is False and again[3]["duplicate_skipped"] is True


def test_a_new_push_of_the_same_invoice_is_written(monkeypatch):
    writes = []
    _run(monkeypatch, "CWP-1", writes)
    second = _run(monkeypatch, "CWP-2", writes)
    assert writes == ["CWP-1", "CWP-2"] and second[2] == "RR-2"


def test_journal_keeps_only_the_latest(tmp_path, monkeypatch):
    monkeypatch.setattr(task_journal, "KEEP", 3)
    for n in range(5):
        task_journal.remember(f"T{n}", {"docnum": str(n)})
    assert task_journal.written("T0") is None and task_journal.written("T4")["docnum"] == "4"


def test_unreadable_journal_means_write_as_usual(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert task_journal.written("T1", path) is None


def test_two_ccs_handed_the_same_task_at_once_write_it_once(monkeypatch, tmp_path):
    """两份 CC（同一账号两个会话）同时领到同一件，都在写之前查过「没写过」：后拿到账套锁的那份不写第二张（12-22）。"""
    from companion import account_write_lock, dbf_writer
    from companion.write_result import DbfWriteResult

    monkeypatch.setattr(account_write_lock, "WAIT_SECONDS", 20.0)   # conftest 关成 0：这里要让后一份等到锁
    monkeypatch.setattr(account_write_lock, "RETRY_SECONDS", (0.01, 0.05))
    writes, both_checked = [], threading.Barrier(2, timeout=10)

    def write_purchase(payload, account_dir, **kwargs):
        writes.append(1)
        time.sleep(0.2)
        return DbfWriteResult(True, docnum=f"RR-{len(writes)}")

    def settings(cfg, payload):   # 查完「写过没有」之后、拿锁之前：等另一份也走到这里
        both_checked.wait()
        return SimpleNamespace(account_dir=str(tmp_path), account_set="A", account_company="", has_selection=lambda: True)

    monkeypatch.setattr(dbf_writer, "write_purchase", write_purchase)
    monkeypatch.setattr(worker, "_task_settings", settings)
    queues = [_Queue(), _Queue()]
    task = SimpleNamespace(id="CWP-9", payload={"direction": "purchase", "account_set": "A"}, invoice_no="X")
    threads = [threading.Thread(target=worker._handle_dbf_task, args=(SimpleNamespace(default_depcod="", ui_lang="en"), q, task))
               for q in queues]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    acks = [q.acks[-1] for q in queues]
    assert len(writes) == 1
    assert [a[0] for a in acks] == ["success", "success"]
    assert {a[2] for a in acks} == {"RR-1"}
    assert sorted(bool(a[3].get("duplicate_skipped")) for a in acks) == [False, True]


def test_a_cc_killed_right_after_its_write_leaves_the_next_one_nothing_to_write(monkeypatch, tmp_path):
    """第一份 CC 写成、写入层当场记下（``shared_write.for_task``）之后被杀；第二份之前已查过「没写过」，拿到锁再查到这一条，照它的
    单号回报、不写第二张。"""
    from companion import dbf_writer, shared_write
    from companion.write_result import DbfWriteResult

    class Killed(BaseException):
        pass

    task = SimpleNamespace(id="CWP-7", payload={"direction": "purchase", "account_set": "A"}, invoice_no="X")
    cfg, writes = SimpleNamespace(default_depcod="", ui_lang="en"), []

    def write_purchase(payload, account_dir, **kwargs):
        writes.append(1)
        shared_write._remember_task({"key": shared_write._task.get(), "receipt": {"docnum": "RR-7", "line_modes": None, "meta": {}}}, "t")
        raise Killed if len(writes) == 1 else AssertionError("written twice")

    def settings(cfg, payload):   # 第二份：查完「没写过」、拿锁之前，第一份写成并被杀
        if not writes:
            monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: place)
            try:
                worker._handle_dbf_task(cfg, _Queue(), task)
            except Killed:
                pass
        return place

    place = SimpleNamespace(account_dir=str(tmp_path), account_set="A", account_company="", has_selection=lambda: True)
    monkeypatch.setattr(dbf_writer, "write_purchase", write_purchase)
    monkeypatch.setattr(worker, "_task_settings", settings)
    queue = _Queue()
    worker._handle_dbf_task(cfg, queue, task)
    assert writes == [1] and queue.acks[-1][0] == "success" and queue.acks[-1][2] == "RR-7"


def _shut(monkeypatch, path, times):
    """登记文件被别的程序占着：前 ``times`` 次打开被拒（Windows 上另一份 CC 正在覆盖它的那一刻）。"""
    from pathlib import Path

    real, left = Path.read_bytes, [times]

    def read_bytes(self):
        if self == path and left[0] > 0:
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(self)

    monkeypatch.setattr(task_journal, "TRY_SECONDS", 0.001)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return left


def test_a_journal_in_use_for_a_moment_is_read_again(monkeypatch, tmp_path):
    path = tmp_path / "written_tasks.json"
    task_journal.remember("T1", {"docnum": "RR-1"}, path)
    _shut(monkeypatch, path, 3)
    assert task_journal.written("T1", path, strict=True)["docnum"] == "RR-1"


def test_a_journal_that_stays_unreadable_is_never_taken_as_not_written(monkeypatch, tmp_path):
    """文件在、一直读不出：持着账套锁的那次查不当成没写过——不写、不回执：回「等账套」会放开给别的电脑（没有这份登记）再写一张；
    不回执时服务端只重发给这台、满 3 次转人工结果不明（`cc_desktop.jobs._redeliver`、Cowork `transport._redeliver`）。"""
    import pytest

    path = task_journal.FILE
    task_journal.remember("CWP-1", {"docnum": "RR-1"})
    left = _shut(monkeypatch, path, 10 ** 6)
    assert task_journal.written("CWP-1") is None
    with pytest.raises(task_journal.Unreadable):
        task_journal.written("CWP-1", strict=True)
    writes = []
    monkeypatch.setattr(worker, "_task_settings", lambda cfg, payload: None)
    assert _run(monkeypatch, "CWP-1", writes) is None   # 一条回执都没有
    assert writes == []
    left[0] = 0   # 占着的程序放开了：照上次的回执回，不写第二张
    assert _run(monkeypatch, "CWP-1", writes)[:3] == ("success", "CWP-1", "RR-1")
    assert writes == []


def test_a_replace_refused_for_a_moment_is_tried_again(monkeypatch, tmp_path):
    path = tmp_path / "written_tasks.json"
    real, left = task_journal.os.replace, [3]

    def replace(source, target):
        if left[0]:
            left[0] -= 1
            raise PermissionError(13, "in use")
        return real(source, target)

    monkeypatch.setattr(task_journal, "TRY_SECONDS", 0.001)
    monkeypatch.setattr(task_journal.os, "replace", replace)
    task_journal.remember("T1", {"docnum": "RR-1"}, path)
    assert task_journal.written("T1", path)["docnum"] == "RR-1"
    assert not list(tmp_path.glob("*.part"))


def _rewrite(path, stop):
    n = 0
    while not stop.is_set():
        n += 1
        task_journal.remember(f"N{n % 50}", {"docnum": "x" * 400}, path)


def test_a_process_reading_while_another_keeps_rewriting_always_finds_the_entry(tmp_path):
    path = tmp_path / "written_tasks.json"
    task_journal.remember("KEEP", {"docnum": "RR-1"}, path)
    context = multiprocessing.get_context("spawn")
    stop = context.Event()
    other = context.Process(target=_rewrite, args=(path, stop))
    other.start()
    try:
        deadline = time.monotonic() + 30
        while len(task_journal._load(path)) < 2 and time.monotonic() < deadline:   # 等另一份真的在改了
            time.sleep(0.01)
        found = [task_journal.written("KEEP", path, strict=True) for _ in range(200)]
    finally:
        stop.set()
        other.join(60)
    assert other.exitcode == 0
    assert all(item and item["docnum"] == "RR-1" for item in found)


def _remember_many(path, prefix):
    for n in range(25):
        task_journal.remember(f"{prefix}{n}", {"docnum": str(n)}, path)


def test_two_processes_do_not_drop_each_others_entries(tmp_path):
    path = tmp_path / "written_tasks.json"
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_remember_many, args=(path, prefix)) for prefix in "AB"]
    [w.start() for w in workers]
    [w.join(60) for w in workers]
    assert [w.exitcode for w in workers] == [0, 0]
    assert all(task_journal.written(f"{prefix}{n}", path) for prefix in "AB" for n in range(25))


def test_a_temporary_file_still_held_does_not_stop_the_receipt(tmp_path, monkeypatch):
    """记不下（改名一直被拒）时连临时文件也删不掉（杀毒软件占着）：照旧只记日志，不把异常抛给正要回「写成了」的那一步。"""
    import os
    from pathlib import Path

    from companion import task_journal

    path = tmp_path / "written_tasks.json"
    monkeypatch.setattr(task_journal, "_patiently", lambda action: (_ for _ in ()).throw(PermissionError(13, "in use")))
    plain = Path.unlink

    def held(self, *a, **k):
        if self.name.endswith(".part"):
            raise PermissionError(13, "in use")
        return plain(self, *a, **k)

    monkeypatch.setattr(Path, "unlink", held)
    task_journal.remember("t1", {"docnum": "HS0000001"}, path)
    assert task_journal.written("t1", path) is None and os.path.exists(tmp_path)
