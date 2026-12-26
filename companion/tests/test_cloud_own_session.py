# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用）：平常连接带固定的启动程序，主机据此单独给一个会话；会计会话里被启动
文件夹拉起的那份云端 CC 不来抢。规律来自 12-26 云端主机实测（docs/work 云端第二阶段施工记录）。"""
from __future__ import annotations

import sys

import pytest

from companion.cloud_link import cloud_books, cloud_side, own_session
from companion.cloud_link import tunnel_protocol as protocol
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
