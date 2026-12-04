"""启动恢复（code review 1204 第 1 条）：撤销日志恢复与补齐续排在一个函数里，正式入口开头调；各自出错不影响启动。"""
from __future__ import annotations

import pytest

from companion import cdx_reindex, express_repair, shared_write, worker


@pytest.fixture
def fresh(monkeypatch):
    monkeypatch.setattr(worker, "_startup_done", False)
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: True)


def test_startup_recovery_undoes_leftovers_then_resumes_repairs_once(fresh, monkeypatch):
    calls = []
    monkeypatch.setattr(shared_write, "recover_leftovers", lambda: calls.append("leftovers") or [])
    monkeypatch.setattr(express_repair, "resume", lambda: calls.append("resume") or [])
    worker.startup_recovery()
    worker.startup_recovery()   # 第二个入口 / 第二次：不再做
    assert calls == ["leftovers", "resume"]


def test_a_failing_step_does_not_stop_the_other_or_the_start(fresh, monkeypatch):
    calls = []

    def boom():
        raise RuntimeError("disk")

    monkeypatch.setattr(shared_write, "recover_leftovers", boom)
    monkeypatch.setattr(express_repair, "resume", lambda: calls.append("resume") or [])
    worker.startup_recovery()
    assert calls == ["resume"]


def test_without_the_runner_nothing_is_done(monkeypatch):
    monkeypatch.setattr(worker, "_startup_done", False)
    monkeypatch.setattr(cdx_reindex, "runner_available", lambda: False)
    calls = []
    monkeypatch.setattr(shared_write, "recover_leftovers", lambda: calls.append("leftovers"))
    monkeypatch.setattr(express_repair, "resume", lambda: calls.append("resume"))
    worker.startup_recovery()
    assert calls == []


def test_a_leftover_whose_runner_is_still_running_is_left_alone(monkeypatch, tmp_path):
    """CC 被杀后 runner 子进程还在跑：目录里记的进程号还活着就不撤，留到下次启动。"""
    import os
    import threading

    monkeypatch.setattr(shared_write.tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(shared_write, "_recovered", threading.Lock())
    left = tmp_path / "pearnly-apply-1"
    left.mkdir()
    (left / "plan.txt").write_text("A|ARTRN|\n")
    (left / "undo.txt").write_text("A|ARTRN|3|1\n")
    (left / shared_write.ACCOUNT_FILE).write_text(str(tmp_path))
    (left / shared_write.RUNNER_PID_FILE).write_text(str(os.getpid()))   # 这个进程当然还活着
    calls = []
    monkeypatch.setattr(shared_write, "_undo_with_runner", lambda *a: calls.append(a) or True)
    if os.name == "nt":   # Windows 上按名字认：本进程不是 runner
        monkeypatch.setattr(shared_write, "_runner_alive", lambda folder: True)
    assert shared_write.recover_leftovers(min_age=0) == [] and calls == [] and left.exists()

    (left / shared_write.RUNNER_PID_FILE).write_text("999999999")   # 不在了：照撤
    monkeypatch.setattr(shared_write, "_recovered", threading.Lock())
    monkeypatch.setattr(shared_write, "_runner_alive", lambda folder: False)
    monkeypatch.setattr(shared_write, "_rows_moved", lambda *a: None)   # 行核对另有单测
    assert len(shared_write.recover_leftovers(min_age=0)) == 1 and len(calls) == 1
