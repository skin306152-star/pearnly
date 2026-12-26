# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用，互不影响）。

同一个云端账号能不能有两个会话、连上去进哪一个，由主机按「连接时的启动程序」认（12-26 云端主机实测：带 :data:`PROGRAM` 连，会计登着、
断开着都新开；之后各自断开再连，都回到自己的会话；换一串字就又另开一个）。所以：

- 桥平常的连接一律带 :data:`PROGRAM`（``window.program_for_connect``）。**这串字永远不要改**：改了就认不出原来的会话，会多占一个；
  它在远端只是设一下窗口标题，不起任何东西。安装连接带的是安装命令，自己另开一个、装完注销。
- 会计那个会话里也会由启动文件夹拉起一份云端 CC。她的登录程序把本机的盘都带上去时，那一份也看得到隧道盘。两份抢着取任务会乱，
  所以不在 CC 自己会话里的那份，看到本账号另有 CC 自己的会话就等着（:func:`stand_by`），没有才照旧干活（主机不认启动程序时）。

只读会话信息（``WTSQuerySessionInformation``），不碰任何会话。读不到按「没有自己的会话」算，行为同以前。
"""
from __future__ import annotations

import os
import sys
from typing import Callable, Iterable, Optional

from ..logger import get_logger

log = get_logger(__name__)

PROGRAM = "cmd.exe /c title Pearnly CC"

_INITIAL_PROGRAM, _USER, _DOMAIN = 0, 5, 7   # WTS_INFO_CLASS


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


def here(read: Optional[Callable[[], Optional[tuple]]] = None) -> bool:
    """这份云端 CC 在不在 CC 自己的会话里（报给桥：在，桥就不必再让着会计）。"""
    return _answer(mine, read)


def stand_by(read: Optional[Callable[[], Optional[tuple]]] = None) -> bool:
    """这份云端 CC 该不该等着：CC 自己的会话是另一个。"""
    return _answer(elsewhere, read)


__all__ = ["PROGRAM", "elsewhere", "here", "mine", "stand_by"]
