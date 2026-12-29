"""在 CC 里看另一台电脑的画面（ADR-030，remote_control/viewer.py）：本机通道的口令与来源、只送最新一张、解错以后从关键帧接着、
没有解码器说原因、关掉就放；没有媒体组件的 Windows 启用被控前就说。解码器是假的，真 DLL 只核随包那一份。"""
import ast
import base64
import hashlib
import json
import os
import re
import socket
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.companion.remote_control import component, panel, viewer

COMPANION = Path(__file__).resolve().parents[1]
SITE = "https://acme.pearnly.com"
KEY, NEXT_FRAME = b"\x00\x00\x00\x01\x67sps\x00\x00\x00\x01\x68p\x00\x00\x00\x01\x65key", b"\x00\x00\x00\x01\x41later"


class Fake:
    """假解码器：画面大小 2×2，内容是解到第几帧。``bad`` 里的帧解错。"""

    made: list = []

    def __init__(self, *, soft=False):
        self.soft, self.units, self.pictures, self.closed = soft, [], 0, False
        self.thread = threading.current_thread()
        type(self).made.append(self)

    def decode(self, unit, at):
        assert threading.current_thread() is self.thread
        self.units.append((unit, at))
        if b"bad" in unit:
            raise viewer.DecodeError("-6")
        return b"mute" not in unit

    def picture(self):
        self.pictures += 1
        return 2, 2, memoryview(bytes([len(self.units)]) * 16)

    def planes(self):
        """第 5 帧起大小是单数：没有 NV12 可给；第 4 帧换成全范围。"""
        count = len(self.units)
        return None if count >= 5 else (2, 2, viewer.COLOURS[count == 4], memoryview(bytes([count]) * 6))

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def fresh():
    Fake.made = []


class Page:
    """对话页那一头：标准 WebSocket 客户端。"""

    def __init__(self, url, *, origin=SITE, token=None):
        where, _slash, path = url.removeprefix("ws://").partition("/")
        host, port = where.split(":")
        assert host == "127.0.0.1"
        self.line = socket.create_connection((host, int(port)), timeout=5)
        key = base64.b64encode(os.urandom(16)).decode()
        self.line.sendall((f"GET /{path if token is None else token} HTTP/1.1\r\nHost: {where}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nOrigin: {origin}\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.data = b""
        while b"\r\n\r\n" not in self.data:
            piece = self.line.recv(4096)
            if not piece:
                break
            self.data += piece
        head, _gap, self.data = self.data.partition(b"\r\n\r\n")
        self.code = head.split(b" ")[1]
        if self.code == b"101":
            accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
            assert accept in head

    def send(self, body, kind=2, final=True):
        mask, size = os.urandom(4), len(body)
        head = bytes([(0x80 if final else 0) | kind])
        head += bytes([0x80 | size]) if size < 126 else bytes([0xFE]) + struct.pack(">H", size) if size < 65536 else bytes([0xFF]) + struct.pack(">Q", size)
        self.line.sendall(head + mask + bytes(value ^ mask[i % 4] for i, value in enumerate(body)))

    def frame(self, unit, at=1):
        self.send(struct.pack("<Q", at) + unit)

    def next(self):
        self.send(b"next", 1)

    def _take(self, size):
        while len(self.data) < size:
            piece = self.line.recv(65536)
            if not piece:
                raise EOFError
            self.data += piece
        found, self.data = self.data[:size], self.data[size:]
        return found

    def read(self, timeout=5.0):
        self.line.settimeout(timeout)
        kind, size = self._take(2)
        size = struct.unpack(">H", self._take(2))[0] if size == 126 else struct.unpack(">Q", self._take(8))[0] if size == 127 else size
        body = self._take(size)
        return body.decode() if kind & 0xF == 1 else body

    def quiet(self, seconds=0.25):
        try:
            return self.read(seconds) and False
        except TimeoutError:
            return True


class Pictures:
    """画面那条路的页面那一头：一次 GET，一直读。"""

    def __init__(self, url, *, origin=SITE, token=None):
        where, _slash, path = url.removeprefix("http://").partition("/")
        self.line = socket.create_connection((where.split(":")[0], int(where.split(":")[1])), timeout=5)
        self.line.sendall(f"GET /{path if token is None else token} HTTP/1.1\r\nHost: {where}\r\nOrigin: {origin}\r\n\r\n".encode())
        self.data = b""
        while b"\r\n\r\n" not in self.data and (piece := self.line.recv(4096)):
            self.data += piece
        self.head, _gap, self.data = self.data.partition(b"\r\n\r\n")
        self.code = self.head.split(b" ")[1] if self.head else b""

    def take(self, size):
        while len(self.data) < size:
            piece = self.line.recv(65536)
            if not piece:
                raise EOFError
            self.data += piece
        found, self.data = self.data[:size], self.data[size:]
        return found

    def picture(self, timeout=5.0):
        self.line.settimeout(timeout)
        width, height, at, first, rows, colour = viewer.PICTURE.unpack(self.take(viewer.PICTURE.size))
        return (width, height, at, first, rows, colour), self.take(width * rows), self.take(width * rows // 2)


def start(make=Fake, **more):
    said, told = [], threading.Event()
    view = viewer.View(SITE, lambda answer: (said.append(answer), told.set()), make=make, **more)
    view.start()
    assert told.wait(5)
    return view, said


def until(done, seconds=5.0):
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        time.sleep(0.005)
    return done()


def test_a_picture_comes_back_with_its_size_and_time():
    view, said = start()
    page = Page(said[0]["url"])
    assert page.code == b"101"
    page.frame(KEY, 77)
    body = page.read()
    assert struct.unpack("<IIQ", body[:16]) == (2, 2, 77) and body[16:] == b"\x01" * 16
    page.line.close()
    assert until(lambda: Fake.made[0].closed)   # 页面关了：解码器放掉


def test_only_our_page_with_the_one_time_address_gets_in_and_only_once():
    view, said = start()
    url = said[0]["url"]
    assert Page(url, origin="https://evil.example").code == b"403"
    assert Page(url, token="wrong").code == b"403"
    page = Page(url)
    assert page.code == b"101"
    with pytest.raises(OSError):   # 接上一条以后不再收
        Page(url)
    view.close()
    assert until(lambda: Fake.made[0].closed)


def test_closing_lets_go_of_the_decoder_even_when_the_page_never_answers():
    """Windows 上另一条线程 shutdown 叫不醒正在收的线程（测试机 2 实测 6 秒没醒，12-28）：页面不关也要自己放掉。拿掉就红。"""
    view, said = start()
    page = Page(said[0]["url"])
    page.frame(KEY)
    assert page.read() and page.quiet()   # 画面送回来了，那条线程回去等下一样东西
    line = view._connection
    view._connection = SimpleNamespace(shutdown=lambda _how: None, close=line.close)   # 当作 Windows：叫了没用
    view.close(3)
    assert Fake.made[0].closed and not view._thread.is_alive()
    page.line.close()


def test_an_address_nobody_uses_expires():
    clock = iter([0.0, 1.0])
    view, said = start(clock=lambda: next(clock, viewer.JOIN_SECONDS + 1))
    assert until(lambda: Fake.made[0].closed)
    with pytest.raises(OSError):
        Page(said[0]["url"])


def test_a_slow_page_only_gets_the_newest_picture_and_every_frame_is_still_decoded():
    _view, said = start()
    page = Page(said[0]["url"])
    page.frame(KEY, 1)
    assert page.read()[16] == 1
    for at in range(2, 7):
        page.frame(NEXT_FRAME, at)
    assert until(lambda: len(Fake.made[0].units) == 6)
    assert page.quiet() and Fake.made[0].pictures == 1   # 没说画完：不送，也不白搬
    page.next()
    body = page.read()
    assert struct.unpack("<IIQ", body[:16])[2] == 6 and body[16] == 6 and Fake.made[0].pictures == 2
    page.next()
    assert page.quiet()   # 没有新的就不重送
    page.line.close()


def test_a_page_that_takes_nv12_gets_it_and_an_older_page_does_not():
    """D-208：新页面连上就说 ``nv12``，一张小到 3/8；不说的旧页面照旧。两种按长度分得出；大小是单数的仍给 BGRX。"""
    _view, said = start()
    page = Page(said[0]["url"])
    page.frame(KEY, 7)
    assert len(page.read()) == 16 + 2 * 2 * 4
    page.send(b"nv12", 1)
    page.frame(NEXT_FRAME, 8)
    assert page.quiet()   # 说收得下 NV12 不等于要下一张
    page.next()
    said = []
    for count in range(2, 6):
        found = page.read()
        while isinstance(found, str):
            said.append((count, found))
            found = page.read()
        assert struct.unpack("<IIQ", found[:16]) == (2, 2, 6 + count) and found[16:] == bytes([count]) * (16 if count == 5 else 6)
        page.next()
        page.frame(NEXT_FRAME, 7 + count)
    assert said == [(2, "nv12:bt709"), (4, "nv12:bt709:full")]   # 第一张之前说一次，变了再说
    page.line.close()


def test_the_nv12_buffer_and_colour_follow_the_library(monkeypatch):
    size, answers = viewer.Decoder.__new__(viewer.Decoder), iter([1, 2, -3])
    size._width, size._height, size._buffer, size._before, size._handle = SimpleNamespace(value=4), SimpleNamespace(value=2), None, None, 1
    size._dll = SimpleNamespace(cc_decoder_copy_last_nv12=lambda _handle, room, capacity: next(answers) if len(room) == capacity == 12 else -2)
    assert [size.planes()[:3], size.planes()[:3]] == [(4, 2, "nv12:bt709"), (4, 2, "nv12:bt709:full")] and len(size._buffer) == 12
    with pytest.raises(viewer.DecodeError):
        size.planes()
    size._width.value = 3
    assert size.planes() is None


def test_decoding_starts_at_a_keyframe_and_again_after_an_error():
    _view, said = start()
    page = Page(said[0]["url"])
    page.frame(NEXT_FRAME)
    assert page.read() == "keyframe" and Fake.made[0].units == []
    page.frame(KEY)
    page.read()
    page.next()
    page.frame(NEXT_FRAME + b"bad")
    assert page.read() == "keyframe"   # 离上次要才一会儿也马上要：对方屏幕静止就不会再来小包
    assert len(Fake.made) == 2 and Fake.made[0].closed
    page.frame(NEXT_FRAME)
    page.frame(KEY + b"bad")
    assert page.read() == "keyframe" and len(Fake.made[1].units) == 1   # 不是关键帧的没拿去解
    page.frame(KEY, 9)
    assert struct.unpack("<IIQ", page.read()[:16])[2] == 9
    page.line.close()


def test_repeated_errors_drop_the_graphics_card_then_say_it_cannot():
    _view, said = start()
    page = Page(said[0]["url"])
    for _ in range(viewer.GIVE_UP_AFTER):
        page.frame(KEY + b"bad")
    seen = []
    while "failed" not in seen:
        seen.append(page.read())
    assert [made.soft for made in Fake.made] == [False] * viewer.SOFT_AFTER + [True] * (viewer.GIVE_UP_AFTER - viewer.SOFT_AFTER)
    assert all(made.closed for made in Fake.made)
    assert len(said) == 1   # 地址只交一次


def test_a_graphics_card_that_fails_now_and_then_is_not_used_again():
    _view, said = start()
    page = Page(said[0]["url"])
    for _ in range(viewer.SOFT_AFTER):
        page.frame(KEY)
        assert isinstance(page.read(), bytes)
        page.next()
        page.frame(NEXT_FRAME + b"bad")
        assert page.read() == "keyframe"
    assert [made.soft for made in Fake.made] == [False] * viewer.SOFT_AFTER + [True]
    page.line.close()


def test_leaving_waits_for_the_decoder_to_be_let_go():
    view, said = start()
    page = Page(said[0]["url"])
    page.frame(KEY)
    page.read()
    view.close(wait=5.0)
    assert Fake.made[0].closed


def test_a_decoder_that_goes_quiet_is_replaced(monkeypatch):
    monkeypatch.setattr(viewer, "SILENT_PACKETS", 3)
    _view, said = start()
    page = Page(said[0]["url"])
    for _ in range(3):
        page.frame(KEY + b"mute")
    assert until(lambda: len(Fake.made) == 2)
    page.line.close()


def test_large_split_and_ping_messages():
    _view, said = start()
    page = Page(said[0]["url"])
    big = struct.pack("<Q", 5) + KEY + b"x" * 70000
    page.send(big[:40000], 2, final=False)
    page.send(b"hi", 9)
    page.send(big[40000:], 0)
    page.line.settimeout(5)
    assert page._take(4) == b"\x8a\x02hi"
    assert struct.unpack("<IIQ", page.read()[:16])[2] == 5 and Fake.made[0].units == [(big[8:], 5)]
    page.line.close()


def test_no_decoder_and_other_failures_are_told_apart():
    def none(**_):
        raise viewer.NoMedia("N edition")

    def broken(**_):
        raise RuntimeError("x")

    assert start(none)[1] == [{"ok": False, "code": "no_media"}]
    assert start(broken)[1] == [{"ok": False, "code": "failed"}]


def test_opening_again_replaces_the_one_before():
    views = []

    class One:
        def __init__(self, origin, ready):
            self.origin, self.closed = origin, False
            views.append(self)

        def start(self):
            pass

        def close(self, wait=0.0):
            self.closed = True

    both = viewer.Viewer(One)
    both.open(SITE, print)
    both.open(SITE, print)
    assert [view.closed for view in views] == [True, False]
    both.close()
    assert views[1].closed


def test_keyframes_are_recognised_by_what_is_inside():
    assert viewer.has_keyframe(KEY) and viewer.has_keyframe(b"\x00\x00\x01\x25x")
    assert not viewer.has_keyframe(NEXT_FRAME) and not viewer.has_keyframe(b"") and not viewer.has_keyframe(b"\x00\x00\x01")


def test_the_window_process_answers_itself_and_closes_the_view_with_the_window():
    pytest.importorskip("PySide6")
    from tests.test_window_process import _controller, _until

    controller, link, _quits = _controller()

    class Views:
        opened, closed = [], 0

        def open(self, origin, ready):
            self.opened.append(origin)
            threading.Thread(target=ready, args=({"ok": True, "url": "ws://127.0.0.1:1/t"},)).start()

        def close(self, wait=0.0):
            assert wait > 0   # 等解码器放掉再退进程
            Views.closed += 1

    controller.bridge._viewer = Views()
    done, before = [], len(link.requests)
    controller.bridge.done.connect(lambda job, text: done.append((job, json.loads(text), threading.current_thread() is threading.main_thread())))
    job = json.loads(controller.bridge.call("remote_view_open", "{}"))["job"]
    assert _until(lambda: done) and done == [(job, {"ok": True, "url": "ws://127.0.0.1:1/t"}, True)]
    assert Views.opened == ["https://acme.pearnly.com"] and len(link.requests) == before   # 不绕在写账的托盘进程
    controller.finish()
    assert Views.closed == 1


def test_windows_without_media_is_told_before_anything_is_installed():
    class Parts:
        ComponentError = component.ComponentError

        @staticmethod
        def media_ready():
            return False

        @staticmethod
        def install(_progress):
            raise AssertionError("装了")

    shown = panel.Panel(parts=Parts(), controller=object(), alive=lambda: None)
    assert shown.enable() == {"ok": False, "code": "no_media"}
    assert shown._stage["stage"] == "" and shown.enable()["code"] == "no_media"   # 锁放开了


def test_the_package_carries_the_registered_library_and_its_licence():
    native = COMPANION / "packaging" / "native"
    body = (native / viewer.LIBRARY).read_bytes()
    said = (native / "README.md").read_text(encoding="utf-8").split("## cc_remote_media.dll", 1)[1]
    assert hashlib.sha256(body).hexdigest()[:16] in said and f"{len(body):,}" in said
    for name in ("openuu_media_startup", "openuu_decoder_create", "openuu_decoder_destroy", viewer.CARD_SWITCH,
                 "openuu_decoder_decode_annexb", "openuu_decoder_copy_last_bgra", "cc_decoder_copy_last_nv12"):
        assert name.encode() + b"\0" in body, name
    spec = (COMPANION / "packaging" / "companion.spec").read_text(encoding="utf-8")
    ast.parse(spec)
    assert '("native/cc_remote_media.dll", "src/companion/remote_control")' in spec and "THIRD-PARTY-LICENSE.txt" in spec
    assert viewer.library() == native / viewer.LIBRARY   # 源码运行时


def test_a_missing_library_is_not_taken_for_missing_media(monkeypatch):
    monkeypatch.setattr(viewer.sys, "platform", "win32")

    def gone(_path):
        raise OSError("blocked")

    monkeypatch.setattr(viewer.ctypes, "CDLL", gone)
    for there, code in ((True, "failed"), (False, "no_media")):
        monkeypatch.setattr(component, "media_ready", lambda there=there: there)
        assert start(viewer.Decoder)[1] == [{"ok": False, "code": code}]


def test_a_busy_computer_asks_for_less_and_a_quiet_one_does_not(monkeypatch):
    monkeypatch.setattr(viewer, "SLOW_SECONDS", 0.05)

    class Slow(Fake):
        pause = 0.04

        def decode(self, unit, at):
            time.sleep(self.pause)
            return super().decode(unit, at)

    for pause, gap, expected in ((0.04, 0.0, True), (0.0, 0.03, False)):
        Slow.pause = pause
        _view, said = start(Slow)
        page, words = Page(said[0]["url"]), []
        for at in range(6):
            page.frame(KEY, at)
            time.sleep(gap)
        page.line.settimeout(0.6)
        try:
            while True:
                found = page.read(0.6)
                words.append(found) if isinstance(found, str) else page.next()
        except TimeoutError:
            pass
        page.line.close()
        assert ("slow" in words) is expected


def test_software_decoding_is_chosen_before_the_decoder_is_made(monkeypatch):
    seen = []

    class Function:
        def __init__(self, name):
            self.name = name

        def __call__(self, *_values):
            if self.name == "openuu_decoder_create":
                seen.append(os.environ.get(viewer.CARD_SWITCH))
                return 1
            return 0

    class Library:
        def __init__(self, _path):
            pass

        def __getattr__(self, name):
            made = Function(name)
            setattr(self, name, made)
            return made

    monkeypatch.setattr(viewer.sys, "platform", "win32")
    monkeypatch.setattr(viewer.ctypes, "CDLL", Library)
    monkeypatch.delenv(viewer.CARD_SWITCH, raising=False)
    viewer.Decoder(soft=True)
    viewer.Decoder()
    monkeypatch.setenv(viewer.CARD_SWITCH, "2")
    viewer.Decoder(soft=True)
    assert seen == ["0", None, "0"] and os.environ[viewer.CARD_SWITCH] == "2"   # 只管那一刻，别处不受影响


def test_the_people_never_see_the_name_of_the_project_it_is_built_from():
    """D-202：组件在电脑上的文件名、安装条目都是自己的名字；主程序的名字几处写的是同一个。"""
    from src.companion.remote_control import service_pipe

    host = COMPANION / "remote-host"
    installer = (host / "installer.iss").read_text(encoding="utf-8")
    changes = (host / "apply.py").read_text(encoding="utf-8")
    page = (COMPANION.parent / "frontend/assistant/src/lib/remote-link.ts").read_text(encoding="utf-8")
    name = service_pipe.PROGRAM
    assert "openuu" not in name.lower() and "openuu" not in viewer.LIBRARY.lower()
    assert f"<AssemblyName>{name.removesuffix('.exe')}</AssemblyName>" in changes
    assert "<AssemblyTitle>CC Remote Control</AssemblyTitle>" in changes   # 不写就取程序名，任务管理器里显示带横线的
    assert f"CC Remote Control\\\\{name}" in page and "OpenUU.exe" not in page
    # 安装包里只剩清掉旧文件名、等旧主程序放开这几行
    left = [line.strip() for line in installer.splitlines() if "openuu" in line.lower() and not line.lstrip().startswith((";", "{"))]
    assert left == ['Type: files; Name: "{app}\\OpenUU.*"', 'Type: files; Name: "{app}\\openuu_*.dll"',
                    'Type: files; Name: "{app}\\LICENSE-OpenUU.txt"',
                    'Type: files; Name: "{commonpf64}\\CC Remote Control Data\\Logs\\openuu*.log"',
                    "if not (FileExists(App + '\\CC-Remote-Control.exe') or FileExists(App + '\\OpenUU.exe')) then",
                    "InUse(App + '\\OpenUU.exe') or InUse(App + '\\openuu_core.dll') do"]
    assert "RenameFile" not in installer   # 正在运行的程序也能改名，拿改名当「放开了」会漏删旧文件
    said = (host / "THIRD-PARTY-LICENSE.txt").read_text(encoding="utf-8")
    assert "MIT License" in said and "Copyright (c) 2026 onekb" in said and "OpenUU" in said


def test_the_page_and_the_remote_control_service_mean_the_same_held_keys():
    """D-229：网页发来的辅助键位与被控组件按下的键是同一套；Windows 键不再换成 Ctrl。"""
    host = COMPANION / "remote-host"
    page = (COMPANION.parent / "frontend/assistant/src/lib/remote-link.ts").read_text(encoding="utf-8")
    sent = dict(re.findall(r"(\w+): (\d+)", re.search(r"export const MOD = \{(.*?)\}", page).group(1)))
    pressed = re.findall(r"\((\d+), (0x[0-9A-F]+)\)", (host / "key_chord.cs").read_text(encoding="utf-8"))
    names = {"0x10": "shift", "0x11": "ctrl", "0x12": "alt", "0x5B": "win"}
    assert {names[key]: bit for bit, key in pressed} == sent
    changes = (host / "apply.py").read_text(encoding="utf-8")
    # 断线松键：每一下都记着，松开时真的送出去、再清掉
    release = changes[changes.index("public void ReleaseHeldButton()"):changes.index('"    public void PasteDroppedFiles("),')]
    assert "KeyChord.Track(_heldKeys, steps)" in changes and release.index("MakeVkInput(key, false)") < release.index("SendInput(") < release.index("_heldKeys.Clear()")
    assert "Pearnly.KeyChord.Plan(vk, isDown, modifiers)" in changes and '("key_chord.cs", "PearnlyKeyChord.cs")' in changes


class Tall(Fake):
    """64 行的 NV12，每行 4 个字节；第 n 张只有第 20 行（和它的色度）写着 n，第 4 张起换成另一个大小。"""

    def planes(self):
        count, height = len(self.units), 64 if len(self.units) < 4 else 32
        body = bytearray(4 * height * 3 // 2)
        body[4 * 20] = body[4 * height + 4 * 10] = min(count, 2)
        return 4, height, viewer.COLOURS[count == 3], memoryview(bytes(body))


def test_the_picture_road_sends_only_the_rows_that_changed_and_two_ahead():
    """D-208：页面连了画面那条路，画面全走它：第一张整张，之后只有变了的那一段；没说收到也先送两张，再多就等。"""
    _view, said = start(Tall)
    road = Pictures(said[0]["pictures"])
    page = Page(said[0]["url"])
    assert road.code == b"200" and f"Access-Control-Allow-Origin: {SITE}".encode() in road.head
    page.send(b"nv12", 1)
    page.send(b"pictures", 1)
    page.frame(KEY, 1)
    head, luma, chroma = road.picture()
    assert head == (4, 64, 1, 0, 64, 0) and luma[80] == 1 and chroma[40] == 1 and len(luma) == 256 and len(chroma) == 128
    page.frame(NEXT_FRAME, 2)
    head, luma, chroma = road.picture()   # 还没说收到第一张
    assert head == (4, 64, 2, 16, 16, 0) and luma[16] == 2 and chroma[8] == 2 and len(luma) == 64 and len(chroma) == 32
    page.frame(NEXT_FRAME, 3)
    with pytest.raises(TimeoutError):   # 两张都没说收到：不再送
        road.picture(0.3)
    page.next()
    assert road.picture()[0] == (4, 64, 3, 0, 0, 1)   # 和上一张一样：只有头，时间戳与颜色照给
    page.next()
    page.frame(NEXT_FRAME, 4)
    assert road.picture()[0] == (4, 32, 4, 0, 32, 0)   # 大小变了：整张
    assert page.quiet()   # 画面、颜色都不再走 WebSocket
    page.line.close()
    assert until(lambda: Tall.made[0].closed)
    assert road.line.recv(1) == b""   # 跟着一起关


def test_an_odd_sized_picture_still_comes_when_the_picture_road_is_there():
    _view, said = start()
    road = Pictures(said[0]["pictures"])
    page = Page(said[0]["url"])
    page.frame(KEY, 1)   # 没说收得下 NV12
    assert struct.unpack("<IIQ", page.read()[:16]) == (2, 2, 1)
    page.line.close()
    road.line.close()


def test_the_picture_road_checks_who_asks_and_takes_one():
    _view, said = start()
    url = said[0]["pictures"]
    assert Pictures(url, origin="https://evil.example").code == b"403"
    assert Pictures(url, token="wrong").code == b"403"
    assert Pictures(url, token=said[0]["url"].rsplit("/", 1)[1]).code == b"403"   # 两条路的口令不通用
    assert Page(said[0]["url"], token=url.rsplit("/", 1)[1]).code == b"200"       # 拿画面的口令开不了收小包那条
    again = Pictures(url)   # 上面那次口令对的已经占着：第二条收下就关，里面没有画面
    assert again.line.recv(1) == b""
    page = Page(said[0]["url"])
    assert page.code == b"101"
    with pytest.raises(OSError):   # 接上以后两条都不再收
        Pictures(url)
    page.line.close()


def test_the_page_going_away_on_the_picture_road_ends_the_view():
    _view, said = start(Tall)
    road = Pictures(said[0]["pictures"])
    page = Page(said[0]["url"])
    page.send(b"nv12", 1)
    page.send(b"pictures", 1)
    road.line.close()
    for at in range(1, 40):
        try:
            page.frame(KEY, at)
            page.next()
        except OSError:
            break
        time.sleep(0.01)
    assert until(lambda: Tall.made[0].closed)
    page.line.close()


def test_changed_rows_are_found_from_both_ends_and_in_the_colour_part():
    width, height = 6, 50   # 最后一段不足一整条
    before = bytes(width * height * 3 // 2)

    def after(*places):
        body = bytearray(before)
        for place in places:
            body[place] = 1
        return memoryview(bytes(body))

    row = lambda number: number * width
    assert viewer.changed(memoryview(before), after(), width, height) == (0, 0)
    assert viewer.changed(memoryview(before), after(row(0)), width, height) == (0, 16)
    assert viewer.changed(memoryview(before), after(row(49) + 5), width, height) == (48, 2)
    assert viewer.changed(memoryview(before), after(row(17), row(40)), width, height) == (16, 32)
    assert viewer.changed(memoryview(before), after(row(height) + row(16) // 2), width, height) == (16, 16)   # 只有颜色变
    assert viewer.changed(memoryview(before), after(len(before) - 1), width, height) == (48, 2)


def test_the_picture_before_is_kept_to_compare_with():
    size = viewer.Decoder.__new__(viewer.Decoder)
    size._width, size._height, size._buffer, size._before, size._handle = SimpleNamespace(value=2), SimpleNamespace(value=2), None, None, 1
    count = iter((1, 2, 3))

    def copy(_handle, room, _capacity):
        room[0] = next(count)
        return 1

    size._dll = SimpleNamespace(cc_decoder_copy_last_nv12=copy)
    one, two = size.planes()[3], size.planes()[3]
    assert (one[0], two[0]) == (1, 2)
    three = size.planes()[3]
    assert (two[0], three[0], one[0]) == (2, 3, 3)   # 只轮着用两块，不越占越多


def test_a_computer_that_keeps_up_is_not_told_to_show_less():
    """D-208 真机：软件解码忙 0.66、30 张送了 28 张，画面好好的不降；送不动的照旧降；快占满了也降。"""
    assert not viewer.too_busy(0.66, 151, 140) and not viewer.too_busy(0.3, 150, 60) and not viewer.too_busy(0.0, 0, 0)
    assert viewer.too_busy(0.52, 150, 100) and viewer.too_busy(0.9, 150, 150)


def test_a_picture_road_the_page_gave_up_on_is_not_used():
    """页面等不及放弃了那条路、桌面端却已经接上：照旧走 WebSocket，不往断了的路上送。"""
    _view, said = start(Tall)
    road = Pictures(said[0]["pictures"])
    road.line.close()
    page = Page(said[0]["url"])
    page.send(b"nv12", 1)
    for at in (1, 2, 3):
        page.frame(KEY, at)
        found = page.read()
        while isinstance(found, str):
            found = page.read()
        assert struct.unpack("<IIQ", found[:16]) == (4, 64, at) and len(found) == 16 + 4 * 64 * 3 // 2
        page.next()
    page.line.close()
