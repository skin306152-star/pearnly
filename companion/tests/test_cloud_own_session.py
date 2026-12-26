# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用）：平常连接带固定的启动程序，主机据此单独给一个会话；会计会话里被启动
文件夹拉起的那份云端 CC 不来抢。规律来自 12-26 云端主机实测（docs/work 云端第二阶段施工记录）。"""
from __future__ import annotations

import json
import sys

import pytest

from companion.cloud_link import cloud_books, cloud_side, own_session
from companion.cloud_link import tunnel_protocol as protocol
from companion.cloud_link.session import Snapshot, State
from test_cloud_host import HOST, _host, _saved, vault  # noqa: F401 - vault 是夹具
from test_cloud_remember import _auto_bridge, _connect, _store

ME, OTHER = "host\\acc-01", "host\\acc-02"
OWN, HERS = (460, own_session.PROGRAM, ME), (463, "", ME)


def test_which_session_belongs_to_cc():
    cases = [(460, [OWN, HERS], True, False),                                  # CC 自己的
             (463, [OWN, HERS], False, True),                                  # 会计的，CC 另有自己的 → 等着
             (463, [HERS], False, False),                                      # 主机不给单独的会话：照旧干活
             (463, [HERS, (470, own_session.PROGRAM, OTHER)], False, False),   # 别人账号的 CC 不算
             (463, [HERS, (464, "powershell -File x.ps1", ME)], False, False),  # 安装连接不算
             (9, [OWN], False, False)]                                         # 自己这个会话没读到：不当成要等
    for sid, rows, own, wait in cases:
        read = lambda sid=sid, rows=rows: (sid, rows)  # noqa: E731
        assert (own_session.here(read), own_session.stand_by(read)) == (own, wait), (sid, rows)


def test_when_the_sessions_cannot_be_read_the_cloud_cc_works_as_before():
    def refused():
        raise OSError("no")

    for read in (refused, lambda: None):
        assert own_session.here(read) is False and own_session.stand_by(read) is False


@pytest.mark.skipif(sys.platform != "win32", reason="reads the real sessions")
def test_the_sessions_are_read_on_windows():
    current, rows = own_session._read()
    assert isinstance(current, int) and all(len(row) == 3 for row in rows)
    assert own_session.stand_by() is False


def test_the_copy_in_the_session_of_the_accountant_leaves_the_tunnel_alone(tmp_path, monkeypatch):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    (ctl / protocol.SESSION_FILE).write_bytes(protocol.encode_session(protocol.new_session()))
    waits = []
    monkeypatch.setattr(own_session, "stand_by", lambda: len(waits) < 2)
    link = cloud_side.connect(lambda: False, find=lambda: tmp_path, sleep=waits.append)
    assert len(waits) >= 2 and link is not None             # 等的时候没拿走会话；CC 自己的会话没了才接手
    assert not (ctl / protocol.SESSION_WANTED_FILE).exists()
    (ctl / protocol.SESSION_FILE).write_bytes(protocol.encode_session(protocol.new_session()))
    monkeypatch.setattr(own_session, "stand_by", lambda: True)
    assert link.refresh() is None and (ctl / protocol.SESSION_FILE).exists()   # 干着活时 CC 自己的会话来了：新会话留给它


def test_the_status_says_whether_it_runs_in_the_session_of_cc():
    link = type("L", (), {"members_code": ""})()
    of = lambda own: cloud_books.status_payload(link, None, places_of=lambda s: [], version="1", own=lambda: own)  # noqa: E731
    assert of(True)["own_session"] is True and of(False)["own_session"] is False


def test_cc_waits_for_the_accountant_only_until_its_own_session_is_known(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    host._in_use = lambda name, port: True
    assert host.must_wait() is True
    host._links().set_own_session(HOST, True)
    assert host.must_wait() is False and host.busy_here() is True
    assert host._links().get(HOST).to_dict()["own_session"] is True
    host._links().set_own_session(HOST, False)              # 换了不认启动程序的主机策略：又回到先看
    assert host.must_wait() is True and "own_session" not in host._links().get(HOST).to_dict()


def test_the_report_of_the_cloud_cc_is_remembered(tmp_path, vault):  # noqa: F811
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    bridge.cloud_autoconnect()
    for own in (True, False, True):
        made[0].cloud_state = {"own_session": own}
        bridge._remember_cloud_seen()
        assert _store(tmp_path).get(HOST).own_session is own


# ── 主机每人只给一个会话：认得出「接到了会计正用着的会话」，还给她 ────────────────

def _watch(spans, now):
    """``spans``：有人连着的时段；从 0 秒起每秒看一次到 ``now``。"""
    clock = [0.0]
    watch = own_session.Watch(active=lambda: any(a <= clock[0] < b for a, b in spans), clock=lambda: clock[0])
    while clock[0] < now:
        watch.note()
        clock[0] += 1.0
    watch.note()
    return watch.taken()


def test_a_session_someone_was_using_is_told_from_one_nobody_was_using():
    assert _watch([(0, 100), (102, 999)], 110) is True      # 用着，被接走，隧道随即来
    assert _watch([(0, 999)], 60) is True                   # 换手快得没看见断开
    assert _watch([(0, 100), (130, 999)], 140) is False     # 她先走了半分钟
    assert _watch([(130, 999)], 160) is False               # 一直没人，只有桥连上来
    assert _watch([(0, 8), (10, 999)], 20) is False         # 只连了几秒：登录过程，不算在用
    assert _watch([(0, 100)], 110) is False


def test_the_cloud_cc_tells_when_it_was_given_the_session_of_someone(tmp_path, monkeypatch):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    for own, taken in ((False, True), (True, False)):       # 在 CC 自己的会话里：是 CC 自己断开重连
        monkeypatch.setattr(own_session, "here", lambda own=own: own)
        (ctl / protocol.SESSION_FILE).write_bytes(protocol.encode_session(protocol.new_session()))
        watch = type("W", (), {"note": lambda self: None, "taken": lambda self: True})()
        link = cloud_side.connect(lambda: False, find=lambda: tmp_path, sleep=lambda s: None, watch=watch)
        assert link.taken is taken
        assert cloud_books.status_payload(link, None, places_of=lambda s: [], version="1")["taken"] is taken


def _landed(tmp_path, *, local_before=False, took=False, agreed=False, taken=False):
    _connect(tmp_path)
    holder, later = {"store": _store(tmp_path)}, []
    bridge, made = _auto_bridge(tmp_path, holder)
    bridge._later = lambda ms, fn: later.append((ms, fn))
    bridge.cloud_autoconnect()
    host = made[0]
    later.clear()
    host.aside, host.local_before, host.took_local = False, local_before, lambda: took
    host.busy_here = lambda: False
    host.stand_aside = lambda: setattr(host, "aside", True)
    host.unanswered, host.silent = (lambda: True), (lambda: False)
    bridge._cloud_agreed = HOST if agreed else ""
    host.cloud_state = {"own_session": False, "taken": taken}
    bridge._cloud_changed(Snapshot(State.CONNECTED, None, None, "", 0, None))
    while later and not host.aside:
        later.pop(0)[1]()
    holder["store"] = _store(tmp_path)
    return bridge, host, holder["store"].get(HOST)


def test_someone_on_another_computer_gets_the_session_back_and_the_row_says_so(tmp_path, vault):  # noqa: F811
    bridge, host, link = _landed(tmp_path, taken=True)
    assert host.running is False and bridge._cloud_host is None
    assert json.loads(bridge.call("cloud_status", "{}"))["state"] == "replaced"   # 「账号已在别处登录」+ 重新连接（点了先说）
    assert link.halted == "replaced" and link.shared_session is True


def test_the_accountant_on_this_computer_gets_it_back_and_cc_returns_when_she_is_done(tmp_path, vault):  # noqa: F811
    for case in ({"took": True}, {"taken": True}):
        bridge, host, link = _landed(tmp_path, local_before=True, **case)
        assert host.aside is True and bridge._cloud_host is host, case
        assert json.loads(bridge.call("cloud_status", "{}"))["state"] == "replaced"
        assert link.halted == "" and link.shared_session is True


def test_nothing_is_given_back_when_each_has_a_session_or_a_person_agreed(tmp_path, vault):  # noqa: F811
    for case in ({}, {"local_before": True}, {"taken": True, "agreed": True}, {"local_before": True, "took": True, "agreed": True}):
        bridge, host, link = _landed(tmp_path, **case)
        assert bridge._cloud_host is host and host.running is True and host.aside is False, case
        assert link.shared_session is False


def test_a_person_who_was_told_keeps_the_session(tmp_path, vault):  # noqa: F811
    bridge, _host_, _link = _landed(tmp_path, taken=True)
    assert bridge._said_other_ends(_store(tmp_path), HOST) is True
    bridge._cloud_halted = None
    _store(tmp_path).set_halted(HOST, "")
    assert bridge._said_other_ends(_store(tmp_path), HOST) is False


def test_once_a_session_was_shared_cc_looks_first_even_if_the_session_bears_its_program(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    host._in_use = lambda name, port: True
    host._links().set_own_session(HOST, True)
    host._links().set_shared_session(HOST)
    assert host.must_wait() is True


def test_the_host_sees_that_the_line_of_the_accountant_went_when_cc_came(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    local = [True]
    host._in_use = lambda name, port: local[0]
    host.start()
    try:
        assert host.took_local() is False                  # 两边都在：各有各的会话
        local[0] = False
        assert host.took_local() is True
    finally:
        host.stop()


def test_while_waiting_for_the_tunnel_the_session_is_looked_at_all_along(tmp_path, monkeypatch):
    """接线整条走：会计用着（没有隧道）100 秒，被接走，隧道跟着来。等待的步子最长 30 秒，换手只有两秒，也要看得见。"""
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    monkeypatch.setattr(own_session, "here", lambda: False)
    for left, wanted in ((100, True), (60, False)):       # 60：她 40 秒前自己走了
        clock = [0.0]
        (ctl / protocol.SESSION_FILE).write_bytes(protocol.encode_session(protocol.new_session()))
        monkeypatch.setattr(own_session, "active_now", lambda left=left, clock=clock: clock[0] < left or clock[0] >= 102)
        link = cloud_side.connect(lambda: False, find=lambda clock=clock: tmp_path if clock[0] >= 104 else None,
                                  sleep=lambda s, clock=clock: clock.__setitem__(0, clock[0] + s), clock=lambda clock=clock: clock[0])
        assert link.taken is wanted, left
