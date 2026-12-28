# -*- coding: utf-8 -*-
"""本机有 Express 停在「重算结存」或别的会独占整本账的画面吗（D-145，12-27；画面清单见 :data:`MARKERS`）。

Express 按下「重算结存」后逐张独占打开账套文件；那一刻只要有人开着其中一张（共享只读也算），它拿不到就崩（ExpressI.exe 1.0.1.94，
0xc0000005，两次现场同一偏移）。账不坏，但人手上的 Express 没了。所以 CC 在打开账套文件之前先看一眼：本机任一 Express 的主窗口
标题是重算画面，就当「账套被独占」，一张都不开（读取层 ``dbf_schema.Table`` / ``open_raw``、写前探测 ``account_lock.exclusive_tables``
都问这里）。画面在人按下「计算」之前至少几秒就打开了（12-27 测试机按键日志），所以能赶在它独占之前让开。

只读标题、不给 Express 发任何消息（``InternalGetWindowText``，同代录 ``win32_desk._itext``）：Express 正忙着重算时也读得到，也不会
打扰它。看不到别的电脑上的 Express——那一种只能靠少开、开得短来减少，归不了零。认不出是哪本账套（账套路径在状态栏里，要发消息才
读得到）：本机有一个 Express 在重算画面，这台电脑上的账套就都先不碰，画面关了自己恢复。

不依赖 dbf、不依赖代录：读取层最底下也能导入。
"""
from __future__ import annotations

import contextlib
import contextvars
import errno
import sys
import threading
import time
from typing import Callable, List, Optional

PROCESS = "expressi.exe"
# 会逐个独占账套文件、或重写整本账的画面（窗口标题，认其中一段就够）。12-27、12-28 测试机 2 实录：
# - 重算结存：主窗口「Express Accounting - คำนวณยอดสะสม/คงเหลือ/ลงบัญชีสินค้า」，按下后每张表、每个索引都以不共享方式打开（Procmon）；
# - 重排索引（8 → 1 → 6）：弹窗「ระบบจัดการแฟ้มข้อมูล」，按下后逐个不共享打开索引文件（Procmon）；
# - 年结（8 → 4）、恢复备份（8 → 1 → 3）：标题实录，执行没录；它们重写整本账，做的时候本来就不该再写进去、读出来的也不算数。
# 停在画面上、没按执行时都还是共享打开。重算订购 / 待售量（4 → 7 → 6）、总账重算变动额（5 → A）执行时也是共享打开（Procmon），不拦。
MARKERS = ("คำนวณยอดสะสม", "ระบบจัดการแฟ้มข้อมูล", "ปิดประมวลผลสิ้นปี", "นำข้อมูลสำรองมาใช้")
TTL_SECONDS = 0.5   # 一次写单要开几十次表：半秒内只枚举一次窗口（画面比按下早出现几秒，半秒不影响让开）

REFUSED_SECONDS = 120.0   # 这条线程被拦过之后这么久内仍算「刚被拦过」（没人 :func:`forgive` 时自己过期）

_lock = threading.Lock()
_cached: tuple = (0.0, False)
_local = threading.local()
_finishing: "contextvars.ContextVar[bool]" = contextvars.ContextVar("pearnly_express_busy_finishing", default=False)


@contextlib.contextmanager
def finishing():
    """一张单已经写进账套、正在读回核对的这一段：不拦。这时让开等于把写好的单撤掉——撤回要再开表写一遍，Express 真开始独占
    的话还撤不干净；把这一两秒的读回做完，是手上最短的一条路。"""
    token = _finishing.set(True)
    try:
        yield
    finally:
        _finishing.reset(token)
PROBE: Optional[Callable[[], List[str]]] = None   # 测试可换：回本机 Express 各主窗口的标题


def _titles() -> List[str]:
    """本机所有顶层窗口里，标题带标记、且属于 ExpressI 进程（认不出进程的也算：标题本身够特别）的那些标题。只枚举、不发消息。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes as W

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    proc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
    user32.EnumWindows.argtypes = [proc, W.LPARAM]
    user32.InternalGetWindowText.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
    kernel32.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
    kernel32.OpenProcess.restype = W.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]
    kernel32.CloseHandle.argtypes = [W.HANDLE]
    found: List[str] = []

    def exe_of(hwnd) -> str:
        pid = W.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        handle = kernel32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ""
        try:
            buffer = ctypes.create_unicode_buffer(520)
            size = W.DWORD(520)
            if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                return ""
            return buffer.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        finally:
            kernel32.CloseHandle(handle)

    def top(hwnd, _):
        buffer = ctypes.create_unicode_buffer(256)
        user32.InternalGetWindowText(hwnd, buffer, 256)
        title = buffer.value
        if title and any(marker in title for marker in MARKERS) and exe_of(hwnd) in (PROCESS, ""):
            found.append(title)
        return True

    user32.EnumWindows(proc(top), 0)
    return found


def showing() -> bool:
    """本机此刻有 Express 停在重算画面。枚举出错（极少：会话切换中）当作没有——不能因为看不了窗口就把读写全停掉。"""
    global _cached
    now = time.monotonic()
    with _lock:
        at, value = _cached
        if PROBE is None and now - at < TTL_SECONDS:
            return value
    try:
        titles = PROBE() if PROBE is not None else _titles()
        value = any(marker in (title or "") for title in titles for marker in MARKERS)
    except Exception:  # noqa: BLE001
        value = False
    with _lock:
        _cached = (now, value)
    return value


def refuse(path) -> None:
    """重算画面开着就不许打开 ``path``：抛的是 Express 真独占着表时系统给的同一种错（``PermissionError``，Errno 13），
    各入口已有的「账套被独占」处理原样接住。"""
    if _finishing.get():
        return
    if showing():
        _local.refused_at = time.monotonic()
        raise PermissionError(errno.EACCES, "Express is on its recalculation screen on this computer, the file was not opened",
                              str(path))


def refused() -> bool:
    """这条线程手上这件事里，有没有哪一次打开被上面拦过。读表出错被吞成默认值的地方不少（科目、日记账、部门、公司名读不到就
    用缺省）：拦过一次之后，这件事读到的东西就不能再当真——写前探测（``exclusive_tables``）据此把表全报成被独占，不落笔。
    每件事开头 :func:`forgive`。"""
    at = getattr(_local, "refused_at", None)
    return at is not None and time.monotonic() - at < REFUSED_SECONDS


def forgive() -> None:
    """开始一件新的事（一张单、一轮补齐）：这条线程之前被拦过的不算在它头上。"""
    _local.refused_at = None
