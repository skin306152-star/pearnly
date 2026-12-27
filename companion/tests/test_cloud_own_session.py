# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用）：平常连接带固定的启动程序，主机据此单独给一个会话；会计会话里被启动
文件夹拉起的那份云端 CC 不来抢。规律来自 12-26 云端主机实测（docs/work 云端第二阶段施工记录）。"""
from __future__ import annotations

import json
import sys

import pytest

from companion.cloud_link import cloud_books, cloud_side, own_session
from companion.cloud_link import tunnel_protocol as protocol
from companion.cloud_link.reasons import Outcome
from companion.cloud_link.session import Snapshot, State
from test_cloud_host import HOST, _host, _saved, vault  # noqa: F401 - vault 是夹具
from test_cloud_remember import _auto_bridge, _connect, _store

def test_the_program_names_the_session_and_its_number():
    # 写法改了，升级后的 CC 就认不出原来的会话（12-26 云端主机实测：换一串就又另开一个）
    assert [own_session.program(n) for n in (1, 12)] == ["cmd.exe /c title Pearnly CC 1", "cmd.exe /c title Pearnly CC 12"]
    for text, number in (("cmd.exe /c title Pearnly CC", None), ("cmd.exe /c title Pearnly CC 12", "12"), ("", None), (None, None),
                         ("cmd.exe /c title Pearnly CC x", None), ("powershell -File x.ps1", None)):
        assert own_session.number_of(text) == number and own_session.here(lambda text=text: text) is (number is not None)


def test_only_the_copy_in_the_session_of_this_number_takes_the_tunnel(tmp_path):
    own = lambda n: lambda: own_session.program(n)  # noqa: E731
    assert own_session.may_take(tmp_path, lambda: "") is True                       # 旧版的桥没写归属
    (tmp_path / "ctl").mkdir()
    owner = tmp_path / "ctl" / own_session.OWNER_FILE
    for text, reads in (("1", {own(1): True, own(3): False, (lambda: ""): False, (lambda: None): True}),   # 会计的会话不取；读不到照取
                        ("2", {own(2): True, own(1): False}),                       # 换号之前的旧会话（留给了会计）不取
                        ("any", {own(5): True, (lambda: ""): True}), ("", {(lambda: ""): True})):
        owner.write_text(text, encoding="ascii")
        for read, wanted in reads.items():
            assert own_session.may_take(tmp_path, read) is wanted, (text, read())


@pytest.mark.skipif(sys.platform != "win32", reason="reads the real session")
def test_the_session_is_read_on_windows():
    assert isinstance(own_session.initial_program(), str) and own_session.here() is False


@pytest.mark.skipif(sys.platform != "win32", reason="reads the real session")
def test_the_programs_and_windows_of_the_session_are_read_on_windows():
    import os

    table = own_session._session_table()
    if own_session.session_id():                       # 服务会话（0 号）里不读，当读不到
        assert table and os.getpid() in table and all(isinstance(name, str) for name in table.values())
        assert isinstance(own_session._windows_here(), list) and isinstance(own_session.in_use_here(), list)
        assert own_session.attached() in (True, False)
    else:
        assert table is None and own_session.in_use_here() is None


def test_the_copy_that_is_not_meant_leaves_everything_in_the_tunnel_alone(tmp_path, monkeypatch):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    hand = lambda: (ctl / protocol.SESSION_FILE).write_bytes(protocol.encode_session(protocol.new_session()))  # noqa: E731
    hand()
    waits = []
    monkeypatch.setattr(own_session, "may_take", lambda root: len(waits) >= 2)
    link = cloud_side.connect(lambda: False, find=lambda: tmp_path, sleep=waits.append)
    assert len(waits) >= 2 and link is not None             # 等的时候没拿走会话；轮到它了才接手
    assert not (ctl / protocol.SESSION_WANTED_FILE).exists()
    monkeypatch.setattr(own_session, "may_take", lambda root: False)   # 桥换了号：会话交给另一份
    hand()
    (ctl / "uninstall.json").write_text("x")
    assert link.refresh() is None and cloud_side.check_ctl(link) is None
    assert (ctl / protocol.SESSION_FILE).exists() and (ctl / "uninstall.json").exists()   # 读后即删的文件一份都没碰


def test_the_status_says_whether_it_runs_in_the_session_of_cc():
    link = type("L", (), {"members_code": ""})()
    of = lambda own: cloud_books.status_payload(link, None, places_of=lambda s: [], version="1", own=lambda: own)  # noqa: E731
    assert of(True)["own_session"] is True and of(False)["own_session"] is False


def test_cc_waits_for_the_accountant_only_until_its_own_session_is_known(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    host._in_use = lambda name, port: True
    assert host.must_wait() is False                        # CC 自己的 RemoteApp 会话碰不到她
    host._links().next_session(HOST)                        # 下面是兜底的桌面会话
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

def _watch(spans, ends, handed=()):
    """``spans``：``(起, 止, 电脑)``；每秒看一次。``handed``：桥交过会话的时刻。回 ``ends`` 那一刻交来会话时的判断。"""
    clock = [0.0]
    watch = own_session.Watch(client=lambda: next((who for a, b, who in spans if a <= clock[0] < b), ""), clock=lambda: clock[0])
    while clock[0] < ends:
        watch.note()
        if clock[0] in handed:
            watch.taken()
        clock[0] += 1.0
    return watch, watch.taken()


def test_the_person_whose_session_cc_was_given_is_told_from_everything_else():
    assert _watch([(0, 100, "HER"), (102, 999, "CCPC")], 130)[1] is True       # 用着，被接走
    assert _watch([(0, 100, "HER"), (100, 999, "CCPC")], 105)[1] is True       # 换手快得没看见断开
    assert _watch([(0, 100, "HER"), (130, 999, "CCPC")], 140)[1] is False      # 她先走了半分钟
    assert _watch([(130, 999, "CCPC")], 160)[1] is False                       # 一直没人
    assert _watch([(0, 8, "HER"), (10, 999, "CCPC")], 20)[1] is False          # 只连了几秒：登录过程
    assert _watch([(0, 100, "CCPC"), (102, 999, "CCPC")], 110)[1] is False     # CC 自己断开再连
    assert _watch([(0, 100, "CC2"), (102, 999, "CCPC")], 110, handed=(5,))[1] is False   # 另一台电脑的 CC，不是人
    assert _watch([(0, 100, "HER")], 110)[1] is False
    # 干着活时桥断了、她登进来、桥又自己连上：也看得见
    assert _watch([(0, 50, "CCPC"), (60, 200, "HER"), (201, 999, "CCPC")], 210, handed=(5,))[1] is True


def test_it_is_said_once_so_that_cc_can_come_back_after_she_is_done():
    watch, taken = _watch([(0, 100, "HER"), (102, 999, "CCPC")], 110)
    assert taken is True and watch.taken() is False


def test_every_new_session_from_the_bridge_is_judged_again(tmp_path, monkeypatch):
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    answers = [True, False, True]
    monkeypatch.setattr(own_session, "WATCH", type("W", (), {"taken": lambda self: answers.pop(0)})())
    hand = lambda: (ctl / protocol.SESSION_FILE).write_bytes(protocol.encode_session(protocol.new_session()))  # noqa: E731
    hand()
    link = cloud_side.connect(lambda: False, find=lambda: tmp_path, sleep=lambda s: None)
    told = lambda: cloud_books.status_payload(link, None, places_of=lambda s: [], version="1")["taken"]  # noqa: E731
    assert told() is True
    for wanted in (False, True):                            # 还回去之后 CC 再连上来：不再当成刚接走她；之后又碰上就再报
        hand()
        assert link.refresh() is not None and told() is wanted


def test_the_cloud_cc_starts_looking_when_it_starts(monkeypatch):
    started = []
    monkeypatch.setattr(own_session, "_watching", False)
    monkeypatch.setattr(own_session.threading, "Thread", lambda **kw: type("T", (), {"start": lambda self: started.append(kw["name"])})())
    assert cloud_side.start(lambda: True) is None and cloud_side.start(lambda: True) is None
    assert started == ["cloud-session-watch"]


def _landed(tmp_path, *, local_before=False, took=False, agreed=False, taken=False, shared=False):
    _connect(tmp_path)
    if shared:
        _store(tmp_path).set_shared_session(HOST)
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
        bridge, host, link = _landed(tmp_path, local_before=True, shared=True, **case)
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
    from companion.tomo_bridge import _host_key

    assert _host_key(" CLOUD.Example.COM ") == "cloud.example.com"   # 页面交来的地址与宿主的写法对得上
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
    host._links().next_session(HOST)
    host.start()
    try:
        assert host.took_local() is False                  # 两边都在：各有各的会话
        local[0] = False
        assert host.took_local() is True
    finally:
        host.stop()


# ── 隔很久后的第一次登录会认错会话（12-26 实测）：换一个，另开自己的，会计那边不动 ──────────

def _bridge(tmp_path):
    _connect(tmp_path)
    _store(tmp_path).set_cloud_seen(HOST)
    holder, later = {}, []
    bridge, made = _auto_bridge(tmp_path, holder)
    bridge._cloud_links = lambda: _store(tmp_path)
    bridge._later = lambda ms, fn: fn() if ms == 0 else later.append((ms, fn))
    bridge.cloud_autoconnect()
    return bridge, made, later


def _push_out(bridge, host):
    halted = Snapshot(State.HALTED, Outcome.REPLACED, Outcome.REPLACED, "x", 0, None)
    host.aside, host.busy_here = False, lambda: False
    host.session = type("S", (), {"snapshot": lambda self: halted})()
    bridge._cloud_changed(halted)


def test_pushed_out_cc_opens_another_session_at_once_and_leaves_that_one_to_her(tmp_path, vault):  # noqa: F811
    bridge, made, _later = _bridge(tmp_path)
    _push_out(bridge, made[0])
    link = _store(tmp_path).get(HOST)
    assert len(made) == 2 and bridge._cloud_host is made[1] and made[1].running is True and made[0].running is False
    assert (link.session_no, link.shared_session, link.halted) == (1, False, "")   # 不用人点；CC 重启也照常自动连
    bridge._cloud_moved[HOST] -= 3600                       # 过了很久又认错一次：再换一个
    _push_out(bridge, made[1])
    assert len(made) == 3 and _store(tmp_path).get(HOST).session_no == 2


def test_pushed_out_again_right_away_means_the_host_gives_one_session(tmp_path, vault):  # noqa: F811
    bridge, made, _later = _bridge(tmp_path)
    _push_out(bridge, made[0])
    _push_out(bridge, made[1])                              # 不和她来回抢：认定共用，停住等人点
    link = _store(tmp_path).get(HOST)
    assert len(made) == 2 and bridge._cloud_host is None and (link.shared_session, link.halted) == (True, "replaced")


def test_a_session_where_the_cloud_cc_never_answers_is_left_for_another(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    for heard, moved in ((True, 1), (False, 2)):
        bridge, made, later = _bridge(tmp_path / str(heard))
        host = made[0]
        connected = Snapshot(State.CONNECTED, None, None, "", 0, None)
        host.session, host.heard, host.aside = type("S", (), {"snapshot": lambda self: connected})(), (lambda heard=heard: heard), False
        bridge._cloud_changed(connected)
        [look] = [fn for ms, fn in later if ms == tomo_bridge.UNHEARD_MS]
        look()
        assert len(made) == moved


def test_the_bridge_says_whom_the_session_is_for_and_connects_under_that_number(tmp_path, monkeypatch):
    from test_cloud_host import FakeWindow

    monkeypatch.setattr(FakeWindow, "hold", None, raising=False)   # 真窗口有这两个接口
    _saved(tmp_path)
    host, _drives, windows, *_ = _host(tmp_path)
    host._links().next_session(HOST)
    host.start()
    owner = host.ctl_dir / own_session.OWNER_FILE
    try:
        assert owner.read_text() == "1" and windows[0].own_program() == own_session.program(1) and windows[0].hidden is False
        host._links().set_shared_session(HOST)
        with host._lock:
            host._rotate()
        assert owner.read_text() == "any"
    finally:
        host.stop()
    assert not owner.exists()
    host._links()._put(host._links().get(HOST).__class__(**{**host._links().get(HOST).__dict__, "shared_session": False}))
    host._links().app_session(HOST)
    host.start()
    try:
        assert owner.read_text() == "0" and windows[1].hidden is True and host.app is True
    finally:
        host.stop()


def test_the_window_connects_to_the_kind_of_session_it_is_for(monkeypatch):
    from companion.cloud_link import window

    used = []
    monkeypatch.setattr(window, "apply_settings", lambda *a, nonscriptable, **kw: used.append(kw))
    for hidden, install, usual in (
            (False, {"start_program": "powershell x"}, {"start_program": own_session.program(3)}),
            (True, {"remote_app": True}, {"remote_app": True})):
        fake = type("W", (), {"_control": lambda self: type("C", (), {"call": lambda self, name: None})(), "_password_provider": lambda self: "pw",
                              "own_program": lambda self: own_session.program(3), "_params": None, "_nonscriptable": None, "hidden": hidden,
                              "_deadline": type("T", (), {"start": lambda self, ms: None})()})()
        fake._start_program = "powershell x"
        window.CloudWindow._open(fake)                      # 安装连接：带安装命令，只这一次
        first = getattr(fake, "_app", None)
        window.CloudWindow._open(fake)
        assert used[-2:] == [install, usual], hidden
        if hidden:
            assert (first, fake._app) == (window.install_app("powershell x"), own_session.APP)


def test_the_cloud_cc_is_started_once_at_every_sign_in(monkeypatch):
    from companion.cloud_link import window

    started = []
    monkeypatch.setattr(window, "start_app", lambda control, app: started.append(app))
    fake = type("W", (), {"_schedule": lambda self: None, "_deadline": type("T", (), {"stop": lambda self: None})(), "_control": lambda self: "ax",
                          "_notify": lambda self, *a: None, "last_description": ""})()
    fake._app = own_session.APP
    connected = Snapshot(State.CONNECTED, None, None, "", 0, None)
    for snapshot in (Snapshot(State.CONNECTING, None, None, "", 0, None), connected, connected):
        window.CloudWindow._on_change(fake, snapshot, "")
    assert started == [own_session.APP]
    fake._app = own_session.APP                             # 断线重连，又登录上一次
    window.CloudWindow._on_change(fake, connected, "")
    assert started == [own_session.APP] * 2


def test_the_cloud_cc_knows_its_session_by_what_the_connection_started_it_with(tmp_path, monkeypatch):
    env = {own_session.ENV: "0"}
    assert own_session.mine(lambda: "", env) == "0" and own_session.in_app(env) is True
    assert own_session.mine(lambda: "", {}) == "" and own_session.mine(lambda: None, {}) is None and own_session.in_app({}) is False
    # 重连时计划任务拉起的那份没有环境变量：看会话里有没有主机的 RemoteApp 外壳（12-27 真机）
    assert own_session.mine(lambda: "", {}, lambda: True) == "0" and own_session.in_app({}, lambda: True) is True
    monkeypatch.setenv(own_session.ENV, "0")
    (tmp_path / "ctl").mkdir()
    (tmp_path / "ctl" / own_session.OWNER_FILE).write_text("0")
    assert own_session.may_take(tmp_path, lambda: "") is True


def test_the_copy_opened_in_the_session_of_the_accountant_leaves_at_once(tmp_path, monkeypatch):
    settle = lambda initial: own_session.settle(tmp_path, lambda: initial)  # noqa: E731
    assert settle("") is True                               # CC 还没有自己的会话（主机只给一个）：照旧留下
    monkeypatch.setenv(own_session.ENV, "0")
    assert settle("") is True                               # CC 自己的会话：记下
    monkeypatch.delenv(own_session.ENV)
    assert settle("") is False and settle(None) is True     # 会计的会话：退出；读不到会话信息：不敢退
    assert settle(own_session.program(1)) is True and settle("") is True   # 退到兜底的桌面会话：标记去掉


def test_the_task_is_removed_in_the_session_of_cc(tmp_path, monkeypatch):
    from companion.cloud_link import cloud_self, cloud_task

    monkeypatch.setattr(cloud_self, "installed_dir", lambda base, exe=None: base)
    monkeypatch.setenv(own_session.ENV, "0")
    ran = []
    assert cloud_task.ensure(tmp_path, run=lambda command: ran.append(command[-1]) or "") == cloud_task.UNNEEDED
    assert len(ran) == 1 and "DeleteTask" in ran[0] and "RegisterTaskDefinition" not in ran[0]

def test_after_every_reconnect_the_session_is_looked_at_again(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    bridge, made, later = _bridge(tmp_path)
    host, connected = made[0], Snapshot(State.CONNECTED, None, None, "", 0, None)
    host.session, host.heard, host.aside = type("S", (), {"snapshot": lambda self: connected})(), (lambda: False), False
    looks = lambda: [fn for ms, fn in later if ms == tomo_bridge.UNHEARD_MS]  # noqa: E731
    for epoch in ("a", "a", "b"):                           # 断线很久后同一个宿主自己重连：换了会话号
        host.epoch = epoch
        bridge._cloud_changed(connected)
    assert len(looks()) == 2
    looks()[0]()                                            # 上一次连接排的，不管这一次
    assert len(made) == 1
    looks()[1]()
    assert len(made) == 2


def test_a_host_taken_for_shared_only_because_the_cloud_was_silent_is_tried_afresh_on_the_next_start(tmp_path, vault):  # noqa: F811
    """整批审查 C4（12-27）：只因为云端一时没回音（没起来、正在换版本）认定的「共用」不是证据，不能一辈子不回 CC 自己的会话——那之后
    CC 连的是会碰到会计的桌面会话。CC 重启或人点连接时清掉、重新从 0 号试；真碰到过她（被挤、接走了她）认定的照旧留着。"""
    _connect(tmp_path)
    store = _store(tmp_path)
    store.next_session(HOST)
    store.set_shared_session(HOST, soft=True)
    link = _store(tmp_path).get(HOST)
    assert (link.shared_session, link.shared_soft, link.session_no) == (True, True, 1)
    _store(tmp_path).app_session(HOST)
    link = _store(tmp_path).get(HOST)
    assert (link.shared_session, link.shared_soft, link.session_no) == (False, False, 0)
    store = _store(tmp_path)
    store.set_shared_session(HOST, soft=True)
    store.set_shared_session(HOST)                           # 之后真碰到了她：升成实的
    store.set_shared_session(HOST, soft=True)                # 再来一次没回音不把它降回去
    store.app_session(HOST)
    link = _store(tmp_path).get(HOST)
    assert (link.shared_session, link.shared_soft) == (True, False)


def test_which_collisions_are_evidence_of_one_session(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    for why, soft in (("没回音", True), ("登录上就断", True), ("被挤", False), ("接走了本机的会计", False)):
        bridge, made, _later = _bridge(tmp_path / why)
        host = made[0]
        bridge._cloud_moved[HOST] = tomo_bridge.time.monotonic()      # 刚换过号又撞上
        assert bridge._collided(host, why) is False
        link = _store(tmp_path / why).get(HOST)
        assert (link.shared_session, link.shared_soft) == (True, soft), why


def test_a_silent_collision_right_after_a_real_one_is_still_evidence_of_one_session(tmp_path, vault):  # noqa: F811
    """主机每人只给一个会话时就是这个次序：先被她挤下来（真碰到），换了号重连仍落进她的会话、那里的云端 CC 不应答（没回音）。
    只看后一次会记成「下次启动重新试」，CC 每次启动都再挤她一回；这一轮里真碰到过一次就记实的（12-28 审查）。"""
    from companion import tomo_bridge

    for first, soft in (("被挤", False), ("接走了本机的会计", False), ("没回音", True), ("登录上就断", True)):
        bridge, made, _later = _bridge(tmp_path / first)
        assert bridge._collided(made[-1], first) is True            # 头一次：换号重连
        assert bridge._collided(made[-1], "没回音") is False         # 刚换过又撞上，这次云端没动静
        link = _store(tmp_path / first).get(HOST)
        assert (link.shared_session, link.shared_soft) == (True, soft), first
    bridge, made, _later = _bridge(tmp_path / "later")
    assert bridge._collided(made[-1], "被挤") is True
    bridge._cloud_moved[HOST] -= tomo_bridge.COLLIDE_AGAIN + 1       # 那次真碰到已经过去很久：新的一轮从这次的原因算起
    assert bridge._collided(made[-1], "没回音") is True
    assert bridge._collided(made[-1], "登录上就断") is False
    link = _store(tmp_path / "later").get(HOST)
    assert (link.shared_session, link.shared_soft) == (True, True)


def test_on_a_host_with_one_session_the_copy_in_it_gets_the_tunnel_in_the_end(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    bridge, made, later = _bridge(tmp_path)
    connected = Snapshot(State.CONNECTED, None, None, "", 0, None)
    for n in (1, 2, 3):                                     # 没回音 → 换号 → 又没回音 → 认定共用，再连一次写 any
        host = made[-1]
        host.session, host.heard, host.aside, host.epoch = type("S", (), {"snapshot": lambda self: connected})(), (lambda: False), False, n
        bridge._cloud_changed(connected)
        [fn for ms, fn in later if ms == tomo_bridge.UNHEARD_MS][-1]()
    assert len(made) == 3 and _store(tmp_path).get(HOST).shared_session is True   # 第三次还没回音：不再折腾


def test_an_owner_that_cannot_be_read_right_now_is_not_taken_as_anyone(tmp_path, monkeypatch):
    (tmp_path / "ctl").mkdir()
    tries = []
    monkeypatch.setattr(own_session.time, "sleep", lambda s: tries.append(s))

    def busy(self, **kw):
        raise PermissionError("replacing")

    monkeypatch.setattr(own_session.Path, "read_text", busy)
    assert own_session.may_take(tmp_path, lambda: "") is False and len(tries) == 2


def test_requests_left_from_another_session_do_not_count_as_the_cloud_cc_at_work(tmp_path):
    from companion.cloud_link.tunnel_relay import TunnelRelay

    heard, mine, old = [], protocol.new_session(), protocol.new_session()
    relay = TunnelRelay(tmp_path, mine, "https://erp.test", "pcc_x_y", lambda out: (_ for _ in ()).throw(OSError()), on_request=lambda: heard.append(1))
    relay.ensure_dirs()
    for session, wanted in ((old, 0), (mine, 1)):
        rid = protocol.new_id()
        (relay.inbox / protocol.request_name(1, rid)).write_bytes(protocol.encode_request(
            session, seq=1, request_id=rid, method="POST", path="/api/method/pearnly_core.cc_desktop.machine.lease", body=b"{}"))
        relay.poll_once()
        assert len(heard) == wanted


def test_who_is_on_this_computer_is_looked_at_before_every_connect(tmp_path):
    _saved(tmp_path)
    host, *_ = _host(tmp_path)
    local = [False]
    host._in_use = lambda name, port: local[0]
    host.start()
    try:
        provide = host._provide(lambda: "pw")
        provide()
        local[0] = True                                     # 断线期间她在本机登进来了
        assert provide() == "pw" and host.local_before is True
    finally:
        host.stop()


def test_the_cloud_cc_ends_no_program_it_did_not_start():
    """CC 的会话里别人开的程序（服务商自动开的 Express 也算）一个都不结束：名字分不出是不是有人在用。"""
    import inspect

    from companion.cloud_link import cloud_side

    for module in (own_session, cloud_side):
        source = inspect.getsource(module)
        assert "TerminateProcess" not in source and "taskkill" not in source.lower() and "Stop-Process" not in source
    assert not hasattr(own_session, "close_unused_express")


def _seat(base, number, session, connected=False, busy=False, others=()):
    done = []
    seat = own_session.Seat(lambda: base, number=lambda: number, session=lambda: session, connected=lambda: connected,
                            log_off=lambda: done.append(session), others=lambda: others if others is None else list(others))
    seat.busy = lambda: busy
    return seat, done


def test_the_session_cc_moved_out_of_signs_itself_off_and_nobody_elses_does(tmp_path):
    old, gone = _seat(tmp_path, "1", 501)
    old.take()
    assert [old.look() for _ in range(3)] == [False] * 3 and gone == []          # 位子还是自己的
    same, left = _seat(tmp_path, "0", 504)                                       # 编号一样、会话不一样的旧会话也收
    same.take()
    new, _ = _seat(tmp_path, "0", 507)
    new.take()
    assert (tmp_path / own_session.SEAT).read_text() == "0 507" and (tmp_path / own_session.MARK).exists()
    assert [old.look(), old.look()] == [False, True] and gone == [501]           # 连着两次才算
    assert [same.look(), same.look()] == [False, True] and left == [504]
    for number, connected, busy in (("", False, False), (None, False, False), ("1", True, False), ("1", False, True)):
        seat, done = _seat(tmp_path, number, 500, connected, busy)               # 别人的会话、有人连着、单还没做完：都不动
        seat.take()
        new.take()
        assert [seat.look() for _ in range(4)] == [False] * 4 and done == [], (number, connected, busy)
    assert _seat(tmp_path / "none", "1", 9)[0].look() is False


def test_a_session_with_somebodys_program_open_in_it_is_never_signed_off(tmp_path):
    """整批审查 C1（12-27）：换下来的旧会话里有会计开着的 Express（她断开没注销）、或看不清里面有什么，都不注销；
    她关掉以后才收。今晚真机：CC 的会话里就有一个服务商自动开的 Express。"""
    new, _ = _seat(tmp_path, "0", 507)
    for others in (["expressi"], ["excel", "notepad"], None):                    # None = 读不到进程或窗口
        old, gone = _seat(tmp_path, "1", 501, others=others)
        old.take()
        new.take()
        assert [old.look() for _ in range(5)] == [False] * 5 and gone == [], others
    here = ["expressi"]
    old, gone = _seat(tmp_path, "1", 502, others=here)
    old.take()
    new.take()
    assert [old.look() for _ in range(3)] == [False] * 3 and gone == []
    here.clear()                                                                 # 她把 Express 关了
    assert old.look() is True and gone == [502]


def test_a_session_whose_state_cannot_be_read_is_not_signed_off(tmp_path):
    """读不到「有没有人连着」不等于没人连着。"""
    old, gone = _seat(tmp_path, "1", 501, connected=None)
    old.take()
    _seat(tmp_path, "0", 507)[0].take()
    assert [old.look() for _ in range(4)] == [False] * 4 and gone == []


def test_only_a_session_that_reads_as_disconnected_counts_as_left(monkeypatch):
    """有人连着（0）回 True，确实断开着（4）回 False；正在接上、空闲等别的状态和读不到一样，认不清。"""
    for state, wanted in ((0, True), (4, False), (1, None), (2, None), (5, None), (None, None)):
        monkeypatch.setattr(own_session, "_ask", lambda what, read, state=state: state)
        assert own_session.attached() is wanted, state


def test_a_copy_the_bridge_never_reached_in_this_session_does_not_sign_it_off(tmp_path):
    """只凭会话里的外壳认出「像是 CC 的会话」不够（C2：会计也可能用 RemoteApp 登录）：这份自己在这个会话里接过桥，才算认清。"""
    _seat(tmp_path, "0", 507)[0].take()
    guess, gone = _seat(tmp_path, "0", 530)
    assert [guess.look() for _ in range(4)] == [False] * 4 and gone == []


def test_what_counts_as_somebody_using_the_session():
    """同「移除」后注销前的那套判据（cloud_self._SESSION_SCRIPT）：Express / Excel / Word 进程不看有没有窗口；别的程序开着窗口；
    资源管理器只算开着的文件夹；CC 自己的、系统外壳的不算；读不到 = None。"""
    me = 40
    table = {me: "companion.exe", 41: "rdpshell.exe", 42: "explorer.exe", 43: "csrss.exe", 44: "svchost.exe", 45: "TextInputHost.exe"}
    used = lambda extra, windows=(): own_session.in_use_here(lambda: {**table, **extra}, lambda: list(windows), me)  # noqa: E731
    assert used({}) == [] and used({}, [(me, "STATIC"), (42, "Progman"), (42, "Shell_TrayWnd"), (41, "x"), (45, "x")]) == []
    assert used({50: "ExpressI.exe"}) == ["expressi"] and used({50: "ExpressI-Cloud.exe"}) == ["expressi-cloud"]
    assert used({50: "EXCEL.EXE", 51: "WINWORD.EXE", 52: "Express.exe"}) == ["excel", "express", "winword"]
    assert used({50: "notepad.exe"}) == [] and used({50: "notepad.exe"}, [(50, "Notepad")]) == ["notepad"]
    assert used({}, [(42, "CabinetWClass")]) == ["explorer"]
    assert used({}, [(99, "Gone")]) == ["?"]                                      # 窗口的进程不在表里：认不清
    assert used({60: "companion.exe"}, [(60, "STATIC")]) == []                    # 另一份云端 CC
    assert own_session.in_use_here(lambda: None, lambda: [], me) is None
    assert own_session.in_use_here(lambda: {}, lambda: [], me) is None           # 连自己都没读到
    assert own_session.in_use_here(lambda: table, lambda: None, me) is None


def test_the_express_the_provider_opens_by_itself_is_not_somebody_using_the_session():
    """D-162（12-27 真机）：服务商在每个会话起来 5–7 秒后自动开 Express。只有三样都成立才不算有人在用：在 CC 自己的隐藏会话里、
    会话起来一分钟内开的、没开着任何账套的表文件。有一样认不清就照旧算。"""
    table = {40: "companion.exe", 41: "rdpshell.exe", 50: "ExpressI-Cloud.exe"}

    def idle(app=True, began=None, books=("D:\\X\\TEST",), holders=None):
        began = {40: 1000.0, 41: 1000.0, 50: 1005.0} if began is None else began
        own_session._asked = None
        def ask(dirs):
            if isinstance(holders, Exception):
                raise holders
            return {folder: list(holders or ()) for folder in dirs}
        return own_session.idle_express(lambda: table, app=lambda: app, began=began.get, books=lambda: None if books is None else list(books),
                                        holders=ask)

    assert idle() == {50}
    assert idle(app=False) == set()                                            # 桌面会话：会计可能正用着它
    assert idle(began={40: 1000.0, 41: 1000.0, 50: 1061.0}) == set()           # 过了一分钟才开的：人开的
    assert idle(began={40: 1000.0, 41: 1000.0}) == set() and idle(began={50: 1005.0}) == set()   # 读不到时刻
    assert idle(holders=[50]) == set() and idle(holders=[77]) == {50}          # 开着账套 / 开着的是别人
    assert idle(holders=OSError("query timed out")) == set()                   # 查不出：按开着算
    assert idle(books=None) == set() and idle(books=()) == set()               # 不知道有哪些账套：按开着算
    me, windows = 40, [(50, "BIT9"), (41, "x")]
    used = lambda auto: own_session.in_use_here(lambda: table, lambda: windows, me, idle=lambda _table: auto)  # noqa: E731
    assert used({50}) == [] and used(set()) == ["expressi-cloud"]              # 它自己的登录框也不算
    assert own_session.in_use_here(lambda: {**table, 51: "EXCEL.EXE"}, lambda: windows, me, idle=lambda _table: {50}) == ["excel"]


def test_who_holds_the_books_is_asked_only_now_and_then():
    """旧会话留着不注销时每 10 秒看一次；查谁开着账套要问一遍全部表文件，同一批进程一分钟内不重复问。"""
    asked, now = [], [0.0]
    table = {40: "companion.exe", 50: "ExpressI-Cloud.exe"}

    def look(held, pids=table):
        def ask(dirs):
            asked.append(now[0])
            return {folder: held for folder in dirs}
        return own_session.idle_express(lambda: pids, app=lambda: True, began=lambda pid: 1000.0, books=lambda: ["D:\\X\\TEST"], holders=ask,
                                        clock=lambda: now[0])

    for now[0] in range(0, 130, 10):
        assert look([50]) == set()
    assert asked == [0, 60, 120]
    assert look([], {40: "companion.exe", 51: "ExpressI-Cloud.exe"}) == {51}       # 换了一个：马上问
    assert look([], {40: "companion.exe", 51: "ExpressI-Cloud.exe"}) == {51}       # 空闲的不压着


@pytest.fixture(autouse=True)
def _nothing_asked_yet(monkeypatch):
    monkeypatch.setattr(own_session, "_asked", None)


def test_a_mark_nobody_renewed_for_days_no_longer_counts(tmp_path):
    import os
    import time

    mark = tmp_path / own_session.MARK
    mark.write_text("")
    assert own_session.settle(tmp_path, lambda: "") is False
    old = time.time() - (own_session.MARK_DAYS + 1) * 86400
    os.utime(mark, (old, old))
    assert own_session.settle(tmp_path, lambda: "") is True


def test_no_answer_in_the_session_of_cc_is_tried_once_more_before_the_fallback(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    bridge, made, later = _bridge(tmp_path)
    connected, numbers = Snapshot(State.CONNECTED, None, None, "", 0, None), []
    for n in (1, 2):
        host = made[-1]
        host.app, host.session, host.heard = True, type("S", (), {"snapshot": lambda self: connected})(), (lambda: False)
        host.aside, host.epoch = False, n
        bridge._cloud_changed(connected)
        [fn for ms, fn in later if ms == tomo_bridge.UNHEARD_MS][-1]()
        numbers.append((_store(tmp_path).get(HOST).session_no, len(made)))
    assert numbers == [(0, 2), (1, 3)]


def test_a_host_that_throws_the_session_of_cc_out_every_time_gets_the_fallback(tmp_path, vault):  # noqa: F811
    from companion import tomo_bridge

    bridge, made, _later = _bridge(tmp_path)
    host, heard = made[0], [False]
    connected, waiting = Snapshot(State.CONNECTED, None, None, "", 0, None), Snapshot(State.RETRY_WAIT, None, Outcome.DROPPED, "", 1, 0.0, True)
    line = Snapshot(State.RETRY_WAIT, None, Outcome.DROPPED, "", 1, 0.0)
    host.app, host.heard, host.aside = True, (lambda: heard[0]), False
    host.session = type("S", (), {"snapshot": lambda self: connected})()

    def drop(epoch, lands=True, ended=waiting):
        host.epoch = epoch
        if lands:
            bridge._cloud_changed(connected)
        bridge._cloud_changed(ended)
        bridge._cloud_changed(ended)                        # 同一次断开报两遍只算一次

    for n in range(tomo_bridge.APP_REFUSED - 1):
        drop(n)
    heard[0] = True                                         # 中间有过动静：重新数
    drop(100)
    heard[0] = False
    for n in range(20):                                     # 断网：没登录上，不算
        drop(200 + n, lands=False)
    for n in range(20):                                     # 登录上以后线路自己断的（网不稳）：不算
        drop(250 + n, ended=line)
    for n in range(tomo_bridge.APP_REFUSED - 1):
        drop(300 + n)
    assert len(made) == 1 and _store(tmp_path).get(HOST).session_no == 0
    drop(400)
    assert len(made) == 2 and _store(tmp_path).get(HOST).session_no == 1
