# -*- coding: utf-8 -*-
"""云端连接的后台画面进程（cloud_link/screen.py）：托盘这边的假控件与子进程那边的真动作隔着一条真管道；控件是假的。"""
from __future__ import annotations

import threading
import time
from multiprocessing.connection import Client

import pytest

from companion.cloud_link import screen


class _Ax:
    """子进程里的控件替身。"""

    def __init__(self):
        self.props, self.subs, self.calls = {"ExtendedDisconnectReason": 5}, {}, []

    def setProperty(self, name, value):  # noqa: N802
        if name == "Bad":
            return False
        self.props[name] = value
        return True

    def querySubObject(self, name):  # noqa: N802
        return None if name == "None9" else self.subs.setdefault(name, _Ax())

    def property(self, name):
        return self.props[name]

    def call(self, name, *args):
        self.calls.append((name, *args))
        return "why" if name == "GetErrorDescription" else None


class _Process:
    pid = 7

    def __init__(self):
        self.ended = threading.Event()

    def wait(self, timeout):
        if not self.ended.wait(timeout):
            raise TimeoutError

    def kill(self):
        self.ended.set()


class _Router:
    def __init__(self):
        self.seen = []

    def __getattr__(self, name):
        return lambda *args: self.seen.append((name, *args))


@pytest.fixture
def pair():
    made, applied, router = [], [], _Router()

    def spawn(env):
        process, ax = _Process(), _Ax()
        conn = Client(env[screen.ENV_PIPE], authkey=env[screen.ENV_KEY].encode())
        child = screen.Child(conn, type("H", (), {"control": ax})(), lambda control, drive, credssp: applied.append((control, drive, credssp)))

        def run():
            wake = threading.Event()
            threading.Thread(target=child.read, args=(wake.set,), daemon=True).start()
            while not child.done:
                wake.wait(5)
                wake.clear()
                child.turn()
            conn.close()
            process.ended.set()

        made.append((child, ax, process, conn))
        threading.Thread(target=run, daemon=True).start()
        return process

    def spawned(env):   # 真的子进程在 accept 之后才连上来
        box = []
        threading.Thread(target=lambda: box.append(spawn(env)), daemon=True).start()
        process = _Process()
        process.wait = lambda timeout: box[0].wait(timeout)
        return process

    host = screen.ScreenHost(0, 1280, 800, router=router, post=lambda action: action(), spawn=spawned)
    yield host, made, applied, router
    host.close()


def _until(check):
    end = threading.Event()
    for _ in range(300):
        if check():
            return True
        end.wait(0.01)
    return check()


def test_the_control_in_the_other_process_is_used_like_a_local_one(pair):
    host, made, applied, _router = pair
    assert made == []                                       # 用到控件才拉起
    control = host.control
    assert control.setProperty("Server", "h") is True and control.setProperty("Bad", 1) is False
    sub = control.querySubObject("AdvancedSettings9")
    assert sub.setProperty("ClearTextPassword", "pw-é") is True and control.querySubObject("None9") is None
    ax = made[0][1]
    assert ax.props["Server"] == "h" and ax.subs["AdvancedSettings9"].props["ClearTextPassword"] == "pw-é" and len(made) == 1
    screen.nonscriptable(control, type("N", (), {"drive": "Z", "enable_credssp": True})())
    assert applied == [(ax, "Z", True)] and control.property("ExtendedDisconnectReason") == 5
    with pytest.raises(screen.ScreenError, match="KeyError"):
        control.property("Nope")                            # 只交回错误类型


def test_events_come_back_with_the_reason_read_on_the_spot(pair):
    host, made, _applied, router = pair
    host.control.call("Connect")
    child = made[0][0]
    child.on_login_complete()
    child.on_disconnected(3)
    assert _until(lambda: len(router.seen) == 2)
    assert router.seen == [("on_login_complete",), ("on_disconnected", 3)] and host.last == (5, "why")


def test_when_the_process_dies_it_counts_as_a_dropped_line_and_is_started_again(pair):
    host, made, _applied, router = pair
    host.control.call("Connect")
    made[0][3].close()
    assert _until(lambda: ("on_disconnected", screen.LOST) in router.seen)
    from companion.cloud_link import reasons

    assert reasons.classify_disconnect(screen.LOST, host.last[0]) is reasons.Outcome.DROPPED
    host.control.call("Connect")
    assert len(made) == 2 and made[1][1].calls == [("Connect",)]


def test_a_process_that_stopped_answering_is_ended(pair, monkeypatch):
    host, made, _applied, _router = pair
    host.control.setProperty("Server", "h")
    monkeypatch.setattr(screen, "CALL_SECONDS", 0.05)
    made[0][0].turn = lambda: None                          # 收得到、不回
    killed = []
    host._child.kill = lambda: killed.append(1)
    with pytest.raises(screen.ScreenError, match="timeout"):
        host.control.setProperty("Server", "h")
    assert killed == [1]


def test_closing_ends_the_process_and_says_nothing_more(pair):
    host, made, _applied, router = pair
    host.control.call("Connect")
    host.close()
    assert _until(lambda: made[0][2].ended.is_set()) and host.control is None and router.seen == []


def test_the_child_needs_its_address_and_key():
    assert screen.child_main({}) == 2


def test_a_process_that_ends_before_it_calls_back_is_reported_at_once():
    """子进程起来就没了（被拦、启动即崩）：不在界面线程上等满 30 秒（12-27 整批审查 C8）。"""
    child = _Process()
    threading.Timer(0.1, child.ended.set).start()
    host = screen.ScreenHost(0, 1280, 800, router=_Router(), post=lambda action: action(), spawn=lambda env: child)
    began = time.monotonic()
    with pytest.raises(screen.ScreenError, match="start"):
        host.control.setProperty("Server", "h")
    assert time.monotonic() - began < 5 and screen.START_SECONDS == 30.0
    host.close()


def test_a_process_that_only_takes_long_is_still_waited_for(monkeypatch):
    child = _Process()
    monkeypatch.setattr(screen, "START_SECONDS", 0.6)
    host = screen.ScreenHost(0, 1280, 800, router=_Router(), post=lambda action: action(), spawn=lambda env: child)
    start = time.monotonic()
    with pytest.raises(screen.ScreenError, match="start"):
        host.control.setProperty("Server", "h")
    assert time.monotonic() - start >= 0.55
    child.ended.set()
    host.close()
