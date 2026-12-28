"""云端 Express 连接窗口的状态机与原因码（``companion.cloud_link.session`` / ``reasons`` / ``window``）。

守住：未连接 → 正在连接 → 已连接；登录失败、被挤停住、不自动重连，点「连接」才再连；普通断线按 1、2、4、8、15 分钟退避，
稳定 10 分钟后清零；人关窗不重连、之后的断开事件不改结果；原因码按微软文档与 11-15 实测映射；
设置控件只经正式属性、密码只进 ClearTextPassword、没有非脚本接口设置就不连；非 Windows 构造窗口抛明确错误。"""
from __future__ import annotations

import os
import sys

import pytest

from companion.cloud_link import own_session, reasons, session, window
from companion.cloud_link.reasons import Outcome
from companion.cloud_link.session import CloudSession, State


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Harness:
    def __init__(self):
        self.clock = Clock()
        self.opened = 0
        self.closed = 0
        self.s = CloudSession(self._open, self._close, self.clock)

    def _open(self):
        self.opened += 1

    def _close(self):
        self.closed += 1

    def login(self):
        self.s.on_connected()
        self.s.on_login_complete()


@pytest.fixture
def h():
    return Harness()


# ---------------- reasons ----------------

@pytest.mark.parametrize("disc, ext, expected", [
    (3, 5, Outcome.REPLACED),                 # 11-15 实测：客户端 3 +「已与远程计算机建立了另一个连接」
    (0, 5, Outcome.REPLACED),
    (2055, 0, Outcome.LOGIN_FAILED),          # 11-15 实测：不写域时 2055
    (2567, 0, Outcome.LOGIN_FAILED),
    (2823, 0, Outcome.LOGIN_FAILED),
    (3079, 0, Outcome.LOGIN_FAILED),
    (3335, 0, Outcome.LOGIN_FAILED),
    (3591, 0, Outcome.LOGIN_FAILED),
    (3847, 0, Outcome.LOGIN_FAILED),
    (4615, 0, Outcome.LOGIN_FAILED),
    (5639, 0, Outcome.LOGIN_FAILED),
    (5895, 0, Outcome.LOGIN_FAILED),
    (6151, 0, Outcome.DROPPED),               # 联系不上验证密码的域：说不清，session 看这组密码成功过没有（D-232）
    (6151, 7, Outcome.LOGIN_FAILED),
    (8455, 0, Outcome.LOGIN_FAILED),
    (3, 7, Outcome.LOGIN_FAILED),
    (3, 8, Outcome.LOGIN_FAILED),
    (3, 9, Outcome.LOGIN_FAILED),
    (3, 10, Outcome.LOGIN_FAILED),
    (3, 768, Outcome.LOGIN_FAILED),
    (1, 0, Outcome.USER_CLOSED),
    (2, 0, Outcome.USER_CLOSED),
    (3, 1, Outcome.USER_CLOSED),
    (3, 2, Outcome.USER_CLOSED),
    (3, 11, Outcome.USER_CLOSED),
    (3, 12, Outcome.USER_CLOSED),
    (3, 0, Outcome.REMOTE_ENDED),             # 服务器断开、没有扩展原因：停住不重连（11-30 宁停不挤）
    (3, 3, Outcome.DROPPED),                  # 空闲超时：没人在用，照旧重连
    (3, 4, Outcome.DROPPED),                  # 登录超时：同上
    (3, 6, Outcome.REMOTE_ENDED),
    (3, 266, Outcome.REMOTE_ENDED),           # 授权类：服务器那边的事，停住等人
    (3, 4500, Outcome.REMOTE_ENDED),
    (0, 0, Outcome.DROPPED),
    (264, 0, Outcome.DROPPED),
    (516, 0, Outcome.DROPPED),
    (520, 0, Outcome.DROPPED),
    (1796, 0, Outcome.DROPPED),
    (2308, 0, Outcome.DROPPED),
    (6919, 0, Outcome.DROPPED),
    (99999, 0, Outcome.DROPPED),
    (None, None, Outcome.DROPPED),
])
def test_classify_disconnect(disc, ext, expected):
    assert reasons.classify_disconnect(disc, ext) is expected


def test_replaced_wins_over_login_code_and_local_request_wins_over_all():
    assert reasons.classify_disconnect(2055, 5) is Outcome.REPLACED
    for disc, ext in ((3, 5), (2055, 0), (3, 0), (1, 0)):
        assert reasons.classify_disconnect(disc, ext, local_requested=True) is Outcome.USER_CLOSED


@pytest.mark.parametrize("code", [-1, 0, 1, 2, -1073741714, -1073741715, -1073741276,
                                  0xC000006E, 0xC000006D, 0xC0000224, 0xFFFFFFFF])
def test_logon_error_failures(code):
    assert reasons.logon_error_is_failure(code)


@pytest.mark.parametrize("code", [-2, -3, -4, -5, -6, -7, 3, 0xFFFFFFFB, 42])
def test_logon_error_informational(code):
    assert not reasons.logon_error_is_failure(code)


@pytest.mark.parametrize("code", [0, 1, 2, 3, 4, 5, 6, 7, 100])
def test_fatal_is_dropped(code):
    assert reasons.classify_fatal(code) is Outcome.DROPPED


def test_signed32():
    assert reasons.signed32(0xFFFFFFFF) == -1
    assert reasons.signed32(-5) == -5
    assert reasons.signed32(7) == 7


def test_reason_name():
    assert reasons.reason_name(3, 5) == "disconnectReasonByServer/exDiscReasonReplacedByOtherConnection"
    assert reasons.reason_name(2055) == "SSL_ERR_LOGON_FAILURE"
    assert reasons.reason_name(3, 9) == "disconnectReasonByServer/exDiscReasonServerInsufficientPrivileges"
    assert reasons.reason_name(516, 4500) == "disc_516/ext_4500"


# ---------------- session ----------------

def test_retry_delay_series():
    assert [session.retry_delay(i) for i in range(-1, 8)] == [60, 60, 120, 240, 480, 900, 900, 900, 900]


def test_initial_and_connect_flow(h):
    assert h.s.state is State.IDLE and h.opened == 0
    assert h.s.connect() is True
    assert h.s.state is State.CONNECTING and h.opened == 1
    assert h.s.connect() is False and h.opened == 1          # 正在连接时再点不重复起
    h.s.on_connected()
    assert h.s.state is State.CONNECTING                     # 网络通了还没登录完
    h.s.on_login_complete()
    assert h.s.state is State.CONNECTED
    assert h.s.connect() is False and h.opened == 1
    assert h.s.seconds_until_retry() is None


def test_login_complete_ignored_when_not_connecting(h):
    h.s.on_login_complete()
    assert h.s.state is State.IDLE


@pytest.mark.parametrize("disc, ext, halt", [(3, 5, Outcome.REPLACED), (2055, 0, Outcome.LOGIN_FAILED),
                                             (3, 9, Outcome.LOGIN_FAILED)])
def test_halt_no_auto_reconnect(h, disc, ext, halt):
    h.s.connect()
    h.login()
    assert h.s.on_disconnected(disc, ext) is halt
    snap = h.s.snapshot()
    assert snap.state is State.HALTED and snap.halt is halt and snap.retry_at is None
    h.clock.now += 10 * 3600
    assert h.s.tick() is False and h.opened == 1             # 永不自己再连
    assert h.s.seconds_until_retry() is None
    assert h.s.connect() is True and h.opened == 2           # 人点「连接」才连，标记清掉
    assert h.s.snapshot().halt is None and h.s.state is State.CONNECTING


def test_login_failure_during_connecting(h):
    h.s.connect()
    h.s.on_disconnected(2055, 0)
    assert h.s.state is State.HALTED and h.s.snapshot().halt is Outcome.LOGIN_FAILED


def test_logon_error_halts_and_closes(h):
    h.s.connect()
    h.s.on_connected()
    h.s.on_logon_error(0)                                    # 密码不对
    assert h.s.state is State.HALTED and h.s.snapshot().halt is Outcome.LOGIN_FAILED
    assert h.closed == 1
    h.s.on_login_complete()                                  # 之后的事件不改结果
    assert h.s.state is State.HALTED
    h.s.on_disconnected(1, 0)
    assert h.s.state is State.HALTED and h.s.snapshot().halt is Outcome.LOGIN_FAILED
    h.clock.now += 3600
    assert h.s.tick() is False and h.opened == 1


def test_logon_error_informational_does_nothing(h):
    h.s.connect()
    h.s.on_logon_error(-5)                                   # 会话争用框：框给人看，状态不变
    h.s.on_logon_error(3)
    assert h.s.state is State.CONNECTING and h.closed == 0
    h.s.on_logon_error(0)
    h.s.on_logon_error(-5)
    assert h.s.state is State.HALTED


def test_logon_error_ignored_when_idle(h):
    h.s.on_logon_error(0)
    assert h.s.state is State.IDLE and h.closed == 0


def test_dropped_backoff_series(h):
    h.s.connect()
    h.login()
    expected = [60, 120, 240, 480, 900, 900, 900]
    for i, delay in enumerate(expected):
        assert h.s.on_disconnected(264, 0) is Outcome.DROPPED
        assert h.s.state is State.RETRY_WAIT
        assert h.s.seconds_until_retry() == delay
        h.clock.now += delay - 1
        assert h.s.tick() is False
        assert h.s.seconds_until_retry() == 1
        h.clock.now += 1
        assert h.s.tick() is True
        assert h.s.state is State.CONNECTING and h.opened == i + 2
    assert h.s.snapshot().attempt == len(expected)


def test_connect_failures_before_login_keep_backing_off(h):
    h.s.connect()
    h.s.on_disconnected(516, 0)                              # 连不上
    assert h.s.seconds_until_retry() == 60
    h.clock.now += 60
    h.s.tick()
    h.s.on_disconnected(264, 0)
    assert h.s.seconds_until_retry() == 120


def test_backoff_resets_only_after_stable(h):
    h.s.connect()
    h.login()
    h.s.on_disconnected(264, 0)
    h.clock.now += 60
    h.s.tick()
    h.login()
    h.clock.now += session.STABLE_SECONDS - 1                # 连上没满 10 分钟就掉：接着退避
    h.s.on_disconnected(264, 0)
    assert h.s.seconds_until_retry() == 120
    h.clock.now += 120
    h.s.tick()
    h.login()
    h.clock.now += session.STABLE_SECONDS                    # 稳定满 10 分钟：清零
    h.s.on_disconnected(264, 0)
    assert h.s.seconds_until_retry() == 60


def test_user_connect_during_retry_wait_connects_now(h):
    h.s.connect()
    h.login()
    h.s.on_disconnected(264, 0)
    h.s.on_disconnected(264, 0)                                # 已在等，重复的事件不再加
    assert h.s.snapshot().attempt == 1
    assert h.s.connect() is True and h.opened == 2
    assert h.s.snapshot().attempt == 0


def test_fatal_error_backs_off_and_closes(h):
    h.s.connect()
    h.s.on_fatal_error(3)
    assert h.s.state is State.RETRY_WAIT and h.closed == 1
    assert h.s.seconds_until_retry() == 60
    h.s.on_fatal_error(3)                                    # 已不在连：忽略
    assert h.closed == 1


def test_user_close_no_reconnect(h):
    h.s.connect()
    h.login()
    h.s.user_close()
    assert h.s.state is State.IDLE and h.closed == 1
    assert h.s.snapshot().last_outcome is Outcome.USER_CLOSED
    assert h.s.on_disconnected(1, 0) is Outcome.USER_CLOSED  # 控件随后报的断开
    assert h.s.on_disconnected(3, 0) is Outcome.USER_CLOSED
    assert h.s.state is State.IDLE
    h.clock.now += 24 * 3600
    assert h.s.tick() is False and h.opened == 1


def test_user_close_while_waiting_or_halted(h):
    h.s.connect()
    h.s.on_disconnected(264, 0)
    h.s.user_close()
    assert h.s.state is State.IDLE and h.closed == 0         # 控件早已断开，不再调关闭
    h.clock.now += 3600
    assert h.s.tick() is False
    h.s.connect()
    h.s.on_disconnected(3, 5)
    h.s.user_close()
    assert h.s.state is State.IDLE and h.s.snapshot().halt is None


def test_remote_logoff_is_user_close(h):
    h.s.connect()
    h.login()
    assert h.s.on_disconnected(3, 12) is Outcome.USER_CLOSED
    assert h.s.state is State.IDLE
    h.clock.now += 3600
    assert h.s.tick() is False


def test_open_failure_returns_to_idle():
    clock = Clock()

    def boom():
        raise window.NonScriptableUnavailable("x")

    s = CloudSession(boom, lambda: None, clock)
    with pytest.raises(window.NonScriptableUnavailable):
        s.connect()
    assert s.state is State.IDLE and s.snapshot().last_reason == "open_failed_NonScriptableUnavailable"
    clock.now += 3600
    assert s.tick() is False


# ---------------- window：不依赖 Windows 的部分 ----------------

class FakeAx:
    def __init__(self, missing=(), refuse=()):
        self.props = {}
        self.subs = {}
        self.missing = set(missing)
        self.refuse = set(refuse)

    def setProperty(self, name, value):  # noqa: N802
        if name in self.refuse:
            return False
        self.props[name] = value
        return True

    def querySubObject(self, name):  # noqa: N802
        if name in self.missing:
            return None
        return self.subs.setdefault(name, FakeAx(refuse=self.refuse))


PARAMS = window.ConnectParams.make(host="198.51.100.7", port=3390, user="CLOUDUSER-01",
                                   domain="example", tunnel_drive="x:")


def test_connect_params_validation():
    assert PARAMS.host == "198.51.100.7" and PARAMS.port == 3390
    assert PARAMS.user == "CLOUDUSER-01" and PARAMS.domain == "example" and PARAMS.tunnel_drive == "X"
    with pytest.raises(Exception):
        window.ConnectParams.make(host="bad host\n", port=1, user="u", domain="", tunnel_drive="X")
    with pytest.raises(Exception):
        window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="C")
    with pytest.raises(Exception):
        window.ConnectParams.make(host="h", port=3389, user="u", domain="", tunnel_drive="X", width=100)


def test_apply_settings_properties_and_password_only_in_cleartext():
    ax, calls = FakeAx(), []
    window.apply_settings(ax, PARAMS, "s3cret!", nonscriptable=lambda a, ns: calls.append((a, ns)))
    assert ax.props == {"Server": "198.51.100.7", "UserName": "CLOUDUSER-01", "Domain": "example",
                        "DesktopWidth": 1280, "DesktopHeight": 800, "ColorDepth": 16}
    adv = ax.subs["AdvancedSettings9"]
    assert adv.props == {"RDPPort": 3390, "AuthenticationLevel": 0, "EnableAutoReconnect": False,
                         "RedirectClipboard": False, "RedirectPrinters": False, "RedirectPorts": False,
                         "RedirectSmartCards": False, "RedirectDrives": False, "ClearTextPassword": "s3cret!"}
    assert calls == [(ax, window.NonScriptable(enable_credssp=True, drive="X"))]
    leaked = [k for k, v in ax.props.items() if v == "s3cret!"]
    assert leaked == []


def test_apply_settings_sets_the_start_program_only_when_given():
    """段 ③ a 路径 A：安装连接把安装命令放进 SecuredSettings 的 StartProgram；平常的连接不碰，上一次设过的用空串清掉。"""
    ax = FakeAx()
    window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None)
    assert not any(name.startswith("SecuredSettings") for name in ax.subs)
    ax = FakeAx(missing={"SecuredSettings3"})
    window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None, start_program="powershell -File x.ps1")
    assert ax.subs["SecuredSettings2"].props == {"StartProgram": "powershell -File x.ps1", "WorkDir": ""}
    window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None, start_program="")
    assert ax.subs["SecuredSettings2"].props["StartProgram"] == ""
    ax = FakeAx(missing=set(window.SECURED_SETTINGS))
    with pytest.raises(window.ControlSettingError, match="SecuredSettings"):
        window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None, start_program="p")
    assert "ClearTextPassword" not in ax.subs["AdvancedSettings9"].props   # 设不进去就不连、不交密码


def test_every_ordinary_connect_carries_the_program_that_names_the_session_of_cc():
    ax = FakeAx()                                           # RemoteApp 类型：主机把它和会计的桌面登录分开算（12-26 实测）
    window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None, remote_app=True)
    assert ax.subs["RemoteProgram"].props == {"RemoteProgramMode": True}
    called = []
    ax.subs["RemoteProgram"].call = lambda *args: called.append(args)
    window.start_app(ax, own_session.APP)
    program, args = own_session.APP
    assert called == [("ServerStartProgram", program, "", "", False, args, True)] and program == "C:\\Windows\\System32\\cmd.exe"
    assert args.startswith('/c set "PEARNLY_CC_SESSION=0"&& start "" "%APPDATA%') and args.endswith('Startup\\CC.lnk"')
    assert window.install_app("powershell -File x.ps1") == (program, "/c powershell -File x.ps1")
    ax = FakeAx(missing={"RemoteProgram"})
    with pytest.raises(window.ControlSettingError, match="RemoteProgramMode"):
        window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None, remote_app=True)
    assert "ClearTextPassword" not in ax.subs["AdvancedSettings9"].props


def test_the_session_of_cc_itself_comes_back_when_the_host_ends_it():
    for keep, state in ((False, State.HALTED), (True, State.RETRY_WAIT)):
        s = CloudSession(lambda: None, lambda: None, lambda: 0.0)
        s.keep = keep
        s.connect()
        s.on_login_complete()
        s.on_disconnected(3, 0)                             # 服务器断开、原因不明
        assert s.state is state, keep
    s = CloudSession(lambda: None, lambda: None, lambda: 0.0)
    s.keep = True
    s.connect()
    s.on_login_complete()
    s.on_disconnected(3, 5)                                 # 被另一台电脑上的 CC 接走：照旧停住，两台不来回抢
    assert s.state is State.HALTED and s.snapshot().halt is Outcome.REPLACED


def test_apply_settings_falls_back_to_older_advanced_settings():
    ax = FakeAx(missing={"AdvancedSettings9", "AdvancedSettings8"})
    window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None)
    assert list(ax.subs) == ["AdvancedSettings7"]
    ax = FakeAx(missing=set(window.ADVANCED_SETTINGS))
    with pytest.raises(window.ControlSettingError, match="AdvancedSettings"):
        window.apply_settings(ax, PARAMS, "pw", nonscriptable=lambda a, ns: None)


def test_apply_settings_refuses_without_nonscriptable_or_password():
    ax = FakeAx()
    with pytest.raises(window.NonScriptableUnavailable):
        window.apply_settings(ax, PARAMS, "pw", nonscriptable=None)
    assert ax.props == {}                                    # 一项都没写
    with pytest.raises(ValueError):
        window.apply_settings(ax, PARAMS, "", nonscriptable=lambda a, ns: None)


def test_apply_settings_stops_when_a_property_is_refused_and_password_not_set():
    ax = FakeAx(refuse={"RedirectClipboard"})
    with pytest.raises(window.ControlSettingError, match="RedirectClipboard") as info:
        window.apply_settings(ax, PARAMS, "pw-xyz", nonscriptable=lambda a, ns: None)
    assert "pw-xyz" not in str(info.value)
    assert "ClearTextPassword" not in ax.subs["AdvancedSettings9"].props


def test_apply_settings_nonscriptable_failure_blocks_password():
    ax = FakeAx()

    def fail(a, ns):
        raise window.NonScriptableUnavailable("drive")

    with pytest.raises(window.NonScriptableUnavailable):
        window.apply_settings(ax, PARAMS, "pw", nonscriptable=fail)
    assert "ClearTextPassword" not in ax.subs["AdvancedSettings9"].props


def test_event_router_forwards(h, caplog):
    changes = []
    ext = {"v": 5}
    router = window.EventRouter(h.s, read_extended=lambda: ext["v"], describe=lambda d, e: f"desc {d}/{e}",
                                on_change=lambda snap, desc: changes.append((snap.state, desc)))
    h.s.connect()
    router.on_connecting()
    router.on_connected()
    router.on_login_complete()
    assert h.s.state is State.CONNECTED
    with caplog.at_level("INFO"):
        router.on_disconnected(3)
    assert h.s.state is State.HALTED and h.s.snapshot().halt is Outcome.REPLACED
    assert changes[-1] == (State.HALTED, "desc 3/5")
    assert "desc 3/5" not in caplog.text                     # 系统说明只给界面，不进日志
    h.s.connect()
    ext["v"] = 0
    router.on_logon_error(0xFFFFFFFF)
    assert h.s.snapshot().halt is Outcome.LOGIN_FAILED
    h.s.connect()
    router.on_fatal_error(7)
    assert h.s.state is State.RETRY_WAIT


def test_event_router_tolerates_control_read_errors(h):
    def bad(*args):
        raise RuntimeError("gone")

    router = window.EventRouter(h.s, read_extended=bad, describe=bad, on_change=lambda s, d: None)
    h.s.connect()
    router.on_disconnected(2055)
    assert h.s.snapshot().halt is Outcome.LOGIN_FAILED


@pytest.mark.skipif(window.available(), reason="Windows 上走下面的真控件用例")
def test_window_construct_raises_off_windows():
    with pytest.raises(window.WindowUnavailable):
        window.CloudWindow(PARAMS, password_provider=lambda: "pw", nonscriptable=None)


@pytest.fixture
def qt_app():
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


# ---------------- window：假的控件宿主（任何平台都跑，核窗口与宿主之间的调用） ----------------

class FakeControl(FakeAx):
    def __init__(self, log, **kw):
        super().__init__(**kw)
        self.log = log
        self.connected = 0

    def property(self, name):
        self.log.append(("get", name))
        return {"Connected": self.connected, "ExtendedDisconnectReason": 5}.get(name)

    def call(self, name, *args):
        self.log.append(("call", name) + args)
        if name == "Connect":
            self.connected = 1
        if name == "GetErrorDescription":
            return "desc %d/%d" % args
        return None


class FakeHost:
    def __init__(self, hwnd, width, height, *, router, log, refuse=()):
        self.args = (hwnd, width, height)
        self.router = router
        self.log = log
        self.control = FakeControl(log, refuse=refuse)
        self.closed = 0
        self.sizes = []

    def resize(self, width, height):
        self.sizes.append((width, height))

    def close(self):
        self.closed += 1
        self.control = None
        self.log.append(("host-close",))


def _fake_window(monkeypatch, *, nonscriptable=lambda c, ns: None, refuse=(), changes=None):
    monkeypatch.setattr(window, "available", lambda: True)
    log, hosts = [], []

    def factory(hwnd, width, height, *, router):
        hosts.append(FakeHost(hwnd, width, height, router=router, log=log, refuse=refuse))
        return hosts[-1]

    w = window.CloudWindow(PARAMS, password_provider=lambda: log.append(("password",)) or "pw-1",
                           nonscriptable=nonscriptable, host_factory=factory,
                           on_change=(lambda s, d: changes.append((s.state, d))) if changes is not None else None)
    return w, hosts[0], log


def test_window_builds_the_host_on_its_own_native_window(qt_app, monkeypatch):
    w, host, _ = _fake_window(monkeypatch)
    hwnd, width, height = host.args
    assert hwnd == int(w.winId()) and width >= 1 and height >= 1
    assert host.router is w.events
    w.close()


def test_window_connects_only_after_every_setting_went_in(qt_app, monkeypatch):
    seen = []
    w, host, log = _fake_window(monkeypatch, nonscriptable=lambda c, ns: seen.append((c, ns)))
    control = host.control
    assert w.connect_now() is True
    assert seen == [(control, window.NonScriptable(enable_credssp=True, drive="X"))]
    assert control.subs["AdvancedSettings9"].props["ClearTextPassword"] == "pw-1"
    assert log[-1] == ("call", "Connect")
    w.close()


@pytest.mark.parametrize("case", ["property", "nonscriptable"])
def test_window_does_not_connect_when_a_setting_fails(qt_app, monkeypatch, case):
    def refuse_ns(c, ns):
        raise window.NonScriptableUnavailable("drive")

    kwargs = {"refuse": {"RedirectDrives"}} if case == "property" else {"nonscriptable": refuse_ns}
    w, host, log = _fake_window(monkeypatch, **kwargs)
    with pytest.raises((window.ControlSettingError, window.NonScriptableUnavailable)):
        w.connect_now()
    assert ("call", "Connect") not in log
    assert "ClearTextPassword" not in host.control.subs["AdvancedSettings9"].props
    assert w.session.state is State.IDLE
    w.close()


def test_window_events_reach_the_session_and_read_the_control(qt_app, monkeypatch):
    changes = []
    w, host, log = _fake_window(monkeypatch, changes=changes)
    w.connect_now()
    host.router.on_connected()
    host.router.on_login_complete()
    assert w.session.state is State.CONNECTED
    host.router.on_disconnected(3)                           # 扩展原因 5：被挤
    assert w.session.snapshot().halt is Outcome.REPLACED
    assert ("get", "ExtendedDisconnectReason") in log and ("call", "GetErrorDescription", 3, 5) in log
    assert w.last_description == "desc 3/5" and changes[-1] == (State.HALTED, "desc 3/5")
    w.close()


def test_closing_the_window_disconnects_then_closes_the_host(qt_app, monkeypatch):
    w, host, log = _fake_window(monkeypatch)
    w.connect_now()
    host.router.on_login_complete()
    w.close()
    assert log[-3:] == [("get", "Connected"), ("call", "Disconnect"), ("host-close",)]
    assert host.closed == 1 and w.session.snapshot().last_outcome is Outcome.USER_CLOSED
    with pytest.raises(window.WindowUnavailable):           # 控件已放掉：不会再碰它，也不连
        w.connect_now()
    assert ("call", "Connect") not in log[log.index(("host-close",)):]


def test_the_window_fits_the_remote_screen_one_to_one_and_cannot_grow(qt_app, monkeypatch):
    # 11-28 用户：云端窗口去掉四周灰边、不像画中画，点击准优先（画面一比一、不缩放）
    w, host, _ = _fake_window(monkeypatch)
    w.show()
    w.resize(1900, 1200)   # 拉不大：固定大小
    qt_app.processEvents()
    ratio = float(w.devicePixelRatioF() or 1.0)
    assert (w.width(), w.height()) == window.fitted_size(PARAMS.width, PARAMS.height, ratio)
    assert w.minimumSize() == w.maximumSize()
    assert all(size == (PARAMS.width, PARAMS.height) for size in host.sizes)   # 控件始终是远程分辨率本身
    w.close()


@pytest.mark.parametrize("ratio,expected", [(1.0, (1280, 800)), (1.5, (854, 534)), (1.25, (1024, 640)),
                                            (2.0, (640, 400)), (0, (1280, 800))])
def test_the_logical_size_is_the_remote_resolution_divided_by_the_screen_scale(ratio, expected):
    assert window.fitted_size(1280, 800, ratio) == expected


def test_host_failure_is_window_unavailable(qt_app, monkeypatch):
    from companion.cloud_link import ax_host

    monkeypatch.setattr(window, "available", lambda: True)

    def factory(*a, **kw):
        raise ax_host.AxUnavailable("AtlAxGetControl 80004005")

    with pytest.raises(window.WindowUnavailable, match="AtlAxGetControl"):
        window.CloudWindow(PARAMS, password_provider=lambda: "pw", nonscriptable=None, host_factory=factory)


# ---------------- window：只在 Windows（有 comtypes 与远程桌面控件）上跑 ----------------

# 真窗口要有交互桌面：CI（QT_QPA_PLATFORM=offscreen，runner 不在交互会话里）的窗口句柄是假的，原生子窗口建不出来（CreateWindowEx 1400）。
# 这两条只在交互会话里手动跑；真机验证见预检脚本。
windows_only = pytest.mark.skipif(
    not window.available() or os.environ.get("QT_QPA_PLATFORM", "") == "offscreen",
    reason="需要 Windows 交互桌面、PySide6 与 comtypes")


@windows_only
def test_window_minimized_titled_and_closing_is_disconnect(qt_app):
    opened = []
    w = window.CloudWindow(PARAMS, password_provider=lambda: opened.append(1) or "pw",
                           nonscriptable=lambda a, ns: (_ for _ in ()).throw(window.NonScriptableUnavailable("x")))
    assert w.windowTitle() == window.WINDOW_TITLE
    w.showMinimized()
    qt_app.processEvents()
    assert w.isMinimized() and w.isVisible()
    assert w.session.state is State.IDLE
    w.close()
    assert w.session.snapshot().last_outcome is Outcome.USER_CLOSED
    assert w._host.closed


@windows_only
def test_window_events_drive_session(qt_app):
    w = window.CloudWindow(PARAMS, password_provider=lambda: "pw", nonscriptable=lambda a, ns: None)
    w.session._open = lambda: None                           # 不真连：只验事件转发
    w.session.connect()
    w.events.on_connected()
    w.events.on_login_complete()
    assert w.session.state is State.CONNECTED
    w.events.on_disconnected(3)
    assert w.session.state in (State.RETRY_WAIT, State.HALTED)
    w.close()
    assert w.session.state is State.IDLE


def test_module_imports_off_windows():
    assert "云端 Express" in window.WINDOW_TITLE
    if sys.platform != "win32":
        assert not window.available()


def test_window_halts_a_connection_that_never_reports_and_tells_the_page(qt_app, monkeypatch):
    """12-22 真机：控件等凭据时不发事件。每次起连接都开总超时；到点还在「正在连接」→ 按登录失败停住、通知上层；已登录的不动。"""
    from companion.cloud_link import session as session_mod

    changes = []
    w, host, log = _fake_window(monkeypatch, changes=changes)
    now = [0.0]
    w.session._clock = lambda: now[0]
    w.connect_now()
    assert w._deadline.isActive()
    w._connect_due()                                   # 没到点：不动
    assert w.session.state is State.CONNECTING and changes == []
    now[0] = session_mod.CONNECT_SECONDS + 1
    w._connect_due()
    snap = w.session.snapshot()
    assert (snap.state, snap.halt, snap.last_reason) == (State.HALTED, Outcome.LOGIN_FAILED, "connect_timeout")
    assert changes == [(State.HALTED, "")] and not w._deadline.isActive()
    w.connect_now()
    w.events.on_login_complete()
    assert not w._deadline.isActive()                  # 登录完成：超时停表
    now[0] += session_mod.CONNECT_SECONDS * 2
    w._connect_due()
    assert w.session.state is State.CONNECTED
    w.close()


def test_the_session_of_cc_itself_never_stops_for_a_host_that_is_slow_or_away():
    """RemoteApp 会话一直在线：断了 5 秒就连；打不开、登录到点没结果都按断线再试；到点没结果连着两次才停住（可能是密码不对）。"""
    from companion.cloud_link.session import CONNECT_SECONDS, CloudSession

    clock, opened, broken = Clock(), [], [False]

    def open_connection():
        opened.append(clock())
        if broken[0]:
            raise RuntimeError

    s = CloudSession(open_connection, lambda: None, clock)
    s.keep = True
    s.connect()
    waits = []
    for _ in range(15):                                      # 主机关着：每次都连不上
        s.on_disconnected(516, 0)
        waits.append(s.seconds_until_retry())
        clock.now += waits[-1]
        assert s.tick() is True
    assert waits == [5, 15, 30] + [60] * 10 + [300, 300]
    broken[0] = True                                         # 后台画面起不来：抛给窗口记一笔，下一次照样排着
    s.on_disconnected(516, 0)
    clock.now += 300
    with pytest.raises(RuntimeError):
        s.tick()
    assert s.state is State.RETRY_WAIT and s.seconds_until_retry() == 300
    broken[0] = False
    clock.now += 300
    s.tick()
    clock.now += CONNECT_SECONDS
    assert s.connect_overdue() is True and s.state is State.RETRY_WAIT
    clock.now += 300
    s.tick()
    clock.now += CONNECT_SECONDS
    assert s.connect_overdue() is True and s.state is State.HALTED and s.snapshot().halt is Outcome.LOGIN_FAILED


def test_the_session_says_whether_the_host_ended_it_or_the_line_dropped():
    from companion.cloud_link.session import CloudSession

    s = CloudSession(lambda: None, lambda: None, Clock())
    s.keep = True
    s.connect()
    s.on_login_complete()
    s.on_disconnected(516, 0)                                # 线路断了
    assert s.state is State.RETRY_WAIT and s.snapshot().ended_there is False
    s.connect()
    s.on_login_complete()
    s.on_disconnected(3, 12)                                 # 主机那头注销了会话
    assert s.state is State.RETRY_WAIT and s.snapshot().ended_there is True
    s.connect()
    assert s.snapshot().ended_there is False


# ---------------- 登录没成、说不清是主机慢还是密码不对（D-232） ----------------

def _kept(proven=False, keep=True):
    h = Harness()
    h.s.keep, h.s.proven = keep, proven
    h.s.connect()
    return h


def _overdue(h):
    h.clock.now += session.CONNECT_SECONDS
    assert h.s.connect_overdue() is True
    return h.s.state


def _again(h):
    h.clock.now += h.s.seconds_until_retry()
    assert h.s.tick() is True


@pytest.mark.parametrize("keep", [True, False])
def test_a_password_that_worked_before_is_tried_every_half_hour_and_never_stops_for_a_slow_host(keep):
    h = _kept(proven=True, keep=keep)
    for _ in range(5):
        assert _overdue(h) is State.RETRY_WAIT and h.s.seconds_until_retry() == 30 * 60
        h.clock.now += 30 * 60 - 1
        assert h.s.tick() is False                       # 不提前试
        _again(h)
    assert (h.opened, h.closed) == (6, 5)
    h.s.on_disconnected(2055, 0)                         # 真改了密码：当场停，之后也不算成功过
    assert h.s.state is State.HALTED and h.s.snapshot().halt is Outcome.LOGIN_FAILED and h.s.proven is False
    h.s.connect()
    _overdue(h)
    if keep:
        _again(h)
        _overdue(h)
    assert h.s.state is State.HALTED


def test_a_login_makes_the_password_a_known_one_and_other_drops_leave_it():
    h = _kept()
    assert _overdue(h) is State.RETRY_WAIT and h.s.seconds_until_retry() == 5
    _again(h)
    h.login()
    assert h.s.proven is True
    h.s.on_disconnected(516, 0)
    assert h.s.proven is True and h.s.seconds_until_retry() < 60   # 线路断了：照常很快重连
    _again(h)
    assert _overdue(h) is State.RETRY_WAIT and h.s.seconds_until_retry() == 30 * 60


@pytest.mark.parametrize("keep, tries", [(True, 2), (False, 1)])
def test_a_password_never_seen_to_work_still_stops_after_the_same_number_of_tries(keep, tries):
    h = _kept(keep=keep)
    for left in range(tries, 0, -1):
        assert _overdue(h) is (State.HALTED if left == 1 else State.RETRY_WAIT)
        if left > 1:
            _again(h)
    assert h.opened == tries and h.s.snapshot().halt is Outcome.LOGIN_FAILED


def test_a_timeout_after_the_host_took_over_the_login_is_only_a_slow_host_for_a_password_that_worked_before():
    h = _kept(proven=True)
    for _ in range(3):
        h.s.on_connected()
        h.s.on_logon_error(-2)
        assert _overdue(h) is State.RETRY_WAIT and h.s.seconds_until_retry() <= 30
        _again(h)
    assert "已接手=False" in h.s.progress and "已通=False" in h.s.progress   # 下一次连接从头记
    assert _overdue(h) is State.RETRY_WAIT and h.s.seconds_until_retry() == 30 * 60


@pytest.mark.parametrize("keep, tries", [(True, 2), (False, 1)])
def test_a_password_never_seen_to_work_stops_just_the_same_when_the_host_took_over_the_login(keep, tries):
    # 主会话 12-28：-2 说明密码已被接受只是推断，没成功过的正是最可能错的
    h = _kept(keep=keep)
    for left in range(tries, 0, -1):
        h.s.on_connected()
        h.s.on_logon_error(-2)
        assert _overdue(h) is (State.HALTED if left == 1 else State.RETRY_WAIT)
        if left > 1:
            _again(h)
    assert h.opened == tries


@pytest.mark.parametrize("disc, ext", [(3, 4), (6151, 0)])
def test_the_two_unclear_codes_follow_whether_the_password_worked_before(disc, ext):
    h = _kept(proven=True)
    assert h.s.on_disconnected(disc, ext) is Outcome.DROPPED and h.s.seconds_until_retry() == 30 * 60
    h = _kept()
    h.s.on_logon_error(-2)                               # 主机自己说等登录等到超时：接手过也照样计次
    assert h.s.on_disconnected(disc, ext) is Outcome.DROPPED and h.s.seconds_until_retry() == 5
    _again(h)
    assert h.s.on_disconnected(disc, ext) is Outcome.LOGIN_FAILED and h.s.state is State.HALTED
    h = _kept()
    h.login()
    assert h.s.on_disconnected(disc, ext) is Outcome.DROPPED and h.s.seconds_until_retry() == 5   # 登录之后断的不是密码的事


def test_codes_that_say_the_login_was_refused_still_win():
    assert not reasons.is_unclear(2055, 4) and not reasons.is_unclear(6151, 5) and not reasons.is_unclear(516, 0)
    assert reasons.reason_name(6151) == "SSL_ERR_NO_AUTHENTICATING_AUTHORITY"
