"""远程控制的被控端（ADR-030）：连接信息只有那部手机解得开；开、连上、断开、换人、组件没装各种情形；组件下载核对与安装失败。"""
import base64
import hashlib
import json
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from companion import request_worker
from companion.remote_control import component, host, line, panel, seal, service_pipe
from companion.request_contract import KINDS, RequestFailed

SESSION = "ab" * 10


class Phone:
    def __init__(self):
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.key = base64.b64encode(self.private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)).decode()

    def open(self, sealed, session=SESSION):
        box = json.loads(sealed)
        theirs = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), base64.b64decode(box["key"]))
        key = HKDF(algorithm=hashes.SHA256(), length=32, salt=session.encode(), info=seal.INFO).derive(self.private.exchange(ec.ECDH(), theirs))
        return json.loads(AESGCM(key).decrypt(base64.b64decode(box["nonce"]), base64.b64decode(box["data"]), session.encode()))


class Component:
    """假的被控组件：记下收到的命令。"""

    def __init__(self, *, dead=False, ticket_after=1):
        self.calls, self.dead, self.running, self.streams, self.pins = [], dead, False, 0, 0
        self.ticket_after = ticket_after

    def __call__(self, cmd, **values):
        if self.dead:
            raise service_pipe.PipeError("gone")
        self.calls.append((cmd, values))
        if cmd == "start_host":
            self.running = True
        if cmd == "stop_host":
            self.running, self.streams = False, 0
        if cmd == "regenerate_pin":
            self.pins += 1
        if cmd == "get_status":
            self.ticket_after -= 1
        return {"is_host_running": self.running, "host_pin": f"strong-pin-{self.pins}", "active_stream_count": self.streams,
                "host_ticket": "openuu://ticket" if self.running and self.ticket_after <= 0 else ""}

    def names(self):
        return [name for name, _values in self.calls]


class Time:
    def __init__(self):
        self.now, self.hook = 0.0, lambda now: None

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.hook(self.now)


def make(parts):
    clock, watches, changes = Time(), [], []
    made = host.Host(pipe=parts, clock=clock, sleep=clock.sleep, on_change=changes.append, spawn=watches.append)
    return made, clock, watches, changes


def params(phone, **more):
    return {"action": "open", "session": SESSION, "key": phone.key, "relay": {"url": "https://relay.example", "token": "t"},
            "phone": "iPhone", **more}


def test_only_that_phone_and_that_session_can_read_the_offer():
    phone, sealed = Phone(), None
    sealed = seal.seal({"pin": "p"}, phone.key, SESSION)
    assert phone.open(sealed) == {"pin": "p"}
    for other, session in ((Phone(), SESSION), (phone, "cd" * 10)):
        with pytest.raises(Exception):
            other.open(sealed, session)
    with pytest.raises(ValueError):
        seal.seal({}, base64.b64encode(b"\x04" + b"0" * 64).decode(), SESSION)


def test_opening_uses_our_relay_only_and_a_fresh_password():
    parts, phone = Component(ticket_after=3), Phone()
    made, _clock, watches, _changes = make(parts)
    offer = phone.open(made.handle(None, params(phone)).content)
    assert offer == {"ticket": "openuu://ticket", "pin": "strong-pin-1"}
    config = next(values["config"] for name, values in parts.calls if name == "update_config")
    assert config["wan_config"] == {"coord_url": "", "relay_url": "https://relay.example", "relay_auth_token": "t",
                                    "enable_public_fallback": False}
    assert config["require_pin_always"] is True and config["auto_start_host"] is False
    assert parts.names().index("regenerate_pin") < parts.names().index("start_host")
    assert len(watches) == 1 and made.active() is None  # 还没连上，不算正在被控制


def test_the_session_ends_by_itself_after_the_phone_leaves():
    parts, phone = Component(), Phone()
    made, clock, watches, changes = make(parts)
    made.open(SESSION, params(phone))
    clock.hook = lambda now: setattr(parts, "streams", 1 if 4 <= now < 100 else 0)
    watches[0]()
    assert [change and change["phone"] for change in changes] == [None, "iPhone", None]
    assert 98 + host.GONE_SECONDS <= clock.now <= 100 + host.GONE_SECONDS + 3 * host.WATCH_SECONDS
    assert not parts.running and parts.names()[-2:] == ["stop_host", "regenerate_pin"]  # 停掉，密码作废


def test_a_phone_that_never_arrives_and_a_component_that_dies():
    parts, phone = Component(), Phone()
    made, clock, watches, _changes = make(parts)
    made.open(SESSION, params(phone))
    watches[0]()
    assert clock.now <= host.JOIN_SECONDS + 2 * host.WATCH_SECONDS + 1 and not parts.running
    made.open(SESSION, params(phone))
    parts.dead = True
    watches[1]()
    assert made.active() is None


def test_a_new_session_replaces_and_a_late_close_of_the_old_one_does_nothing():
    parts, phone = Component(), Phone()
    made, _clock, watches, _changes = make(parts)
    made.open(SESSION, params(phone))
    made.open("cd" * 10, params(phone))
    assert made.close(SESSION) is False and parts.running
    watches[0]()   # 旧的那条盯守自己退出，不关新的
    assert parts.running
    made.handle(None, {"action": "close", "session": "cd" * 10})
    assert not parts.running


def test_after_disconnect_on_the_computer_the_phone_cannot_resume_but_can_start_again():
    parts, phone = Component(), Phone()
    made, *_rest = make(parts)
    made.open(SESSION, params(phone))
    assert made.refuse() and not parts.running
    with pytest.raises(RequestFailed) as caught:
        made.open("cd" * 10, params(phone, after=SESSION))
    assert caught.value.code == "ended" and not parts.running
    made.open("ef" * 10, params(phone, after=""))   # 本人重新点进来
    assert parts.running
    made.close()
    made.open("ab" * 9 + "00", params(phone, after="ef" * 10))   # 网络断开等别的原因关掉的：照样接着连
    assert parts.running


@pytest.mark.parametrize("bad", [{"action": "run"}, {"session": "../x"}, {"session": None}, {"relay": {}}, {"key": "x"}])
def test_bad_requests_leave_the_host_stopped(bad):
    parts = Component()
    made, *_rest = make(parts)
    with pytest.raises(RequestFailed) as caught:
        made.handle(None, params(Phone(), **bad))
    assert caught.value.code == "params_invalid" and not parts.running


def test_without_the_component_the_phone_is_told_it_is_off():
    made, *_rest = make(Component(dead=True))
    with pytest.raises(RequestFailed) as caught:
        made.handle(None, params(Phone()))
    assert caught.value.code == "remote_off"


def test_the_kind_is_registered_on_both_sides():
    assert "remote_control" in KINDS and "remote_control" in request_worker.HANDLERS


def test_pipe_replies():
    ok = lambda line: json.dumps({"ok": True, "status": {"seen": json.loads(line)["cmd"]}}).encode() + b"\n"
    assert service_pipe.call("get_status", talk=ok) == {"seen": "get_status"}
    for bad in (lambda _line: b"", lambda _line: b"[]\n", lambda _line: b'{"ok": false, "error": "no"}\n'):
        with pytest.raises(service_pipe.PipeError):
            service_pipe.call("get_status", talk=bad)
    with pytest.raises(ValueError):
        service_pipe.call("shutdown", talk=ok)



@pytest.mark.parametrize("owner, trusted", [("S-1-5-18", True), ("S-1-5-32-544", True), ("S-1-5-21-1-2-3-1001", False), ("", False)])
def test_only_a_pipe_made_by_the_system_is_spoken_to(tmp_path, monkeypatch, owner, trusted):
    """D-194：认管道的所有者，不去开组件的进程（系统账号的进程，普通权限的 CC 打不开，会一直当成没在跑）。"""
    line, reply = b'{"cmd": "get_status"}\n', b'{"ok": true}\n'
    pipe = tmp_path / "pipe"
    pipe.write_bytes(b"." * len(line) + reply)
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda number: number))
    monkeypatch.setattr(service_pipe, "PIPE", str(pipe))
    monkeypatch.setattr(service_pipe, "_owner", lambda _handle: owner)
    if trusted:
        assert service_pipe._talk(line) == reply
    else:
        with pytest.raises(service_pipe.PipeError):
            service_pipe._talk(line)
        assert pipe.read_bytes().startswith(b".")   # 不认识的管道，一个字都不发


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 的管道")
def test_the_owner_of_a_real_pipe_can_be_read():
    import _winapi

    handle = _winapi.CreateNamedPipe(r"\\.\pipe\pearnly-test-owner", 3, 0, 1, 512, 512, 0, 0)
    try:
        assert service_pipe._owner(handle).startswith("S-1-5-")
    finally:
        _winapi.CloseHandle(handle)


# ── 组件 ──────────────────────────────────────────────────────────────────────

BODY = b"component" * 1000


@pytest.fixture
def parts(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("ProgramW6432", str(tmp_path / "program"))
    made = {"version": "1.0.1", "url": "https://x/r.exe", "sha256": hashlib.sha256(BODY).hexdigest(), "size": len(BODY)}
    monkeypatch.setattr(component, "_manifest", lambda: dict(made))
    monkeypatch.setattr(component, "_free", lambda _path: 50 * 1024 ** 3)
    served = {"body": BODY, "times": 0}

    class Client:
        def __init__(self, **_kw): pass
        def __enter__(self): return self
        def __exit__(self, *_a): return False
        def stream(self, *_a): return self
        def raise_for_status(self): pass
        def iter_bytes(self, chunk_size):
            served["times"] += 1
            yield served["body"]

    monkeypatch.setattr(component.net, "client", Client)
    monkeypatch.setattr(component.http_tls, "context", lambda: None)
    return made, served


def test_prefetch_keeps_one_copy_and_skips_metered_or_full_disks(parts, monkeypatch):
    made, served = parts
    assert component.prefetch(is_metered=lambda: True) == "skipped"
    monkeypatch.setattr(component, "_free", lambda _path: 1024 ** 3)
    assert component.prefetch(is_metered=lambda: False) == "skipped" and served["times"] == 0
    monkeypatch.setattr(component, "_free", lambda _path: 50 * 1024 ** 3)
    assert component.prefetch(is_metered=lambda: False) == "ready"
    assert component.prefetch(is_metered=lambda: True) == "ready" and served["times"] == 1  # 有了就不再下
    monkeypatch.setattr(component, "_manifest", lambda: {**made, "version": "1.0.2"})
    component.prefetch(is_metered=lambda: False)
    assert [path.name for path in component.folder().iterdir()] == ["CC-Remote-Control-1.0.2.exe"]


def test_a_downloaded_newer_version_is_offered(parts, monkeypatch):
    assert component.prefetch(is_metered=lambda: False) == "ready"
    for current, offered in (("", ""), ("1.0.0", "1.0.1"), ("1.0.1", ""), ("1.0.10", "")):
        monkeypatch.setattr(component, "installed_version", lambda: current)
        assert component.waiting_version() == offered


def test_a_wrong_file_is_never_kept(parts):
    made, served = parts
    for body in (b"x" * len(BODY), BODY + b"more", BODY[:-1]):
        served["body"] = body
        with pytest.raises(component.ComponentError) as caught:
            component.download(made)
        assert caught.value.code == "mismatch" and not list(component.folder().iterdir())


def test_install_outcomes(parts, monkeypatch):
    ran = []
    monkeypatch.setattr(component.service_pipe, "running", lambda: {})
    run = lambda path, arguments, _timeout: ran.append(arguments) or 0
    assert component.install(run=run, sid=lambda: "S-1-5-21-1") == "1.0.1"
    assert "/ALLOWSID=S-1-5-21-1" in ran[0] and "/VERYSILENT" in ran[0]
    assert not list(component.folder().iterdir())   # 装好了，安装包不留
    with pytest.raises(component.ComponentError) as caught:
        component.install(run=lambda *_a: 5, sid=lambda: "S-1-5")
    assert caught.value.code == "failed"

    def blocked(*_a):
        error = OSError("virus")
        error.winerror = 225
        raise error

    with pytest.raises(component.ComponentError) as caught:
        component.install(run=blocked, sid=lambda: "S-1-5")
    assert caught.value.code == "blocked"


def test_panel_states(monkeypatch):
    seen = []

    class Parts:
        ComponentError = component.ComponentError
        version, code = "", ""

        def media_ready(self): return True

        def installed_version(self): return self.version

        def waiting_version(self): return "1.0.2" if self.version else ""

        def install(self, progress):
            progress("downloading", 50, 100)
            seen.append(shown.state())
            progress("installing", 0, 0)
            seen.append(shown.state())
            if self.code:
                raise component.ComponentError(self.code)
            self.version = "1.0.1"
            return self.version

        def uninstall(self): self.version = ""

    parts_, controller, other = Parts(), make(Component())[0], [False]
    shown = panel.Panel(parts=parts_, controller=controller, alive=lambda: {} if parts_.version else None,
                        refused=lambda: other[0])
    assert shown.state()["status"] == "off"
    parts_.code = "declined"
    assert shown.enable() == {"ok": False, "code": "declined"} and shown.state()["status"] == "off"
    parts_.code = ""
    assert shown.enable()["ok"] and shown.state()["status"] == "on" and shown.state()["update"] == "1.0.2"
    assert [(row["status"], row["done"]) for row in seen[-2:]] == [("downloading", 50), ("installing", 0)]
    assert shown.disable() == {"ok": True} and shown.state()["status"] == "off"


def test_the_bar_shows_who_controls_and_never_takes_focus():
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import Qt

    from companion.gui_font import qt_app
    from companion.gui_remote_bar import RemoteNotice

    app, parts = qt_app(), Component()
    made, _clock, _watches, _changes = make(parts)
    told = []
    notice = RemoteNotice(made, lang=lambda: "zh", on_change=lambda: told.append(1))
    notice.changed.emit({"phone": "iPhone", "since": 1.0})
    app.processEvents()
    bar = notice._bar
    assert bar.isVisible() and bar.text.text() == "iPhone 正在控制此电脑" and bar.button.text() == "断开"
    assert bar.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus and bar.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    notice.changed.emit({"phone": "", "since": 1.0})
    app.processEvents()
    assert bar.text.text() == "手机 正在控制此电脑"
    notice.changed.emit(None)
    app.processEvents()
    assert not bar.isVisible() and len(told) == 3


def test_the_bar_is_measured_and_centred_again_when_the_screen_scale_or_size_changes():
    """D-302：连着时换缩放 / 分辨率，提示条原来只在连上那一刻量一次：「断开」被裁或跑到屏幕外。连着来的几个信号只重放一次；
    收起着的不会因为换屏自己冒出来。"""
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtTest import QTest

    from companion import gui_remote_bar
    from companion.gui_font import qt_app

    app = qt_app()
    bar = gui_remote_bar.RemoteBar(lang=lambda: "zh", disconnect=lambda: None)
    screen, placed, place = QGuiApplication.primaryScreen(), [], bar._place
    bar._place = lambda: (placed.append(1), place())

    def whole():
        area = screen.availableGeometry()
        return (bar.isVisible() and bar.size() == bar.sizeHint() and bar.rect().contains(bar.button.geometry())
                and bar.y() == area.y() and abs(bar.geometry().center().x() - area.center().x()) <= 1)

    def spoil():
        bar.resize(40, 10)
        bar.move(5000, 300)

    bar.update_from({"phone": "iPhone"})
    assert whole() and len(placed) == 1
    for changed in (lambda: screen.logicalDotsPerInchChanged.emit(120.0), lambda: screen.geometryChanged.emit(screen.geometry()),
                    lambda: screen.availableGeometryChanged.emit(screen.availableGeometry()),
                    lambda: app.sendEvent(bar, QEvent(QEvent.Type.DevicePixelRatioChange)),
                    lambda: app.primaryScreenChanged.emit(screen)):
        placed.clear()
        spoil()
        changed()
        changed()
        QTest.qWait(gui_remote_bar.SETTLE_MS + 150)
        assert whole() and len(placed) == 1
    bar.update_from(None)
    screen.geometryChanged.emit(screen.geometry())
    QTest.qWait(gui_remote_bar.SETTLE_MS + 150)
    assert not bar.isVisible()


def test_a_component_installed_by_another_windows_user_reads_as_not_enabled():
    class Parts:
        def installed_version(self): return "1.0.0"

        def waiting_version(self): return ""

    for refused, status in ((True, "off"), (False, "stopped")):
        assert panel.Panel(parts=Parts(), controller=make(Component())[0], alive=lambda: None, refused=lambda: refused).state()["status"] == status

    def denied(_line):
        raise PermissionError

    assert service_pipe.refused(talk=denied) is True and service_pipe.refused(talk=lambda _line: b"") is False


def test_the_page_can_ask_who_is_connected_while_the_component_is_slow():
    made, *_rest = make(Component())
    with made._lock:   # 正在开：组件还没答话
        import threading
        done = threading.Event()
        threading.Thread(target=lambda: (made.active(), done.set()), daemon=True).start()
        assert done.wait(2)


# ── CC 退出与上次没好好退出 ─────────────────────────────────────────────


def test_leaving_cc_ends_the_session_and_a_leftover_is_stopped_at_the_next_start():
    parts, phone = Component(), Phone()
    made, *_rest = make(parts)
    made.shutdown()
    assert parts.calls == []   # 没人连着：退出不碰组件
    made.open(SESSION, params(phone))
    parts.calls = []
    made.shutdown()
    assert not parts.running and made.active() is None
    assert parts.names() == ["stop_host"]   # 不换密码：换了会把手机点「重启」留下的接力一起作废
    parts.running, parts.calls = True, []   # 上次崩溃留下的
    fresh, *_rest = make(parts)
    fresh.tidy()
    assert not parts.running and parts.names() == ["get_status", "stop_host", "regenerate_pin"]
    fresh.open(SESSION, params(phone))
    fresh.tidy()
    assert parts.running   # 正有人用着：不动
    make(Component(dead=True))[0].tidy()


# ── 只能远程控制的电脑自己的那条线 ─────────────────────────────────────────


class Plain:
    protect = staticmethod(lambda value: "locked:" + value)
    unprotect = staticmethod(lambda value: value.removeprefix("locked:"))


def own_line(tmp_path, post, handle=lambda _cfg, params: request_worker.Result(b'{"v":1}')):
    class Site:
        def __init__(self, site, token):
            self.known = site, token

        def __call__(self, method, body):
            return post(*self.known, method, body)

        def close(self):
            pass

    return line.Line(handle=handle, store=line.Store(tmp_path / "remote_link.json", Plain), connect=Site)


def test_the_own_line_answers_and_ends_when_the_site_says_so(tmp_path):
    said = [{"request": {"id": "r1", "params": {"action": "open"}}}, {"request": None}, {"leave": True}]
    posts = []

    def post(site, token, method, body):
        posts.append((method, body))
        return said.pop(0) if method == "next" else {"ok": True}

    made = own_line(tmp_path, post)
    made._store.save("https://site.example", "prc_x")
    assert "prc_x" not in (tmp_path / "remote_link.json").read_text().replace("locked:prc_x", "")

    class Never:
        is_set = staticmethod(lambda: False)
        wait = staticmethod(lambda _seconds: None)

    made.run("https://site.example", "prc_x", Never)
    assert [method for method, _body in posts] == ["next", "complete", "next", "next"]
    assert posts[1][1] == {"request": "r1", "content": '{"v":1}', "code": ""}
    assert made._store.load() == {}   # 转成正常登记了：密钥删掉，不再问


def test_the_own_line_slows_down_offline_and_tells_why_a_request_failed(tmp_path):
    waits, posts = [], []

    def refuse(_cfg, _params):
        raise RequestFailed("remote_off")

    def post(site, token, method, body):
        posts.append((method, body))
        if len(waits) < 9:
            raise OSError("offline")
        return {"request": {"id": "r1", "params": {}}} if method == "next" else {}

    made = own_line(tmp_path, post, refuse)

    class Stop:
        is_set = staticmethod(lambda: any(method == "complete" for method, _body in posts))
        wait = staticmethod(waits.append)

    made.run("https://site.example", "prc_x", Stop)
    assert waits[0] == 6.0 and waits == sorted(waits) and waits[-1] == line.WAIT_MAX_SECONDS
    assert posts[-1] == ("complete", {"request": "r1", "content": "", "code": "remote_off"})


def test_only_a_remote_key_is_accepted_and_turning_off_drops_it(tmp_path):
    posts = []
    made = own_line(tmp_path, lambda *args: posts.append(args) or {})
    assert made.join("https://site.example", "pcc_x") == {"ok": False} and made.start() is False
    made._store.save("https://site.example", "prc_x")
    made.leave()
    assert posts == [("https://site.example", "prc_x", "leave", {})] and made._store.load() == {} and made.sites() == []


def test_two_sites_keep_their_own_keys_and_a_passing_refusal_drops_none(tmp_path):
    asked = []

    def post(site, token, method, body):
        asked.append((site, token))
        raise line.Gone("401") if site == "https://b.example" else OSError("403")

    made = own_line(tmp_path, post)
    made._store.save("https://a.example", "prc_a")
    made._store.save("https://b.example", "prc_b")
    assert made._store.load() == {"https://a.example": "prc_a", "https://b.example": "prc_b"}
    assert made.start() is True
    until = time.monotonic() + 3
    while time.monotonic() < until and (len(set(asked)) < 2 or made.sites() != ["https://a.example"]):
        time.sleep(0.01)
    assert made.sites() == ["https://a.example"] and made._store.load() == {"https://a.example": "prc_a"}   # 只删站点不认的那一把
    made.stop()


def test_only_an_unknown_key_counts_as_gone():
    for status, gone in ((401, True), (403, False), (404, False), (502, False)):
        said = line.Site.__new__(line.Site)
        said._client = httpx.Client(base_url="https://site.example", transport=httpx.MockTransport(lambda _request, status=status: httpx.Response(status)))
        with pytest.raises(line.Gone if gone else httpx.HTTPStatusError):
            said("next", {})


def test_a_computer_reading_a_ledger_still_opens_for_the_phone(monkeypatch):
    """读账套占着按需请求那条线程：旁边另有一条只领远程控制，读完就收；没启用过远程控制的电脑不多问。"""
    from types import SimpleNamespace

    from companion.request_contract import Result

    monkeypatch.setattr(request_worker, "ASIDE_SECONDS", 0.02)
    opened, clients = threading.Event(), []

    class Client:
        def __init__(self, _url, _token):
            self.asked, self.sent, self.closed = [], [], False
            clients.append(self)

        def next(self, body):
            self.asked.append(body["kinds"])
            kind = "remote_control" if body["kinds"] == ["remote_control"] else "express_read"
            return {"ok": True, "request": {"id": kind, "handle": "h", "kind": kind, "params": {}, "max_bytes": 100} if len(self.asked) == 1 else None}

        def complete(self, body):
            self.sent.append(body["request"])
            return {"ok": True}

        def close(self):
            self.closed = True

    def read(_cfg, _params):
        opened.wait(5 if installed[0] else 0.1)
        return Result(b"x")

    def remote(_cfg, _params):
        opened.set()
        return Result(b"y")

    installed, cfg = [True], SimpleNamespace(backend_url="https://a.example", bearer_token="t")
    monkeypatch.setattr(component, "installed_version", lambda: "1.0.11" if installed[0] else "")
    worker = request_worker.RequestWorker(lambda: [cfg], client_factory=Client, handlers={"express_read": read, "remote_control": remote})
    assert worker.round(cfg) and opened.is_set()
    until = time.monotonic() + 5
    while not clients[1].closed and time.monotonic() < until:
        time.sleep(0.01)
    assert [client.sent for client in clients] == [["express_read"], ["remote_control"]] and clients[1].closed and not clients[0].closed
    installed[0] = False
    opened.clear()
    worker.close_clients()
    assert worker.round(cfg) and len(clients) == 3 and not opened.is_set()


def test_an_update_waits_until_nobody_controls_this_computer(monkeypatch):
    pytest.importorskip("PySide6")
    from companion import gui_tray

    made, clock, watches, _changes = make(Component())
    monkeypatch.setattr(host, "HOST", made)
    monkeypatch.setattr(gui_tray, "_window_open", lambda: False)
    app = gui_tray.TrayApp.__new__(gui_tray.TrayApp)
    app._profile_states, app._update_requested = {}, False
    assert app._busy() is False
    made.handle(None, params(Phone()))
    assert app._busy() is True
    app._update_requested = True
    assert app._busy() is False   # 人点了「立即更新」照装
    app._update_requested = False
    made.close()
    assert app._busy() is False


def test_leaving_cc_goes_on_when_the_remote_part_fails(monkeypatch, caplog):
    pytest.importorskip("PySide6")
    from companion import gui_tray

    class Broken:
        def shutdown(self):
            raise RuntimeError("pipe")

    monkeypatch.setattr(host, "HOST", Broken())
    gui_tray._end_remote()
    assert "退出时断开远程控制失败" in caplog.text
