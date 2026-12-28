"""云端 Express 输一次记住、自动连、弹窗收密码、代录登录（第二阶段 D5）。
守住：页面带 ``inline: true`` 才用弹窗里填的密码（旧页面照旧弹原生小窗、交的密码不看）；不带密码时同一账号且本机存过就用存的、
否则回 ``password_required``；登录失败的状态带原因；CC 启动时存着连接与密码就自动连，上次被别处挤下线就不连（免得开机挤掉正在用的人），
人连上了清掉这个标记；「代录登录」页面交用户名密码只存桥本机。Windows 凭据管理器、连接窗口都是假的。"""
from __future__ import annotations

import json
import time
import types

import pytest

pytest.importorskip("PySide6.QtWidgets")   # 先导入：假凭据管理器会把 sys.platform 改成 win32，之后再导入 Qt 会走 Windows 的 DLL 路径

from companion.cloud_link import settings_link  # noqa: E402
from companion.cloud_link.reasons import Outcome  # noqa: E402
from companion.cloud_link.session import Snapshot, State  # noqa: E402

from test_cloud_settings_link import HOST, PASSWORD, _bridge, _connect, _store, _wait, vault  # noqa: E402,F401


# ── settings_link ────────────────────────────────────────────────────────────

def test_connect_without_a_password_uses_the_stored_one_for_the_same_account(tmp_path, vault):
    generic, _domain = vault
    _connect(tmp_path)
    stored = dict(generic)
    result = _connect(tmp_path, _store(tmp_path), password=None, port=3391)
    assert result == {"ok": True, "state": "idle", "host": HOST}
    assert generic == stored and _store(tmp_path).get(HOST).port == 3391   # 密码没动，端口改了照存


def test_connect_without_a_password_asks_for_one_when_nothing_matches(tmp_path, vault):
    assert _connect(tmp_path, None, password=None) == {"ok": False, "code": "password_required"}
    _connect(tmp_path)
    assert _connect(tmp_path, _store(tmp_path), password=None, user="OTHER") == {
        "ok": False, "code": "password_required"}
    generic, _domain = vault
    generic.clear()
    assert _connect(tmp_path, _store(tmp_path), password=None) == {"ok": False, "code": "password_required"}


@pytest.mark.parametrize("name, reason", [
    ("SSL_ERR_LOGON_FAILURE", "password"),
    ("SSL_ERR_NO_SUCH_USER", "password"),
    ("disconnectReasonByServer/exDiscReasonRdpEncInvalidCredentials", "password"),
    ("LOGON_FAILED_BAD_PASSWORD", "password"),
    ("SSL_ERR_PASSWORD_EXPIRED", "password_change"),
    ("STATUS_PASSWORD_MUST_CHANGE", "password_change"),
    ("SSL_ERR_ACCOUNT_LOCKED_OUT", "account"),
    ("disconnectReasonByServer/exDiscReasonServerInsufficientPrivileges", "account"),
    ("disc_123", ""),
])
def test_login_reason(name, reason):
    snapshot = Snapshot(State.HALTED, Outcome.LOGIN_FAILED, Outcome.LOGIN_FAILED, name, 0, None)
    assert settings_link.login_reason(snapshot) == reason


def test_status_says_why_the_login_failed(tmp_path, vault):
    _connect(tmp_path)
    session = types.SimpleNamespace(snapshot=lambda: Snapshot(State.HALTED, Outcome.LOGIN_FAILED, Outcome.LOGIN_FAILED,
                                                              "SSL_ERR_LOGON_FAILURE", 0, None))
    found = settings_link.status(_store(tmp_path), session)
    assert found["state"] == "login_failed" and found["reason"] == "password" and found["remembered"] is True
    assert PASSWORD not in json.dumps(found)


def test_link_store_keeps_the_replaced_mark_and_old_files_read_without_it(tmp_path, vault):
    _connect(tmp_path)
    assert _store(tmp_path).get(HOST).halted == ""
    assert "halted" not in (tmp_path / "cloud_link.json").read_text(encoding="utf-8")
    _store(tmp_path).set_halted(HOST, "replaced")
    assert _store(tmp_path).get(HOST).halted == "replaced"
    _store(tmp_path).set_halted(HOST, "whatever")
    assert _store(tmp_path).get(HOST).halted == ""


# ── 桥：弹窗收密码 ─────────────────────────────────────────────────────────────

def test_inline_connect_takes_the_dialog_password_without_a_native_window(tmp_path, vault):
    generic, _domain = vault
    holder = {}
    bridge = _bridge(tmp_path, holder)
    reply = bridge.call("cloud_connect", json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01",
                                                     "password": PASSWORD, "inline": True}))
    assert PASSWORD not in reply
    assert _wait(bridge, reply)["ok"] is True
    assert "asked" not in holder
    assert list(generic.values())[0][1] == PASSWORD


def test_inline_connect_without_a_password_uses_the_stored_one_or_asks_the_page(tmp_path, vault):
    holder = {}
    bridge = _bridge(tmp_path, holder)
    args = {"host": HOST, "port": 3390, "user": "CLOUDUSER-01", "inline": True}
    assert _wait(bridge, bridge.call("cloud_connect", json.dumps(args))) == {"ok": False, "code": "password_required"}
    _wait(bridge, bridge.call("cloud_connect", json.dumps({**args, "password": PASSWORD})))
    assert _wait(bridge, bridge.call("cloud_connect", json.dumps(args)))["ok"] is True
    assert "asked" not in holder
    assert json.loads(bridge.call("cloud_connect", json.dumps({**args, "password": ""}))) == {
        "ok": False, "code": "invalid", "field": "password"}
    assert json.loads(bridge.call("cloud_connect", json.dumps({**args, "user": " "}))) == {
        "ok": False, "code": "invalid", "field": "user"}


def test_old_pages_still_get_the_native_window_and_their_password_is_ignored(tmp_path, vault):
    generic, _domain = vault
    holder = {"login": ("CLOUDUSER-01", PASSWORD)}
    bridge = _bridge(tmp_path, holder)
    reply = bridge.call("cloud_connect", json.dumps({"host": HOST, "port": 3390, "user": "CLOUDUSER-01",
                                                     "password": "typed-in-page"}))
    assert _wait(bridge, reply)["ok"] is True
    assert [item[1] for item in holder["asked"]] == ["cloud_login_title"]
    assert list(generic.values())[0][1] == PASSWORD


# ── 桥：启动自动连 ─────────────────────────────────────────────────────────────

class _Host:
    def __init__(self, host, on_change):
        self.host, self.on_change, self.started, self.running = host, on_change, 0, False
        self.session = None

    def start(self):
        self.started += 1
        self.running = True

    def stop(self):
        self.running = False

    def request_forget(self, connection):
        pass


def _auto_bridge(tmp_path, holder):
    bridge = _bridge(tmp_path, holder)
    made = []
    bridge._cloud_host_new = lambda host, on_change: made.append(_Host(host, on_change)) or made[-1]
    bridge._refresh_cloud_package = lambda host: None
    return bridge, made


def test_autoconnect_starts_the_saved_link_once(tmp_path, vault):
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is True
    assert [(h.host, h.started) for h in made] == [(HOST, 1)]
    assert bridge.cloud_autoconnect() is False   # 已在连
    assert len(made) == 1


def test_autoconnect_skips_without_a_link_or_password_or_after_being_replaced(tmp_path, vault):
    generic, _domain = vault
    bridge, made = _auto_bridge(tmp_path, {})
    assert bridge.cloud_autoconnect() is False
    _connect(tmp_path)
    _store(tmp_path).set_halted(HOST, "replaced")
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is False
    _store(tmp_path).set_halted(HOST, "")
    generic.clear()
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is False and made == []


def test_a_link_rewritten_by_an_older_version_waits_for_a_person_and_then_connects_by_itself_again(tmp_path, vault):
    # 12-19 测试机 2：人断开过（halted=user），不认识这一键的 1.12.43 改写文件时把它丢了；装回新版后开机就把正在用的人挤掉
    _connect(tmp_path)
    store = _store(tmp_path)
    store.set_cloud_seen(HOST)
    store.set_halted(HOST, "user")
    path = tmp_path / "cloud_link.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for key in ("halted", "cloud_seen", "program"):
        raw["links"][0].pop(key, None)          # 1.12.49 及以前的 to_dict 只写它认识的键
    path.write_text(json.dumps(raw), encoding="utf-8")
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is False and made == []
    _store(tmp_path).set_cloud_seen(HOST)       # 人点了连接、云端 CC 报到
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is True and len(made) == 1


def test_being_replaced_is_remembered_and_cleared_on_connect(tmp_path, vault):
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, _made = _auto_bridge(tmp_path, holder)
    bridge.cloud_autoconnect()
    bridge._cloud_changed(Snapshot(State.HALTED, Outcome.REPLACED, Outcome.REPLACED, "x", 0, None))
    assert _store(tmp_path).get(HOST).halted == "replaced"
    holder["store"] = _store(tmp_path)
    bridge._cloud_changed(Snapshot(State.CONNECTING, None, None, "", 0, None))
    assert _store(tmp_path).get(HOST).halted == "replaced"
    bridge._cloud_changed(Snapshot(State.CONNECTED, None, None, "", 0, None))
    assert _store(tmp_path).get(HOST).halted == ""


def test_replaced_while_waiting_for_the_sign_out_still_says_sign_out_first(tmp_path, vault):
    # 12-18 主会话：挂着需先注销时被挤（人按提示用服务商登录程序进去注销）→ 状态仍带 install_logoff，页面不写账号已在别处登录
    _connect(tmp_path)
    _store(tmp_path).set_halted(HOST, "replaced")
    bridge, _made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    status = json.loads(bridge.call("cloud_status", "{}"))
    assert status["state"] == "replaced" and "install_logoff" not in status
    bridge._install_logoff.add(HOST)
    status = json.loads(bridge.call("cloud_status", "{}"))
    assert status["state"] == "replaced" and status.get("install_logoff") is True


def test_the_finding_step_does_not_outlive_the_connection(tmp_path, vault):
    # 云端 CC 还没报到就断开 / 被挤：行上不能一直转「查找账套」（那时也不出「重新连接」）
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    bridge.cloud_autoconnect()
    bridge._cloud_step = "finding"
    assert json.loads(bridge.call("cloud_status", "{}"))["step"] == "finding"
    _wait(bridge, bridge.call("cloud_disconnect", "{}"))
    assert "step" not in json.loads(bridge.call("cloud_status", "{}"))


# ── 桥：代录登录 ─────────────────────────────────────────────────────────────

def test_operator_login_from_the_dialog_is_stored_only_on_the_bridge(tmp_path, vault):
    _connect(tmp_path)
    vaulted = {}
    holder = {"store": _store(tmp_path)}
    bridge = _bridge(tmp_path, holder)
    bridge._cloud_cred_store = lambda target, user, password: vaulted.__setitem__(target, (user, password))
    reply = bridge.call("cloud_operator_authorize", json.dumps({"connection": "default", "inline": True,
                                                                "username": " EXPUSER ", "password": "exp-pass-1"}))
    assert json.loads(reply) == {"ok": True} and "exp-pass-1" not in reply
    assert vaulted == {f"Pearnly CC/cloud-express/{HOST}/default": ("EXPUSER", "exp-pass-1")}
    assert "asked" not in holder
    assert json.loads(bridge.call("cloud_operator_authorize", json.dumps(
        {"connection": "default", "inline": True, "username": "x"}))) == {"ok": False, "code": "invalid"}


def test_a_leftover_tunnel_drive_is_released_when_we_do_not_connect(tmp_path, vault, monkeypatch):
    # 11-25 测试机1 真机：CC 被强行结束后 Z: 一直留着，重启后被挤下线标记不自动连，盘还在
    from companion.cloud_link import host as host_mod

    released = []
    monkeypatch.setattr(host_mod, "release_stale_drive", lambda host, letter: released.append((host, letter)) or True)
    _connect(tmp_path)
    store = _store(tmp_path)
    store.set_tunnel_drive(HOST, "Z")
    store.set_halted(HOST, "replaced")
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is False and made == []
    assert released == [(HOST, "Z")]
    _store(tmp_path).set_halted(HOST, "")
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is True and released == [(HOST, "Z")]   # 要连：交给宿主接着用，不撤


def test_release_stale_drive_only_removes_our_own_mapping(tmp_path):
    from companion.cloud_link import host as host_mod
    from test_cloud_host import FakeDrives

    root = host_mod.tunnel_root(HOST, tmp_path)
    drives = FakeDrives(maps={"Z": "\\??\\" + str(root), "Y": "\\??\\C:\\elsewhere"})
    assert host_mod.release_stale_drive(HOST, "Y", drives=drives, base=tmp_path) is False
    assert host_mod.release_stale_drive(HOST, "", drives=drives, base=tmp_path) is False
    assert host_mod.release_stale_drive(HOST, "C:", drives=drives, base=tmp_path) is False
    assert host_mod.release_stale_drive(HOST, "z", drives=drives, base=tmp_path) is True
    assert ("unsubst", "Z") in drives.events and ("unsubst", "Y") not in drives.events
    assert host_mod.release_stale_drive(HOST, "Z", drives=None, base=tmp_path) in (False, True)   # 非 Windows：不抛


def test_an_unexplained_server_disconnect_is_remembered_and_blocks_autoconnect(tmp_path, vault):
    # 11-30 主会话：服务器断开、原因不明（disc 3 + 扩展 0 / 认不出）宁停不挤——不重连，重启也不自动连，连上后清掉
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, _made = _auto_bridge(tmp_path, holder)
    bridge.cloud_autoconnect()
    bridge._cloud_changed(Snapshot(State.HALTED, Outcome.REMOTE_ENDED, Outcome.REMOTE_ENDED, "x", 0, None))
    assert _store(tmp_path).get(HOST).halted == "remote"
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is False and made == []
    holder["store"] = _store(tmp_path)
    bridge2, _ = _auto_bridge(tmp_path, holder)
    bridge2._cloud_host = _made[0]
    bridge2._cloud_changed(Snapshot(State.CONNECTED, None, None, "", 0, None))
    assert _store(tmp_path).get(HOST).halted == ""


def test_an_unexplained_server_disconnect_halts_the_session_without_retrying():
    from companion.cloud_link.session import CloudSession

    opened = []
    session = CloudSession(lambda: opened.append(1), lambda: None, lambda: 0.0)
    session.connect()
    session.on_connected()
    session.on_disconnected(3, 0)
    snap = session.snapshot()
    assert snap.state is State.HALTED and snap.halt is Outcome.REMOTE_ENDED
    assert session.seconds_until_retry() is None and session.tick() is False and opened == [1]


# ── 停住后自动关连接窗口（11-30 用户：被挤后连接窗口成了大白屏） ─────────────────────────────────────────

class _Session:
    def __init__(self, snap):
        self.snap = snap

    def snapshot(self):
        return self.snap


def _halted(halt):
    return Snapshot(State.HALTED, halt, halt, "x", 0, None)


@pytest.mark.parametrize("halt,word", [
    (Outcome.REPLACED, "replaced"),
    (Outcome.LOGIN_FAILED, "login_failed"),
    (Outcome.REMOTE_ENDED, "idle"),
])
def test_a_halted_connection_closes_its_window_and_keeps_the_state(tmp_path, vault, halt, word):
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, made = _auto_bridge(tmp_path, holder)
    bridge._later = lambda ms, fn: fn()
    bridge.cloud_autoconnect()
    host = made[0]
    host.session = _Session(_halted(halt))
    bridge._cloud_changed(host.session.snap)
    assert host.running is False and bridge._cloud_host is None   # 窗口关了、宿主停了
    holder["store"] = _store(tmp_path)
    assert json.loads(bridge.call("cloud_status", "{}"))["state"] == word
    # 人点「断开」：停住的状态清掉
    _wait(bridge, bridge.call("cloud_disconnect", "{}"))
    assert bridge._cloud_halted is None


def test_a_connection_that_recovers_before_the_close_runs_is_kept(tmp_path, vault):
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, made = _auto_bridge(tmp_path, holder)
    later = []
    bridge._later = lambda ms, fn: later.append(fn)
    bridge.cloud_autoconnect()
    host = made[0]
    host.session = _Session(_halted(Outcome.REPLACED))
    bridge._cloud_changed(host.session.snap)
    host.session.snap = Snapshot(State.CONNECTING, None, None, "", 0, None)   # 人马上点了连接
    later.pop()()
    assert host.running is True and bridge._cloud_host is host


def test_being_pushed_out_while_installing_ends_the_install_without_blaming_the_provider(tmp_path, vault):
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, made = _auto_bridge(tmp_path, holder)
    bridge._later = lambda ms, fn: fn()
    bridge.cloud_autoconnect()
    host = made[0]
    bridge._auto_installing = host.host
    bridge._cloud_step = "installing"
    host.session = _Session(_halted(Outcome.REPLACED))
    bridge._cloud_changed(host.session.snap)
    assert bridge._auto_installing == "" and bridge._cloud_step == ""
    assert host.host not in bridge._install_blocked
    holder["store"] = _store(tmp_path)
    status = json.loads(bridge.call("cloud_status", "{}"))
    assert status["state"] == "replaced" and "install_blocked" not in status


def test_after_a_restart_a_link_pushed_out_last_time_still_says_so(tmp_path, vault):
    _connect(tmp_path)
    _store(tmp_path).set_halted(HOST, "replaced")
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is False
    assert json.loads(bridge.call("cloud_status", "{}"))["state"] == "replaced"


def test_a_server_disconnect_during_the_install_connection_is_left_to_the_install(tmp_path, vault):
    # 安装脚本跑完、会话随之注销可能报成服务器断开（原因不明）：不关窗、不结束安装，由安装流程回到平常连接
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, made = _auto_bridge(tmp_path, holder)
    bridge._later = lambda ms, fn: fn()
    bridge.cloud_autoconnect()
    host = made[0]
    bridge._auto_installing = host.host
    host.session = _Session(_halted(Outcome.REMOTE_ENDED))
    bridge._cloud_changed(host.session.snap)
    assert host.running is True and bridge._cloud_host is host and bridge._auto_installing == host.host


def test_an_old_round_does_not_finish_a_new_install_of_the_same_host(tmp_path, vault):
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    old, new = _Host(HOST, None), _Host(HOST, None)
    bridge._auto_installing, bridge._auto_install_host = HOST, new
    bridge._end_auto_install(old, "stopped")
    assert bridge._auto_installing == HOST and bridge._auto_install_host is new
    bridge._end_auto_install(new, "stopped")
    assert bridge._auto_installing == "" and bridge._auto_install_host is None


# ── 首装：云端 CC 从没报过时第一次连接直接就是安装连接（11-30 真机：先建的平常会话让 CC.lnk 没机会执行） ─────────

class _FreshHost(_Host):
    def __init__(self, host, on_change):
        super().__init__(host, on_change)
        self.root, self.drive, self.cloud_state = "Z:\\\\", "", None
        self.connects, self.programs, self.idle_starts = 0, [], 0
        self.session = _Session(Snapshot(State.IDLE, None, None, "", 0, None))

    def start(self, connect=True):
        self.started += 1
        self.running, self.drive = True, "Z:"
        if not connect:
            self.idle_starts += 1

    def connect_now(self):
        self.connects += 1
        return True

    def begin_pairing(self, lang="", ttl=None):
        return types.SimpleNamespace(token="7K3M-Q9TB-ABCD-EFGH-JKMN-PQRS-TVXX", expires=0)  # scan: fake

    def run_install_program(self, program):
        self.programs.append(program)
        return True

    def pairing_status(self):
        return {"state": "waiting"}


def _fresh_bridge(tmp_path, holder):
    bridge = _bridge(tmp_path, holder)
    made = []
    bridge._cloud_host_new = lambda host, on_change: made.append(_FreshHost(host, on_change)) or made[-1]
    bridge._refresh_cloud_package = lambda host: None
    bridge._cloud_prepare = lambda root, name: None
    bridge._later = lambda ms, fn: None
    return bridge, made


def test_a_link_the_cloud_cc_never_reported_from_starts_with_the_install_connection(tmp_path, vault):
    from PySide6.QtWidgets import QApplication

    _connect(tmp_path)
    bridge, made = _fresh_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge.cloud_autoconnect() is True
    host = made[0]
    assert host.idle_starts == 1 and host.connects == 0      # 先不建平常连接
    deadline = time.monotonic() + 5
    while not host.programs and time.monotonic() < deadline:   # 备包在后台
        QApplication.processEvents()
        time.sleep(0.01)
    assert len(host.programs) == 1 and host.programs[0].endswith(" -Logoff")
    bridge.shutdown()


def test_once_the_cloud_cc_reported_the_link_only_makes_plain_connections(tmp_path, vault):
    _connect(tmp_path)
    holder = {"store": _store(tmp_path)}
    bridge, made = _fresh_bridge(tmp_path, holder)
    bridge.cloud_autoconnect()
    host = made[0]
    host.cloud_state = {"version": "1.12.26"}
    bridge._cloud_changed(None)
    assert _store(tmp_path).get(HOST).cloud_seen is True
    holder["store"] = _store(tmp_path)
    bridge2, made2 = _fresh_bridge(tmp_path, {"store": _store(tmp_path)})
    assert bridge2.cloud_autoconnect() is True
    assert made2[0].idle_starts == 0                          # 平常连接
    bridge.shutdown()
    bridge2.shutdown()


def _legacy(tmp_path):
    """把连接文件改成 1.12.30 之前的样子：没有 cloud_seen 这一项。"""
    path = tmp_path / "cloud_link.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    for entry in raw.get("links", raw if isinstance(raw, list) else []):
        if isinstance(entry, dict):
            entry.pop("cloud_seen", None)
    path.write_text(json.dumps(raw), encoding="utf-8")


def _placed_host(made, root):
    def placed(host, on_change):
        h = _FreshHost(host, on_change)
        h.root = str(root)
        made.append(h)
        return h
    return placed


def test_a_link_from_an_older_version_that_already_placed_the_package_is_not_treated_as_new(tmp_path, vault):
    # 11-30 真机：cloud_seen 是 1.12.30 才有的字段，旧版连过、装过的连接没有它；装上新版一连上就起了安装连接（云端明明装着 CC）
    _connect(tmp_path)
    _legacy(tmp_path)
    assert _store(tmp_path).get(HOST).cloud_seen is None
    bridge, made = _fresh_bridge(tmp_path, {"store": _store(tmp_path)})
    root = tmp_path / "tunnel-root"
    (root / "cc").mkdir(parents=True)
    (root / "cc" / "cloud.json").write_text("{}", encoding="utf-8")

    def placed(host, on_change):
        h = _FreshHost(host, on_change)
        h.root = str(root)
        made.append(h)
        return h

    bridge._cloud_host_new = placed
    assert bridge.cloud_autoconnect() is False and made == []   # 旧版写的文件没有停住记录：启动不替人连（12-22）
    bridge._after_cloud_connect(settings_link, {"ok": True, "host": HOST}, by_person=True)   # 人点「重新连接」
    host = made[0]
    assert host.started == 1 and host.idle_starts == 0 and host.programs == []   # 平常连接，不是安装连接
    bridge.shutdown()


def test_a_new_link_whose_first_install_did_not_finish_still_starts_with_the_install_connection(tmp_path, vault):
    # 1.12.30 起新建的连接写明 cloud_seen=false：首装没成（cc\ 已放过包）后人点重试，照样直接走安装连接，不按「装过」处理
    _connect(tmp_path)
    assert _store(tmp_path).get(HOST).cloud_seen is False
    bridge, made = _fresh_bridge(tmp_path, {"store": _store(tmp_path)})
    root = tmp_path / "tunnel-root"
    (root / "cc").mkdir(parents=True)
    (root / "cc" / "cloud.json").write_text("{}", encoding="utf-8")
    bridge._cloud_host_new = _placed_host(made, root)
    assert bridge.cloud_autoconnect() is True
    assert made[0].idle_starts == 1                           # 安装连接先起
    bridge.shutdown()


def test_a_first_install_that_cannot_start_falls_back_to_a_plain_connection(tmp_path, vault):
    _connect(tmp_path)
    bridge, made = _fresh_bridge(tmp_path, {"store": _store(tmp_path)})
    bridge._later = lambda ms, fn: fn() if ms < 60000 else None
    made_hosts = made

    def broken(host, on_change):
        h = _FreshHost(host, on_change)
        h.start = lambda connect=True: setattr(h, "running", True)   # 隧道盘没映射上
        made_hosts.append(h)
        return h

    bridge._cloud_host_new = broken
    bridge.cloud_autoconnect()
    host = made[0]
    assert host.programs == [] and host.connects == 1          # 没起安装连接：照常连
    bridge.shutdown()


def test_a_link_whose_cloud_cc_reported_before_is_never_reinstalled_automatically(tmp_path, vault):
    # 11-30 主会话：报到过的连接（cloud_seen）不再自动装；连上后迟迟不报到，页面显示需先注销云端登录、「···」里仍有云端安装命令
    _connect(tmp_path)
    _store(tmp_path).set_cloud_seen(HOST)
    holder = {"store": _store(tmp_path)}
    bridge, made = _fresh_bridge(tmp_path, holder)
    pending = []
    bridge._later = lambda ms, fn: pending.append((ms, fn))
    bridge.cloud_autoconnect()
    host = made[0]
    assert host.idle_starts == 0 and host.programs == [] and bridge._auto_installing == ""
    host.session = _Session(Snapshot(State.CONNECTED, None, None, "", 0, None))
    ms, check = pending[-1]
    assert ms >= 120000
    check()
    assert json.loads(bridge.call("cloud_status", "{}")).get("install_logoff") is True
    assert host.programs == []
    bridge.shutdown()


# ── 登录失败要落盘、这组密码成功过没有（D-232） ─────────────────────────────────────────────

def test_a_refused_login_is_not_tried_again_by_a_restart_until_a_person_connects(tmp_path, vault):
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    bridge.cloud_autoconnect()
    bridge._cloud_changed(Snapshot(State.CONNECTED, None, None, "", 0, None))
    assert _store(tmp_path).get(HOST).proven is True
    bridge._cloud_changed(_halted(Outcome.REPLACED))
    assert _store(tmp_path).get(HOST).proven is True      # 被挤说的不是密码
    bridge._cloud_changed(Snapshot(State.HALTED, Outcome.LOGIN_FAILED, Outcome.LOGIN_FAILED, "SSL_ERR_LOGON_FAILURE", 0, None))
    link = _store(tmp_path).get(HOST)
    assert (link.halted, link.proven, link.login_reason) == ("login", False, "password")

    again, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})   # CC 重启
    assert again.cloud_autoconnect() is False and made == []
    found = json.loads(again.call("cloud_status", "{}"))
    assert (found["state"], found["reason"]) == ("login_failed", "password")   # 重启后照样说得出为什么
    args = {"host": HOST, "port": 3390, "user": "CLOUDUSER-01", "inline": True}
    assert _wait(again, again.call("cloud_connect", json.dumps(args)))["ok"] is True and len(made) == 1
    assert _store(tmp_path).get(HOST).halted == "login"   # 人点了、还没登录上：这时重启仍不自动试
    again._cloud_changed(Snapshot(State.CONNECTED, None, None, "", 0, None))
    link = _store(tmp_path).get(HOST)
    assert (link.halted, link.proven) == ("", True)


def test_a_new_password_or_account_starts_as_never_seen_to_work(tmp_path, vault):
    _connect(tmp_path)

    def mark(halted=""):
        _store(tmp_path).set_halted(HOST, halted, proven=True)

    mark()
    port = _store(tmp_path).get(HOST).port
    _connect(tmp_path, _store(tmp_path), password=None, port=port)      # 用存着的重新连：不动
    assert _store(tmp_path).get(HOST).proven is True
    _connect(tmp_path, _store(tmp_path), password=None, port=port + 1)  # 换了端口
    assert _store(tmp_path).get(HOST).proven is False
    mark("login")
    _connect(tmp_path, _store(tmp_path), port=port + 1)                 # 重新输了密码：旧密码的记录都不算
    link = _store(tmp_path).get(HOST)
    assert (link.halted, link.proven) == ("", False)
    mark("replaced")
    _connect(tmp_path, _store(tmp_path), port=port + 1)
    assert _store(tmp_path).get(HOST).halted == "replaced"              # 被挤不是密码的事


def test_the_old_connection_cannot_vouch_for_a_password_typed_since(tmp_path, vault):
    _connect(tmp_path)
    bridge, made = _auto_bridge(tmp_path, {"store": _store(tmp_path)})
    bridge.cloud_autoconnect()
    store = bridge._cloud_links()
    bridge._cloud_changed(Snapshot(State.CONNECTED, None, None, "", 0, None))   # 存好新密码之后旧连接又报了一次已连接
    assert store.get(HOST).proven is True
    result = bridge._person_connected(settings_link, {"ok": True, "state": "idle", "host": HOST}, typed=HOST)
    assert result["ok"] is True and store.get(HOST).proven is False and len(made) == 2


def test_old_files_read_as_never_seen_to_work(tmp_path, vault):
    _connect(tmp_path)
    assert "proven" not in (tmp_path / "cloud_link.json").read_text(encoding="utf-8")
    assert _store(tmp_path).get(HOST).proven is False
