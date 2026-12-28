# -*- coding: utf-8 -*-
"""在 CC 里看另一台电脑的画面（ADR-030，控制端）：CC 的网页内核解不了 H.264，由这里用 Windows 自带的解码器解，画面送回页面。

连接、加密、直连与中转、鼠标键盘都还在对话页里，这里只管「小包进、画面出」：

- 只在 CC 窗口进程里跑（``window_main.RemoteBridge``），托盘进程在写账，解码库出错不连累它；关窗口就全释放；
- 页面点进一台电脑才开：``127.0.0.1`` 随机端口上的一条 WebSocket，口令一次性、30 秒内要用、核对来源站点，连上一条就不再收；
- 页面 → 这里：二进制 = 8 字节时间戳（小端，微秒）+ 一帧 H.264（Annex-B）；文字 ``next`` = 收得下一张了、``nv12`` = 收得下 NV12；
- 这里 → 页面：二进制 = 宽、高（各 4 字节小端）+ 时间戳（8 字节小端）+ BGRX；页面说过 ``nv12`` 的改送：同样的头 + NV12
  （先亮度后色度，每行正好一个宽），一张小到 3/8（D-208），第一张之前和范围变了时先说 ``nv12:bt709``（16–235）或 ``nv12:bt709:full``（0–255）。
  旧页面不说，照旧 BGRX；页面按长度分得出是哪种。文字 ``keyframe`` = 请对方重发关键帧、``failed`` = 解不了；
- 这台电脑太忙（解码、送画面占去这条线程一半以上的时间）就发文字 ``slow``，页面请对方降分辨率、降帧；还忙就再发；
- 页面没要就不送下一张，只留最新的；没人看就没有线程、没有加载解码库。
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import os
import secrets
import select
import socket
import struct
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Callable, Iterator, Optional, Tuple

from ..logger import get_logger
from . import component

log = get_logger(__name__)

LIBRARY = "cc_remote_media.dll"
CARD_SWITCH = "OPENUU_HW_DECODE"
STOP_SECONDS = 0.25        # 没有东西来时，隔这么久看一眼要不要停
JOIN_SECONDS = 30.0        # 地址交给页面以后，这么久没连上就作废
SHAKE_SECONDS = 5.0
MAX_MESSAGE = 16 * 1024 ** 2   # 一帧小包不会这么大；超过当作不是我们的页面
HURRY_SECONDS = 0.1        # 小包积着时先解不送，但最久隔这么久也送一张
KEYFRAME_SECONDS = 0.65    # 两次请对方重发关键帧之间
SLOW_SECONDS, SLOW_SHARE = 5.0, 0.5   # 每这么久算一次忙不忙；忙的时间占到这么多就请页面降一档
COLOURS = ("nv12:bt709", "nv12:bt709:full")   # 不满范围、全范围；矩阵一律 bt709，与换成 BGRX 的那条路相同
SILENT_PACKETS = 60        # 连着这么多帧没解出画面，当作解码器坏了
SOFT_AFTER, GIVE_UP_AFTER = 3, 8   # 一共坏 3 次：改用不靠显卡的解法；连着坏 8 次：说解不了


class NoMedia(Exception):
    """这台 Windows 没有媒体组件或 H.264 解码器（N 版要装媒体功能包）。"""


class DecodeError(Exception):
    pass


def library() -> Path:
    """随包放在本模块旁边（companion.spec）；源码运行时在 packaging/native。"""
    beside = Path(__file__).with_name(LIBRARY)
    return beside if beside.exists() else Path(__file__).resolve().parents[3] / "packaging" / "native" / LIBRARY


@contextmanager
def _without_graphics_card():
    """解码库只在建解码器那一刻看这个环境变量；建好以后再切（``set_hw_mode``）解不出画面（测试机 2，12-27）。"""
    before = os.environ.get(CARD_SWITCH)
    os.environ[CARD_SWITCH] = "0"
    try:
        yield
    finally:
        if before is None:
            os.environ.pop(CARD_SWITCH, None)
        else:
            os.environ[CARD_SWITCH] = before


class Decoder:
    """``cc_remote_media.dll`` 的解码部分。在哪条线程建就在哪条线程用。"""

    def __init__(self, *, soft: bool = False) -> None:
        if sys.platform != "win32":
            raise NoMedia("not on Windows")
        try:
            dll = ctypes.CDLL(str(library()))
        except OSError as error:
            if component.media_ready():
                raise   # 媒体组件在：是解码库自己不在、被杀毒拦了，不叫人去装媒体功能包
            raise NoMedia(repr(error)) from error
        handle, number = ctypes.c_void_p, ctypes.c_int32
        dll.openuu_decoder_create.restype, dll.openuu_decoder_create.argtypes = handle, [ctypes.c_uint8]
        dll.openuu_decoder_destroy.restype, dll.openuu_decoder_destroy.argtypes = None, [handle]
        dll.openuu_decoder_decode_annexb.argtypes = [handle, ctypes.c_char_p, number, ctypes.c_uint64, ctypes.c_void_p, number, number,
                                                     ctypes.POINTER(number), ctypes.POINTER(number)]
        dll.openuu_decoder_copy_last_bgra.argtypes = [handle, ctypes.c_void_p, number, number]
        dll.cc_decoder_copy_last_nv12.argtypes = [handle, ctypes.c_void_p, number]
        if dll.openuu_media_startup() != 0:
            raise NoMedia("media startup")
        self._dll, self._handle = dll, None
        with _without_graphics_card() if soft else nullcontext():
            self._handle = dll.openuu_decoder_create(1)
        if not self._handle:
            raise NoMedia("no H.264 decoder")
        self._width, self._height = number(), number()
        self._buffer = None

    def decode(self, unit: bytes, at: int) -> bool:
        """解一帧，不取画面（取画面要整张搬一遍，页面来不及画时白搬）。有画面可取回 True。"""
        code = self._dll.openuu_decoder_decode_annexb(self._handle, unit, len(unit), at, None, 0, 0,
                                                      ctypes.byref(self._width), ctypes.byref(self._height))
        if code < 0:
            raise DecodeError(str(code))
        return code != 0

    def _room(self, size: int):
        if self._buffer is None or len(self._buffer) != size:
            self._buffer = (ctypes.c_uint8 * size)()
        return self._buffer

    def planes(self) -> Optional[Tuple[int, int, str, memoryview]]:
        """NV12：宽、高、颜色怎么算（:data:`COLOURS`）、内容。宽或高是单数的回 None，改用 :meth:`picture`。"""
        width, height = self._width.value, self._height.value
        if (width | height) & 1:
            return None
        size = width * height * 3 // 2
        code = self._dll.cc_decoder_copy_last_nv12(self._handle, self._room(size), size)
        if code < 0:
            raise DecodeError(str(code))
        return width, height, COLOURS[code == 2], memoryview(self._buffer).cast("B")

    def picture(self) -> Tuple[int, int, memoryview]:
        width, height = self._width.value, self._height.value
        size = width * height * 4
        self._room(size)
        code = self._dll.openuu_decoder_copy_last_bgra(self._handle, self._buffer, width * 4, size)
        if code < 0:
            raise DecodeError(str(code))
        return width, height, memoryview(self._buffer).cast("B")

    def close(self) -> None:
        if self._handle:
            self._dll.openuu_decoder_destroy(self._handle)
            self._handle = None


def has_keyframe(unit: bytes) -> bool:
    """这一帧里有没有 IDR（类型 5）：解码器新开、出错以后要从它开始。"""
    at = unit.find(b"\x00\x00\x01")
    while 0 <= at < len(unit) - 3:
        if unit[at + 3] & 0x1F == 5:
            return True
        at = unit.find(b"\x00\x00\x01", at + 3)
    return False


class Socket:
    """一条已经接上的本机 WebSocket（服务端一侧，RFC 6455 里用得到的那几样）。"""

    def __init__(self, connection: socket.socket, rest: bytes = b"") -> None:
        self._connection, self._buffer = connection, bytearray(rest)
        self._kind, self._parts = 0, bytearray()

    def send(self, kind: int, *pieces) -> None:
        size = sum(len(piece) for piece in pieces)
        head = bytes([0x80 | kind]) + (bytes([size]) if size < 126 else struct.pack(">BH", 126, size) if size < 65536
                                       else struct.pack(">BQ", 127, size))
        self._connection.sendall(head + pieces[0] if len(pieces) == 1 else head)
        for piece in pieces if len(pieces) > 1 else ():
            self._connection.sendall(piece)

    def text(self, word: str) -> None:
        self.send(1, word.encode("ascii"))

    def waiting(self, seconds: float = 0.0) -> bool:
        """有收到没读的；没有就最多等这么久。"""
        return bool(select.select([self._connection], [], [], seconds)[0])

    def read(self) -> Optional[list]:
        """等到有东西，回完整的几条 ``(文字?, 内容)``；对方关了回 None。"""
        piece = self._connection.recv(262144)
        if not piece:
            return None
        self._buffer += piece
        found = []
        for kind, body in self._frames():
            if kind == 8:
                return None
            if kind == 9:
                self.send(10, body)
            elif kind in (1, 2):
                found.append((kind == 1, body))
        return found

    def _frames(self) -> Iterator[Tuple[int, bytes]]:
        while True:
            data = self._buffer
            if len(data) < 2:
                return
            size, at = data[1] & 0x7F, 2
            if size >= 126:
                wide = 2 if size == 126 else 8
                if len(data) < at + wide:
                    return
                size, at = int.from_bytes(data[at:at + wide], "big"), at + wide
            if not data[1] & 0x80 or size + len(self._parts) > MAX_MESSAGE:   # 页面发来的一定带掩码
                raise ConnectionError("bad frame")
            if len(data) < at + 4 + size:
                return
            mask, body = bytes(data[at:at + 4]), bytes(data[at + 4:at + 4 + size])
            final, kind = data[0] & 0x80, data[0] & 0x0F
            del data[:at + 4 + size]
            if size:
                key = (mask * (size // 4 + 1))[:size]
                body = (int.from_bytes(body, "little") ^ int.from_bytes(key, "little")).to_bytes(size, "little")
            if kind >= 8:
                yield kind, body
                continue
            if kind:
                self._kind, self._parts = kind, bytearray()
            self._parts += body
            if final:
                yield self._kind, bytes(self._parts)
                self._parts = bytearray()


def shake(connection: socket.socket, token: str, origin: str) -> Optional[Socket]:
    """核对口令与来源站点再接；不对的回 403，不说原因。"""
    connection.settimeout(SHAKE_SECONDS)
    head = b""
    while b"\r\n\r\n" not in head:
        piece = connection.recv(4096)
        if not piece or len(head) > 16384:
            return None
        head += piece
    head, rest = head.split(b"\r\n\r\n", 1)
    first, *lines = head.decode("latin-1").split("\r\n")
    fields = {name.strip().lower(): value.strip() for name, _colon, value in (line.partition(":") for line in lines)}
    asked, key = first.split(" "), fields.get("sec-websocket-key", "")
    if (len(asked) != 3 or asked[0] != "GET" or not hmac.compare_digest(asked[1].encode("latin-1"), f"/{token}".encode("ascii"))
            or fields.get("origin") != origin or fields.get("upgrade", "").lower() != "websocket" or not key):
        connection.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return None
    accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("latin-1")).digest())
    connection.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "
                       + accept + b"\r\n\r\n")
    connection.settimeout(None)
    return Socket(connection, rest)


class View:
    """一次看画面：开通道、等页面连上、解到页面关掉为止。全在自己的一条线程上。"""

    def __init__(self, origin: str, ready: Callable[[dict], None], *, make: Callable = Decoder,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._origin, self._tell, self._make, self._clock = origin, ready, make, clock
        self._told = False
        self._stop = threading.Event()
        self._connection: Optional[socket.socket] = None
        self._decoder = None
        self._thread = threading.Thread(target=self.run, name="pearnly-remote-view", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def running(self) -> bool:
        return self._thread.is_alive()

    def close(self, wait: float = 0.0) -> None:
        """``wait``：进程要退时等它把解码器放掉再走，不在媒体组件还跑着时结束进程。"""
        self._stop.set()
        connection = self._connection
        if connection is not None:
            try:
                connection.shutdown(socket.SHUT_RDWR)   # 让页面知道断了；那条线程自己看 _stop（Windows 上这样叫不醒正在收的线程）
            except OSError:
                pass   # 对方先关了
        if wait:
            self._thread.join(wait)

    def _ready(self, answer: dict) -> None:
        if not self._told:   # 只回一次：地址交出去以后再出事，由通道自己告诉页面
            self._told = True
            self._tell(answer)

    def run(self) -> None:
        try:
            self._decoder = self._make()
            token = secrets.token_urlsafe(32)
            with socket.create_server(("127.0.0.1", 0), backlog=2) as server:
                self._ready({"ok": True, "url": f"ws://127.0.0.1:{server.getsockname()[1]}/{token}"})
                page = self._accept(server, token)
            if page is not None:
                log.info("在 CC 里看另一台电脑的画面：开始")
                self._watch(page)
        except NoMedia as error:
            log.warning("这台电脑解不了远程画面：%s", error)
            self._ready({"ok": False, "code": "no_media"})
        except OSError as error:
            log.info("远程画面的本机通道断了：%r", error)
            self._ready({"ok": False, "code": "failed"})
        except Exception:
            log.exception("远程画面出错")
            self._ready({"ok": False, "code": "failed"})
        finally:
            if self._decoder is not None:
                self._decoder.close()
            if self._connection is not None:
                self._connection.close()
                log.info("在 CC 里看另一台电脑的画面：结束")

    def _accept(self, server: socket.socket, token: str) -> Optional[Socket]:
        until = self._clock() + JOIN_SECONDS
        server.settimeout(0.5)
        while not self._stop.is_set() and self._clock() < until:
            try:
                connection, _address = server.accept()
            except socket.timeout:
                continue
            try:
                page = shake(connection, token, self._origin)
            except OSError:
                page = None
            if page is None:
                connection.close()
                continue
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._connection = connection
            return page
        return None

    def _watch(self, page: Socket) -> None:
        ready, fresh, at = True, False, 0        # 页面收得下一张；有还没送的新画面；它的时间戳
        compact, colour = False, ""              # 页面收得下 NV12；告诉过它颜色怎么算
        need_key, asked, sent = True, 0.0, 0.0
        broken, wrong, silent = 0, 0, 0          # 连着坏几次；这一次观看里一共坏几次；连着几帧没画面

        busy, since = 0.0, self._clock()

        def ask(*, at_once: bool = False) -> None:
            nonlocal asked
            now = self._clock()
            if at_once or not asked or now - asked >= KEYFRAME_SECONDS:
                asked = now
                page.text("keyframe")

        def broke(error: DecodeError) -> bool:
            """解错了：换一个新解码器，从下一个关键帧接着解。回 False = 不再试了。"""
            nonlocal broken, wrong, silent, fresh, need_key
            broken, wrong, silent, fresh, need_key = broken + 1, wrong + 1, 0, False, True
            log.info("远程画面解错一次（连着第 %s 次）：%s", broken, error)
            self._decoder.close()
            try:
                self._decoder = self._make(soft=wrong >= SOFT_AFTER) if broken < GIVE_UP_AFTER else None
            except NoMedia:
                self._decoder = None
            if self._decoder is None:
                page.text("failed")
                return False
            ask(at_once=True)   # 对方屏幕静止时不再来小包，这次不要就没有下次了
            return True

        while not self._stop.is_set():
            if not page.waiting(STOP_SECONDS):
                continue
            messages = page.read()
            if messages is None:
                return
            began = self._clock()
            for is_text, body in messages:
                if is_text:
                    ready, compact = ready or body == b"next", compact or body == b"nv12"
                    continue
                unit = body[8:]
                if not unit:
                    continue
                if need_key and not has_keyframe(unit):
                    ask()
                    continue
                need_key = False
                try:
                    if self._decoder.decode(unit, int.from_bytes(body[:8], "little")):
                        fresh, at, silent = True, int.from_bytes(body[:8], "little"), 0
                        continue
                    silent += 1
                    if silent >= SILENT_PACKETS:
                        raise DecodeError("silent")
                except DecodeError as error:
                    if not broke(error):
                        return
            now = self._clock()
            if ready and fresh and (now - sent >= HURRY_SECONDS or not page.waiting()):
                try:
                    planes = self._decoder.planes() if compact else None
                    if planes is None:
                        width, height, picture = self._decoder.picture()
                    else:
                        width, height, found, picture = planes
                        if found != colour:
                            colour = found
                            page.text(colour)
                except DecodeError as error:
                    if not broke(error):
                        return
                    continue
                page.send(2, struct.pack("<IIQ", width, height, at), picture)
                ready, fresh, sent, broken = False, False, now, 0
            now = self._clock()
            busy += now - began
            if now - since >= SLOW_SECONDS:
                if busy >= (now - since) * SLOW_SHARE:
                    page.text("slow")
                busy, since = 0.0, now


class Viewer:
    """窗口进程里同一时间只有一条；再开就换掉前一条。"""

    def __init__(self, view: Callable = View) -> None:
        self._make, self._view = view, None

    def open(self, origin: str, ready: Callable[[dict], None]) -> None:
        self.close()
        self._view = self._make(origin, ready)
        self._view.start()

    def watching(self) -> bool:
        return self._view is not None and self._view.running()

    def close(self, wait: float = 0.0) -> None:
        view, self._view = self._view, None
        if view is not None:
            view.close(wait)
