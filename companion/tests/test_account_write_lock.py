# -*- coding: utf-8 -*-
"""账套写者锁的公平（12-04 两台实测：一台连写，另一台 5 秒一试总撞不上空档、饿了 10 分钟）。"""

from __future__ import annotations

import pytest

from companion import account_write_lock as L


def test_a_busy_lock_is_retried_with_random_backoff_until_it_frees(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "WAIT_SECONDS", 30.0)
    tries, slept = [], []
    real = L._lock

    def busy_twice(fd):
        tries.append(fd)
        if len(tries) <= 2:
            raise OSError("busy")
        real(fd)

    monkeypatch.setattr(L, "_lock", busy_twice)
    monkeypatch.setattr(L.time, "sleep", slept.append)
    with L.held(str(tmp_path)):
        pass
    assert len(tries) == 3 and len(slept) == 2 and all(0.2 <= s <= 1.0 for s in slept)


def test_a_lock_still_busy_after_the_wait_reports_busy(tmp_path, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(L, "WAIT_SECONDS", 3.0)
    monkeypatch.setattr(L.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(L.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(L, "_lock", lambda fd: (_ for _ in ()).throw(OSError("busy")))
    with pytest.raises(L.Busy):
        with L.held(str(tmp_path)):
            pass
    assert 3.0 <= clock[0] < 4.1


def test_writing_the_same_book_again_right_away_first_gives_way(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "YIELD_SECONDS", (0.3, 1.5))
    slept = []
    monkeypatch.setattr(L.time, "sleep", slept.append)
    with L.held(str(tmp_path)):
        pass
    assert slept == []                       # 第一次：不让
    with L.held(str(tmp_path)):
        pass
    assert len(slept) == 1 and 0.3 <= slept[0] <= 1.5   # 刚放开又写同一份账套：先让一下
    other = tmp_path / "other"
    other.mkdir()
    with L.held(str(other)):
        pass
    assert len(slept) == 1                   # 别的账套不让


def test_recovery_at_start_does_not_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(L, "WAIT_SECONDS", 30.0)
    monkeypatch.setattr(L, "_lock", lambda fd: (_ for _ in ()).throw(OSError("busy")))
    monkeypatch.setattr(L.time, "sleep", lambda s: pytest.fail("should not wait"))
    with pytest.raises(L.Busy):
        with L.held(str(tmp_path), wait=0):
            pass
