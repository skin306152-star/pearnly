# -*- coding: utf-8 -*-
"""CC 与会计共用一个云端账号、在同一台电脑上（用户 12-26）：会计用服务商的登录程序登进云端时 CC 让开、不把她挤下线，她关了 CC 自己
连回去；让开时中转留着，云端 CC 经她那条连接照样领单（11-30 真机：被挤后领单没断）。别的电脑上的人挤的，照旧停住等人点。"""
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys

import pytest

from companion.cloud_link import local_use
from companion.cloud_link import tunnel_protocol as protocol
from companion.cloud_link.reasons import Outcome
from companion.cloud_link.session import Snapshot, State
from test_cloud_host import CORE_TOKEN, HOST, _drop_request, _host, _saved, vault  # noqa: F401 - vault 是夹具
from test_cloud_remember import _auto_bridge, _connect, _store

PORT = 3390


def _row(state, address, port, pid):
    return struct.pack("<IIIIII", state, 0, 0, struct.unpack("<I", socket.inet_aton(address))[0], socket.htons(port), pid)


def test_only_another_program_connected_to_that_very_host_counts():
    ours, theirs = os.getpid(), os.getpid() + 1
    cases = [((5, "198.51.100.7", PORT, theirs), True), ((5, "198.51.100.7", PORT, ours), False),
             ((5, "198.51.100.8", PORT, theirs), False), ((5, "198.51.100.7", 443, theirs), False),
             ((8, "198.51.100.7", PORT, theirs), False)]   # 8 = 对方已关，还没收尾
    for row, wanted in cases:
        table = lambda row=row: local_use.parse(struct.pack("<I", 2) + _row(5, "203.0.113.1", 80, 4) + _row(*row))  # noqa: E731
        assert local_use.in_use("198.51.100.7", PORT, table=table) is wanted, row


def test_the_connection_cc_itself_keeps_in_its_background_process_is_not_somebody_else():
    """整批审查 C5（12-27）：CC 自己的 RemoteApp 连接在后台画面子进程里，进程号不是本进程；换到兜底会话那一下它还没退干净，
    不能被当成「会计在本机连着」（那会接着走到「接走了会计」、认定共用）。"""
    from companion.cloud_link import host as host_module, screen

    child = os.getpid() + 7
    table = lambda: [(5, "198.51.100.7", PORT, child)]  # noqa: E731
    assert local_use.in_use("198.51.100.7", PORT, table=table, resolve=lambda _h: {"198.51.100.7"}) is True
    assert local_use.in_use("198.51.100.7", PORT, table=table, resolve=lambda _h: {"198.51.100.7"}, pids=[child]) is False

    class Running:
        pid = child

        def __init__(self):
            self.over = False

        def wait(self, timeout):
            if not self.over:
                raise TimeoutError

    running = Running()
    screen.note_child(running)
    try:
        assert child in screen.own_pids()
        seen = {}
        real = local_use.in_use
        local_use.in_use = lambda host, port, **kw: seen.update(kw) or False
        try:
            host_module._in_use_here("198.51.100.7", PORT)
        finally:
            local_use.in_use = real
        assert child in set(seen.get("pids") or ())
        running.over = True                                  # 退干净以后不再排除（进程号会被别的程序用到）
        assert child not in screen.own_pids()
        ended = Running()
        screen.note_child(ended)
        ended.over = True
        screen._end(ended)                                   # 收尾线程等到它退了：当场忘掉，不握着它的句柄等下一次连接
        assert ended.pid not in screen._CHILDREN
    finally:
        screen._CHILDREN.clear()


def test_when_the_table_cannot_be_read_nothing_counts():
    def refused():
        raise OSError("no")

    assert local_use.in_use("198.51.100.7", PORT, table=refused) is False


@pytest.mark.skipif(sys.platform != "win32", reason="reads the real connection table")
def test_a_connection_of_another_process_is_seen_on_windows():
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert local_use.in_use("127.0.0.1", port) is False
        code = f"import socket,sys; s=socket.create_connection(('127.0.0.1',{port})); print('up',flush=True); sys.stdin.read()"
        child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            assert child.stdout.readline().strip() == b"up"
            assert local_use.in_use("127.0.0.1", port) is True
        finally:
            child.communicate(b"")


def test_standing_aside_closes_the_window_and_still_answers_the_cloud_cc(tmp_path):
    _saved(tmp_path).set_token(HOST, "erp.pearnly.com", "https://erp.pearnly.com", CORE_TOKEN)
    host, _drives, windows, events, site = _host(tmp_path)
    now = [1000.0]
    host._clock = lambda: now[0]
    host.start()
    session = protocol.decode_session(host.ctl_file.read_bytes())
    close = windows[0].close
    windows[0].close = lambda: (close(), windows[0].on_closed())   # 真窗口关掉时会报一声：不能当成人关了窗、把中转也停掉
    host.stand_aside()
    try:
        assert "close" in events and host.running and host.session is None
        assert host.unanswered() is True                    # 换了路，先听到一声再说还连着
        _drop_request(host, session)                        # 云端 CC 用原来的会话经会计那条连接来领单
        host.pump()
        assert len(site) == 1 and host.unanswered() is False and host.silent() is False
    finally:
        host.stop()
    assert host.running is False


def test_a_retry_after_a_dropped_line_asks_first_whether_the_accountant_is_on(tmp_path):
    _saved(tmp_path)
    _saved(tmp_path).next_session(HOST)              # 兜底的桌面会话；CC 自己的 RemoteApp 会话从不等她
    host, _drives, windows, *_ = _host(tmp_path)
    asked = []
    host._in_use = lambda name, port: asked.append((name, port)) or True
    assert host.busy_here() is True and asked == [(HOST, host._links().get(HOST).port)]

    from companion.cloud_link.window import HOLD_MS, CloudWindow

    did = []
    window = type("W", (), {"hidden": False, "hold": staticmethod(host.must_wait), "session": type("S", (), {"tick": lambda self: did.append("connect") or True})(),
                            "_timer": type("T", (), {"start": lambda self, ms: did.append(ms)})()})()
    CloudWindow._retry_due(window)
    window.hold = lambda: False
    CloudWindow._retry_due(window)
    assert did == [HOLD_MS, "connect"]


def _pushed_out(tmp_path, local):
    """连着时被挤下线；``local``：本机有没有登录程序连着（逐次）。"""
    _connect(tmp_path)
    _store(tmp_path).set_shared_session(HOST)              # 主机每人只给一个会话：换号也没用，让开（换号见 test_cloud_own_session）
    holder, later = {"store": _store(tmp_path)}, []
    bridge, made = _auto_bridge(tmp_path, holder)
    bridge._later = lambda ms, fn: fn() if ms == 0 else later.append((ms, fn))
    bridge.cloud_autoconnect()
    host = made[0]
    later.clear()
    host.aside, host.heard = False, True
    host.busy_here = lambda: local.pop(0) if local else False
    host.stand_aside = lambda: setattr(host, "aside", True)
    host.unanswered, host.silent = (lambda: not host.heard), (lambda: False)
    halted = Snapshot(State.HALTED, Outcome.REPLACED, Outcome.REPLACED, "x", 0, None)
    host.session = type("S", (), {"snapshot": lambda self: halted})()
    bridge._cloud_changed(halted)
    holder["store"] = _store(tmp_path)
    return bridge, made, host, later


def test_pushed_out_by_the_program_on_this_computer_cc_waits_and_returns_by_itself(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    bridge, made, host, later = _pushed_out(tmp_path, [True, True, False, True])   # 被挤那一刻有；看一次还有；空一下又开了
    state = lambda: json.loads(bridge.call("cloud_status", "{}"))["state"]  # noqa: E731
    assert bridge._cloud_host is host and host.running is True and host.aside is True
    assert state() == "connected"               # 云端 CC 还经她那条连接领着单
    host.heard = False
    assert state() == "replaced"                # 听不到云端：账号已在别处登录，也可以手动点
    assert _store(tmp_path).get(HOST).halted == ""
    looks = 0
    while len(made) == 1:
        ms, look = later.pop(0)
        assert ms == tomo_bridge.LOCAL_LOOK_MS and not later
        look()
        looks += 1
    assert looks == 3 + tomo_bridge.LOCAL_FREE_TIMES                      # 又开过一次就重新数，连着几次没有才连
    assert host.running is False and bridge._cloud_host is made[1] and made[1].running is True


def test_pushed_out_by_someone_on_another_computer_still_waits_for_a_person(tmp_path, vault):  # noqa: F811
    bridge, made, host, later = _pushed_out(tmp_path, [])
    assert bridge._cloud_host is None and host.running is False and later == [] and len(made) == 1
    assert _store(tmp_path).get(HOST).halted == "replaced"


def test_a_person_who_disconnects_while_cc_stands_aside_is_not_reconnected(tmp_path, vault):  # noqa: F811
    bridge, made, host, later = _pushed_out(tmp_path, [True])
    bridge._stop_cloud_host()
    while later:
        later.pop(0)[1]()
    assert len(made) == 1


def test_starting_cc_while_the_accountant_is_on_does_not_push_her_out(tmp_path, vault):  # noqa: F811
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    make, starts = bridge._cloud_host_new, []

    def busy(name, on_change):
        host = make(name, on_change)
        begin = host.start
        host.busy_here = host.must_wait = lambda: True
        host.aside = False
        host.start = lambda **kw: starts.append(kw) or begin()
        host.stand_aside = lambda: setattr(host, "aside", True)
        return host

    bridge._cloud_host_new, bridge._later = busy, lambda ms, fn: None
    assert bridge.cloud_autoconnect() is True
    assert starts == [{"connect": False}] and made[0].aside is True
