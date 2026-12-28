"""云端登录「说不清」（主机不应答）时整条路上一共交几次密码（D-232）：真的桥 + 真的会话状态机，假时钟、假宿主。

守住：首次安装的流程收尾不清计次、不提前再连；一次都没登录上的安装不写「需服务商处理」、连上了接着装；配好以后主机变慢，行上不一直
「查找账套」；说不清停住的不挡重启后自动连；换密码时旧密码的「成功过」先清、清不成不换密码。"""
from __future__ import annotations

import heapq
import json
import types

import pytest

pytest.importorskip("PySide6.QtWidgets")

from companion import tomo_bridge as bridge_mod  # noqa: E402
from companion.cloud_link import link_store  # noqa: E402
from companion.cloud_link.session import CloudSession, State  # noqa: E402

from test_cloud_settings_link import HOST, PASSWORD, _bridge, _connect, _store, vault  # noqa: E402,F401

START = 1000.0
OTHER = PASSWORD + "2"
TICKET = "-".join(["AAAA"] * 7)


class Sim:
    def __init__(self):
        self.now, self.queue, self.count = START, [], 0

    def later(self, ms, fn):
        self.count += 1
        heapq.heappush(self.queue, (self.now + ms / 1000, self.count, fn))

    def run(self, seconds):
        until = START + seconds
        while self.queue and self.queue[0][0] <= until:
            at, _count, fn = heapq.heappop(self.queue)
            self.now = max(self.now, at)
            fn()
        self.now = until


class Host:
    """宿主 + 窗口：计时器同 ``window.CloudWindow``，会话是真的。``answer(第几次)``：这次连接（几秒后, 做什么），None = 不应答。"""

    def __init__(self, sim, link, on_change, opened, answer):
        self.sim, self.host, self.on_change, self.opened, self.answer = sim, link.host, on_change, opened, answer
        self.running, self.drive, self.root, self.cloud_state, self.app, self.pair = False, "", "Z:", None, True, "waiting"
        self.installs, self.timers, self.command, self.install_connection = 0, {}, False, False
        self.session = CloudSession(self._open, lambda: None, lambda: sim.now)
        self.session.keep, self.session.proven = True, link.proven
        Host.latest = self

    def _timer(self, name, ms, fn):
        self.timers[name] = mark = object()
        self.sim.later(ms, lambda: self.timers.get(name) is mark and fn())

    def _open(self):
        self.opened.append(round(self.sim.now - START))
        self.install_connection, self.command = self.command, False
        self._timer("deadline", 120500, lambda: self.session.connect_overdue() and self.changed())
        found = self.answer(len(self.opened) - 1)
        if found:
            self.sim.later(found[0] * 1000, lambda: (found[1](self.session), self.changed()))

    def changed(self):
        wait = self.session.seconds_until_retry()
        self.timers.pop("retry", None)
        if wait is not None:
            self._timer("retry", wait * 1000 + 50, self.session.tick)
        self.on_change(self.session.snapshot(), "")

    def _again(self):
        self.session.user_close()
        self.timers.pop("retry", None)
        self._timer("again", 3000, lambda: self.session.reconnect() or self.changed())

    def start(self, connect=True):
        self.running, self.drive = True, "Z:"
        if connect:
            self.session.connect()

    def stop(self):
        self.running = False
        self.timers.clear()
        self.session.user_close()

    def request_forget(self, connection):
        pass

    def begin_pairing(self, lang="", ttl=None):
        self.pair = "waiting"
        self.sim.later((ttl or 120) * 1000, lambda: self.pair == "waiting" and setattr(self, "pair", "failed"))
        return types.SimpleNamespace(token=TICKET, expires=0)

    def run_install_program(self, program):
        self.installs, self.command = self.installs + 1, True
        self._again()
        return True

    def install_greeted(self):
        return self.install_connection and self.session.state is State.CONNECTED

    def resume_connection(self):
        self._again()

    def pairing_status(self):
        return {"state": self.pair}


def _login(session):
    session.on_connected()
    session.on_login_complete()


@pytest.fixture
def rig(tmp_path, vault, monkeypatch):
    def make(answer, *, proven=False, seen=False):
        _connect(tmp_path)
        store = lambda: _store(tmp_path)  # noqa: E731
        store().set_halted(HOST, "", proven=proven)
        if seen:
            store().set_cloud_seen(HOST)
        sim, opened, hosts = Sim(), [], []
        monkeypatch.setattr(bridge_mod.time, "monotonic", lambda: sim.now)
        bridge = _bridge(tmp_path, {})
        bridge._cloud_links, bridge._later, bridge._cloud_session = store, sim.later, bridge._host_session
        bridge._refresh_cloud_package = lambda host: None
        bridge._cloud_prepare = lambda root, name: None

        def job(work, after=None, **_more):
            result = work()
            sim.later(0, lambda: after and after(result))
            return {"job": "x"}

        bridge._job = job
        bridge._cloud_host_new = lambda host, changed: hosts.append(Host(sim, store().get(host), changed, opened, answer)) or hosts[-1]
        assert bridge.cloud_autoconnect() is True
        return types.SimpleNamespace(bridge=bridge, sim=sim, opened=opened, hosts=hosts, link=lambda: store().get(HOST),
                                     status=lambda: json.loads(bridge.call("cloud_status", "{}")))
    return make


def test_the_first_installation_gives_an_unknown_password_no_extra_tries(rig):
    r = rig(lambda n: (90, lambda s: s.on_disconnected(264, 0)) if n == 0 else None)   # 头一次断网，之后都不应答
    r.sim.run(4000)
    assert len(r.opened) == 3                              # 断网那次 + 说不清的两次
    assert r.status()["state"] == "login_failed" and "install_blocked" not in r.status()


def test_the_first_installation_keeps_the_half_hour_for_a_password_that_worked_before(rig):
    r = rig(lambda n: None, proven=True)
    r.sim.run(4000)
    assert [b - a >= 1800 for a, b in zip(r.opened, r.opened[1:])] == [True] * (len(r.opened) - 1) and len(r.opened) == 3
    assert "install_blocked" not in r.status()


def test_an_installation_that_never_got_in_goes_on_once_connected(rig):
    r = rig(lambda n: (5, _login) if n == 1 else None, proven=True)
    r.sim.run(1900)
    assert r.hosts[0].installs == 1
    r.sim.run(2100)                                        # 第二次连上了：平常连接，云端没报到，接着装
    assert r.hosts[0].installs == 2


def test_a_retry_that_gets_in_without_the_command_is_installed_again_instead_of_asking_to_sign_out(rig):
    r = rig(lambda n: (5, _login) if n else None)          # 带安装命令的那次没结果，5 秒后窗口自己重试连上了
    r.sim.run(170)
    assert r.hosts[0].installs == 1
    r.sim.run(200)
    assert r.hosts[0].installs == 2 and "install_logoff" not in r.status()


def test_the_installation_is_taken_up_again_only_once(rig):
    # 平常连接登得上、带安装命令的总不应答：不能一轮一轮地断开重装
    r = rig(lambda n: None if r_command() else (5, _login), proven=True)
    r.sim.run(12000)
    assert r.hosts[0].installs == 2 and r.hosts[0].session.state is State.CONNECTED


def test_a_short_drop_while_the_script_runs_does_not_start_the_installation_over(rig):
    r = rig(lambda n: (5, _login) if n == 0 else (1, _login))
    host = r.hosts[0]
    host.install_greeted = lambda: False                   # 脚本在跑，还没握手
    r.sim.run(12)
    host.session.on_disconnected(516, 0)                   # 线路闪断，窗口几秒后自己接回
    host.changed()
    r.sim.run(40)
    host.pair = "paired"
    r.sim.run(120)
    assert host.installs == 1 and "install_logoff" not in r.status()


def test_an_installation_waiting_for_a_slow_host_is_not_forgotten(rig):
    r = rig(lambda n: None if n in (0, 2) else (5, _login), proven=True)
    host = r.hosts[0]
    r.sim.run(1930)                                        # 第一次没结果，半小时后连上了
    host.session.on_disconnected(516, 0)                   # 还没轮到装又断了，主机不应答，再等半小时
    host.changed()
    r.sim.run(4000)
    assert host.installs == 2


def r_command():
    return Host.latest.install_connection


def test_connecting_after_a_disconnect_lets_a_restart_connect_even_if_the_host_was_slow(rig, tmp_path):
    r = rig(lambda n: None, proven=True, seen=True)
    _store(tmp_path).set_halted(HOST, "user")
    r.bridge.call("cloud_connect", json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01", "inline": True}))
    r.sim.run(400)
    assert r.link().halted == "" and r.link().proven is True
    r.bridge._stop_cloud_host()
    assert r.bridge.cloud_autoconnect() is True


def test_a_password_that_was_not_changed_after_all_keeps_its_record(rig, monkeypatch):
    r = rig(lambda n: (5, _login), proven=True, seen=True)
    r.sim.run(10)

    def held(*_args):
        raise PermissionError

    monkeypatch.setattr(link_store.os, "replace", held)
    args = {"host": HOST, "port": 3390, "user": "CLOUDUSER-01", "inline": True, "password": OTHER}
    r.bridge.call("cloud_connect", json.dumps(args))
    r.sim.run(20)
    assert r.link().proven is True and r.hosts[0].session.proven is True and len(r.hosts) == 1


def test_the_row_does_not_keep_finding_account_sets_when_the_host_turns_slow_after_pairing(rig):
    r = rig(lambda n: (5, _login) if n == 0 else None)
    r.sim.run(20)
    host = r.hosts[0]
    host.pair = "paired"
    r.sim.run(25)
    assert r.status()["step"] == "finding"
    host.session.on_disconnected(3, 12)                    # 安装会话自己注销
    host.changed()
    r.sim.run(400)
    assert host.session.state is State.RETRY_WAIT and "step" not in r.status()


def test_a_stop_for_an_unclear_reason_does_not_keep_a_restart_from_connecting(rig):
    r = rig(lambda n: None, seen=True)
    r.sim.run(400)
    assert len(r.opened) == 2 and r.status()["state"] == "login_failed" and r.link().halted == ""
    assert r.bridge._cloud_host is None and r.bridge.cloud_autoconnect() is True


def test_an_unclear_stop_leaves_an_earlier_refusal_in_place(rig, tmp_path):
    r = rig(lambda n: None, seen=True)
    _store(tmp_path).set_halted(HOST, "login", reason="password")   # 人点了重新连接、这次又说不清
    r.sim.run(400)
    assert (r.link().halted, r.link().login_reason) == ("login", "password")


def test_the_password_is_not_changed_while_the_old_ones_record_cannot_be_cleared(tmp_path, vault, monkeypatch):
    generic, _domain = vault
    _connect(tmp_path)
    _store(tmp_path).set_halted(HOST, "", proven=True)
    store = _store(tmp_path)

    def held(*_args):
        raise PermissionError

    monkeypatch.setattr(link_store.os, "replace", held)
    assert _connect(tmp_path, store, password=OTHER) == {"ok": False, "code": "save_failed"}
    assert [item[1] for item in generic.values()] == [PASSWORD]


def test_typing_a_password_takes_the_mark_off_the_running_connection_at_once(rig, tmp_path):
    r = rig(lambda n: (5, _login), proven=True, seen=True)
    r.sim.run(10)
    old = r.hosts[0]
    r.bridge._job = lambda work, after=None, **_more: {"job": "x"}   # 后台还没做
    args = {"host": HOST, "port": 3390, "user": "CLOUDUSER-01", "inline": True}
    r.bridge.call("cloud_connect", json.dumps(args))
    assert old.session.proven is True
    r.bridge.call("cloud_connect", json.dumps({**args, "password": OTHER}))
    assert old.session.proven is False


def test_only_a_person_clears_the_count():
    now, opened = [0.0], []
    s = CloudSession(lambda: opened.append(1), lambda: None, lambda: now[0])
    s.keep = True

    def overdue():
        now[0] += 120
        assert s.connect_overdue() is True

    s.connect()
    overdue()
    s.user_close()
    assert s.reconnect() is True
    overdue()
    assert s.state is State.HALTED and s.snapshot().unclear is True
    s.connect()
    overdue()
    assert s.state is State.RETRY_WAIT
    now[0] += 5
    s.tick()
    _login(s)
    s.on_disconnected(516, 0)
    s.proven = False
    assert s.reconnect() is True
    overdue()
    assert s.state is State.RETRY_WAIT                     # 登录成功过一次，也从头数
