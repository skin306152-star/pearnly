# -*- coding: utf-8 -*-
r"""代录开哪个 Express 程序（ExpressI.exe）：按这台电脑上的真实情况找，本地与云端同一个函数（:func:`find_program`）。

依次看（找到第一个真实存在的文件就用）：

1. 这张单的数据根（年度文件夹）里的 ``ExpressI.exe``：服务器版 Express 的程序就在年度文件夹里，同一年度的程序开同一年度的
   公司列表（10-27 实机：69EXP 的单要开 69EXP 的程序）。本地原来就是这样取，排第一，本地行为不变；
2. 成员配置里已有、文件还在的 ``express_exe``（配对时定的，或上次找到后写回的）；
3. 本 Windows 用户会话里正在跑的 ExpressI 进程的程序路径（云端登录后 Express 常已自动开在登录框，程序不在数据目录里，
   12-01 云端首次代录 ``Express program not found``）。只看本会话：服务器上别的账号的进程不看；
4. 系统登记：``App Paths\ExpressI.exe``、卸载信息里指向 ExpressI.exe 的（``DisplayIcon`` / ``InstallLocation``）、
   Windows 远程应用发布表（``Terminal Server\TSAppAllowList\Applications\*\Path``）。

TSplus 自己的发布配置存在哪里未证实（官方文档没查到），不读；它发布的程序在会话里开着时由第 3 条找到。

找不到回空串：代录按 ``program_missing`` 整批停（同批后面的单开的是同一个程序，必然也失败）。
本模块只读、不写文件；写回成员配置由调用方做（``host.express_program``）。Mac 上各探测可注入，离线测。
"""
from __future__ import annotations

import ntpath
import os
import sys
from typing import Callable, Iterable, List, Optional

from ..logger import get_logger

log = get_logger(__name__)

PROGRAM = "ExpressI.exe"


def _same_name(path: str) -> bool:
    return ntpath.basename(str(path or "").strip().strip('"')).lower() == PROGRAM.lower()


def _clean(path: str) -> str:
    """登记表里的值可能带引号、带图标序号（``"C:\\x\\ExpressI.exe",0``）、带环境变量。"""
    text = str(path or "").strip()
    if text.startswith('"') and '"' in text[1:]:
        text = text[1:text.index('"', 1)]
    elif "," in text and not text.lower().endswith(".exe"):
        text = text.rsplit(",", 1)[0]
    return os.path.expandvars(text.strip())


def find_program(*, roots: Iterable[str] = (), saved: str = "",
                 running: Optional[Callable[[], List[str]]] = None,
                 registered: Optional[Callable[[], List[str]]] = None,
                 is_file: Callable[[str], bool] = os.path.isfile) -> str:
    """按模块说明的顺序找 Express 程序，回第一个真实存在的路径；都没有回 ``""``。后面的探测只在前面没找到时才做。"""
    def first(paths: Iterable[str]) -> str:
        for path in paths:
            path = _clean(path)
            try:
                if path and _same_name(path) and is_file(path):
                    return path
            except OSError:
                continue
        return ""

    found = first(os.path.join(str(root), PROGRAM) for root in roots if str(root or "").strip())
    found = found or first([saved])
    for probe in (running if running is not None else running_programs,
                  registered if registered is not None else registered_programs):
        if found:
            break
        try:
            found = first(probe())
        except Exception as exc:  # noqa: BLE001 — 一种查法出错不影响下一种
            log.warning("找 Express 程序时一种查法失败：%s", type(exc).__name__)
    return found


def running_programs() -> List[str]:
    """本 Windows 会话里在跑的 ExpressI 进程的程序路径（别的会话的不列）。不是 Windows 回空。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32

    class Entry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    mine = wintypes.DWORD()
    if not kernel.ProcessIdToSessionId(kernel.GetCurrentProcessId(), ctypes.byref(mine)):
        return []
    raw = kernel.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not raw or raw == wintypes.HANDLE(-1).value:
        return []
    snap = wintypes.HANDLE(raw)  # 64 位句柄不能按 int 传（没设 argtypes 时会截成 32 位）
    out: List[str] = []
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        ok = kernel.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() == PROGRAM.lower():
                session = wintypes.DWORD()
                if (kernel.ProcessIdToSessionId(entry.th32ProcessID, ctypes.byref(session))
                        and session.value == mine.value):
                    path = _image_path(kernel, entry.th32ProcessID)
                    if path and path not in out:
                        out.append(path)
            ok = kernel.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snap)
    return out


def _image_path(kernel, pid: int) -> str:
    import ctypes
    from ctypes import wintypes

    handle = kernel.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        return buffer.value if kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) else ""
    finally:
        kernel.CloseHandle(handle)


_APP_PATHS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\ExpressI.exe"
_UNINSTALL = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
              r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")
_REMOTE_APPS = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Terminal Server\TSAppAllowList\Applications"


def registered_programs() -> List[str]:
    """系统登记里指向 ExpressI.exe 的路径（只读注册表）：App Paths、卸载信息、远程应用发布表。不是 Windows 回空。"""
    if sys.platform != "win32":
        return []
    import winreg

    out: List[str] = []
    hives = (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE)

    def value(key, name: str) -> str:
        try:
            return str(winreg.QueryValueEx(key, name)[0] or "")
        except OSError:
            return ""

    def subkeys(key):
        index = 0
        while True:
            try:
                yield winreg.EnumKey(key, index)
            except OSError:
                return
            index += 1

    for hive in hives:
        try:
            with winreg.OpenKey(hive, _APP_PATHS) as key:
                out.append(value(key, ""))
        except OSError:
            pass
        for base in _UNINSTALL:
            try:
                with winreg.OpenKey(hive, base) as root:
                    for name in list(subkeys(root)):
                        try:
                            with winreg.OpenKey(root, name) as item:
                                icon = _clean(value(item, "DisplayIcon"))
                                if _same_name(icon):
                                    out.append(icon)
                                place = value(item, "InstallLocation").strip().strip('"')
                                if place:
                                    out.append(ntpath.join(place, PROGRAM))
                        except OSError:
                            continue
            except OSError:
                pass
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _REMOTE_APPS) as root:
            for name in list(subkeys(root)):
                try:
                    with winreg.OpenKey(root, name) as item:
                        out.append(value(item, "Path"))
                except OSError:
                    continue
    except OSError:
        pass
    return [path for path in out if _same_name(_clean(path))]


__all__ = ["PROGRAM", "find_program", "registered_programs", "running_programs"]
