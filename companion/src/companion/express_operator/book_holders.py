# -*- coding: utf-8 -*-
"""进公司后核对的替代依据：哪个进程占着账套目录里的表文件（云端 Express 的状态栏读不到字时用，主会话 12-16 定）。

本地版核公司只认 Express 状态栏「公司名 (账套路径) by 用户」（``session.company_ok``）。云端主窗的状态栏是 BCGPStatusBar（不是通用
控件），WM_GETTEXT、UI Automation、MSAA 都读不到字（12-01 真机证实）。这时改用 Windows 重启管理器只读查「这几个目录里的 *.DBF 被
哪些进程开着」，两条都满足才算进对了账套：

1. 目标账套目录里的表文件被 CC 自己起的那个 Express（按进程号）开着；
2. 这个进程没有开着别的账套目录的表文件（同一数据根下其余带 *.DBF 的文件夹；程序所在文件夹、系统表文件夹 ``secure`` 不算）。

任一不满足都不算进对：别的目录被它开着 = 开错了公司（``other``），停下；目标目录也没被它开着 = 还没打开 / 查不出（``none``），按
现有口径等到时限、报认不出的画面。查询只读、有超时，查不出来当作不满足。

局限（记在施工记录）：读不出公司名，只能证明这个进程开着这个目录（一个目录只登记一家公司）；只比同一数据根下的兄弟目录，
别的年度根下的目录不查（Express 一次只开一家）。
"""
from __future__ import annotations

import os
import threading
from typing import Dict, Iterable, List, Optional

DIRS_MAX = 64          # 同一数据根下最多比这么多个账套目录（按名字排），多了只取前面的
FILES_MAX = 64         # 每个目录最多登记这么多个表文件（按名字排）；够判断谁开着
TIMEOUT_S = 8.0        # 一次查询（全部目录）的时限；超了当查不出
SYSTEM_DIRS = ("SECURE",)  # Express 的系统表文件夹（公司登记表 SCCOMP 等），不算账套目录

OK, OTHER, NONE = "ok", "other", "none"


def _norm(path) -> str:
    return os.path.normcase(os.path.normpath(str(path or ""))).rstrip("\\/")


def _has_tables(folder: str) -> bool:
    try:
        return any(name.upper().endswith(".DBF") for name in os.listdir(folder))
    except OSError:
        return False


def other_books(account_dir: str, program_dir: str = "") -> List[str]:
    """同一数据根下、除目标账套以外带 *.DBF 的文件夹（程序所在文件夹与系统表文件夹不算）。列不了回空。"""
    target = _norm(account_dir)
    parent = os.path.dirname(os.path.normpath(str(account_dir or "")).rstrip("\\/"))  # 保留原写法（Windows 上 normcase 会转小写）
    skip = {target, _norm(program_dir), _norm(parent)}
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return []
    found = []
    for name in names:
        path = os.path.join(parent, name)
        if name.upper() in SYSTEM_DIRS or _norm(path) in skip or not os.path.isdir(path):
            continue
        if _has_tables(path):
            found.append(path)
        if len(found) >= DIRS_MAX:
            break
    return found


def verdict(pid: Optional[int], holders: Dict[str, Iterable[int]], target: str) -> str:
    """按查到的占用判：``ok`` = 目标目录被 ``pid`` 开着、别的目录都没有；``other`` = 别的账套目录被 ``pid`` 开着（开错了公司）；
    ``none`` = 目标目录没被它开着、或没有进程号。``holders`` 是 ``{目录: [进程号]}``，目标目录要在里面。"""
    if not pid:
        return NONE
    mine = int(pid)
    key = _norm(target)
    if any(mine in set(pids or ()) for path, pids in holders.items() if _norm(path) != key):
        return OTHER
    held = next((pids for path, pids in holders.items() if _norm(path) == key), ())
    return OK if mine in set(held or ()) else NONE


# ── Windows：重启管理器（rstrtmgr）只读查询 ─────────────────────────────────────────

def _tables(folder: str) -> List[str]:
    try:
        names = sorted(name for name in os.listdir(folder) if name.upper().endswith(".DBF"))
    except OSError:
        return []
    return [os.path.join(folder, name) for name in names[:FILES_MAX]]


def _holders_of(files: List[str]) -> List[int]:
    """这些文件被哪些进程开着（RmStartSession → RmRegisterResources → RmGetList → RmEndSession）：不关、不重启任何进程。
    查询失败抛 OSError。"""
    import ctypes

    class _Unique(ctypes.Structure):
        _fields_ = [("dwProcessId", ctypes.c_ulong), ("ProcessStartTime", ctypes.c_ulonglong)]

    class _Info(ctypes.Structure):
        _fields_ = [("Process", _Unique), ("strAppName", ctypes.c_wchar * 256),
                    ("strServiceShortName", ctypes.c_wchar * 64), ("ApplicationType", ctypes.c_int),
                    ("AppStatus", ctypes.c_ulong), ("TSSessionId", ctypes.c_ulong), ("bRestartable", ctypes.c_int)]

    if not files:
        return []
    rm = ctypes.WinDLL("rstrtmgr")
    handle = ctypes.c_ulong(0)
    key = ctypes.create_unicode_buffer(33)  # CCH_RM_SESSION_KEY + 1
    rc = rm.RmStartSession(ctypes.byref(handle), 0, key)
    if rc:
        raise OSError(f"RmStartSession {rc}")
    try:
        paths = (ctypes.c_wchar_p * len(files))(*files)
        rc = rm.RmRegisterResources(handle, len(files), paths, 0, None, 0, None)
        if rc:
            raise OSError(f"RmRegisterResources {rc}")
        need, count, reasons = ctypes.c_uint(0), ctypes.c_uint(0), ctypes.c_ulong(0)
        rc = rm.RmGetList(handle, ctypes.byref(need), ctypes.byref(count), None, ctypes.byref(reasons))
        if rc == 0:
            return []
        if rc != 234 or not need.value:  # 234 = ERROR_MORE_DATA：有占用者，按要的个数再取
            raise OSError(f"RmGetList {rc}")
        items = (_Info * need.value)()
        count = ctypes.c_uint(need.value)
        rc = rm.RmGetList(handle, ctypes.byref(need), ctypes.byref(count), items, ctypes.byref(reasons))
        if rc:
            raise OSError(f"RmGetList {rc}")
        return sorted({int(items[i].Process.dwProcessId) for i in range(count.value)})
    finally:
        rm.RmEndSession(handle)


def query(dirs: Iterable[str], timeout: float = TIMEOUT_S, holders_of=None) -> Dict[str, List[int]]:
    """``{目录: [进程号]}``：每个目录里的 *.DBF 被哪些进程开着。整次查询超过 ``timeout`` 秒或出错抛 OSError（调用方当查不出）。"""
    holders_of = holders_of or _holders_of
    wanted = [str(d) for d in dirs if str(d or "").strip()]
    out: Dict[str, List[int]] = {}
    failed: List[BaseException] = []

    def run():
        try:
            for folder in wanted:
                out[folder] = holders_of(_tables(folder))
        except BaseException as exc:  # noqa: BLE001 - 交回调用线程
            failed.append(exc)

    worker = threading.Thread(target=run, name="book-holders", daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise OSError("book holders query timed out")
    if failed:
        raise OSError(f"book holders query failed: {type(failed[0]).__name__}: {failed[0]}")
    return dict(out)
