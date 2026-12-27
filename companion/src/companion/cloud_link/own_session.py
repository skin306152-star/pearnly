# -*- coding: utf-8 -*-
"""CC 自己的云端会话（用户 12-26：会计登没登小程序，CC 都照常用；不被挤、不挤她、不打断她，云端不多占资源）。

主机的策略是每个账号一个会话。普通桌面类型的连接之间，主机随时可能把一个接到另一个里——带不带启动程序、带哪一串都挡不住，两个方向都有
（12-26 云端主机重现 8 次）。RemoteApp 类型的会话主机另算：7 轮、谁先谁后、隔 20 秒到 10 分钟，没有一次碰到会计的桌面。所以：

- **编号 0 = RemoteApp 类型**（:data:`APP`），平常都用它。每次登录上由桥叫主机在会话里起这个程序：设上 :data:`ENV` 再打开启动文件夹里的
  ``CC.lnk``（云端 CC 自己升级时改它指向新版本；路径由云端那边的 cmd 展开）。这种会话没有桌面，占内存约是桌面会话的一半，云端 CC 退出后
  主机自己注销它，不留残余。它会把会话里的窗口画到本机，所以连接放在本机一个看不见的桌面上（``screen``）。
- 会话里没有窗口约 30 秒就会被主机注销：云端 CC 留一个 1×1、放在屏幕外的窗口撑着（:func:`keep_window`）。
- 会话里别的程序一律不碰、不结束：服务商的登录脚本要是在里面开了 Express，凭名字分不出它是不是谁正用着的，结束一个开着账套的
  Express 会坏账；12-26 真机 9 轮里这个会话一次也没见到 Express 开着，所以不留「替它关」这一步。
- 会计登录时启动文件夹也会拉起一份云端 CC：看到 :data:`MARK` 知道 CC 有自己的会话，立刻退出（:func:`settle`）。
- 主机换给 CC 一个新会话后（注销、重启、换编号），接上的那份记下位子（:func:`take_seat`）；旧会话里的那份看到位子不是自己的、没人连着、
  手上没有单，就注销自己的会话（:class:`Seat`）。任何时候属于 CC 的会话只留一个，别人的会话从不碰。注销之前先认清（12-27 整批审查
  C1）：这份自己在这个会话里接过桥、读得到会话确实断开着、会话里没有谁在用的程序（:func:`in_use_here`）；有一样认不清就不注销，
  留着过 10 秒再看——会计断开没注销、Express 还开着账套的会话，注销就是强行结束它。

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
_DISCONNECTED = 4      # WTSDisconnected：会话在、没人连着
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


def attached() -> Optional[bool]:
    """当前会话此刻有没有人连着：有（WTSActive）回 True，确实断开着（WTSDisconnected）回 False；读不到、正在接上、空闲等别的状态
    回 None——认不清，不等于没人连着。"""
    import ctypes

    state = _ask(_STATE, lambda at: ctypes.c_int.from_address(at).value)
    return True if state == _ACTIVE else False if state == _DISCONNECTED else None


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
    连着两次都没有单在做、会话里没有谁在用的程序，就注销自己。别人的会话里（编号空）、这份没在这里接过桥的会话，从不注销。
    ``busy`` 由 ``main.step_cloud_loop`` 接上。"""

    def __init__(self, base: Callable[[], Optional[Path]], number=None, session: Callable[[], int] = session_id,
                 connected: Optional[Callable[[], Optional[bool]]] = None, log_off: Callable[[], None] = _log_off,
                 others: Optional[Callable[[], Optional[list]]] = None) -> None:
        self._base, self._number, self._session = base, number or mine, session
        self._connected, self._log_off = connected or attached, log_off
        self._others = others or (lambda: in_use_here())
        self.busy: Callable[[], bool] = lambda: False
        self._idle, self._started = 0, False
        self._held = False            # 这份在这个会话里接过桥：只凭会话的样子认不准是不是 CC 的（会计也可能用同一类会话）
        self._said: Optional[str] = None

    def _me(self) -> str:
        number, session = self._number(), self._session()
        return f"{number} {session}" if number and session else ""

    def take(self) -> None:
        me, base = self._me(), self._base()
        if not me or base is None:
            return
        self._held = True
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
            now = (Path(base) / SEAT).read_text(encoding="ascii").strip() if me and base is not None and self._held else ""
        except (OSError, ValueError):
            now = ""
        # 读不到有没有人连着（None）不算没人连着
        gone = bool(now) and now != me and self._connected() is False and not self.busy()
        self._idle = self._idle + 1 if gone else 0
        if self._idle < 2:
            return False
        others = self._others()
        if others is None or others:
            said = "?" if others is None else ",".join(others)
            if said != self._said:    # 同一种情况只记一行，不是每 10 秒一行
                self._said = said
                log.info("CC 换了新的云端会话；旧的这个里还有程序开着或看不清，不注销 · 程序=%s", said)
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


# 会话里「谁在用的程序」：「移除」后注销前也用这一份（``cloud_self._session_script`` 从这里生成；11-30 主会话：绝不能注销用户的工作会话）
_WORK = ("express", "excel", "winword")      # 这几样不看有没有窗口；``expressi`` 打头的（ExpressI、ExpressI-Cloud…）同
_OURS = ("companion",)                       # 云端 CC 自己（含别的版本目录起的那份）
# 会话自带的外壳与系统进程：它们的窗口不算有人在用
_SHELL = frozenset({"rdpshell", "rdpinit", "rdpclip", "csrss", "winlogon", "logonui", "dwm", "sihost", "taskhostw", "ctfmon",
                    "conhost", "fontdrvhost", "textinputhost", "shellexperiencehost", "startmenuexperiencehost", "searchhost",
                    "searchapp", "runtimebroker", "svchost", "dllhost", "smartscreen", "securityhealthsystray"})
_FOLDER = ("cabinetwclass", "explorewclass")  # 资源管理器只算开着的文件夹


def _bare(name: str) -> str:
    name = str(name or "").strip().lower()
    return name[:-4] if name.endswith(".exe") else name


ASK_SECONDS = 60.0    # 问过谁开着账套、没问出空闲的：隔这么久再问
_asked: Optional[tuple] = None   # （什么时候问的，问的是哪些进程）
AUTO_SECONDS = 60.0   # 服务商自动开的 Express 都在会话起来后 5–7 秒（12-27 真机三个会话）；晚于这么久的是人开的


def idle_express(table: Optional[Callable[[], Optional[dict]]] = None, *, app: Optional[Callable[[], bool]] = None,
                 began: Optional[Callable[[int], Optional[float]]] = None, books: Optional[Callable[[], Optional[list]]] = None,
                 holders: Optional[Callable[[list], dict]] = None, clock: Callable[[], float] = time.monotonic) -> set:
    """服务商随会话自动开、没有人在用的 Express 的进程号（D-162）。三样都成立才算：在 CC 自己的隐藏会话里（它的窗口画在本机看不见的
    桌面上，没有人能点）；会话起来 :data:`AUTO_SECONDS` 秒内开的；没开着任何账套的表文件。有一样认不清、查不出就不算进来，从不抛。
    最后一样要问一遍全部账套的表文件：同一批进程刚答过「开着」或没查出来，:data:`ASK_SECONDS` 秒内不再问（旧会话每 10 秒看一次）。"""
    global _asked
    try:
        names = (table or _session_table)() or {}
        found = {pid for pid, name in names.items() if _bare(name).startswith("expressi")}
        if not found or not (app or in_app)():
            return set()
        times = {pid: (began or _began)(pid) for pid in names}
        first = min((at for at in times.values() if at is not None), default=None)
        others = any(at is not None for pid, at in times.items() if pid not in found)   # 只读得到 Express 自己：不知道会话何时起的
        if first is None or not others:
            return set()
        found = {pid for pid in found if times[pid] is not None and times[pid] - first <= AUTO_SECONDS}
        if not found or (_asked is not None and _asked[1] == found and clock() - _asked[0] < ASK_SECONDS):
            return set()
        _asked = (clock(), set(found))
        folders = (books or _books)()
        if not folders:
            return set()
        if holders is None:
            from ..express_operator.book_holders import query as holders
        idle = found - {int(pid) for pids in holders(list(folders)).values() for pid in pids}
        if idle:
            _asked = None
        return idle
    except Exception as exc:  # noqa: BLE001 - 认不清：都按有人在用
        log.info("认不出 Express 是不是自动开的：%s", type(exc).__name__)
        return set()


def _books() -> Optional[list]:
    """这台云端主机上已知的全部账套文件夹；没有数据根、一个根下多到列不全都回 None。"""
    from .. import express_machine
    from ..express_operator import book_holders
    from ..profile_store import ProfileStore

    found: list = []
    for root in express_machine.machine_roots(ProfileStore.load()):
        here = book_holders.other_books(os.path.join(root, "-"))   # 这个根下所有带表文件的文件夹
        if len(here) >= book_holders.DIRS_MAX:
            return None
        found += here
    return found or None


def _began(pid: int) -> Optional[float]:
    """进程什么时候起的（秒，只用来相减）；不是 Windows、读不了回 None。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.OpenProcess.argtypes, kernel.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, int(pid))   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        made, *rest = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, ctypes.byref(made), *(ctypes.byref(item) for item in rest)):
            return None
        return ((made.dwHighDateTime << 32) | made.dwLowDateTime) / 1e7
    finally:
        kernel.CloseHandle(handle)


def in_use_here(table: Optional[Callable[[], Optional[dict]]] = None, windows: Optional[Callable[[], Optional[list]]] = None,
                me: Optional[int] = None, idle: Optional[Callable[[Callable[[], dict]], set]] = None) -> Optional[list]:
    """本会话里像是有人在用的程序（小写名，排好序）；空 = 没有。进程表或窗口读不到回 None——认不清，调用方按「有」办。
    只读，不碰任何进程。窗口的进程不在表里记作 ``?``。"""
    names = (table or _session_table)()
    shown = (windows or _windows_here)() if names else None
    if not names or shown is None:
        return None
    me = os.getpid() if me is None else me
    auto = (idle or idle_express)(lambda: names)
    found = {name for pid, name in ((pid, _bare(name)) for pid, name in names.items())
             if pid not in auto and (name in _WORK or name.startswith("expressi"))}
    for pid, kind in shown:
        name = _bare(names.get(pid, "?")) if pid in names else "?"
        if pid == me or pid in auto or name in _OURS or name in _SHELL:
            continue
        if name == "explorer" and str(kind or "").lower() not in _FOLDER:
            continue
        found.add(name)
    return sorted(found)


def _windows_here() -> Optional[list]:
    """本会话桌面上看得见、有标题、没有属主的顶层窗口：``[(进程号, 窗口类名)]``；不是 Windows、读不了回 None。"""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    try:
        user32 = ctypes.WinDLL("user32")
        user32.GetWindow.argtypes, user32.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
        user32.IsWindowVisible.argtypes = user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        found: list = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(window, _extra):
            if user32.IsWindowVisible(window) and not user32.GetWindow(window, 4) and user32.GetWindowTextLengthW(window) > 0:
                pid, kind = wintypes.DWORD(), ctypes.create_unicode_buffer(128)
                user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
                user32.GetClassNameW(window, kind, 128)
                found.append((int(pid.value), kind.value))
            return True

        user32.EnumWindows.argtypes = [type(each), wintypes.LPARAM]
        return found if user32.EnumWindows(each, 0) else None
    except Exception as exc:  # noqa: BLE001
        log.info("读云端会话里的窗口失败：%s", type(exc).__name__)
        return None


def _session_table() -> Optional[dict]:
    """本会话里的进程 ``{进程号: 名字}``；不是 Windows、读不了回 None。"""
    if sys.platform != "win32":
        return None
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
            return None
        try:
            return {int(table[i].pid): str(table[i].name or "") for i in range(count.value) if table[i].sid == session.value}
        finally:
            wts.WTSFreeMemory(ctypes.cast(table, ctypes.c_void_p))
    except Exception as exc:  # noqa: BLE001
        log.info("读云端会话里的进程失败：%s", type(exc).__name__)
        return None


def _processes_here(wanted: Callable[[str], bool]) -> list:
    """本会话里名字合 ``wanted``（小写）的进程号；不是 Windows、读不了回空。"""
    return [pid for pid, name in (_session_table() or {}).items() if wanted(name.lower())]


__all__ = ["ANY", "APP", "ENV", "MARK", "OWNER_FILE", "PROGRAM", "SEAT", "SEAT_WATCH", "Seat", "WATCH", "Watch", "attached", "client_now", "here", "idle_express", "in_app", "in_use_here",
           "initial_program", "keep_window", "may_take", "mine", "number_of", "program", "remote_app_here", "settle", "start_watch"]
