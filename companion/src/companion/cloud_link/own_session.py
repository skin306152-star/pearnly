# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用，互不影响）。

同一个云端账号能不能有两个会话、连上去进哪一个，由主机按「连接时的启动程序」认（12-26 云端主机实测）：带 :data:`PROGRAM` 连就另有一个
会话，之后断开再连都回到它；换一串字又另开一个。但隔很久以后的第一次登录会认错：会计登进来接走 CC 的会话，或 CC 连上去落进她断开着的
那个；紧接着再连一次就各归各（11-30、12-18、12-26 共四对）。所以：

- 桥平常的连接带 :func:`program`；**这串字的写法不要改**，改了就认不出原来的会话。它在远端只是设一下窗口标题，不起任何东西。
- 被挤下线、或落进不是自己的会话：换下一个编号马上重连，另开自己的，原来那个会话留给会计（``tomo_bridge._collided``）。
- 桥把这次的编号写在 ``ctl\\session-owner``；云端 CC 在编号对得上的会话里才取会话文件（:func:`may_take`）。会计会话里由启动文件夹拉起的
  那一份、CC 换号之前的那一份都看得到隧道盘（她的登录程序把本机的盘带上去时），靠这个不来抢。
- 主机要是每人只给一个会话，换号也还是同一个：短时间里又撞上就认定「共用」，桥写 ``any``，谁在谁取，并让着会计。这时 :class:`Watch`
  看着「另一台电脑上的人刚被接走」，报给桥还回去（``tomo_bridge._give_back``）。

只读会话信息（``WTSQuerySessionInformation``），不碰任何会话。读不到就照取，行为同以前。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ..logger import get_logger

log = get_logger(__name__)

PROGRAM = "cmd.exe /c title Pearnly CC"
OWNER_FILE = "session-owner"
ANY = "any"

_INITIAL_PROGRAM, _STATE, _CLIENT = 0, 8, 10   # WTS_INFO_CLASS
_ACTIVE = 0            # WTSActive：有人连着
_THIS = 0xFFFFFFFF     # WTS_CURRENT_SESSION
_READ_TRIES = 3
USED_SECONDS = 20.0    # 连着这么久才算在用
HANDOVER_SECONDS = 5.0   # 她断开到别的电脑接上，不超过这么久才算「被接走」；再久是她自己先走了


def program(number: int = 0) -> str:
    """第 ``number`` 个 CC 自己会话的启动程序；0 就是 :data:`PROGRAM`。"""
    return f"{PROGRAM} {int(number)}" if number else PROGRAM


def number_of(initial: Optional[str]) -> Optional[str]:
    """会话的启动程序 → CC 自己会话的编号（字符串，同 ``session-owner`` 里写的）；不是 CC 的回 None。"""
    text = str(initial or "").strip()
    if text == PROGRAM:
        return "0"
    rest = text[len(PROGRAM) + 1:] if text.startswith(PROGRAM + " ") else ""
    return rest if rest.isascii() and rest.isdigit() else None


def _ask(what: int, read):
    """当前会话的一项信息（``read(地址)``）；不是 Windows、读不了回 None。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    try:
        wts = ctypes.WinDLL("wtsapi32")
        wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                                    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        wts.WTSFreeMemory.argtypes, wts.WTSFreeMemory.restype = [ctypes.c_void_p], None
        found, size = ctypes.c_void_p(), wintypes.DWORD()
        if not wts.WTSQuerySessionInformationW(None, _THIS, what, ctypes.byref(found), ctypes.byref(size)):
            return None
        try:
            return read(found.value)
        finally:
            wts.WTSFreeMemory(found)
    except Exception as exc:  # noqa: BLE001
        log.info("读云端会话信息失败：%s", type(exc).__name__)
        return None


def _text(what: int) -> Optional[str]:
    import ctypes

    return _ask(what, ctypes.wstring_at)


def initial_program() -> Optional[str]:
    """当前会话的启动程序；普通会话是空串，读不了是 None。启动程序在会话里不变，但每次现读（一次调用，不费事）。"""
    return _text(_INITIAL_PROGRAM)


def here(read: Optional[Callable[[], Optional[str]]] = None) -> bool:
    """这份云端 CC 在不在 CC 自己的会话里（报给桥：在，桥自动连就不必先等会计关掉本机的登录程序）。"""
    return number_of((read or initial_program)()) is not None


def may_take(root: Path, read: Optional[Callable[[], Optional[str]]] = None) -> bool:
    """桥交在 ``ctl`` 的会话是不是给这一份云端 CC 的。旧版的桥没写归属、写的是 ``any``、读不到自己的启动程序：照取。"""
    owner = ""
    for left in range(_READ_TRIES, 0, -1):
        try:
            owner = (Path(root) / "ctl" / OWNER_FILE).read_text(encoding="ascii").strip()
            break
        except (FileNotFoundError, UnicodeDecodeError):
            return True
        except OSError:            # 桥正在替换这份文件、隧道盘刚断：读不到不等于没写，这一轮不取
            if left == 1:
                return False
            time.sleep(0.2)
    if not owner or owner == ANY:
        return True
    initial = (read or initial_program)()
    return initial is None or number_of(initial) == owner


class Watch:
    """这个会话里连着的是哪台电脑，每秒看一次（:meth:`note`）。桥交来新会话时 :meth:`taken` 答：刚才在用的是不是别的电脑上的人、
    现在被接过来了。那一段里桥交过会话的是另一台电脑的 CC，不是人，不算。"""

    def __init__(self, client: Optional[Callable[[], str]] = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._client, self._clock, self._lock = client or client_now, clock, threading.Lock()
        self._name, self._since, self._cc = "", 0.0, False    # 此刻连着的电脑、从什么时候起、它是不是 CC
        self._left: Optional[tuple] = None                    # 上一个在用的人：（电脑，什么时候断的）

    def note(self) -> None:
        name, now = self._client(), self._clock()
        with self._lock:
            if name == self._name:
                return
            if self._name and not self._cc and now - self._since >= USED_SECONDS:
                self._left = (self._name, now)
            self._name, self._since, self._cc = name, now, False

    def taken(self) -> bool:
        self.note()
        with self._lock:
            left, self._left = self._left, None               # 只算一次：她拿回去、CC 之后再连上来，要重新看
            self._cc = bool(self._name)
            return left is not None and bool(self._name) and left[0] != self._name and self._since - left[1] <= HANDOVER_SECONDS

    def run(self) -> None:
        while True:
            self.note()
            time.sleep(1.0)


WATCH = Watch(client=lambda: client_now())


_watching = False


def start_watch() -> None:
    """云端 CC 起来时调（``cloud_side.start``）：后台每秒看一眼，只读；一个进程只起一条线程。"""
    global _watching
    if _watching:
        return
    _watching = True
    threading.Thread(target=WATCH.run, name="cloud-session-watch", daemon=True).start()


def client_now() -> str:
    """当前会话此刻是哪台电脑连着（电脑名）；没人连着、读不了回空串。"""
    import ctypes

    if _ask(_STATE, lambda at: ctypes.c_int.from_address(at).value) != _ACTIVE:
        return ""
    return str(_text(_CLIENT) or "").upper()


__all__ = ["ANY", "OWNER_FILE", "PROGRAM", "WATCH", "Watch", "client_now", "here", "initial_program", "may_take", "number_of", "program",
           "start_watch"]
