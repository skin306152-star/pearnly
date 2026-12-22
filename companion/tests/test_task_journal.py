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
    return queue.acks[-1]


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
    task = SimpleNamespace(id="CWP-9", payload={"direction": "purchase"}, invoice_no="X")
    threads = [threading.Thread(target=worker._handle_dbf_task, args=(SimpleNamespace(default_depcod="", ui_lang="en"), q, task))
               for q in queues]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    acks = [q.acks[-1] for q in queues]
    assert len(writes) == 1
    assert [a[0] for a in acks] == ["success", "success"]
    assert {a[2] for a in acks} == {"RR-1"}
    assert sorted(bool(a[3].get("duplicate_skipped")) for a in acks) == [False, True]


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
