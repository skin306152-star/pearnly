# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用；不被挤、不挤她、不打断她，云端不多占资源）。

主机的策略是每个账号一个会话。普通桌面类型的连接之间，主机随时可能把一个接到另一个里——带不带启动程序、带哪一串都挡不住，两个方向都有
（12-26 云端主机重现 8 次）。RemoteApp 类型的会话主机另算：7 轮、谁先谁后、隔 20 秒到 10 分钟，没有一次碰到会计的桌面。所以：

- **编号 0 = RemoteApp 类型**（:data:`APP`），平常都用它。每次登录上由桥叫主机在会话里起这个程序：设上 :data:`ENV` 再打开启动文件夹里的
  ``CC.lnk``（云端 CC 自己升级时改它指向新版本；路径由云端那边的 cmd 展开）。这种会话没有桌面，占内存约是桌面会话的一半，云端 CC 退出后
  主机自己注销它，不留残余。它会把会话里的窗口画到本机，所以连接放在本机一个看不见的桌面上（``screen``）。
- 会话里没有窗口约 30 秒就会被主机注销：云端 CC 留一个 1×1、放在屏幕外的窗口撑着（:func:`keep_window`）；服务商自动开的那个 Express
  停在登录框、没人用，关掉（:func:`close_unused_express`）。
- 会计登录时启动文件夹也会拉起一份云端 CC：看到 :data:`MARK` 知道 CC 有自己的会话，立刻退出（:func:`settle`）。
- 主机换给 CC 一个新会话后（注销、重启、换编号），接上的那份记下位子（:func:`take_seat`）；旧会话里的那份看到位子不是自己的、没人连着、
  手上没有单，就注销自己的会话（:class:`Seat`）。任何时候属于 CC 的会话只留一个，别人的会话从不碰。

**兜底**（主机不许 RemoteApp、连上后云端一直没回音）：编号 1 起是带启动程序的桌面会话（:func:`program`），撞上了换下一个编号
（``tomo_bridge._collided``）；主机连这样也只给一个会话，就认定共用，让着会计。CC 每次启动先回到编号 0 再试。

桥把这次的编号写在 ``ctl\\session-owner``，编号对得上的那份云端 CC 才取会话文件、才碰 ``ctl``（:func:`may_take`）；共用时写 ``any``。

只读会话信息（``WTSQuerySessionInformation``），不碰任何会话。读不到就照取，行为同以前。
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from ..logger import get_logger

log = get_logger(__name__)

PROGRAM = "cmd.exe /c title Pearnly CC"
ENV = "PEARNLY_CC_SESSION"
# RemoteApp 类型：主机上起的程序与参数。cmd 展开 %APPDATA%；它的黑框只画在本机看不见的桌面上
APP = ("C:\\Windows\\System32\\cmd.exe",
       '/c set "' + ENV + '=0"&& start "" "%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\CC.lnk"')
MARK = ".own-session"      # 在安装目录里：CC 有自己的会话，别的会话里的那份不用跑
MARK_DAYS = 7              # 标记这么久没更新就不算（主机后来不给 RemoteApp 了，别的会话里的那份得能跑起来）
SEAT = ".session-now"      # 在安装目录里：接着桥的是哪个编号、哪个会话
OWNER_FILE = "session-owner"
ANY = "any"

_INITIAL_PROGRAM, _STATE, _CLIENT = 0, 8, 10   # WTS_INFO_CLASS
_ACTIVE = 0            # WTSActive：有人连着
_THIS = 0xFFFFFFFF     # WTS_CURRENT_SESSION
_READ_TRIES = 3
USED_SECONDS = 20.0    # 连着这么久才算在用
HANDOVER_SECONDS = 5.0   # 她断开到别的电脑接上，不超过这么久才算「被接走」；再久是她自己先走了


def program(number: int) -> str:
    """兜底：第 ``number`` 个带启动程序的桌面会话（1 起）。这串字在远端只是设一下窗口标题。"""
    return f"{PROGRAM} {int(number)}"


def number_of(initial: Optional[str]) -> Optional[str]:
    """会话的启动程序 → 兜底那几个桌面会话的编号（字符串，同 ``session-owner`` 里写的）；不是 CC 的回 None。"""
    text = str(initial or "").strip()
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


def mine(read: Optional[Callable[[], Optional[str]]] = None, env=None, app: Optional[Callable[[], bool]] = None) -> Optional[str]:
    """这份云端 CC 所在会话的编号：``"0"`` = CC 自己的 RemoteApp 会话；``"1"`` 起 = 兜底的桌面会话；空串 = 别人的会话；None = 读不到。
    RemoteApp 会话看两样：连接拉起它时设的 :data:`ENV`，或会话里有主机的 RemoteApp 外壳——重连时计划任务拉起的那份没有前一样
    （12-27 真机：它占着单实例锁，又以为自己在别人的会话里）。"""
    given = str((os.environ if env is None else env).get(ENV) or "")
    if given.isascii() and given.isdigit():
        return given
    if (app or remote_app_here)():
        return "0"
    initial = (read or initial_program)()
    return None if initial is None else number_of(initial) or ""


def remote_app_here() -> bool:
    """本会话是 RemoteApp 类型（外壳是 ``rdpshell.exe``，没有桌面）。"""
    return bool(_processes_here(lambda name: name == "rdpshell.exe"))


def here(read: Optional[Callable[[], Optional[str]]] = None) -> bool:
    """这份云端 CC 在不在 CC 自己的会话里（报给桥）。"""
    return bool(mine(read))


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
    number = mine(read)
    return number is None or number == owner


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


# ── 云端 CC 起来时 ────────────────────────────────────────────────────────────

def settle(base: Optional[Path], read: Optional[Callable[[], Optional[str]]] = None) -> bool:
    """云端 CC 起来先看自己该不该跑，回 False = 立刻退出：CC 有自己的会话（:data:`MARK`）而这份在别人的会话里。
    在 CC 自己的 RemoteApp 会话里：记下标记；在兜底的桌面会话里：去掉标记（那时别的会话里的可能还用得上）。"""
    number = mine(read)
    mark = Path(base) / MARK if base is not None else None
    if mark is None:
        return True
    try:
        if number == "0":
            mark.write_text("", encoding="ascii")
        elif number:
            mark.unlink(missing_ok=True)
        elif number == "" and mark.exists() and time.time() - mark.stat().st_mtime < MARK_DAYS * 86400:
            log.info("CC 有自己的云端会话，这个会话里的这份不用跑")
            return False
    except OSError as exc:
        log.info("云端会话标记读写失败：%s", type(exc).__name__)
    return True


def session_id() -> int:
    """本进程所在的会话号；不是 Windows、读不了回 0。"""
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    found = wintypes.DWORD()
    return int(found.value) if ctypes.WinDLL("kernel32").ProcessIdToSessionId(os.getpid(), ctypes.byref(found)) else 0


def _log_off() -> None:
    """注销本会话（只有本会话）。"""
    import ctypes
    from ctypes import wintypes

    wts = ctypes.WinDLL("wtsapi32")
    wts.WTSLogoffSession.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL]
    wts.WTSLogoffSession(None, _THIS, False)


SEAT_SECONDS = 10.0


class Seat:
    """CC 自己的会话只留一个：每次接上桥时 :meth:`take`；之后每 10 秒 :meth:`look` 一次，位子给了 CC 的另一个会话、这边没人连着、
    连着两次都没有单在做，就注销自己。别人的会话里（编号空）从不注销。``busy`` 由 ``main.step_cloud_loop`` 接上。"""

    def __init__(self, base: Callable[[], Optional[Path]], number=None, session: Callable[[], int] = session_id,
                 connected: Optional[Callable[[], bool]] = None, log_off: Callable[[], None] = _log_off) -> None:
        self._base, self._number, self._session = base, number or mine, session
        self._connected, self._log_off = connected or (lambda: bool(client_now())), log_off
        self.busy: Callable[[], bool] = lambda: False
        self._idle, self._started = 0, False

    def _me(self) -> str:
        number, session = self._number(), self._session()
        return f"{number} {session}" if number and session else ""

    def take(self) -> None:
        me, base = self._me(), self._base()
        if not me or base is None:
            return
        try:
            (Path(base) / SEAT).write_text(me, encoding="ascii")
            if me.startswith("0 "):
                (Path(base) / MARK).write_text("", encoding="ascii")
        except OSError as exc:
            log.info("云端会话位子没记下：%s", type(exc).__name__)

    def look(self) -> bool:
        """该注销就注销，回注销了没有。"""
        me, base = self._me(), self._base()
        try:
            now = (Path(base) / SEAT).read_text(encoding="ascii").strip() if me and base is not None else ""
        except (OSError, ValueError):
            now = ""
        gone = bool(now) and now != me and not self._connected() and not self.busy()
        self._idle = self._idle + 1 if gone else 0
        if self._idle < 2:
            return False
        log.info("CC 换了新的云端会话，注销这个旧的")
        self._log_off()
        return True

    def start(self) -> None:
        if self._started:
            return
        self._started = True

        def run() -> None:
            while True:
                time.sleep(SEAT_SECONDS)
                try:
                    if self.look():
                        return
                except Exception:
                    log.exception("看云端会话位子失败")

        threading.Thread(target=run, name="cloud-session-seat", daemon=True).start()


def _base() -> Optional[Path]:
    from . import cloud_self

    return cloud_self.install_base()


SEAT_WATCH = Seat(_base)


def in_app(env=None, app: Optional[Callable[[], bool]] = None) -> bool:
    """在 CC 自己的 RemoteApp 会话里。"""
    return mine(lambda: "", env, app) == "0"


def keep_window() -> None:
    """留一个看不见的小窗口：RemoteApp 会话里一个窗口都没有时，主机约 30 秒后注销它。一条线程只为它转消息。"""
    if sys.platform != "win32":
        return

    def run() -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *([ctypes.c_int] * 4),
                                           wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        # WS_EX_NOACTIVATE；WS_POPUP | WS_VISIBLE。不加 WS_EX_TOOLWINDOW：那种窗口主机不算
        if not user32.CreateWindowExW(0x08000000, "STATIC", "CC", 0x90000000, -32000, -32000, 1, 1, None, None, None, None):
            log.warning("云端会话的小窗口没建成")
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.DispatchMessageW(ctypes.byref(message))

    threading.Thread(target=run, name="cloud-keep-window", daemon=True).start()


EXPRESS_WATCH_SECONDS = 90.0   # 服务商的登录脚本开 Express 在登录后几秒到几十秒


def close_unused_express(end: Optional[Callable[[], int]] = None, sleep: Callable[[float], None] = time.sleep,
                         clock: Callable[[], float] = time.monotonic, fresh: Optional[Callable[[], bool]] = None) -> threading.Thread:
    """CC 自己的 RemoteApp 会话里，服务商的登录脚本自动开的 Express 停在登录框、没人会用：关掉，不白占内存。
    只在刚登录出来的新会话里做、只在起来后的这一阵子看、只关本会话里的；CC 直写不经 Express 程序。早就登着的会话不碰：
    主机要是把人开着的会话接给了 CC，里面的 Express 是她的。"""
    end = end or _end_express_here
    fresh = fresh or just_logged_on

    def run() -> None:
        if not fresh():
            log.info("这个云端会话不是刚登录的，里面的 Express 不动")
            return
        until, closed = clock() + EXPRESS_WATCH_SECONDS, 0
        while clock() < until:
            closed += end()
            sleep(3.0)
        log.info("云端会话里自动开的 Express · 关了=%d", closed)

    thread = threading.Thread(target=run, name="cloud-close-express", daemon=True)
    thread.start()
    return thread


FRESH_SECONDS = 180.0


def just_logged_on() -> bool:
    """本会话是不是刚登录出来的（:data:`FRESH_SECONDS` 内）；读不到按不是。"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):   # WTSINFOW
        _fields_ = [("state", ctypes.c_int), ("sid", wintypes.DWORD), ("counts", wintypes.DWORD * 6), ("station", wintypes.WCHAR * 32),
                    ("domain", wintypes.WCHAR * 17), ("user", wintypes.WCHAR * 21), ("connect", ctypes.c_int64), ("disconnect", ctypes.c_int64),
                    ("input", ctypes.c_int64), ("logon", ctypes.c_int64), ("now", ctypes.c_int64)]

    def age(at: int) -> float:
        info = Info.from_address(at)
        return (info.now - info.logon) / 1e7 if info.logon > 0 else -1.0

    found = _ask(24, age)   # WTSSessionInfo
    log.info("云端会话登录了 %s 秒", "?" if found is None else int(found))
    return found is not None and 0 <= found <= FRESH_SECONDS


def _processes_here(wanted: Callable[[str], bool]) -> list:
    """本会话里名字合 ``wanted``（小写）的进程号；不是 Windows、读不了回空。"""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    class Info(ctypes.Structure):
        _fields_ = [("sid", wintypes.DWORD), ("pid", wintypes.DWORD), ("name", wintypes.LPWSTR), ("user", wintypes.LPVOID)]

    try:
        wts, kernel = ctypes.WinDLL("wtsapi32"), ctypes.WinDLL("kernel32")
        wts.WTSEnumerateProcessesW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.POINTER(Info)),
                                               ctypes.POINTER(wintypes.DWORD)]
        wts.WTSFreeMemory.argtypes, wts.WTSFreeMemory.restype = [ctypes.c_void_p], None
        session, table, count = wintypes.DWORD(), ctypes.POINTER(Info)(), wintypes.DWORD()
        kernel.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
        if not session.value or not wts.WTSEnumerateProcessesW(None, 0, 1, ctypes.byref(table), ctypes.byref(count)):
            return []
        try:
            return [table[i].pid for i in range(count.value)
                    if table[i].sid == session.value and wanted(str(table[i].name or "").lower())]
        finally:
            wts.WTSFreeMemory(ctypes.cast(table, ctypes.c_void_p))
    except Exception as exc:  # noqa: BLE001
        log.info("读云端会话里的进程失败：%s", type(exc).__name__)
        return []


def _end_express_here() -> int:
    done = 0
    for pid in _processes_here(lambda name: name.startswith("expressi")):
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype, kernel.OpenProcess.argtypes = wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.TerminateProcess.argtypes, kernel.CloseHandle.argtypes = [wintypes.HANDLE, wintypes.UINT], [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x0001, False, pid)   # PROCESS_TERMINATE
        if handle:
            done += bool(kernel.TerminateProcess(handle, 0))
            kernel.CloseHandle(handle)
    return done


__all__ = ["ANY", "APP", "ENV", "MARK", "OWNER_FILE", "PROGRAM", "SEAT", "SEAT_WATCH", "Seat", "WATCH", "Watch", "client_now", "close_unused_express", "here", "in_app",
           "initial_program", "just_logged_on", "keep_window", "may_take", "mine", "number_of", "program", "remote_app_here", "settle", "start_watch"]
