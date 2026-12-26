# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用，互不影响）。

同一个云端账号能不能有两个会话、连上去进哪一个，由主机按「连接时的启动程序」认（12-26 云端主机实测：带 :data:`PROGRAM` 连，会计登着、
断开着都新开；之后各自断开再连，都回到自己的会话；换一串字就又另开一个）。所以：

- 桥平常的连接一律带 :data:`PROGRAM`（``window.program_for_connect``）。**这串字永远不要改**：改了就认不出原来的会话，会多占一个；
  它在远端只是设一下窗口标题，不起任何东西。安装连接带的是安装命令，自己另开一个、装完注销。
- 会计那个会话里也会由启动文件夹拉起一份云端 CC。她的登录程序把本机的盘都带上去时，那一份也看得到隧道盘。两份抢着取任务会乱，
  所以不在 CC 自己会话里的那份，看到本账号另有 CC 自己的会话就等着（:func:`stand_by`），没有才照旧干活（主机不认启动程序时）。

主机要是每人只给一个会话（不认启动程序），连上去接到的就是会计正用着的那个。云端 CC 用 :class:`Watch` 看着：
另一台电脑上的人正连着，随即换成了桥那台 = 她刚被接走；报给桥，桥把会话还给她（``tomo_bridge._give_back``）。

只读会话信息（``WTSQuerySessionInformation``），不碰任何会话。读不到按「没有自己的会话」算，行为同以前。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from typing import Callable, Iterable, Optional

from ..logger import get_logger

log = get_logger(__name__)

PROGRAM = "cmd.exe /c title Pearnly CC"

_INITIAL_PROGRAM, _USER, _DOMAIN, _STATE, _CLIENT = 0, 5, 7, 8, 10   # WTS_INFO_CLASS
_ACTIVE = 0            # WTSActive：有人连着
USED_SECONDS = 20.0    # 连着这么久才算在用
HANDOVER_SECONDS = 5.0   # 她断开到别的电脑接上，不超过这么久才算「被接走」；再久是她自己先走了


def mine(current: int, rows: Iterable[tuple]) -> bool:
    """``current`` 这个会话是不是 CC 自己的。``rows``：``(会话号, 启动程序, 账号)``。"""
    return any(sid == current and program == PROGRAM for sid, program, _user in rows)


def elsewhere(current: int, rows: Iterable[tuple]) -> bool:
    """CC 自己的会话是另外一个：本账号另有会话带着 :data:`PROGRAM`，而 ``current`` 不是。"""
    rows = list(rows)
    if mine(current, rows):
        return False
    user = next((name for sid, _program, name in rows if sid == current), "")
    return bool(user) and any(sid != current and program == PROGRAM and name == user for sid, program, name in rows)


def _read() -> Optional[tuple]:
    """``(当前会话号, [(会话号, 启动程序, 账号)])``；不是 Windows、读不了回 None。别的账号的会话读不到，跳过。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)

    class Info(ctypes.Structure):
        _fields_ = [("sid", wintypes.DWORD), ("station", wintypes.LPWSTR), ("state", ctypes.c_int)]

    wts.WTSEnumerateSessionsW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                                          ctypes.POINTER(ctypes.POINTER(Info)), ctypes.POINTER(wintypes.DWORD)]
    wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                                ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
    wts.WTSFreeMemory.argtypes, wts.WTSFreeMemory.restype = [ctypes.c_void_p], None

    def ask(sid: int, what: int) -> str:
        found, size = ctypes.c_void_p(), wintypes.DWORD()
        if not wts.WTSQuerySessionInformationW(None, sid, what, ctypes.byref(found), ctypes.byref(size)):
            return ""
        try:
            return ctypes.wstring_at(found.value) if found.value else ""
        finally:
            wts.WTSFreeMemory(found)

    current = wintypes.DWORD()
    kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    if not kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(current)):
        return None
    table, count = ctypes.POINTER(Info)(), wintypes.DWORD()
    if not wts.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(table), ctypes.byref(count)):
        return None
    try:
        ids = [table[i].sid for i in range(count.value)]
    finally:
        wts.WTSFreeMemory(ctypes.cast(table, ctypes.c_void_p))
    rows = []
    for sid in ids:
        name = ask(sid, _USER)
        if name:
            rows.append((sid, ask(sid, _INITIAL_PROGRAM), (ask(sid, _DOMAIN) + "\\" + name).lower()))
    return current.value, rows


def _answer(rule: Callable[[int, list], bool], read) -> bool:
    try:
        found = (read or _read)()
        return found is not None and rule(*found)
    except Exception as exc:  # noqa: BLE001 - 读不到会话信息：照没有自己的会话跑（同以前）
        log.info("读云端会话信息失败：%s", type(exc).__name__)
        return False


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
    """本进程所在的会话此刻是哪台电脑连着（电脑名）；没人连着、不是 Windows、读不了回空串。"""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    try:
        wts = ctypes.WinDLL("wtsapi32")
        wts.WTSQuerySessionInformationW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
                                                    ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        wts.WTSFreeMemory.argtypes, wts.WTSFreeMemory.restype = [ctypes.c_void_p], None

        def ask(what: int, read):
            found, size = ctypes.c_void_p(), wintypes.DWORD()
            if not wts.WTSQuerySessionInformationW(None, 0xFFFFFFFF, what, ctypes.byref(found), ctypes.byref(size)):   # 当前会话
                return None
            try:
                return read(found.value)
            finally:
                wts.WTSFreeMemory(found)

        if ask(_STATE, lambda at: ctypes.c_int.from_address(at).value) != _ACTIVE:
            return ""
        return str(ask(_CLIENT, ctypes.wstring_at) or "").upper()
    except Exception:  # noqa: BLE001
        return ""


def here(read: Optional[Callable[[], Optional[tuple]]] = None) -> bool:
    """这份云端 CC 在不在 CC 自己的会话里（报给桥：在，桥就不必再让着会计）。"""
    return _answer(mine, read)


def stand_by(read: Optional[Callable[[], Optional[tuple]]] = None) -> bool:
    """这份云端 CC 该不该等着：CC 自己的会话是另一个。"""
    return _answer(elsewhere, read)


__all__ = ["PROGRAM", "WATCH", "Watch", "client_now", "elsewhere", "here", "mine", "stand_by", "start_watch"]
